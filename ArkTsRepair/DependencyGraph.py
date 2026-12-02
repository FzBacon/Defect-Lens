import os
import json
import ctypes
from pathlib import Path
import networkx as nx
from tree_sitter import Language, Parser
from pyvis.network import Network
import matplotlib.pyplot as plt
from tqdm import tqdm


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


class DependencyGraph:
    def __init__(self):
        """
        Initializes the parser with the ArkTS language.
        """
        self.ARKTS_LANGUAGE = _load_arkts_language()
        self.parser = Parser()

    def extract_imports(self, file_content, language):
        """
        Extracts import statements from the file content.

        Parameters:
            file_content (str): The content of the file to parse.
            language (Language): The Tree-sitter language instance.

        Returns:
            list: A list of imported module/file names.
        """
        _set_parser_language(self.parser, language)
        tree = self.parser.parse(bytes(file_content, "utf8"))
        root_node = tree.root_node
        imports = []

        def traverse(node):
            if node.type in ("import_statement", "export_statement", "lazy_import_statement"):
                import_path_node = node.child_by_field_name("source")
                if import_path_node:
                    import_path = import_path_node.text.decode("utf8").strip("\"'")
                    imports.append(import_path)
            for child in node.children:
                traverse(child)

        traverse(root_node)
        return imports

    def parse_project(self, root_dir):
        """
        Parses all ArkTS (.ets) files in a directory to build import relationships.

        Parameters:
            root_dir (str): The root directory containing the project files.

        Returns:
            nx.DiGraph: A directed graph representing the import relationships.
        """
        graph = nx.DiGraph()

        for dirpath, _, filenames in os.walk(root_dir):
            rel_dirpath = os.path.relpath(dirpath, root_dir)
            if is_test_related_path(rel_dirpath):
                continue
            for filename in filenames:
                if is_test_related_path(filename):
                    continue
                if filename.endswith(".ets"):
                    file_path = os.path.join(dirpath, filename)
                    with open(file_path, "r", encoding="utf8") as file:
                        content = file.read()

                    language = self.ARKTS_LANGUAGE

                    # Extract imports
                    imports = self.extract_imports(content, language)

                    # Add edges for imports
                    graph.add_node(file_path, type="file")
                    for imp in imports:
                        # Only relative imports ("./" or "../") can resolve to a local
                        # .ets file. Bare module names (npm packages, path aliases) and
                        # system packages (e.g. "@ohos.hilog", "@kit.ArkUI") are external
                        # and must not be treated as local file nodes.
                        if not (imp.startswith("./") or imp.startswith("../")):
                            continue

                        _, ext = os.path.splitext(imp)
                        if ext:
                            if ext != '.ets':
                                continue
                        else:
                            imp += '.ets'

                        if imp.startswith("./"):
                            imp = os.path.join(dirpath, imp[2:])
                        elif imp.startswith("../"):
                            imp_path = dirpath
                            while imp.startswith("../"):
                                imp_path = os.path.dirname(imp_path)
                                imp = imp[3:]
                            imp = os.path.join(imp_path, imp)
                        graph.add_edge(file_path, imp, type="import")

        return graph

    def save_graph(self, graph, output_path):
        """
        Saves the graph to a JSON file.

        Parameters:
            graph (nx.DiGraph): The directed graph.
            output_path (str): The path to save the graph.
        """
        data = nx.readwrite.json_graph.node_link_data(graph)
        with open(output_path, "w", encoding="utf8") as file:
            json.dump(data, file, ensure_ascii=False, indent=4)

    def visualize_graph_static(self, graph, output_image_path):
        """
        Visualizes the dependency graph as a static image.
        """
        plt.figure(figsize=(14, 10))
        pos = nx.spring_layout(graph, seed=42)  # Consistent layout
        nx.draw(
            graph, pos,
            with_labels=True,
            node_color="lightblue",
            edge_color="gray",
            node_size=2000,
            font_size=10,
            alpha=0.8,
            arrowsize=15
        )
        plt.title("File Dependency Graph", fontsize=16)
        plt.savefig(output_image_path)
        plt.show()
        print(f"Static graph saved as {output_image_path}")

    def visualize_graph_interactive(self, graph, output_html_path):
        """
        Visualizes the dependency graph as an interactive HTML file.
        """
        net = Network(notebook=False, height="750px", width="100%", directed=True)

        for node, attrs in graph.nodes(data=True):
            net.add_node(node, title=attrs.get('type', 'File'), label=node)

        for u, v, attrs in graph.edges(data=True):
            edge_type = attrs.get("type", "Edge")
            net.add_edge(u, v, title=edge_type)

        net.save_graph(output_html_path)
        print(f"Interactive graph saved as {output_html_path}")


if __name__ == "__main__":
    if not os.path.exists('dependency_graph'):
        os.makedirs('dependency_graph')

    for repo_name in tqdm(os.listdir('repo_defect')):
        root_directory = os.path.join('repo_defect', repo_name)
        if not os.path.isdir(root_directory):
            continue

        output_path = os.path.join('dependency_graph', repo_name.replace('/', '_') + '.json')

        if os.path.exists(output_path):
            continue

        print(f"Processing: {root_directory}")
        parser = DependencyGraph()
        dependency_graph = parser.parse_project(root_directory)
        parser.save_graph(dependency_graph, output_path)
        print(f"Dependency graph saved to {output_path}")
