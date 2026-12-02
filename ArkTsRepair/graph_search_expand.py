import json
import os
from typing import Set, List, Dict, Optional
from pathlib import Path


def is_test_file(file_path):
    """
    判断文件路径是否包含test或tests文件夹

    Args:
        file_path: 文件路径

    Returns:
        是否包含test/tests文件夹
    """
    # 将路径分割成部分
    path_parts = file_path.split('/')

    # 检查是否有任何部分包含test（不区分大小写）
    for part in path_parts:
        if part.lower() in ['test', 'tests']:
            return True

    return False


class DependencyExpander:
    """依赖关系扩展器 - 基于DEPENDS_ON关系扩展文件"""

    def __init__(self, graph_data: dict):
        self.graph_data = graph_data
        self._build_indices()

    def _build_indices(self):
        """构建索引"""
        # 文件节点索引 - 只存储文件节点
        self.file_nodes = {}  # 文件路径 -> 文件信息

        for node in self.graph_data.get('nodes', []):
            data = node.get('data', {})
            node_id = data.get('id', '')
            node_type = data.get('type', '')
            node_name = data.get('name', '')

            # 只索引文件类型的节点，且ID就是路径
            if node_type == 'file' and node_id:
                self.file_nodes[node_id] = {
                    'id': node_id,
                    'path': node_name
                }

        print(f"  找到 {len(self.file_nodes)} 个文件节点")

        # 依赖关系索引 - 只关注文件间的DEPENDS_ON关系
        self.depends_on = {}  # 文件路径 -> [依赖的文件路径列表]
        self.depended_by = {}  # 文件路径 -> [被谁依赖的文件路径列表]

        for edge in self.graph_data.get('edges', []):
            data = edge.get('data', {})
            source = data.get('source', '')
            target = data.get('target', '')
            relation = data.get('relation', '')

            # 只处理DEPENDS_ON关系
            if relation == 'DEPENDS_ON':
                # 检查源和目标是否都是文件
                if source in self.file_nodes and target in self.file_nodes:
                    # 正向依赖：source依赖target
                    if source not in self.depends_on:
                        self.depends_on[source] = []
                    if target not in self.depends_on[source]:
                        self.depends_on[source].append(target)

                    # 反向依赖：target被source依赖
                    if target not in self.depended_by:
                        self.depended_by[target] = []
                    if source not in self.depended_by[target]:
                        self.depended_by[target].append(source)

        print(f"  找到 {len(self.depends_on)} 个文件有依赖关系")

    def expand_single_file(self, file_path: str, max_depth: int = 1) -> List[str]:
        """
        扩展单个文件的所有依赖（包含直接和间接）

        Args:
            file_path: 文件路径
            max_depth: 最大扩展深度

        Returns:
            扩展的文件列表（包含所有深度的依赖）
        """
        if file_path not in self.file_nodes:
            print(f"    警告: 文件不在图谱中: {file_path}")
            return []

        # BFS收集所有依赖文件
        visited = set([file_path])  # 已访问的文件（包含自身）
        queue = [(file_path, 0)]  # (文件路径, 当前深度)
        all_deps = set()

        while queue:
            current_path, depth = queue.pop(0)

            # 达到最大深度，停止扩展
            if depth >= max_depth:
                continue

            # # 获取当前文件依赖的文件（向外依赖）
            # if current_path in self.depends_on:
            #     for dep_path in self.depends_on[current_path]:
            #         # 检查是否是测试文件
            #         if is_test_file(dep_path):
            #             print(f"    跳过测试文件: {dep_path}")
            #             continue
            #
            #         if dep_path not in visited:
            #             visited.add(dep_path)
            #             all_deps.add(dep_path)
            #             queue.append((dep_path, depth + 1))

            # 获取依赖当前文件的文件（向内依赖）
            if current_path in self.depended_by:
                for dep_path in self.depended_by[current_path]:
                    # 检查是否是测试文件
                    if is_test_file(dep_path):
                        print(f"    跳过测试文件: {dep_path}")
                        continue

                    if dep_path not in visited:
                        visited.add(dep_path)
                        all_deps.add(dep_path)
                        queue.append((dep_path, depth + 1))

        return list(all_deps)

    def expand_files(self, file_paths: List[str], max_depth: int = 1) -> Dict[str, List[str]]:
        """
        扩展多个文件，返回每个文件对应的扩展文件列表

        Args:
            file_paths: 文件路径列表
            max_depth: 最大扩展深度

        Returns:
            字典: {文件路径: [扩展的文件列表]}
        """
        result = {}

        for file_path in file_paths:
            print(f"  扩展: {file_path}")
            expanded = self.expand_single_file(file_path, max_depth)
            if expanded:
                result[file_path] = expanded
                print(f"    找到 {len(expanded)} 个相关文件")
            else:
                result[file_path] = []
                print(f"    没有找到相关文件")

        return result


def process_all_projects():
    """处理所有项目，生成指定格式的JSONL"""

    results = []
    total_projects = 0
    success_projects = 0

    # 遍历所有定位文件
    input_path = Path('localization_file')
    for json_file in input_path.rglob('*.json'):
        total_projects += 1
        print(f"\n{'=' * 60}")
        print(f"处理: {json_file}")
        print(f"{'=' * 60}")

        try:
            # 读取定位文件
            with open(json_file, 'r', encoding='utf-8') as f:
                data = json.load(f)

            # 提取可疑文件（精准匹配，只取relevant_files中的路径）
            suspicious_files = []
            if 'analysis' in data and 'relevant_files' in data['analysis']:
                for item in data['analysis']['relevant_files']:
                    file_path = item.get('file_path', '')
                    if file_path:
                        suspicious_files.append(file_path)

            if not suspicious_files:
                print(f"  没有找到可疑文件")
                continue

            # 获取项目信息
            path_parts = Path(json_file).parts
            repo = '/'.join(path_parts[1:3])
            repo_id = path_parts[3].replace('.json', '')

            print(f"  项目: {repo}")
            print(f"  ID: {repo_id}")
            print(f"  可疑文件: {suspicious_files}")

            # 构建图谱文件路径
            graph_file = os.path.join(
                'repo_graph',
                f"{repo.replace('/', '_')}_{repo_id}.json"
            )

            if not os.path.exists(graph_file):
                print(f"  图谱文件不存在: {graph_file}")
                continue

            # 加载图谱数据
            with open(graph_file, 'r', encoding='utf-8') as f:
                graph_data = json.load(f)

            # 创建扩展器并执行依赖扩展
            expander = DependencyExpander(graph_data)

            # 扩展每个可疑文件
            extend_files = {}
            all_expanded_files = set()  # 用于统计去重后的总文件数

            for file_path in suspicious_files:
                expanded = expander.expand_single_file(file_path, max_depth=1)
                if expanded:
                    extend_files[file_path] = expanded
                    all_expanded_files.update(expanded)  # 添加到总集合中
                    print(f"    {file_path} -> 找到 {len(expanded)} 个相关文件")

            # 构建输出结果
            result = {
                "repo": repo,
                "repo_id": repo_id,
                "extend_files": extend_files,
                "file_count": len(all_expanded_files)  # 去重后的总文件数
            }

            results.append(result)
            success_projects += 1

            print(f"\n结果统计:")
            print(f"  成功扩展的文件数: {len(extend_files)}")
            print(f"  总扩展关系数: {sum(len(v) for v in extend_files.values())}")
            print(f"  去重后总文件数: {len(all_expanded_files)}")

        except Exception as e:
            print(f"  错误: {e}")
            continue

    # 保存结果
    output_file = 'graph_search/results_fl_expand.jsonl'
    os.makedirs('suspicious_files', exist_ok=True)

    with open(output_file, 'w', encoding='utf-8') as f:
        for result in results:
            f.write(json.dumps(result, ensure_ascii=False) + '\n')

    print(f"\n{'=' * 60}")
    print(f"处理完成！")
    print(f"总项目数: {total_projects}")
    print(f"成功项目数: {success_projects}")
    print(f"结果保存在: {output_file}")


if __name__ == "__main__":
    # 先测试单个项目
    # test_single_project()

    # 然后批量处理所有项目
    process_all_projects()
