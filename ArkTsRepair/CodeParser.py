import os
import json
import ctypes
from pathlib import Path
from tqdm import tqdm
from tree_sitter import Language, Parser


def _load_arkts_language():
    path = Path(__file__).resolve().parent / 'build' / 'my-languages.so'
    try:
        return Language(str(path), 'arkts')
    except (TypeError, ValueError):
        native = ctypes.CDLL(str(path))
        language_fn = native.tree_sitter_arkts
        language_fn.restype = ctypes.c_void_p
        capsule_api = ctypes.pythonapi.PyCapsule_New
        capsule_api.restype = ctypes.py_object
        capsule_api.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
        return Language(capsule_api(language_fn(), b'tree_sitter.Language', None))


def _set_parser_language(parser, language):
    try:
        parser.set_language(language)
    except AttributeError:
        parser.language = language


def is_test_related_path(path):
    """
    判断路径（目录或文件）是否属于HarmonyOS/ArkTS项目的测试代码。

    HarmonyOS工程（DevEco Studio默认模板）的测试代码约定：
    - 本地单元测试位于模块的 src/test/ 目录下（如 entry/src/test/ets/test/LocalUnit.test.ets）
    - 端到端/设备测试位于模块的 src/ohosTest/ 目录下（如 entry/src/ohosTest/ets/test/Ability.test.ets）
    - 测试文件名通常以 .test.ets / .test.ts（或 .spec.ets / .spec.ts）结尾

    仅按路径分段做精确匹配（而非子串匹配），避免像 Attestation、Latest、Contest 等
    含有“test”子串但并非测试代码的正常业务命名被误判。
    """
    normalized = path.replace('\\', '/').strip('/')
    if not normalized:
        return False

    segments = normalized.split('/')
    test_dir_segments = {'test', 'ohostest', 'ohos_test'}
    if any(seg.lower() in test_dir_segments for seg in segments):
        return True

    filename_lower = segments[-1].lower()
    test_filename_suffixes = ('.test.ets', '.test.ts', '.spec.ets', '.spec.ts')
    return filename_lower.endswith(test_filename_suffixes)


class CodeParser:
    def __init__(self):
        """
        Initializes the parser with the ArkTS language.
        """
        # Load the compiled language
        self.ARKTS_LANGUAGE = _load_arkts_language()
        self.parser = Parser()

    def extract_code_structure(self, file_content, language):
        """
        Extracts the file's top-level nodes (classes, structs, namespaces, functions,
        interfaces, type aliases, enums, top-level statements, ...) as coarse-grained
        blocks. Each block keeps its full source text so it can be handed to an LLM
        as-is for summarization, instead of being split into nested class/function
        sub-structures.

        Parameters:
            file_content (str): The content of the file to parse.
            language (Language): The Tree-sitter language instance (ArkTS).

        Returns:
            dict: A dictionary of block_N -> block info for the file's top-level nodes.
        """
        _set_parser_language(self.parser, language)
        tree = self.parser.parse(bytes(file_content, "utf8"))
        root_node = tree.root_node
        lines = file_content.splitlines()

        def get_previous_comments(node):
            """
            Extracts all relevant comments preceding a node, including multi-line and consecutive blocks.

            Parameters:
                node (Node): The Tree-sitter node to check for preceding comments.

            Returns:
                str: The comments preceding the node, if any.
            """
            start_line = node.start_point[0]
            comments = []
            for i in range(start_line - 1, -1, -1):  # Traverse lines backward
                line = lines[i].strip()
                if line.startswith("//") or line.startswith("/*") or line.startswith("*"):
                    comments.append(line)
                elif line == "":  # Allow empty lines between comments
                    if comments:  # Stop if we already found comments and hit another empty line
                        break
                else:  # Stop at the first non-comment line
                    break
            return "\n".join(reversed(comments)) if comments else None

        # import_statement is skipped: DependencyGraph.py already extracts import
        # relationships separately, so there is nothing left to summarize here.
        SKIP_TYPES = {"import_statement", "hash_bang_line", "empty_statement"}

        result = {}
        block_counter = 0
        for node in root_node.children:
            if node.type in SKIP_TYPES:
                continue

            # export_statement wraps the real declaration. Unwrap it to get the
            # declaration's name/type, but keep the outer node's full text (which
            # includes the "export" keyword) as the block content.
            target_node = node
            if node.type == "export_statement":
                decl_node = node.child_by_field_name("declaration")
                if decl_node is None:
                    # `export { a, b };` / `export default <expr>;` — nothing
                    # structural underneath to summarize.
                    continue
                target_node = decl_node
            elif node.type == "expression_statement" and node.named_child_count == 1 \
                    and node.named_children[0].type == "internal_module":
                # `namespace` isn't a reserved word in this grammar, so a bare
                # top-level `namespace Foo { ... }` (no export/declare prefix)
                # parses as an expression_statement wrapping internal_module.
                target_node = node.named_children[0]
            elif node.type == "ambient_declaration" and node.named_child_count == 1:
                # `declare namespace/class/function ...` wraps the real
                # declaration the same way export_statement does. Unwrap it to
                # get the real name/type, keeping the outer "declare ..." text
                # as the block content.
                target_node = node.named_children[0]

            name_node = target_node.child_by_field_name("name")
            block_counter += 1
            if name_node:
                name = name_node.text.decode("utf8")
            elif target_node.type in ("lexical_declaration", "variable_declaration"):
                # No single "name" field: the declared names live on each
                # variable_declarator child (`const a = 1, b = 2;`).
                declarator_names = [
                    declarator.child_by_field_name("name").text.decode("utf8")
                    for declarator in target_node.named_children
                    if declarator.type == "variable_declarator" and declarator.child_by_field_name("name")
                ]
                name = ", ".join(declarator_names) if declarator_names else f"{target_node.type}_{block_counter}"
            else:
                name = f"{target_node.type}_{block_counter}"
            signature = get_previous_comments(node) or ""
            content = "\n".join(lines[node.start_point[0]:node.end_point[0] + 1])

            result[f"block_{block_counter}"] = {
                "node_type": target_node.type,
                "name": name,
                "signature": signature,
                "content": content,
                "start_line": node.start_point[0] + 1,
                "end_line": node.end_point[0] + 1,
            }

        return result

    def parse_file(self, file_path):
        """
        Parses an ArkTS (.ets) file and returns its structure in JSON format.

        Parameters:
            file_path (str): The path to the file to parse.

        Returns:
            dict: The structure of the parsed file or an error message.
        """
        try:
            with open(file_path, "r", encoding="utf8") as file:
                content = file.read()

            # Determine the language based on file extension
            if file_path.endswith((".ets", ".ts")):
                language = self.ARKTS_LANGUAGE
            else:
                return {"error": "Unsupported file extension."}

            # Extract structure
            structure = self.extract_code_structure(content, language)
            return structure
        except Exception as e:
            return {"error": str(e)}


# Example Usage
if __name__ == "__main__":
    if not os.path.exists('code_structure'):
        os.makedirs('code_structure')

    for repo_name in tqdm(os.listdir('repo_defect')):
        repo_path = os.path.join('repo_defect', repo_name)
        if not os.path.isdir(repo_path):
            continue

        parser = CodeParser()
        result = {}
        output_path = os.path.join('code_structure', repo_name.replace('/', '_') + '.json')

        if os.path.exists(output_path):
            continue

        print(f"Processing: {repo_path}")
        EXCLUDED_DIRS = {'build', 'oh_modules', 'node_modules', '.git', '.hvigor', '.idea'}
        ets_files = []
        for root, dirs, files in os.walk(repo_path):
            dirs[:] = [d for d in dirs if d not in EXCLUDED_DIRS]
            rel_root = os.path.relpath(root, repo_path)
            if is_test_related_path(rel_root):
                continue
            for file_name in files:
                if is_test_related_path(file_name):
                    continue
                file_path = os.path.join(root, file_name)
                if file_path.split('.')[-1] in ['ets', 'ts']:
                    ets_files.append(file_path)

        for file in ets_files:
            result[file] = parser.parse_file(file)

        with open(output_path, "w", encoding="utf8") as output_file:
            json.dump(result, output_file, ensure_ascii=False, indent=4)
        print(f"Code structure has been saved to {output_path}")
