import os
import json
import re
import time
from openai import OpenAI
from typing import Set, List, Dict, Optional, Tuple

# Credentials are supplied by the caller/environment; never commit them here.
os.environ.setdefault("OPENAI_API_KEY_1", "")
os.environ.setdefault("OPENAI_BASE_URL_1", "https://api.openai.com/v1")


def openai_chat(messages):
    client = OpenAI(
        api_key=os.environ.get("OPENAI_API_KEY_1"),
        base_url=os.environ.get("OPENAI_BASE_URL_1")
    )

    try:
        completion = client.chat.completions.create(
            model="deepseek-ai/DeepSeek-V4-Flash",
            max_tokens=4096,
            messages=messages
        )
        prompt_tokens = completion.usage.prompt_tokens
        completion_tokens = completion.usage.completion_tokens
        total_tokens = completion.usage.total_tokens
        return completion.choices[0].message.content, prompt_tokens, completion_tokens, total_tokens
    except Exception as e:
        print(e)
        return 'ERROR', 0, 0, 0


def read_file_content(file_path: str, instance_name: str) -> Optional[str]:
    """读取原始代码文件内容"""
    base_path = f"repo_defect/{instance_name}"
    full_path = os.path.normpath(os.path.join(base_path, file_path))

    if os.path.exists(full_path):
        try:
            with open(full_path, 'r', encoding='utf-8') as f:
                return f.read()
        except Exception as e:
            print(f"读取文件失败 {full_path}: {e}")
            return None
    else:
        print(f"文件不存在: {full_path}")
        return None


class GraphSearcher:
    """从图谱中检索函数/类/变量的相关代码及文件关系"""

    def __init__(self, graph_data: dict):
        self.graph_data = graph_data
        self._build_indices()

    @staticmethod
    def _get_file_from_node_id(node_id: str, node_type: str = '') -> str:
        """
        从节点 ID 中提取文件路径

        节点 ID 格式：
        - 文件节点：'entry/src/main/ets/common/Constants.ets'
        - 标准节点：'entry/src/main/ets/common/Constants.ets:Constants'
        - Pending 节点：'pending:entry/src/main/ets/common/Constants.ets:Constants'
        """
        if not node_id:
            return ''

        if node_type == 'file':
            return node_id

        if node_id.startswith('pending:'):
            rest = node_id[8:]  # 去掉 'pending:' 前缀
            return rest.rsplit(':', 1)[0] if ':' in rest else rest

        return node_id.split(':', 1)[0] if ':' in node_id else ''

    def _build_indices(self):
        """构建索引"""
        self.nodes_by_id = {}
        self.nodes_by_name_lower = {}
        self.nodes_by_file = {}
        self.files_by_path = {}  # 文件路径到节点ID的映射

        for node in self.graph_data.get('nodes', []):
            data = node.get('data', {})
            node_id = data.get('id', '')
            node_name = data.get('name', '')
            node_type = data.get('type', '')

            # 从节点 ID 中提取文件路径
            file_path = self._get_file_from_node_id(node_id, node_type)

            if node_id:
                self.nodes_by_id[node_id] = data

                if node_name:
                    lower_name = node_name.lower()
                    if lower_name not in self.nodes_by_name_lower:
                        self.nodes_by_name_lower[lower_name] = []
                    self.nodes_by_name_lower[lower_name].append(data)

                if file_path:
                    if file_path not in self.nodes_by_file:
                        self.nodes_by_file[file_path] = []
                    self.nodes_by_file[file_path].append(data)

                    # 如果是文件节点，建立路径到ID的映射
                    if node_type == 'file':
                        self.files_by_path[file_path] = node_id

        # 边索引
        self.edges_by_source = {}
        self.edges_by_target = {}
        self.relations_by_type = {}  # 按关系类型索引

        for edge in self.graph_data.get('edges', []):
            data = edge.get('data', {})
            source = data.get('source', '')
            target = data.get('target', '')
            relation = data.get('relation', '')

            if source:
                if source not in self.edges_by_source:
                    self.edges_by_source[source] = []
                self.edges_by_source[source].append(data)

                # 按关系类型索引
                if relation:
                    if relation not in self.relations_by_type:
                        self.relations_by_type[relation] = []
                    self.relations_by_type[relation].append(data)

            if target:
                if target not in self.edges_by_target:
                    self.edges_by_target[target] = []
                self.edges_by_target[target].append(data)

    def find_node_by_name_and_file(self, name: str, file_path: str) -> Optional[dict]:
        """通过名称和文件查找节点"""
        lower_name = name.lower()

        if lower_name in self.nodes_by_name_lower:
            for node in self.nodes_by_name_lower[lower_name]:
                node_id = node.get('id', '')
                node_type = node.get('type', '')

                # 从节点 ID 中提取文件路径
                node_file = self._get_file_from_node_id(node_id, node_type)

                if node_file == file_path:
                    return node
        return None

    def get_file_node_id(self, file_path: str) -> Optional[str]:
        """获取文件节点的ID"""
        return self.files_by_path.get(file_path)

    def extract_file_relationships(self, suspicious_files: List[str]) -> Dict:
        """
        提取文件间的核心关系（只输出最必要的信息）

        Args:
            suspicious_files: 可疑文件路径列表

        Returns:
            精简的文件关系字典
        """
        relationships = {
            'imports': [],  # 文件导入关系
            'calls': [],  # 函数调用关系
            'inherits': [],  # 继承关系
            'references': []  # 引用关系
        }

        file_node_ids = {}
        for file_path in suspicious_files:
            node_id = self.get_file_node_id(file_path)
            if node_id:
                file_node_ids[file_path] = node_id

        # 1. DEPENDS_ON关系（文件导入/依赖）
        for file_path, node_id in file_node_ids.items():
            if node_id in self.edges_by_source:
                for edge in self.edges_by_source[node_id]:
                    if edge.get('relation') == 'DEPENDS_ON':
                        target_id = edge.get('target')
                        # target_id 就是目标文件路径（因为 DEPENDS_ON 关系连接的是文件节点）
                        if target_id and target_id in suspicious_files:
                            relationships['imports'].append({
                                'from': file_path,
                                'to': target_id
                            })

        # 2. CALLS关系（函数调用）
        for edge in self.relations_by_type.get('CALLS', []):
            source_id = edge.get('source')
            target_id = edge.get('target')

            if source_id in self.nodes_by_id and target_id in self.nodes_by_id:
                source_node = self.nodes_by_id[source_id]
                target_node = self.nodes_by_id[target_id]

                # 从节点 ID 中提取文件路径
                source_file = self._get_file_from_node_id(source_id)
                target_file = self._get_file_from_node_id(target_id)
                source_func = source_node.get('name', '?')
                target_func = target_node.get('name', '?')

                if (source_file != target_file and
                        source_file in suspicious_files and
                        target_file in suspicious_files):
                    relationships['calls'].append({
                        'from': source_file,
                        'to': target_file,
                        'from_func': source_func,
                        'to_func': target_func
                    })

        # 3. EXTENDS关系（继承）
        for edge in self.relations_by_type.get('EXTENDS', []):
            source_id = edge.get('source')
            target_id = edge.get('target')

            if source_id in self.nodes_by_id and target_id in self.nodes_by_id:
                child_node = self.nodes_by_id[source_id]
                parent_node = self.nodes_by_id[target_id]

                # 从节点 ID 中提取文件路径
                child_file = self._get_file_from_node_id(source_id)
                parent_file = self._get_file_from_node_id(target_id)
                child_class = child_node.get('name', '?')
                parent_class = parent_node.get('name', '?')

                if (child_file != parent_file and
                        child_file in suspicious_files and
                        parent_file in suspicious_files):
                    relationships['inherits'].append({
                        'from': child_file,
                        'to': parent_file,
                        'from_class': child_class,
                        'to_class': parent_class
                    })

        # 4. REFERENCES关系（其他引用）
        for edge in self.relations_by_type.get('REFERENCES', []):
            source_id = edge.get('source')
            target_id = edge.get('target')

            if source_id in self.nodes_by_id and target_id in self.nodes_by_id:
                source_node = self.nodes_by_id[source_id]
                target_node = self.nodes_by_id[target_id]

                # 从节点 ID 中提取文件路径
                source_file = self._get_file_from_node_id(source_id)
                target_file = self._get_file_from_node_id(target_id)
                source_name = source_node.get('name', '?')
                target_name = target_node.get('name', '?')
                source_type = source_node.get('type', '?')
                target_type = target_node.get('type', '?')

                if (source_file != target_file and
                        source_file in suspicious_files and
                        target_file in suspicious_files):
                    relationships['references'].append({
                        'from': source_file,
                        'to': target_file,
                        'from_name': source_name,
                        'from_type': source_type,
                        'to_name': target_name,
                        'to_type': target_type
                    })

        return relationships

    def get_all_related_code_fragments(self, file_path: str) -> Dict[str, Dict]:
        """
        Get external code fragments used by all functions and classes in the file

        Includes:
        1. Functions called by each function
        2. Parent classes extended by each class
        3. Variables referenced by functions/classes
        4. External functions called by class methods

        Args:
            file_path: Path to the file

        Returns:
            Dictionary of external code fragments used by each element in the file
        """
        related_info = {}

        # Get all nodes in the file
        file_nodes = self.nodes_by_file.get(file_path, [])

        # Filter for functions and classes only
        target_nodes = []
        for node in file_nodes:
            node_type = node.get('type', '')
            if node_type in ['function', 'class']:
                target_nodes.append(node)

        if not target_nodes:
            return related_info

        print(f"    Found {len(target_nodes)} functions/classes to analyze")

        # Find related code for each function/class
        for node in target_nodes:
            node_id = node.get('id', '')
            node_name = node.get('name', '')
            node_type = node.get('type', '')

            element_info = {
                'type': node_type,
                'uses': []  # External code used by this element
            }

            # Analyze outgoing edges: what external elements this element uses
            if node_id in self.edges_by_source:
                for edge in self.edges_by_source[node_id]:
                    target_id = edge.get('target')
                    relation = edge.get('relation')

                    if target_id in self.nodes_by_id:
                        target_node = self.nodes_by_id[target_id]
                        # 从节点 ID 中提取文件路径
                        target_file = self._get_file_from_node_id(target_id)
                        target_name = target_node.get('name', '')
                        target_type = target_node.get('type', '')
                        target_code = target_node.get('code_snippet', '')

                        # Only focus on cross-file usage
                        if target_file and target_file != file_path:
                            element_info['uses'].append({
                                'relation': relation,
                                'file': target_file,
                                'name': target_name,
                                'type': target_type,
                                'code': target_code
                            })

            # If this element is a class, analyze methods in the class
            if node_type == 'class':
                # Find all methods contained in this class
                class_methods = []
                if node_id in self.edges_by_source:
                    for edge in self.edges_by_source[node_id]:
                        if edge.get('relation') == 'CONTAINS':
                            method_id = edge.get('target')
                            if method_id in self.nodes_by_id:
                                method_node = self.nodes_by_id[method_id]
                                if method_node.get('type') == 'function':
                                    method_name = method_node.get('name', '')
                                    class_methods.append(method_node)

                if class_methods:
                    method_uses = {}
                    for method_node in class_methods:
                        method_id = method_node.get('id', '')
                        method_name = method_node.get('name', '')

                        method_info = {
                            'type': 'method',
                            'uses': []
                        }

                        # Analyze method's outgoing edges
                        if method_id in self.edges_by_source:
                            for edge in self.edges_by_source[method_id]:
                                target_id = edge.get('target')
                                relation = edge.get('relation')

                                if target_id in self.nodes_by_id:
                                    target_node = self.nodes_by_id[target_id]
                                    # 从节点 ID 中提取文件路径
                                    target_file = self._get_file_from_node_id(target_id)
                                    target_name = target_node.get('name', '')
                                    target_type = target_node.get('type', '')
                                    target_code = target_node.get('code_snippet', '')

                                    if target_file and target_file != file_path:
                                        method_info['uses'].append({
                                            'relation': relation,
                                            'file': target_file,
                                            'name': target_name,
                                            'type': target_type,
                                            'code': target_code
                                        })

                        if method_info['uses']:
                            method_uses[method_name] = method_info

                    if method_uses:
                        element_info['methods'] = method_uses

            # Deduplicate (based on file + name + relation)
            seen = set()
            unique_uses = []
            for item in element_info['uses']:
                key = (item['file'], item['name'], item['relation'])
                if key not in seen:
                    seen.add(key)
                    unique_uses.append(item)

            # Limit number to avoid too long context
            element_info['uses'] = unique_uses[:10]  # Max 10 items per element

            if element_info['uses'] or 'methods' in element_info:
                related_info[node_name] = element_info

        return related_info


def clean_code_snippet(snippet: str) -> str:
    """
    Clean code snippet by removing context markers

    Args:
        snippet: Raw code snippet with markers like "... (前2行上下文)\n> code\n... (后2行上下文)"

    Returns:
        Cleaned code without context markers
    """
    if not snippet:
        return ""

    lines = snippet.split('\n')
    cleaned_lines = []

    for line in lines:
        # Remove context markers like "... (前2行上下文)" and "... (后2行上下文)"
        if line.startswith('... (前') or line.startswith('... (后'):
            continue

        # Remove the "> " marker at the beginning of code lines
        if line.startswith('> '):
            cleaned_lines.append(line[2:])  # Remove the "> " prefix
        else:
            cleaned_lines.append(line)

    return '\n'.join(cleaned_lines)


def format_related_info_simple(related_info: Dict[str, Dict]) -> str:
    """
    Format related info in a simple way: just file::element and code snippets
    """
    context_parts = ["\n"]

    for element_name, info in related_info.items():
        # Current element
        context_parts.append(f"\n{element_name} ({info['type']}) uses:")

        # External elements used by current element
        for item in info['uses']:
            context_parts.append(f"\n  {item['file']}::{item['name']} ({item['type']})")
            if item.get('code'):
                cleaned_code = clean_code_snippet(item['code'])
                if cleaned_code:
                    context_parts.append(f"  ```\n{cleaned_code}\n  ```")

        # Recursively handle class methods
        if 'methods' in info:
            for method_name, method_info in info['methods'].items():
                context_parts.append(f"\n  {method_name} (method) uses:")
                for item in method_info['uses']:
                    context_parts.append(f"\n    {item['file']}::{item['name']} ({item['type']})")
                    if item.get('code'):
                        cleaned_code = clean_code_snippet(item['code'])
                        if cleaned_code:
                            context_parts.append(f"    ```\n{cleaned_code}\n    ```")

    return "\n".join(context_parts)


def load_graph_data(orig_name: str) -> Optional[dict]:
    """加载图谱数据"""
    graph_file = f"repo_graph/{orig_name}.json"

    try:
        with open(graph_file, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"加载图谱数据失败 {graph_file}: {e}")
        return None


def determine_repair_order_in_conversation(messages: List[dict], problem_statement: str, cot_reasoning: str, suspicious_files_info: List[dict], file_relationships: dict, repo_name: str, repo_id: str, repair_order_instruction: str, images) -> Tuple[
    Optional[List[dict]], int, List[dict]]:
    """在对话中确定修复顺序"""

    # 构建修复顺序确定的prompt
    order_prompt = repair_order_instruction.format(
        problem_statement=problem_statement,
        cot_reasoning=json.dumps(cot_reasoning, indent=2),
        suspicious_files_info=json.dumps(suspicious_files_info, indent=2),
        file_relationships=json.dumps(file_relationships, indent=2)
    )

    # 添加到对话
    content = [{"type": "text", "text": order_prompt}]
    for image in images:
        content.append({"type": "image_url", "image_url": {"url": image}, "detail": "high"})
    messages.append({"role": "user", "content": content})

    # 调用API
    max_try = 3
    while max_try > 0:
        response, prompt_tokens, completion_tokens, total_tokens = openai_chat(messages)

        if response and response != 'ERROR':
            try:
                # 提取JSON数组
                json_start = response.find('[')
                json_end = response.rfind(']') + 1
                if json_start >= 0 and json_end > json_start:
                    json_str = response[json_start:json_end]
                    repair_order = json.loads(json_str)

                    # 将LLM的响应添加到对话历史
                    messages.append({"role": "assistant", "content": response})

                    # 保存修复顺序到文件
                    save_repair_order(repair_order, repo_name, repo_id)

                    return repair_order, total_tokens, messages
            except Exception as e:
                print(f"解析修复顺序失败: {e}")
                os.makedirs('bug_repair_orders', exist_ok=True)
                with open('bug_repair_orders/' + repo_name.replace('/', '_') + repo_id + '.json', 'w', encoding='utf-8') as f:
                    f.write(response)
                max_try -= 1
        else:
            max_try -= 1
        time.sleep(5)

    return None, 0, messages


def save_repair_order(repair_order: List[dict], repo_name: str, repo_id: str):
    """保存修复顺序到文件"""
    order_dir = "bug_repair_orders/"
    os.makedirs(order_dir, exist_ok=True)

    repo_name_safe = repo_name.replace('/', '_')
    order_file = os.path.join(order_dir, f"{repo_name_safe}_{repo_id}.json")

    with open(order_file, 'w', encoding='utf-8') as f:
        json.dump({
            'repo': repo_name,
            'repo_id': repo_id,
            'repair_order': repair_order
        }, f, indent=2, ensure_ascii=False)

    print(f"修复顺序已保存到: {order_file}")


def load_repair_order(repo_name: str, repo_id: str) -> Optional[List[dict]]:
    """加载之前保存的修复顺序"""
    order_dir = "bug_repair_orders/"
    repo_name_safe = repo_name.replace('/', '_')
    order_file = os.path.join(order_dir, f"{repo_name_safe}_{repo_id}.json")

    if os.path.exists(order_file):
        try:
            with open(order_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return data.get('repair_order')
        except Exception as e:
            print(f"加载修复顺序失败: {e}")

    return None


def repair_files_in_conversation(messages: List[dict], repair_order: List[dict], instance_name: str, searcher: Optional[GraphSearcher], file_repair_instruction: str, pr_info: Optional[Dict] = None) -> Tuple[List[dict], int]:
    """在同一个对话中连续修复多个文件"""

    repair_results = []
    total_tokens_used = 0

    # 添加PR信息到对话（在开始修复第一个文件之前）
    if pr_info:
        pr_context = format_pr_context(pr_info)
        pr_prompt = f"""Before we start fixing the files, here is some information about related PRs that might be helpful for reference:

{pr_context}

Please consider this PR information as background context when fixing the files. Use it if relevant, but don't force it if it doesn't apply to the current issue.

Now let's start fixing the files in the determined order. We have {len(repair_order)} files to fix."""

        messages.append({"role": "user", "content": pr_prompt})
        print("\n  已添加PR上下文信息到对话")
    else:
        messages.append({"role": "user", "content": f"Now let's start fixing the files in the determined order. We have {len(repair_order)} files to fix."})

    for i, item in enumerate(repair_order):
        file_path = item['file_path']
        functions_to_fix = item.get('functions_to_fix', [])
        priority = item.get('priority', i + 1)

        print(f"\n  处理文件 {i + 1}/{len(repair_order)}: {file_path}")

        # 读取文件内容
        file_content = read_file_content(file_path, instance_name)
        if not file_content:
            print(f"    无法读取文件内容，跳过")
            repair_results.append({
                'file_path': file_path,
                'functions_to_fix': functions_to_fix,
                'success': False,
                'error': 'File not found or unreadable'
            })
            # 添加简单的跳过消息到对话
            messages.append({
                "role": "user",
                "content": f"[File {file_path} skipped - could not read content]"
            })
            continue

        # 获取相关上下文
        related_context = "No related code context found."
        if searcher:
            print(f"    Analyzing all functions/classes in {file_path}")
            related_info = searcher.get_all_related_code_fragments(file_path)
            if related_info:
                related_context = format_related_info_simple(related_info)
                total_elements = len(related_info)
                total_relations = 0
                for elem, info in related_info.items():
                    total_relations += len(info.get('uses', []))
                    if 'methods' in info:
                        for method_info in info['methods'].values():
                            total_relations += len(method_info.get('uses', []))
                print(f"    Found {total_elements} elements using {total_relations} external code fragments")
            else:
                print("    No cross-file relations found in this file")

        if file_path.endswith(".py"):
            language = 'python'
        elif file_path.endswith((".ets", ".ts")):
            language = 'typescript'
        else:
            language = 'javascript'

        # 构建当前文件的修复prompt（不再包含PR信息，因为已经在前面统一提供了）
        current_file_prompt = file_repair_instruction.format(
            current_file=file_path,
            priority=priority,
            total_files=len(repair_order),
            functions_to_fix=', '.join(functions_to_fix) if functions_to_fix else 'None specified',
            related_context=related_context,
            file_content=file_content,
            language=language
        )

        # 记录当前消息的索引，以便后续可能替换
        user_msg_index = len(messages)
        messages.append({"role": "user", "content": current_file_prompt})

        # 调用API
        response, prompt_tokens, completion_tokens, total_tokens = openai_chat(messages)
        total_tokens_used += total_tokens

        if response and response != 'ERROR':
            # 检查是否是SKIP_FILE响应
            if 'SKIP_FILE' in response:
                print(f"    LLM判定此文件无需修改，跳过")
                # 替换掉原来的user消息（包含完整文件内容）为简化版本
                messages[user_msg_index] = {
                    "role": "user",
                    "content": f"[File {file_path} reviewed - no changes needed]"
                }
                # 只添加简单的跳过消息，不添加完整的response
                messages.append({
                    "role": "assistant",
                    "content": f"[File {file_path} skipped - no changes needed]"
                })
                repair_results.append({
                    'file_path': file_path,
                    'functions_to_fix': functions_to_fix,
                    'repair_response': response,  # 完整响应仍然保存到结果中
                    'search_replace_blocks': [],
                    'success': True,
                    'skipped': True,
                    'tokens_used': total_tokens
                })
            else:
                # 正常解析SEARCH/REPLACE块
                blocks = parse_search_replace(response)
                # 添加完整的响应到对话
                messages.append({"role": "assistant", "content": response})

                repair_results.append({
                    'file_path': file_path,
                    'functions_to_fix': functions_to_fix,
                    'repair_response': response,
                    'search_replace_blocks': blocks,
                    'success': len(blocks) > 0,
                    'skipped': False,
                    'tokens_used': total_tokens
                })

                print(f"    修复完成，生成 {len(blocks)} 个修改块")

            # 检查是否需要继续
            if 'DONE' in response:
                print(f"    LLM表示完成，停止后续文件修复")
                break
        else:
            print(f"    修复失败")
            # 替换掉原来的user消息为简化版本
            messages[user_msg_index] = {
                "role": "user",
                "content": f"[File {file_path} processing failed]"
            }
            repair_results.append({
                'file_path': file_path,
                'functions_to_fix': functions_to_fix,
                'repair_response': None,
                'search_replace_blocks': [],
                'success': False,
                'skipped': False,
                'error': 'API call failed'
            })
            # 添加简单的失败消息
            messages.append({
                "role": "assistant",
                "content": f"[File {file_path} processing failed]"
            })

        time.sleep(5)  # 避免API限流

    return repair_results, total_tokens_used


def parse_search_replace(response: str) -> List[dict]:
    """解析SEARCH/REPLACE块"""
    blocks = []

    # 正则匹配SEARCH/REPLACE块
    pattern = r'<<<<<<< SEARCH\n(.*?)\n=======\n(.*?)\n>>>>>>> REPLACE'
    matches = re.findall(pattern, response, re.DOTALL)

    for search, replace in matches:
        blocks.append({
            'search': search,
            'replace': replace
        })

    return blocks


def save_final_conversation(messages: List[dict], repo_name: str, repo_id: str):
    """
    保存最终的对话历史

    Args:
        messages: 完整的对话历史
        repo_name: 仓库名称
        repo_id: 仓库ID
    """
    # 创建会话记录目录
    conversation_dir = "bug_repair_record/"
    os.makedirs(conversation_dir, exist_ok=True)

    # 生成文件名（包含时间戳）
    repo_name_safe = repo_name.replace('/', '_')
    conversation_file = os.path.join(
        conversation_dir,
        f"{repo_name_safe}_{repo_id}_final_conversation.json"
    )

    # 准备要保存的对话数据
    conversation_data = {
        'repo': repo_name,
        'repo_id': repo_id,
        'message_count': len(messages),
        'messages': messages
    }

    # 保存到文件
    with open(conversation_file, 'w', encoding='utf-8') as f:
        json.dump(conversation_data, f, indent=2, ensure_ascii=False)

    print(f"最终会话历史已保存到: {conversation_file}")


def load_pr_analysis(repo_name: str, repo_id: str) -> Optional[Dict]:
    """
    加载PR分析结果

    Args:
        repo_name: 仓库名称 (如 alibaba-fusion/next)
        repo_id: 实例ID

    Returns:
        PR分析结果的字典，如果没有相关PR则返回None
    """
    # 构建PR分析文件路径
    pr_analysis_file = f"pr_judgement/{repo_name}/{repo_id}.json"

    try:
        if os.path.exists(pr_analysis_file):
            with open(pr_analysis_file, 'r', encoding='utf-8') as f:
                pr_judgement = json.load(f)

            # 检查是否有相关PR
            if pr_judgement.get('analysis', {}).get('has_related_pr', False):
                related_pr_id = pr_judgement['analysis'].get('related_pr_id')

                # 如果有相关PR，加载详细的PR信息
                if related_pr_id:
                    pr_details = load_pr_details(repo_name, related_pr_id)
                    if pr_details:
                        return {
                            'has_related_pr': True,
                            'related_pr_id': related_pr_id,
                            'pr_judgement': pr_judgement,
                            'pr_details': pr_details
                        }

            # 没有相关PR，只返回判断结果
            return {
                'has_related_pr': False,
                'pr_judgement': pr_judgement,
                'related_pr_id': None,
                'pr_details': None
            }
    except Exception as e:
        print(f"加载PR分析文件失败 {pr_analysis_file}: {e}")

    return None


def load_pr_details(repo_name: str, pr_id: str) -> Optional[Dict]:
    """
    加载特定PR的详细信息

    Args:
        repo_name: 仓库名称
        pr_id: PR编号

    Returns:
        PR详细信息
    """
    # 构建PR详情文件路径
    repo_name_safe = repo_name.replace('/', '_')
    pr_details_file = f"repo_history/{repo_name_safe}.jsonl"

    try:
        if os.path.exists(pr_details_file):
            with open(pr_details_file, 'r', encoding='utf-8') as f:
                for line in f:
                    pr_data = json.loads(line.strip())
                    if pr_data.get('pr_id') == pr_id:
                        # 提取必要信息
                        return {
                            'pr_id': pr_id,
                            'title': pr_data.get('title', ''),
                            'problem_statement': pr_data.get('problem_statement', ''),
                            'llm_analysis': pr_data.get('llm_analysis', ''),
                            'commit_files': pr_data.get('commit_files', []),
                            'commit_diff': pr_data.get('commit_diff', {})
                        }
    except Exception as e:
        print(f"加载PR详情失败 {pr_details_file}: {e}")

    return None


def format_pr_context(pr_info: Optional[Dict]) -> str:
    """
    格式化PR信息为LLM可读的上下文

    Args:
        pr_info: PR信息字典

    Returns:
        格式化的PR上下文字符串
    """
    if not pr_info:
        return ""

    context_parts = ["\n## Related PR Information\n"]

    if not pr_info.get('has_related_pr', False):
        context_parts.append(
            "No directly related PRs were found for this issue."
        )
        return "\n".join(context_parts)

    # 有相关PR的情况
    pr_details = pr_info.get('pr_details', {})
    pr_judgement = pr_info.get('pr_judgement', {})

    context_parts.append(f"**A relevant PR (PR #{pr_details.get('pr_id')}) has been identified that may help with this fix:**\n")

    # PR基本信息
    context_parts.append(f"**Title:** {pr_details.get('title', 'N/A')}")

    # PR描述的问题
    if pr_details.get('problem_statement'):
        context_parts.append(f"\n**PR Description:**\n{pr_details.get('problem_statement')}")

    # LLM分析
    if pr_details.get('llm_analysis'):
        context_parts.append(f"\n**Analysis of PR:**\n{pr_details.get('llm_analysis')}")

    # PR修改的文件
    # commit_files = pr_details.get('commit_files', [])
    # if commit_files:
    #     context_parts.append(f"\n**Files modified in this PR:**")
    #     for file in commit_files:
    #         context_parts.append(f"- {file}")

    # PR的diff内容（如果有）
    commit_diff = pr_details.get('commit_diff', {})
    if commit_diff:
        context_parts.append(f"\n**Code changes in this PR:**")
        for file_path, diff in commit_diff.items():
            # if file_path in commit_files:  # 只显示主要修改的文件
            context_parts.append(f"\n```diff\n# {file_path}\n{diff}\n```")

    # 添加PR分析的结论
    # analysis = pr_judgement.get('analysis', {})
    # cot_reasoning = analysis.get('cot_reasoning', {})
    # if cot_reasoning:
    #     step3_conclusion = cot_reasoning.get('step3_conclusion', '')
    #     if step3_conclusion:
    #         context_parts.append(f"\n**How this PR relates to current issue:**\n{step3_conclusion}")

    return "\n".join(context_parts)


REPAIR_ORDER_INSTRUCTION = '''你是一个代码分析专家。基于问题描述（包含图片）以及已识别的可疑文件和它们的关系，请确定修复这些文件的最佳顺序。

## 问题描述
{problem_statement}

## LLM 分析（推理过程）
{cot_reasoning}

## 可疑文件及其函数
{suspicious_files_info}

## 文件关系（从代码图谱中提取）
{file_relationships}

文件关系包括：
- imports：哪些文件依赖其他文件（DEPENDS_ON）
- calls：跨文件的函数调用（含 from_func / to_func）
- inherits：跨文件的类继承关系（含 from_class / to_class）
- references：其他类型的跨文件引用（含 from_name / to_name / from_type / to_type）

## 分析指引

请按以下步骤思考：

1. **根因分析**：基于问题描述和 LLM 分析，根本原因是什么？哪个文件包含主要 bug？

2. **依赖分析**（使用提取的关系）：
   - 哪些文件是功能的核心（例如主组件文件）？
   - 哪些文件是工具类或辅助函数，可能被多个文件使用？
   - 是否存在继承关系（例如影响多个文件的基类）？（检查 inherits）
   - 哪些文件导入其他文件？（检查 imports）
   - 哪些文件调用其他文件的函数？（检查 calls）

3. **引用关系分析**：
   - 是否有跨文件的变量或类型引用？（检查 references）
   - 如果多个文件调用同一个函数，可能需要协调变更
   - 如果存在循环依赖，可能需要按特定顺序进行变更

4. **修复影响分析**：
   - 先修复核心文件可能会影响依赖文件
   - 先修复工具类文件可能使多个文件受益
   - 基于调用图和继承链考虑变更的连锁反应

5. **顺序确定**：
   - 主要修复文件（包含根本原因的文件）应该首先修复
   - 其次，修复直接相关或可能受主要修复影响的文件
   - 最后，修复外围或工具类文件
   - 如果存在共同变更模式，考虑一起或连续修复这些文件

## 输出格式

返回一个 JSON 对象数组，每个对象包含：
- file_path：文件路径
- priority：1（最高）到 N（最低）
- reason：为什么此文件应该在此优先级修复（包括对提取关系的引用）
- primary_fix：布尔值，表示此文件是否包含根本原因
- functions_to_fix：此文件中需要关注的函数名列表

示例：
```json
[
  {{
    "file_path": "src/number-picker/index.jsx",
    "priority": 1,
    "reason": "此文件包含主要的 NumberPicker 组件，浮点数运算问题发生在 upStep/downStep 方法中。这是根本原因，并且被其他文件依赖。",
    "primary_fix": true,
    "functions_to_fix": ["_NumberPicker", "upStep", "downStep"]
  }},
  {{
    "file_path": "src/range/utils.jsx",
    "priority": 2,
    "reason": "此工具文件包含被 NumberPicker 调用的 getPrecision 函数。这里的变更支持主要修复，并可能影响使用此工具的其他文件。",
    "primary_fix": false,
    "functions_to_fix": ["getPrecision"]
  }}
]
```

只包含真正可疑且需要修复的文件。顺序应该基于依赖关系和影响。
'''

REPAIR_ORDER_INSTRUCTION_2 = r"""我们正在修复仓库中的一个问题。以下是问题描述（包含图片）：

## 问题描述
{problem_statement}

我们之前已经确定了修复顺序。以下是修复顺序：
{repair_order}

让我们按照这个顺序修复这些文件。"""

FILE_REPAIR_INSTRUCTION = '''现在我们正在修复文件 {current_file}（优先级 {priority}/{total_files}）。

## 待修复文件：{current_file}

### 需要关注的函数
此文件中以下函数被识别为最相关：
{functions_to_fix}

### 相关代码上下文（来自图谱）
{related_context}

### 当前文件内容
```{language}
{file_content}
```

请修复此文件中的 bug。生成 SEARCH/REPLACE 编辑块来修改代码。

**注意**：如果在审查文件后，你确定此文件不需要修改（例如，bug 不在这里，或文件已经是正确的），请直接回复 "SKIP_FILE" 而不是生成任何 SEARCH/REPLACE 编辑块。

每个 SEARCH/REPLACE 编辑块必须使用以下格式：
1. 文件路径：{current_file}
2. 搜索块的开始：<<<<<<< SEARCH
3. 在现有源代码中要搜索的连续代码块
4. 分隔线：=======
5. 要替换到源代码中的内容
6. 替换块的结束：>>>>>>> REPLACE

以下是一个示例：

```javascript
### src/lib/file.js
<<<<<<< SEARCH
const x = (y) => y * 2;
=======
const x = (y) => y * 2 - 1;
>>>>>>> REPLACE
```

请注意，*SEARCH/REPLACE* 编辑块需要正确的缩进。如果你想添加代码行 '        console.log(x)'，你必须完整地写出来，包括代码前的所有空格！
将 *SEARCH/REPLACE* 编辑块包裹在 ```javascript...``` 或 ```python...``` 等代码块中。

在为此文件生成修复后：
- 如果你认为到目前为止的修复已经足以解决问题，无需继续修改其他文件，请回复 "DONE"。
- 如果问题尚未完全解决，还需要修复后续文件，请回复 "NEXT_FILE"。
- 如果这是最后一个文件，请回复 "DONE"。
'''


def main():
    # ==================== 配置路径 ====================
    DEFECT_ROOT = "repo_defect"
    PROBLEM_DIR = "problem_statements"
    FUNC_LOC_DIR = "localization_func"
    OUTPUT_DIR = "bug_repair"

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    # ==================== 统计信息 ====================
    total_repos = 0
    total_files_fixed = 0
    total_tokens = 0

    instances = sorted(
        [d for d in os.listdir(DEFECT_ROOT) if os.path.isdir(os.path.join(DEFECT_ROOT, d))],
        key=lambda x: (x.rsplit('_', 1)[0], int(x.rsplit('_', 1)[1]) if x.rsplit('_', 1)[-1].isdigit() else 0)
    )

    # 遍历所有函数定位结果
    for instance_name in instances:
        name_parts = instance_name.rsplit('_', 1)
        if len(name_parts) != 2 or not name_parts[1].isdigit():
            print(f"跳过非标准命名: {instance_name}")
            continue
        orig_name = name_parts[0]
        repo_id = name_parts[1]
        # repo_name 用斜杠还原（如 bpmn-io_bpmn-js -> bpmn-io/bpmn-js）
        repo_name = orig_name.replace('_', '/', 1)

        func_loc_file = os.path.join(FUNC_LOC_DIR, instance_name + '.json')
        if not os.path.exists(func_loc_file):
            print(f"函数定位结果不存在，跳过: {func_loc_file}")
            continue

        problem_file = os.path.join(PROBLEM_DIR, instance_name + '.txt')
        if not os.path.exists(problem_file):
            print(f"问题描述文件不存在，跳过: {problem_file}")
            continue

        output_file = os.path.join(OUTPUT_DIR, instance_name + '.json')

        # 检查是否已处理
        if os.path.exists(output_file):
            print(f"跳过已处理: {instance_name}")
            continue

        print(f"\n{'=' * 60}")
        print(f"处理: {instance_name}")
        print(f"{'=' * 60}")

        with open(problem_file, 'r', encoding='utf-8') as f:
            problem_statement = f.read().strip()
        image_assets = []

        # 读取函数定位结果
        try:
            with open(func_loc_file, 'r', encoding='utf-8') as f:
                func_loc = json.load(f)
        except Exception as e:
            print(f"读取函数定位结果失败: {e}")
            continue

        # 提取必要信息
        cot_reasoning = func_loc.get('cot_reasoning', {})
        relevant_files = func_loc.get('relevant_files', {})

        if not relevant_files:
            print("没有可疑文件，跳过")
            continue

        # 加载图谱数据
        graph_data = load_graph_data(orig_name)
        searcher = GraphSearcher(graph_data) if graph_data else None

        # 构建可疑文件信息
        suspicious_files_info = []
        for file_path, functions in relevant_files.items():
            suspicious_files_info.append({
                'file_path': file_path,
                'functions': functions
            })

        # 提取文件关系（从图中）
        file_relationships = {}
        if searcher:
            print("\n从图中提取文件关系...")
            suspicious_files = list(relevant_files.keys())
            file_relationships = searcher.extract_file_relationships(suspicious_files)

            imports_count = len(file_relationships.get('imports', []))
            calls_count = len(file_relationships.get('calls', []))
            inherits_count = len(file_relationships.get('inherits', []))
            references_count = len(file_relationships.get('references', []))
            total_relations = imports_count + calls_count + inherits_count + references_count

            print(f"  找到文件关系: {total_relations} 个")
            print(f"    - 导入关系: {imports_count} 个")
            print(f"    - 函数调用: {calls_count} 个")
            print(f"    - 继承关系: {inherits_count} 个")
            print(f"    - 其他引用: {references_count} 个")

            if imports_count > 0:
                print("\n  导入关系:")
                for imp in file_relationships['imports']:
                    print(f"    {imp['from']} → {imp['to']}")

            if calls_count > 0:
                print("\n  函数调用:")
                for call in file_relationships['calls']:
                    print(f"    {call['from']}::{call['from_func']} → {call['to']}::{call['to_func']}")

            if inherits_count > 0:
                print("\n  继承关系:")
                for inh in file_relationships['inherits']:
                    print(f"    {inh['from']}::{inh['from_class']} → {inh['to']}::{inh['to_class']}")

            if references_count > 0:
                print("\n  其他引用:")
                for ref in file_relationships['references']:
                    print(f"    {ref['from']}::{ref['from_name']}({ref['from_type']}) → {ref['to']}::{ref['to_name']}({ref['to_type']})")

        # 加载PR信息
        print("\n加载PR分析信息...")
        pr_info = load_pr_analysis(repo_name, repo_id)
        if pr_info:
            if pr_info.get('has_related_pr'):
                print(f"  找到相关PR: #{pr_info['related_pr_id']}")
            else:
                print("  没有直接相关的PR，但提供了PR分析总结")
                pr_info = None
        else:
            print("  没有找到PR分析信息")
            pr_info = None

        # 初始化对话历史
        messages = [
            {"role": "system", "content": "你是一个专业的软件工程师。我们将在本次对话中分析并修复一个或多个文件。"}
        ]

        # 先检查是否有保存的修复顺序
        repair_order = load_repair_order(repo_name, repo_id)

        if repair_order:
            print("\n加载已保存的修复顺序...")
            prompt = REPAIR_ORDER_INSTRUCTION_2.format(problem_statement=problem_statement, repair_order=json.dumps(repair_order, indent=2))
            content = [{"type": "text", "text": prompt}]
            for image in image_assets:
                content.append({"type": "image_url", "image_url": {"url": image}, "detail": "high"})
            messages.append({"role": "user", "content": content})
        else:
            print("\n确定修复顺序...")
            repair_order, order_tokens, messages = determine_repair_order_in_conversation(
                messages=messages,
                problem_statement=problem_statement,
                cot_reasoning=cot_reasoning,
                suspicious_files_info=suspicious_files_info,
                file_relationships=file_relationships,
                repo_name=repo_name,
                repo_id=repo_id,
                repair_order_instruction=REPAIR_ORDER_INSTRUCTION,
                images=image_assets
            )
            total_tokens += order_tokens

        if not repair_order:
            print("无法确定修复顺序，跳过修复！")
            continue

        print(f"修复顺序确定，共 {len(repair_order)} 个文件")
        for i, item in enumerate(repair_order):
            print(f"  [{item.get('priority', i + 1)}] {item['file_path']}")
            if 'reason' in item:
                print(f"     理由: {item['reason']}")

        # 在同一个对话中连续修复文件
        print("\n开始连续修复...")
        repair_results, conversation_tokens = repair_files_in_conversation(
            messages=messages,
            repair_order=repair_order,
            instance_name=instance_name,
            searcher=searcher,
            file_repair_instruction=FILE_REPAIR_INSTRUCTION,
            pr_info=pr_info
        )
        total_tokens += conversation_tokens

        # 保存修复结果
        final_result = {
            'instance_name': instance_name,
            'repo': repo_name,
            'repo_id': repo_id,
            'problem_statement': problem_statement,
            'cot_reasoning': cot_reasoning,
            'file_relationships': file_relationships,
            'repair_order': repair_order,
            'repair_results': repair_results,
            'token_usage': {
                'total': total_tokens
            },
            'summary': {
                'total_files': len(repair_order),
                'successful_fixes': sum(1 for r in repair_results if r.get('success', False)),
                'failed_fixes': sum(1 for r in repair_results if not r.get('success', False))
            }
        }

        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(final_result, f, indent=2, ensure_ascii=False)

        save_final_conversation(messages, repo_name, repo_id)

        print(f"\n修复结果已保存到: {output_file}")

        total_repos += 1
        total_files_fixed += len(repair_results)

        print(f"本次处理使用 tokens: {total_tokens}")

    print(f"\n{'=' * 60}")
    print(f"修复完成！共处理 {total_repos} 个项目，修复 {total_files_fixed} 个文件")
    print(f"总计使用 tokens: {total_tokens}")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
