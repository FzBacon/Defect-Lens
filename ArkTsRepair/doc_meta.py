import os
import json
import time
import ctypes
from pathlib import Path
from tqdm import tqdm
from tree_sitter import Language, Parser
import transformers

_MODULE_DIR = Path(__file__).resolve().parent
tokenizer = transformers.AutoTokenizer.from_pretrained(
    str(_MODULE_DIR / 'deepseek_v4_tokenizer'),
    trust_remote_code=True,
)


def _load_arkts_language():
    path = _MODULE_DIR / 'build' / 'my-languages.so'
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

# Maps tree-sitter node types (see CodeParser.extract_code_structure) to
# human-readable labels used in the generated doc meta.
# 只保留有功能含义的代码块类型
NODE_TYPE_LABELS = {
    "class_declaration": "Class",
    "abstract_class_declaration": "Class",
    "struct_declaration": "Struct",
    "internal_module": "Namespace",
    "interface_declaration": "Interface",
    "function_declaration": "Function",
    "generator_function_declaration": "Function",
    "enum_declaration": "Enum",  # 枚举保留，可能包含业务逻辑
}


class CodeParser:
    def __init__(self):
        """
        Initializes the parser with the ArkTS language.
        """
        # Load the compiled languages
        self.ARKTS_LANGUAGE = _load_arkts_language()
        self.parser = Parser()

    def extract_code_structure(self, file_content, language):
        """
        Extracts class, function, and type alias information from the code using Tree-sitter.

        Parameters:
            file_content (str): The content of the file to parse.
            language (Language): The Tree-sitter language instance (ArkTS).

        Returns:
            dict: A dictionary representing the structure of the code.
        """
        _set_parser_language(self.parser, language)
        tree = self.parser.parse(bytes(file_content, "utf8"))
        root_node = tree.root_node

        def find_call_function(node):
            functions = []
            if node.type == 'call_expression':
                for children in node.children:
                    if children.type == "identifier":
                        call_name = children.text.decode("utf8")
                        functions.append(call_name)
                        break
            for child in node.children:
                functions.extend(find_call_function(child))
            return functions

        return find_call_function(root_node)

    def parse_function(self, file_path, content):
        """
        Parses an ArkTS file and returns its structure in JSON format.

        Parameters:
            file_path (str): The path to the file to parse.

        Returns:
            dict: The structure of the parsed file or an error message.
        """
        try:
            # Determine the language based on file extension
            if file_path.endswith(".ets"):
                language = self.ARKTS_LANGUAGE
            else:
                return {"error": "Unsupported file extension."}

            # Extract structure
            structure = self.extract_code_structure(content, language)
            return structure
        except Exception as e:
            return {"error": str(e)}


if __name__ == '__main__':
    if not os.path.exists('repo_doc_meta'):
        os.makedirs('repo_doc_meta')

    for repo_name in tqdm(os.listdir('repo_defect')):
        repo_path = os.path.join('repo_defect', repo_name)
        if not os.path.isdir(repo_path):
            continue

        save_path = os.path.join('repo_doc_meta', repo_name + '.jsonl')
        print(f"Processing: {save_path}")

        if os.path.exists(save_path):
            continue

        code_structure_file = os.path.join('code_structure', repo_name + '.json')
        dependency_graph_file = os.path.join('dependency_graph', repo_name + '.json')

        if not os.path.exists(code_structure_file):
            print(f"Warning: Code structure file not found: {code_structure_file}")
            continue

        if not os.path.exists(dependency_graph_file):
            print(f"Warning: Dependency graph file not found: {dependency_graph_file}")
            continue

        parser = CodeParser()

        import_info = {}
        with open(dependency_graph_file, 'r', encoding="utf-8") as f:
            file_dependency = json.load(f)
            dependencies = file_dependency['links']
            for dependency in dependencies:
                if dependency['source'] not in import_info.keys():
                    import_info[dependency['source']] = []
                    import_info[dependency['source']].append(dependency['target'])
                else:
                    import_info[dependency['source']].append(dependency['target'])

        with open(code_structure_file, 'r', encoding='utf-8') as f:
            code_structure = json.load(f)

        doc_meta = []
        for file_name in code_structure.keys():
            file_meta = {'file_name': file_name, 'node_meta': []}
            import_list = []
            if file_name in import_info.keys():
                import_list = import_info[file_name]
            import_file_meta = {}
            if len(import_list) > 0:
                for imp in import_list:
                    if imp not in code_structure.keys():
                        continue
                    if imp not in import_file_meta.keys():
                        import_file_meta[imp] = []
                        for key in code_structure[imp].keys():
                            import_file_meta[imp].append(code_structure[imp][key])
                    else:
                        for key in code_structure[imp].keys():
                            import_file_meta[imp].append(code_structure[imp][key])

            # code_structure[file_name] now holds coarse-grained, top-level
            # blocks (see CodeParser.extract_code_structure) rather than a
            # nested class -> functions structure, so each block is
            # summarized as a single unit.
            file_blocks = code_structure[file_name]
            for node_name in file_blocks.keys():
                block = file_blocks[node_name]

                # 过滤掉不需要生成文档的节点类型
                node_type = block.get('node_type', '')

                # 跳过注释节点
                if node_type == 'comment':
                    continue

                # 只处理NODE_TYPE_LABELS中定义的类型（Class、Function、Interface等）
                # 其他类型如变量声明、类型别名、表达式语句等都跳过
                if node_type not in NODE_TYPE_LABELS:
                    continue

                block_type = NODE_TYPE_LABELS[node_type]
                content = block['content']

                try:
                    token_list = tokenizer.encode(content)
                    if len(token_list) > 500000:
                        # log += file_name + '-' + node_name + '\n'
                        continue
                except:
                    continue

                call_functions = parser.parse_function(file_name, content)
                import_functions = []
                for call in call_functions:
                    for imp in import_file_meta.keys():
                        for imported_block in import_file_meta[imp]:
                            if call == imported_block['name']:
                                import_functions.append({'file': imp, 'function': imported_block})
                node_meta = {'type': block_type, 'class_or_function': block, 'import': import_functions}
                file_meta['node_meta'].append(node_meta)
            doc_meta.append(file_meta)

        with open(save_path, 'w', encoding='UTF-8') as f:
            for doc in doc_meta:
                f.write(json.dumps(doc) + "\n")
        print(f"Doc meta saved to {save_path}")
