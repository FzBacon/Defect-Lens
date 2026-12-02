from pathlib import Path
import os
from typing import Optional, Dict, Optional as Opt, List
from tree_sitter import Language, Parser
import json
import re

# 记录"最近一次解析的文件"，用于给跨文件 CALLS 边补全 target 的文件路径
_last_seen_file: Opt[str] = None
# 项目根目录，用于生成相对路径
_project_root: Opt[Path] = None
# 别名映射：每个文件内，将标识符映射到被导入/require 的实际文件路径
_alias_map: Dict[str, Dict[str, str]] = {}
# 文件夹的文件计数
_folder_file_count: Dict[str, int] = {}
# 解析符号缓存
_resolved_symbols_cache: Dict[str, List[str]] = {}
# 待处理的跨文件边
_pending_cross_file_edges: List[dict] = []
# 待处理边去重
_pending_edge_keys: set[tuple[str, str, str]] = set()
# 已存在的边集合，用于快速去重
_edge_set: set[tuple[str, str, str]] = set()

# 使用已编译的语言库；若不存在则根据 vendor 目录构建。路径始终相对于
# 本脚本所在目录，避免插件从 DevEco 的任意工作目录启动时找不到资源。
_MODULE_DIR = Path(__file__).resolve().parent
LIB_PATH = _MODULE_DIR / 'build' / 'my-languages.so'
if not LIB_PATH.exists():
    Language.build_library(
        str(LIB_PATH),
        [str(_MODULE_DIR / 'vendor' / 'tree-sitter-arkts')],
    )


def _load_arkts_language(path: Path):
    """Load the bundled grammar on both legacy and current tree-sitter APIs."""
    try:
        return Language(str(path), 'arkts')
    except (TypeError, ValueError):
        # tree-sitter >= 0.22 accepts a PyCapsule instead of the legacy
        # (path, name) constructor. The bundled .so still exports the normal
        # tree_sitter_arkts symbol, so bridge it without changing the grammar.
        import ctypes

        native = ctypes.CDLL(str(path.resolve()))
        language_fn = native.tree_sitter_arkts
        language_fn.restype = ctypes.c_void_p
        pointer = language_fn()
        capsule_api = ctypes.pythonapi.PyCapsule_New
        capsule_api.restype = ctypes.py_object
        capsule_api.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
        capsule = capsule_api(pointer, b'tree_sitter.Language', None)
        return Language(capsule)


ARKTS_LANGUAGE = _load_arkts_language(LIB_PATH)
parser = Parser()


# 设置解析器的语言为 ArkTS
def set_language(file_type):
    if not parser:
        return
    if file_type in ['ets', 'arkts']:
        try:
            parser.set_language(ARKTS_LANGUAGE)
        except AttributeError:
            parser.language = ARKTS_LANGUAGE


# 创建一个图谱字典
graph = {
    'nodes': {},
    'edges': []
}


def reset_graph():
    """重置图谱（添加缓存清理）"""
    graph['nodes'].clear()
    graph['edges'].clear()
    _edge_set.clear()
    _alias_map.clear()
    _folder_file_count.clear()
    _resolved_symbols_cache.clear()
    _pending_cross_file_edges.clear()
    _pending_edge_keys.clear()
    global _last_seen_file
    _last_seen_file = None


def _merge_attrs(base: dict, updates: dict):
    for k, v in updates.items():
        if v is None:
            continue
        base[k] = v


def _is_valid_node_id(node_id: str) -> bool:
    """检查节点ID是否有效"""
    if not node_id or node_id.strip() == '':
        return False

    # 检查是否包含换行符或过多空格
    if '\n' in node_id or '\r' in node_id:
        return False

    # 检查是否主要是空格
    if node_id.strip() == '':
        return False

    # 检查是否看起来像空节点
    if re.match(r'^\s+$', node_id):
        return False

    return True


def _clean_node_id(node_id: str) -> str:
    """清理节点ID"""
    if not node_id:
        return ''
    # 移除首尾空白字符
    cleaned = node_id.strip()
    # 将多个连续空格替换为单个空格
    cleaned = re.sub(r'\s+', ' ', cleaned)
    return cleaned


def _is_valid_node_by_format(node_id: str, node_type: str) -> bool:
    """根据ID格式检查节点是否有效 - 放宽验证规则"""
    if not _is_valid_node_id(node_id):
        return False

    # 检查通用无效模式
    if node_id.startswith('class::') or node_id.startswith('function::') or node_id.startswith('variable::'):
        # 这是后备的通用ID，应该过滤掉
        return False

    # 只允许五种节点类型
    allowed_types = {'folder', 'file', 'function', 'class', 'variable'}
    if node_type not in allowed_types:
        return False

    # 根据节点类型进行基本格式检查
    if node_type == 'file':
        # 文件节点：不能以/或\结尾
        if node_id.endswith('/') or node_id.endswith('\\'):
            return False
        return True

    elif node_type == 'folder':
        # 文件夹节点：要么有路径分隔符，要么是根目录
        return '/' in node_id or '\\' in node_id or node_id != '.'

    elif node_type == 'class':
        # 类节点：格式应为 文件路径:类名
        # 只需要检查基本格式，不验证类名内容
        if ':' not in node_id:
            return False
        parts = node_id.split(':', 1)
        if len(parts) != 2:
            return False
        file_part, class_part = parts
        if not file_part or not class_part:
            return False
        # 类名不能是纯空格
        if class_part.strip() == '':
            return False
        return True

    elif node_type == 'function':
        # 函数节点：格式应为 文件路径:函数名 或 文件路径:类名.函数名
        if ':' not in node_id:
            return False
        parts = node_id.split(':', 1)
        if len(parts) != 2:
            return False
        file_part, func_part = parts
        if not file_part or not func_part:
            return False
        # 函数名不能是纯空格
        if func_part.strip() == '':
            return False
        return True

    elif node_type == 'variable':
        # 变量节点：格式为 文件路径:变量名 或 文件路径:类名:变量名 等
        if ':' not in node_id:
            return False
        parts = node_id.split(':')
        if len(parts) < 2:
            return False
        file_part = parts[0]
        var_part = parts[-1]
        if not file_part or not var_part:
            return False
        # 变量名不能是纯空格
        if var_part.strip() == '':
            return False
        return True

    return False


def add_node(node_id, node_type, node_name, code_snippet: str = None, **attrs):
    """添加节点，对ID和名称进行清理和验证，支持代码片段"""
    # 只允许五种节点类型
    allowed_types = {'folder', 'file', 'function', 'class', 'variable'}
    if node_type not in allowed_types:
        return

    # 清理ID和名称
    cleaned_id = _clean_node_id(str(node_id))
    cleaned_name = _clean_node_id(str(node_name)) if node_name else ''

    # 验证ID
    if not _is_valid_node_id(cleaned_id):
        return

    # 验证名称（对于文件和文件夹节点特别严格）
    if node_type in ['file', 'folder'] and not _is_valid_node_id(cleaned_name):
        return

    # 检查ID格式是否有效
    if not _is_valid_node_by_format(cleaned_id, node_type):
        return

    # 清理其他属性
    cleaned_attrs = {}
    for k, v in attrs.items():
        if isinstance(v, str):
            cleaned_attrs[k] = _clean_node_id(v)
        else:
            cleaned_attrs[k] = v

    # 添加代码片段（如果有）
    if code_snippet:
        cleaned_attrs['code_snippet'] = code_snippet

    existing = graph['nodes'].get(cleaned_id)
    if existing:
        _merge_attrs(existing, {'type': node_type, 'name': cleaned_name, **cleaned_attrs})
    else:
        graph['nodes'][cleaned_id] = {'type': node_type, 'name': cleaned_name, **cleaned_attrs}


def _should_add_edge(from_node: str, to_node: str, relation: str) -> bool:
    """检查是否应该添加这条边"""
    # 检查节点ID是否有效
    if not _is_valid_node_id(from_node) or not _is_valid_node_id(to_node):
        return False

    # 检查是否是自调用（同一节点调用自身）
    if from_node == to_node and relation == 'CALLS':
        return False

    # 检查节点是否存在
    if from_node not in graph['nodes'] or to_node not in graph['nodes']:
        return False

    # 获取节点类型
    from_type = graph['nodes'][from_node].get('type', '')
    to_type = graph['nodes'][to_node].get('type', '')

    # 只允许五种节点类型
    allowed_types = {'folder', 'file', 'function', 'class', 'variable'}
    if from_type not in allowed_types or to_type not in allowed_types:
        return False

    # 对于CALLS关系，检查是否在同一文件中
    if relation == 'CALLS':
        # 如果源是文件，目标是同一文件中的函数，则跳过（已经有CONTAINS关系）
        if from_type == 'file' and to_type == 'function':
            # 提取文件部分进行比较
            if ':' in to_node:
                to_file_part = to_node.split(':', 1)[0]
                if to_file_part == from_node:
                    return False

    # 对于REFERENCES关系，检查是否在同一文件中
    if relation == 'REFERENCES':
        if from_type == 'file' and to_type in ('class', 'function'):
            # 提取文件部分进行比较
            if ':' in to_node:
                to_file_part = to_node.split(':', 1)[0]
                if to_file_part == from_node:
                    return False

    return True


def add_edge(from_node, to_node, relation):
    """添加边，对节点ID进行清理和验证"""
    cleaned_from = _clean_node_id(str(from_node))
    cleaned_to = _clean_node_id(str(to_node))
    cleaned_relation = _clean_node_id(str(relation))

    if not _should_add_edge(cleaned_from, cleaned_to, cleaned_relation):
        return

    # 确保边两端的节点都存在
    if cleaned_from not in graph['nodes'] or cleaned_to not in graph['nodes']:
        return

    key = (cleaned_from, cleaned_to, cleaned_relation)
    if key in _edge_set:
        return

    graph['edges'].append({'from': cleaned_from, 'to': cleaned_to, 'relation': cleaned_relation})
    _edge_set.add(key)


def _add_pending_edge(from_node: str, to_node: str, relation: str):
    """添加待处理的边（用于跨文件引用）"""
    cleaned_from = _clean_node_id(str(from_node))
    cleaned_to = _clean_node_id(str(to_node))
    cleaned_relation = _clean_node_id(str(relation))

    # 跳过自调用
    if cleaned_from == cleaned_to and cleaned_relation == 'CALLS':
        return

    key = (cleaned_from, cleaned_to, cleaned_relation)
    if key in _pending_edge_keys:
        return

    _pending_cross_file_edges.append({
        'from': cleaned_from,
        'to': cleaned_to,
        'relation': cleaned_relation
    })
    _pending_edge_keys.add(key)


def _process_pending_edges():
    """处理所有待处理的边"""
    failed = 0

    for edge in _pending_cross_file_edges:
        from_node = edge['from']
        to_node = edge['to']
        relation = edge['relation']

        # 尝试添加边
        if from_node in graph['nodes'] and to_node in graph['nodes']:
            add_edge(from_node, to_node, relation)
        else:
            failed += 1

    if failed > 0:
        print(f"警告: {failed} 条待处理边无法添加（节点不存在）")

    # 清空待处理边列表
    _pending_cross_file_edges.clear()
    _pending_edge_keys.clear()


# ------- ID 与属性辅助 -------
def _language_for(file_type: str) -> str:
    key = (file_type or '').lower()
    return {
        'ets': 'ArkTS',
        'arkts': 'ArkTS',
    }.get(key, file_type or 'unknown')


def _rel_path(path: Path, root: Opt[Path]) -> str:
    if root:
        rel = os.path.relpath(path.resolve(), root.resolve())
    else:
        rel = str(path.resolve())
    return Path(rel).as_posix()


def _file_id(path: Path, root: Opt[Path]) -> str:
    return _rel_path(path, root)


def _folder_id(path: Path, root: Opt[Path]) -> str:
    """生成文件夹节点ID"""
    if root:
        rel = os.path.relpath(path.resolve(), root.resolve())
        if rel == '.':
            # 如果是根目录本身，使用项目根目录名称
            root_name = root.name
            return root_name
        return Path(rel).as_posix()
    else:
        return str(path.resolve())


def _ensure_folder_hierarchy(file_path: Path, root: Opt[Path]) -> str:
    """为文件创建文件夹节点与 CONTAINS 边，返回最内层文件夹 id。"""
    base_root = root or file_path.parent
    root_name = base_root.name
    root_id = root_name
    add_node(root_id, 'folder', root_name)
    rel_dir = Path(os.path.relpath(file_path.parent.resolve(), base_root.resolve()))
    parent_id = root_id
    if str(rel_dir) != '.':
        parts = rel_dir.parts
        for idx in range(len(parts)):
            seg = "/".join(parts[:idx + 1])
            current_id = seg
            add_node(current_id, 'folder', parts[idx])
            add_edge(parent_id, current_id, 'CONTAINS')
            parent_id = current_id
    # 文件计数：根 + 经过的所有文件夹
    walked = [root_id]
    if str(rel_dir) != '.':
        for idx in range(len(rel_dir.parts)):
            seg = "/".join(rel_dir.parts[:idx + 1])
            walked.append(seg)
    for fid in walked:
        _folder_file_count[fid] = _folder_file_count.get(fid, 0) + 1
    return parent_id


def _apply_folder_counts():
    for folder_id, cnt in _folder_file_count.items():
        node = graph['nodes'].get(folder_id)
        if node and node.get('type') == 'folder':
            node['file_count'] = cnt


def _class_id(file_id: str, class_name: str) -> Optional[str]:
    """生成类节点ID"""
    if not file_id or not class_name:
        return None

    clean_class_name = _clean_node_id(class_name)
    if not clean_class_name:
        return None

    # 允许更宽松的类名验证（支持点分名称）
    if not re.match(r'^[A-Za-z_][A-Za-z0-9_\.]*$', clean_class_name):
        return None

    return f"{file_id}:{clean_class_name}"


def _function_id(file_id: str, func_name: str, class_name: Opt[str] = None) -> Optional[str]:
    """生成函数节点ID"""
    if not file_id or not func_name:
        return None

    clean_func_name = _clean_node_id(func_name)
    if not clean_func_name:
        return None

    # 允许更宽松的函数名验证
    if not re.match(r'^[A-Za-z_][A-Za-z0-9_\.]*$', clean_func_name):
        return None

    if class_name:
        clean_class_name = _clean_node_id(class_name)
        if clean_class_name:
            return f"{file_id}:{clean_class_name}.{clean_func_name}"

    return f"{file_id}:{clean_func_name}"


def _variable_id(file_id: str, var_name: str, class_name: Opt[str] = None, func_name: Opt[str] = None) -> Optional[str]:
    """生成变量节点ID"""
    if not file_id or not var_name:
        return None

    clean_var_name = _clean_node_id(var_name)
    if not clean_var_name:
        return None

    # 检查变量名是否有效
    if not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', clean_var_name):
        return None

    prefix = file_id

    if class_name and func_name:
        clean_class_name = _clean_node_id(class_name)
        clean_func_name = _clean_node_id(func_name)
        if not clean_class_name or not clean_func_name:
            return f"{prefix}:{clean_var_name}"

        # 检查类名和函数名是否有效
        if (not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', clean_class_name) or
                not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', clean_func_name)):
            return f"{prefix}:{clean_var_name}"

        return f"{prefix}:{clean_class_name}.{clean_func_name}:{clean_var_name}"

    if class_name:
        clean_class_name = _clean_node_id(class_name)
        if not clean_class_name:
            return f"{prefix}:{clean_var_name}"

        # 检查类名是否有效
        if not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', clean_class_name):
            return f"{prefix}:{clean_var_name}"

        return f"{prefix}:{clean_class_name}:{clean_var_name}"

    if func_name:
        clean_func_name = _clean_node_id(func_name)
        if not clean_func_name:
            return f"{prefix}:{clean_var_name}"

        # 检查函数名是否有效
        if not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', clean_func_name):
            return f"{prefix}:{clean_var_name}"

        return f"{prefix}:{clean_func_name}:{clean_var_name}"

    return f"{prefix}:{clean_var_name}"


def _extract_code_snippet(node, code_lines: List[str], context_lines: int = 2) -> str:
    """
    从语法树节点提取代码片段，包含上下文
    """
    if not node or not code_lines:
        return ""

    try:
        # 获取节点的起始和结束位置
        start_line = node.start_point[0]
        start_col = node.start_point[1]
        end_line = node.end_point[0]
        end_col = node.end_point[1]

        # 添加上下文行
        context_start = max(0, start_line - context_lines)
        context_end = min(len(code_lines) - 1, end_line + context_lines)

        # 提取代码行
        snippet_lines = []

        # 添加上下文提示
        if context_start < start_line:
            snippet_lines.append(f"... (前{start_line - context_start}行上下文)")

        # 添加主要代码
        for i in range(start_line, end_line + 1):
            if i < len(code_lines):
                line = code_lines[i]
                # 标记是否是节点所在行
                if i == start_line:
                    # 第一行，从起始列开始
                    if start_col < len(line):
                        line_content = line[start_col:]
                    else:
                        line_content = line
                    snippet_lines.append(f"> {line_content}")
                elif i == end_line:
                    # 最后一行，只到结束列
                    if end_col < len(line):
                        line_content = line[:end_col]
                    else:
                        line_content = line
                    snippet_lines.append(f"  {line_content}")
                else:
                    # 中间行，完整显示
                    snippet_lines.append(f"  {line}")

        # 添加下文提示
        if context_end > end_line:
            snippet_lines.append(f"... (后{context_end - end_line}行上下文)")

        # 合并代码片段
        snippet = '\n'.join(snippet_lines)

        return snippet
    except Exception as e:
        print(f"提取代码片段时出错: {e}")
        return ""


def _get_code_lines(code: str) -> List[str]:
    """将代码字符串分割成行列表"""
    return code.splitlines(keepends=False)


# ------- 通用辅助函数 -------
def _text(node) -> str:
    try:
        text = node.text.decode('utf-8')
        # 清理文本
        return _clean_node_id(text)
    except Exception:
        return ''


def _field(node, name: str):
    try:
        return node.child_by_field_name(name)
    except Exception:
        return None


def _first_child_of_types(node, types):
    for ch in node.children:
        if ch.type in types:
            return ch
    return None


def _extract_string_literal(node) -> Optional[str]:
    lit = _first_child_of_types(node, ('string', 'string_literal', 'template_string'))
    if lit:
        txt = _text(lit).strip('\'"')
        return txt if txt else None
    return None



def _find_method_node_ids(file_id: str, method_name: str) -> List[str]:
    """在指定文件中查找名为 method_name 的函数/方法节点。

    方法节点ID格式为 file:ClassName.methodName，裸函数为 file:funcName；
    调用方（obj.method()）通常拿不到 obj 的类型，因此这里同时兼容两种命名，
    按名称在该文件的所有 function 节点里做匹配。
    """
    if not file_id or not method_name:
        return []
    prefix = f"{file_id}:"
    plain_id = f"{prefix}{method_name}"
    suffix = f".{method_name}"
    results = []
    for node_id, info in graph['nodes'].items():
        if info.get('type') != 'function':
            continue
        if not node_id.startswith(prefix):
            continue
        if node_id == plain_id or node_id.endswith(suffix):
            results.append(node_id)
    return results


def _resolve_symbol_to_target(symbol_name: str, current_file: str, symbol_type: str = 'class') -> List[str]:
    """
    解析符号到目标节点ID列表（支持两阶段解析）
    """
    target_ids = []

    # 1. 首先检查当前文件的别名映射
    if current_file in _alias_map:
        if symbol_name in _alias_map[current_file]:
            target_file = _alias_map[current_file][symbol_name]
            if symbol_type == 'class':
                target_id = _class_id(target_file, symbol_name)
                if target_id:
                    target_ids.append(target_id)
            elif symbol_type == 'function':
                target_id = _function_id(target_file, symbol_name)
                if target_id:
                    target_ids.append(target_id)
            elif symbol_type == 'method':
                target_ids.extend(_find_method_node_ids(target_file, symbol_name))
            else:
                target_id = _variable_id(target_file, symbol_name)
                if target_id:
                    target_ids.append(target_id)

        # 检查点分名称，如 React.Component
        for alias, target_file in _alias_map[current_file].items():
            if symbol_name.startswith(alias + '.'):
                remaining = symbol_name[len(alias) + 1:]
                if symbol_type == 'class':
                    target_id = _class_id(target_file, remaining)
                    if target_id:
                        target_ids.append(target_id)
                elif symbol_type == 'function':
                    target_id = _function_id(target_file, remaining)
                    if target_id:
                        target_ids.append(target_id)
                elif symbol_type == 'method':
                    target_ids.extend(_find_method_node_ids(target_file, remaining))
                else:
                    target_id = _variable_id(target_file, remaining)
                    if target_id:
                        target_ids.append(target_id)

    # 2. 检查当前文件中定义的符号
    if symbol_type == 'class':
        local_target = _class_id(current_file, symbol_name)
        if local_target and local_target in graph['nodes']:
            target_ids.append(local_target)
    elif symbol_type == 'function':
        local_target = _function_id(current_file, symbol_name)
        if local_target and local_target in graph['nodes']:
            target_ids.append(local_target)
    elif symbol_type == 'method':
        target_ids.extend(_find_method_node_ids(current_file, symbol_name))
    else:
        local_target = _variable_id(current_file, symbol_name)
        if local_target and local_target in graph['nodes']:
            target_ids.append(local_target)

    # 3. 检查缓存
    cache_key = f"{current_file}:{symbol_name}:{symbol_type}"
    if cache_key in _resolved_symbols_cache:
        cached_ids = _resolved_symbols_cache[cache_key]
        for cached_id in cached_ids:
            if cached_id not in target_ids and cached_id in graph['nodes']:
                target_ids.append(cached_id)

    # 4. 检查项目中的所有文件
    # function/method 在此阶段（单次遍历中）跳过全项目搜索：本文件内稍后定义的同名符号
    # （如 build() 在类靠前位置调用同一个类稍后才定义的方法）此时还没被创建为节点，
    # 全项目模糊搜索会匹配到其它文件里的同名方法，产生错误的跨文件边。
    # 这类符号统一走占位符机制，交给 _resolve_pending_nodes 在整个文件遍历完后
    # 优先复查本文件，避免过早的错误猜测。
    if not target_ids and symbol_type not in ('function', 'method'):
        # 我们需要找到实际包含该符号的文件
        # 首先检查所有已解析的文件
        for file_id in _alias_map:
            if file_id == current_file:
                continue

            # 检查这个文件是否导出了我们需要的符号
            if symbol_type == 'class':
                target_id = _class_id(file_id, symbol_name)
                if target_id and target_id in graph['nodes']:
                    target_ids.append(target_id)
                    if cache_key not in _resolved_symbols_cache:
                        _resolved_symbols_cache[cache_key] = []
                    _resolved_symbols_cache[cache_key].append(target_id)
                    break  # 找到一个就足够
            elif symbol_type == 'function':
                target_id = _function_id(file_id, symbol_name)
                if target_id and target_id in graph['nodes']:
                    target_ids.append(target_id)
                    if cache_key not in _resolved_symbols_cache:
                        _resolved_symbols_cache[cache_key] = []
                    _resolved_symbols_cache[cache_key].append(target_id)
                    break  # 找到一个就足够
            elif symbol_type == 'method':
                found = _find_method_node_ids(file_id, symbol_name)
                if found:
                    target_ids.extend(found)
                    if cache_key not in _resolved_symbols_cache:
                        _resolved_symbols_cache[cache_key] = []
                    _resolved_symbols_cache[cache_key].extend(found)
                    break  # 找到一个就足够
            else:
                target_id = _variable_id(file_id, symbol_name)
                if target_id and target_id in graph['nodes']:
                    target_ids.append(target_id)
                    if cache_key not in _resolved_symbols_cache:
                        _resolved_symbols_cache[cache_key] = []
                    _resolved_symbols_cache[cache_key].append(target_id)
                    break  # 找到一个就足够

    # 5. 如果找不到目标，创建占位符节点
    if not target_ids:
        # 根据别名映射创建占位符ID
        placeholder_id = None
        if current_file in _alias_map and symbol_name in _alias_map[current_file]:
            target_file = _alias_map[current_file][symbol_name]
            if symbol_type == 'class':
                placeholder_id = _class_id(target_file, symbol_name)
            elif symbol_type in ('function', 'method'):
                placeholder_id = _function_id(target_file, symbol_name)

        # 如果没有别名映射，使用通用占位符
        if not placeholder_id:
            # 使用简化的 pending 格式：pending:文件路径:元素名
            # 不再对文件路径进行编码，直接使用原始路径
            placeholder_id = f"pending:{current_file}:{symbol_name}"

        # 添加占位符节点（node_type 必须是允许的五种类型之一，method 归入 function）
        placeholder_node_type = 'function' if symbol_type == 'method' else symbol_type
        if placeholder_id not in graph['nodes']:
            add_node(placeholder_id, placeholder_node_type, f"pending_{symbol_name}")

        target_ids.append(placeholder_id)

    return list(set(target_ids))  # 去重


def _collect_identifiers(n):
    """收集标识符名称"""
    names = []
    if not n:
        return names

    stack = [n]
    while stack:
        cur = stack.pop()

        if cur.type in ('identifier', 'type_identifier'):
            try:
                text = _text(cur)
                # 避免重复和空值
                if text and text not in names:
                    names.append(text)
            except Exception:
                pass
        elif cur.type in ('property_identifier', 'shorthand_property_identifier_pattern'):
            try:
                text = _text(cur)
                if text and text not in names:
                    names.append(text)
            except Exception:
                pass

        # 递归遍历子节点
        for ch in cur.children:
            stack.append(ch)

    return names



def _resolve_import_to_node(spec: str, importer_file: Optional[str], project_root: Opt[Path]) -> tuple[str, str, dict]:
    """
    解析导入路径，返回节点ID、节点类型和额外属性。
    基于当前文件位置计算真实的项目内路径。
    """
    if not importer_file or not project_root:
        return None, None, {}

    # 只处理相对路径导入
    if not (spec.startswith('.') or spec.startswith('..')):
        # 外部模块，跳过
        return None, None, {}

    try:
        # 获取导入者文件的绝对路径
        importer_path = (project_root / importer_file).resolve()
        importer_dir = importer_path.parent

        # 解析相对路径
        target_path = (importer_dir / spec).resolve()

        # 转换为相对于项目根的路径
        try:
            rel_to_project = os.path.relpath(target_path, project_root.resolve())
            rel_to_project = Path(rel_to_project).as_posix()

            # 检查路径是否在项目内
            if rel_to_project.startswith('..'):
                # 路径在项目外，但可能是计算错误
                # 尝试另一种方法：直接从spec计算
                print(f"警告: 路径似乎在项目外: {rel_to_project} (导入: {spec} 来自: {importer_file})")

                # 方法2: 解析相对路径的层级
                # 例如: 从 docs/badge/theme/index.jsx 导入 ../../../src/demo-helper
                # docs/badge/theme/index.jsx 的层级: 3级 (docs, badge, theme)
                # 向上3级: 项目根
                # 再向下: src/demo-helper

                # 计算导入者的目录深度
                importer_parts = Path(importer_file).parent.parts
                importer_depth = len(importer_parts) if importer_parts[0] else 0

                # 计算spec中的向上层级
                spec_parts = spec.split('/')
                up_levels = 0
                for part in spec_parts:
                    if part == '..':
                        up_levels += 1
                    elif part != '.':
                        break

                # 计算剩余路径
                remaining_parts = spec_parts[up_levels:]

                if up_levels <= importer_depth:
                    # 可以计算出项目内路径
                    # 移除导入者路径中向上移动的部分
                    if up_levels > 0:
                        new_parts = importer_parts[:-up_levels]
                    else:
                        new_parts = importer_parts

                    # 添加剩余路径
                    final_parts = list(new_parts) + remaining_parts
                    rel_to_project = '/'.join(final_parts)
                else:
                    # 向上层级超过了导入者深度，可能是外部引用
                    # 使用简单方法：直接取剩余部分
                    if remaining_parts:
                        rel_to_project = '/'.join(remaining_parts)
                    else:
                        return None, None, {}

            # 检查路径是否存在
            full_path = project_root / rel_to_project
            exists = full_path.exists()

            if exists:
                if full_path.is_file():
                    ext = full_path.suffix.lower()
                    if ext in ('.ets', '.ts'):
                        lang = _language_for(ext[1:])
                        return rel_to_project, 'file', {'language': lang}
                    else:
                        # 非源代码文件，跳过
                        return None, None, {}
                elif full_path.is_dir():
                    # 检查目录是否有入口文件
                    index_file = full_path / 'index.ets'
                    if not index_file.exists():
                        index_file = full_path / 'index.ts'
                    if index_file.exists():
                        rel_index = os.path.relpath(index_file, project_root.resolve())
                        rel_index = Path(rel_index).as_posix()
                        return rel_index, 'file', {'language': _language_for('ets')}

                    # 没有index文件，就是普通目录
                    return rel_to_project, 'folder', {}
            else:
                # 路径不存在，但根据扩展名猜测类型
                # 首先检查是否缺少扩展名
                test_paths = [full_path, Path(str(full_path) + '.ets'), Path(str(full_path) + '.ts')]

                for test_path in test_paths:
                    if test_path.exists():
                        if test_path.is_file():
                            ext = test_path.suffix.lower()
                            if ext in ('.ets', '.ts'):
                                rel_test = os.path.relpath(test_path, project_root.resolve())
                                rel_test = Path(rel_test).as_posix()
                                return rel_test, 'file', {'language': _language_for('ets')}
                        elif test_path.is_dir():
                            rel_test = os.path.relpath(test_path, project_root.resolve())
                            rel_test = Path(rel_test).as_posix()
                            return rel_test, 'folder', {}

                # 所有尝试都失败，根据扩展名猜测
                if rel_to_project.endswith(('.ets', '.ts')):
                    return rel_to_project, 'file', {'language': _language_for('ets')}
                else:
                    # 没有扩展名，假设是目录
                    return rel_to_project, 'folder', {}

        except Exception as e:
            print(f"路径解析异常 {spec}: {e}")
            # 使用备用方法

    except Exception as e:
        print(f"导入解析异常 {spec}: {e}")

    # 备用方法：简单清理
    if spec.startswith('.') or spec.startswith('..'):
        parts = spec.split('/')
        clean_parts = []

        for part in parts:
            if part != '..' and part != '.':
                clean_parts.append(part)

        if clean_parts:
            clean_path = '/'.join(clean_parts)

            # 根据扩展名猜测类型
            if clean_path.endswith('.ets'):
                return clean_path, 'file', {'language': _language_for('ets')}
            else:
                return clean_path, 'folder', {}

    return None, None, {}


# 提取导入（import）关系
def extract_imports(node, ctx: Dict[str, Opt[str]]):
    file_path = ctx.get('file', '')
    if not file_path:
        return

    # ArkTS import 语句（普通 import_statement 直接有 source 字段；
    # import lazy {...} from '...' 会被包成内层的 lazy_import_statement，
    # source 字段和 import_clause 都挂在内层节点上）
    if node.type == 'import_statement':
        import_node = _first_child_of_types(node, ('lazy_import_statement',)) or node
        spec_node = _field(import_node, 'source')
        module_name = _text(spec_node).strip('\'"') if spec_node else None
        if not module_name:
            module_name = _extract_string_literal(import_node)

        if module_name:
            # 跳过明显的外部模块（没有路径分隔符的简单名称）
            if not (module_name.startswith('.') or module_name.startswith('..')):
                # 检查是否包含路径分隔符
                if '/' not in module_name and '\\' not in module_name:
                    # 简单名称，很可能是外部模块（如@ohos/hypium等）
                    return

            # 解析导入路径
            node_id, node_type, extra_attrs = _resolve_import_to_node(
                module_name,
                ctx.get('file'),
                _project_root
            )

            if node_id and node_type:
                # 先创建节点
                node_name = Path(node_id).name
                add_node(node_id, node_type, node_name, **extra_attrs)

                # 再创建边
                cur_file = ctx.get('file')
                if cur_file:
                    add_edge(cur_file, node_id, 'DEPENDS_ON')

                    # 建立别名映射
                    try:
                        clause = _first_child_of_types(import_node, ('import_clause', 'named_imports', 'namespace_import'))
                        names = _collect_identifiers(clause)

                        if names:
                            if cur_file not in _alias_map:
                                _alias_map[cur_file] = {}

                            for nm in names:
                                _alias_map[cur_file][nm] = node_id
                    except Exception:
                        pass
            # 不再打印跳过信息
        return


# 提取继承（inherit）关系
def extract_inheritance(node, ctx: Dict[str, Opt[str]]):
    # class/struct/abstract class：继承结构统一走 class_heritage -> extends_clause
    if node.type in ('class_declaration', 'class_expression', 'struct_declaration', 'abstract_class_declaration'):
        name_node = _field(node, 'name')
        class_name = _text(name_node) if name_node else None

        if not class_name and node.type == 'class_expression':
            # 对于匿名类表达式，尝试从赋值中获取名称
            parent = node.parent
            if parent and parent.type in ('variable_declarator', 'assignment_expression'):
                name_node = _field(parent, 'name') or _field(parent, 'left')
                class_name = _text(name_node)

        heritage = _field(node, 'superclass') or _first_child_of_types(
            node, ('class_heritage', 'extends_clause', 'heritage_clause')
        )
        extends_clause = heritage
        if heritage and heritage.type == 'class_heritage':
            extends_clause = _first_child_of_types(heritage, ('extends_clause',))

        parent_class = None
        if extends_clause:
            value_node = _field(extends_clause, 'value')
            id_node = value_node or _first_child_of_types(
                extends_clause, ('identifier', 'type_identifier', 'qualified_name', 'member_expression')
            )
            if id_node:
                parent_class = _text(id_node)
                # 如果是成员表达式，如 ns.Base
                if id_node.type == 'member_expression':
                    property_node = _field(id_node, 'property')
                    if property_node:
                        parent_class = _text(property_node)

        # 生成当前类/struct节点
        if class_name:
            code_lines = ctx.get('code_lines')
            code_snippet = _extract_code_snippet(node, code_lines) if code_lines else None
            class_id = _class_id(ctx.get('file') or 'virtual', class_name)
            if class_id:
                decorators = [_text(d) for d in node.children_by_field_name('decorator')]
                extra = {'decorators': decorators} if decorators else {}
                add_node(class_id, 'class', class_name, code_snippet=code_snippet, language=ctx.get('language'), **extra)
                if ctx.get('file'):
                    add_edge(ctx['file'], class_id, 'CONTAINS')
                ctx['cls'] = class_id

        # 处理继承关系
        if class_name and parent_class:
            cur_file = ctx.get('file')

            # 使用解析函数查找父类
            parent_ids = _resolve_symbol_to_target(parent_class, cur_file, 'class')

            # 添加继承边
            for parent_id in parent_ids:
                if parent_id:
                    class_id = _class_id(cur_file, class_name)
                    if class_id and class_id in graph['nodes']:
                        # 检查是否是占位符节点
                        if parent_id.startswith('pending:'):
                            # 添加待处理边
                            _add_pending_edge(class_id, parent_id, 'EXTENDS')
                        else:
                            add_edge(class_id, parent_id, 'EXTENDS')

    # interface：继承结构走 extends_type_clause（字段 type，可多个）
    elif node.type == 'interface_declaration':
        name_node = _field(node, 'name')
        iface_name = _text(name_node) if name_node else None

        if iface_name:
            code_lines = ctx.get('code_lines')
            code_snippet = _extract_code_snippet(node, code_lines) if code_lines else None
            iface_id = _class_id(ctx.get('file') or 'virtual', iface_name)
            if iface_id:
                add_node(iface_id, 'class', iface_name, code_snippet=code_snippet, language=ctx.get('language'))
                if ctx.get('file'):
                    add_edge(ctx['file'], iface_id, 'CONTAINS')
                ctx['cls'] = iface_id

        extends_clause = _first_child_of_types(node, ('extends_type_clause',))
        if iface_name and extends_clause:
            cur_file = ctx.get('file')
            for type_node in extends_clause.children_by_field_name('type'):
                parent_name = _text(type_node)
                if not parent_name:
                    continue
                parent_ids = _resolve_symbol_to_target(parent_name, cur_file, 'class')
                for parent_id in parent_ids:
                    if parent_id:
                        iface_id = _class_id(cur_file, iface_name)
                        if iface_id and iface_id in graph['nodes']:
                            if parent_id.startswith('pending:'):
                                _add_pending_edge(iface_id, parent_id, 'EXTENDS')
                            else:
                                add_edge(iface_id, parent_id, 'EXTENDS')


# 提取函数调用（invoke）关系
def extract_invocations(node, ctx: Dict[str, Opt[str]]):

    def resolve_callee(callee_node, current_file):
        """解析被调用者"""
        if not callee_node:
            return None, None

        # 提取调用名称
        if callee_node.type in ('identifier', 'type_identifier'):
            return _text(callee_node), 'function'

        elif callee_node.type == 'member_expression':
            # obj.method()
            property_node = _field(callee_node, 'property')
            if property_node:
                return _text(property_node), 'method'
            else:
                return _text(callee_node), 'function'

        elif callee_node.type == 'subscript_expression':
            return _text(callee_node), 'function'

        return _text(callee_node), 'unknown'

    if True:
        # ArkTS 函数/方法调用
        if node.type == 'call_expression':
            callee = _field(node, 'function') or _field(node, 'callee')
            if callee:
                called_name, node_type = resolve_callee(callee, ctx.get('file'))

                if called_name:
                    current_file = ctx.get('file')

                    # 使用解析函数查找目标
                    symbol_type = 'function' if node_type == 'function' else 'method'
                    target_ids = _resolve_symbol_to_target(called_name, current_file, symbol_type)

                    for target_id in target_ids:
                        if target_id:
                            src = ctx.get('func') or ctx.get('cls') or ctx.get('file')
                            if src:
                                # 检查是否是占位符节点
                                if target_id.startswith('pending:'):
                                    # 添加待处理边
                                    _add_pending_edge(src, target_id, 'CALLS')
                                else:
                                    add_edge(src, target_id, 'CALLS')

            return

        # 构造函数调用
        if node.type == 'new_expression':
            ctor = _field(node, 'constructor') or _field(node, 'callee')
            if ctor:
                called_name, _ = resolve_callee(ctor, ctx.get('file'))

                if called_name:
                    current_file = ctx.get('file')

                    # 使用解析函数查找类
                    target_ids = _resolve_symbol_to_target(called_name, current_file, 'class')

                    for target_id in target_ids:
                        if target_id:
                            src = ctx.get('func') or ctx.get('cls') or ctx.get('file')
                            if src:
                                # 检查是否是占位符节点
                                if target_id.startswith('pending:'):
                                    # 添加待处理边
                                    _add_pending_edge(src, target_id, 'REFERENCES')
                                else:
                                    add_edge(src, target_id, 'REFERENCES')
        # ArkUI 声明式组件调用：Column() { ... }、ChildComponent({ ... }) 等
        if node.type == 'arkui_component_expression':
            func_node = _field(node, 'function')
            called_name = _text(func_node) if func_node else None

            if called_name:
                current_file = ctx.get('file')
                src = ctx.get('func') or ctx.get('cls') or ctx.get('file')

                # 首字母大写视为自定义组件/Builder引用，其余（Column/Text等系统组件）跳过
                if src and called_name[0].isupper():
                    target_ids = _resolve_symbol_to_target(called_name, current_file, 'class')
                    for target_id in target_ids:
                        if target_id:
                            if target_id.startswith('pending:'):
                                _add_pending_edge(src, target_id, 'REFERENCES')
                            else:
                                add_edge(src, target_id, 'REFERENCES')

                    target_ids = _resolve_symbol_to_target(called_name, current_file, 'function')
                    for target_id in target_ids:
                        if target_id:
                            if target_id.startswith('pending:'):
                                _add_pending_edge(src, target_id, 'CALLS')
                            else:
                                add_edge(src, target_id, 'CALLS')


# 遍历树并提取关系
def traverse_tree(node, ctx: Dict[str, Opt[str]]):
    code_lines = ctx.get('code_lines')

    # 进入函数/方法/类上下文时标记，退出时清理，避免污染兄弟节点
    entered_func = False
    entered_cls = False

    if node.type in ('function_declaration', 'function_expression', 'arrow_function'):
        name_node = _field(node, 'name')
        func_name = _text(name_node) if name_node else None

        # 对于匿名函数，尝试从上下文中获取名称
        if not func_name:
            parent = node.parent
            if parent and parent.type in ('variable_declarator', 'assignment_expression'):
                name_node = _field(parent, 'name') or _field(parent, 'left')
                func_name = _text(name_node)

        if func_name:
            func_id = _function_id(ctx.get('file') or 'virtual', func_name)
            if func_id:
                code_snippet = _extract_code_snippet(node, code_lines) if code_lines else None
                add_node(func_id, 'function', func_name, code_snippet=code_snippet, language=ctx.get('language'))
                if ctx.get('file'):
                    add_edge(ctx['file'], func_id, 'CONTAINS')
                ctx['func'] = func_id
                entered_func = True

    elif node.type == 'method_definition':
        name_node = _field(node, 'name')
        meth_name = _text(name_node) if name_node else None
        if meth_name and ctx.get('cls'):
            # class name part already in cls id
            class_id = ctx['cls']
            class_name = class_id.split(':', 1)[1] if ':' in class_id else None
            meth_id = _function_id(ctx.get('file') or 'virtual', meth_name, class_name=class_name)
            if meth_id:
                code_snippet = _extract_code_snippet(node, code_lines) if code_lines else None
                add_node(meth_id, 'function', meth_name, code_snippet=code_snippet, language=ctx.get('language'))
                # contain: class -> method
                add_edge(ctx['cls'], meth_id, 'CONTAINS')
                ctx['func'] = meth_id
                entered_func = True

    # 类/struct/interface/抽象类定义
    elif node.type in ('class_declaration', 'class_expression', 'struct_declaration',
                        'abstract_class_declaration', 'interface_declaration'):
        name_node = _field(node, 'name')
        class_name = _text(name_node) if name_node else None

        if not class_name and node.type == 'class_expression':
            # 对于匿名类表达式，尝试从赋值中获取名称
            parent = node.parent
            if parent and parent.type in ('variable_declarator', 'assignment_expression'):
                name_node = _field(parent, 'name') or _field(parent, 'left')
                class_name = _text(name_node)

        if class_name:
            class_id = _class_id(ctx.get('file') or 'virtual', class_name)
            if class_id:
                code_snippet = _extract_code_snippet(node, code_lines) if code_lines else None
                add_node(class_id, 'class', class_name, code_snippet=code_snippet, language=ctx.get('language'))
                if ctx.get('file'):
                    add_edge(ctx['file'], class_id, 'CONTAINS')
                ctx['cls'] = class_id
                entered_cls = True

    # 变量定义
    elif node.type == 'variable_declarator':
        name_node = _field(node, 'name') or _first_child_of_types(node, ('identifier', 'property_identifier', 'shorthand_property_identifier_pattern'))
        var_name = _text(name_node) if name_node else None
        if var_name:
            cls_name = None
            if ctx.get('cls'):
                cls_part = ctx['cls'].split(':', 1)[1] if ':' in ctx['cls'] else None
                cls_name = cls_part
            func_name = None
            if ctx.get('func'):
                tail = ctx['func'].split(':', 1)[1] if ':' in ctx['func'] else None
                if tail and '.' in tail:
                    func_name = tail.split('.', 1)[1]
                else:
                    func_name = tail
            var_id = _variable_id(ctx.get('file') or 'virtual', var_name, class_name=cls_name, func_name=func_name)
            if var_id:
                code_snippet = _extract_code_snippet(node, code_lines) if code_lines else None
                add_node(var_id, 'variable', var_name, code_snippet=code_snippet, language=ctx.get('language'))
                owner = ctx.get('func') or ctx.get('cls') or ctx.get('file')
                if owner:
                    add_edge(owner, var_id, 'CONTAINS')

    extract_imports(node, ctx)
    extract_inheritance(node, ctx)
    extract_invocations(node, ctx)

    for child in node.children:
        # 创建上下文的副本，防止递归调用间污染
        child_ctx = ctx.copy()
        traverse_tree(child, child_ctx)

    # 退出函数/类上下文
    if entered_func:
        ctx['func'] = None
    if entered_cls:
        ctx['cls'] = None


def _resolve_pending_nodes():
    """解析和处理所有占位符节点"""
    # 收集所有占位符节点
    placeholder_nodes = []
    for node_id, node_info in list(graph['nodes'].items()):
        if node_id.startswith('pending:'):
            placeholder_nodes.append((node_id, node_info))

    for placeholder_id, node_info in placeholder_nodes:
        # 尝试解析占位符节点
        # 新的占位符ID格式: pending:file_path:symbol_name
        if placeholder_id.startswith('pending:'):
            # 移除 'pending:' 前缀
            rest = placeholder_id[8:]  # len('pending:') = 8

            # 分割为 file_path:symbol_name
            if ':' in rest:
                # 找到最后一个冒号，之前是文件路径，之后是符号名
                last_colon_idx = rest.rfind(':')
                current_file = rest[:last_colon_idx]
                symbol_name = rest[last_colon_idx + 1:]

                # 尝试查找实际目标（因为没有 symbol_type，需要尝试所有类型）
                actual_targets = []

                # 1. 优先尝试在当前文件中查找 function
                target_id = _function_id(current_file, symbol_name)
                if target_id and target_id in graph['nodes']:
                    actual_targets.append(target_id)

                # 2. 尝试在当前文件中查找 method
                if not actual_targets:
                    actual_targets.extend(_find_method_node_ids(current_file, symbol_name))

                # 3. 尝试在当前文件中查找 class
                if not actual_targets:
                    target_id = _class_id(current_file, symbol_name)
                    if target_id and target_id in graph['nodes']:
                        actual_targets.append(target_id)

                # 4. 检查当前文件的别名映射
                if not actual_targets and current_file in _alias_map and symbol_name in _alias_map[current_file]:
                    target_file = _alias_map[current_file][symbol_name]

                    # 尝试 class
                    target_id = _class_id(target_file, symbol_name)
                    if target_id and target_id in graph['nodes']:
                        actual_targets.append(target_id)

                    # 尝试 function
                    if not actual_targets:
                        target_id = _function_id(target_file, symbol_name)
                        if target_id and target_id in graph['nodes']:
                            actual_targets.append(target_id)

                    # 尝试 method
                    if not actual_targets:
                        actual_targets.extend(_find_method_node_ids(target_file, symbol_name))

                # 5. 搜索所有文件
                if not actual_targets:
                    for file_id in _alias_map:
                        if file_id == current_file:
                            continue

                        # 尝试 class
                        target_id = _class_id(file_id, symbol_name)
                        if target_id and target_id in graph['nodes']:
                            actual_targets.append(target_id)

                        # 尝试 function
                        if not actual_targets:
                            target_id = _function_id(file_id, symbol_name)
                            if target_id and target_id in graph['nodes']:
                                actual_targets.append(target_id)

                        # 尝试 method
                        if not actual_targets:
                            found = _find_method_node_ids(file_id, symbol_name)
                            if found:
                                actual_targets.extend(found)

                        # 如果找到了就停止搜索
                        if actual_targets:
                            break

                    # 如果找到实际目标，更新相关边
                    if actual_targets:
                        # 找到所有指向占位符节点的边
                        edges_to_update = []
                        for edge in graph['edges']:
                            if edge['to'] == placeholder_id:
                                edges_to_update.append(edge)
                            elif edge['from'] == placeholder_id:
                                edges_to_update.append(edge)

                        # 更新边
                        for edge in edges_to_update:
                            # 为每个实际目标创建新边
                            for actual_target in actual_targets:
                                if edge['to'] == placeholder_id:
                                    add_edge(edge['from'], actual_target, edge['relation'])
                                elif edge['from'] == placeholder_id:
                                    add_edge(actual_target, edge['to'], edge['relation'])

                        # 删除指向占位符的旧边
                        for edge in edges_to_update:
                            if edge in graph['edges']:
                                graph['edges'].remove(edge)

                        # 删除占位符节点
                        if placeholder_id in graph['nodes']:
                            del graph['nodes'][placeholder_id]


# 解析代码
def parse_code(file_type, code):
    if parser:
        set_language(file_type)
        tree = parser.parse(bytes(code, "utf8"))
        root_node = tree.root_node
        code_lines = _get_code_lines(code)
        file_id = f"virtual/{file_type}.code"
        add_node(file_id, 'file', file_id, language=_language_for(file_type))
        traverse_tree(root_node, {'file': file_id, 'cls': None, 'func': None,
                                  'language': _language_for(file_type), 'code_lines': code_lines})
    else:
        file_id = f"virtual/{file_type}.code"
        add_node(file_id, 'file', file_id, language=_language_for(file_type))
        _fallback_parse_text(code, file_id)


# ------- 项目/文件级解析 -------
def parse_file(path: Path, root: Opt[Path] = None):
    global _last_seen_file
    ext = path.suffix.lower()
    file_type = {
        '.ets': 'ets',
        '.ts': 'ets',
    }.get(ext)
    if not file_type:
        return

    try:
        code = path.read_text(encoding='utf-8')
        code_lines = _get_code_lines(code)
    except Exception as e:
        print(f"无法读取文件 {path}: {e}")
        return

    # 计算相对路径
    file_id = _file_id(path, root)
    parent_folder_id = _ensure_folder_hierarchy(path, root)
    _last_seen_file = file_id

    # 初始化当前文件的别名映射
    _alias_map[file_id] = {}

    # 创建文件节点
    add_node(file_id, 'file', Path(file_id).name, language=_language_for(file_type))

    # 文件夹 -> 文件
    if parent_folder_id:
        add_edge(parent_folder_id, file_id, 'CONTAINS')

    if parser:
        set_language(file_type)
        tree = parser.parse(bytes(code, 'utf8'))
        root_node = tree.root_node

        # 遍历解析，传递代码行
        traverse_tree(root_node, {'file': file_id, 'cls': None, 'func': None,
                                  'language': _language_for(file_type), 'code_lines': code_lines})
    else:
        _fallback_parse_text(code, file_id)


_EXCLUDED_DIR_NAMES = {'oh_modules', 'node_modules', '.git', '.hvigor', '.idea'}


def parse_project(root: Path, debug: bool = False, progress_callback=None):
    global _project_root
    _project_root = root
    reset_graph()

    print(f"开始解析项目: {root}")

    # 第一阶段：收集和解析所有文件，创建所有节点
    # 收集所有文件（用 os.walk 以便剔除依赖/工具目录，避免扫入失效的符号链接/目录联接）
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _EXCLUDED_DIR_NAMES]
        for fname in filenames:
            if fname.lower().endswith(('.ets', '.ts')):
                fpath = Path(dirpath) / fname
                try:
                    if fpath.is_file():
                        files.append(fpath)
                except OSError:
                    continue

    print(f"找到 {len(files)} 个文件")

    # 解析所有文件
    for i, p in enumerate(files):
        try:
            parse_file(p, root)
        except Exception as e:
            print(f"解析文件出错 {p}: {e}")
        if progress_callback:
            progress_callback(i + 1, len(files), _rel_path(p, root))

    # 应用文件夹计数
    _apply_folder_counts()

    print(f"第一阶段完成。节点数: {len(graph['nodes'])}, 边数: {len(graph['edges'])}")

    # 统计各类型边的数量
    def count_edges_by_relation():
        counts = {}
        for edge in graph['edges']:
            relation = edge.get('relation', 'UNKNOWN')
            counts[relation] = counts.get(relation, 0) + 1
        return counts

    edge_counts = count_edges_by_relation()
    print("第一阶段边统计:")
    for relation, count in sorted(edge_counts.items()):
        print(f"  {relation}: {count}")

    # 第二阶段：处理所有待处理的边
    # 先处理DEPENDS_ON边（确保文件依赖关系被正确处理）
    _process_pending_edges()

    # 然后处理跨文件引用关系
    _resolve_pending_nodes()

    # 最后再次处理所有待处理的边
    _process_pending_edges()

    # 清理无效节点
    _clean_invalid_nodes()

    print(f"解析完成。节点数: {len(graph['nodes'])}, 边数: {len(graph['edges'])}")

    # 最终统计
    depends_final = [e for e in graph['edges'] if e['relation'] == 'DEPENDS_ON']
    print(f"最终DEPENDS_ON边数量: {len(depends_final)}")


def _clean_invalid_nodes():
    """清理无效节点"""
    invalid_nodes = []

    for node_id, node_info in list(graph['nodes'].items()):
        node_type = node_info.get('type')

        # 检查ID有效性
        if not _is_valid_node_id(node_id):
            invalid_nodes.append(node_id)
            continue

        # 只允许五种节点类型
        allowed_types = {'folder', 'file', 'function', 'class', 'variable'}
        if node_type not in allowed_types:
            invalid_nodes.append(node_id)
            continue

        # 根据格式检查节点有效性
        if not _is_valid_node_by_format(node_id, node_type):
            invalid_nodes.append(node_id)
            continue

        # 特别检查文件节点
        if node_type == 'file':
            node_name = node_info.get('name', '')
            # 检查名称是否有效
            if not _is_valid_node_id(node_name):
                invalid_nodes.append(node_id)

    # 移除无效节点
    invalid_count = 0
    for node_id in invalid_nodes:
        if node_id in graph['nodes']:
            del graph['nodes'][node_id]
            invalid_count += 1

    if invalid_count > 0:
        print(f"清理了 {invalid_count} 个无效节点")

    # 清理无效边
    valid_edges = []
    invalid_edge_count = 0
    for edge in graph['edges']:
        from_node = edge.get('from')
        to_node = edge.get('to')

        if (from_node in graph['nodes'] and to_node in graph['nodes'] and
                _is_valid_node_id(from_node) and _is_valid_node_id(to_node)):
            valid_edges.append(edge)
        else:
            invalid_edge_count += 1

    if invalid_edge_count > 0:
        print(f"清理了 {invalid_edge_count} 条无效边")

    graph['edges'] = valid_edges
    _edge_set.clear()
    for e in valid_edges:
        _edge_set.add((e['from'], e['to'], e['relation']))


def _fallback_parse_text(code: str, file_id: str):
    """后备文本解析，用于没有tree-sitter的情况"""
    _alias_map[file_id] = {}
    code_lines = _get_code_lines(code)

    # 正则表达式匹配导入语句（ArkTS 语法基本沿用 ES6/TS 的 import）
    patterns = [
        (r"import\s+([A-Za-z_$][\w$]*)\s+from\s+['\"]([^'\"]+)['\"]", "import"),
        (r"import\s+\*\s+as\s+([A-Za-z_$][\w$]*)\s+from\s+['\"]([^'\"]+)['\"]", "import_all"),
        (r"import\s+\{[^}]*\}\s+from\s+['\"]([^'\"]+)['\"]", "import_named"),
    ]

    for pattern, import_type in patterns:
        for match in re.finditer(pattern, code):
            if import_type in ["import", "import_all"]:
                name, spec = match.group(1), match.group(2)
            elif import_type == "import_named":
                spec = match.group(1)
                name = None
            else:
                continue

            # 解析导入路径
            node_id, node_type, extra_attrs = _resolve_import_to_node(
                spec,
                file_id,
                _project_root
            )

            if node_id and node_type:
                # 根据解析的类型创建节点
                node_name = Path(node_id).name if node_type in ['file', 'folder'] else spec

                # 创建节点
                add_node(node_id, node_type, node_name, **extra_attrs)

                # 添加依赖边
                add_edge(file_id, node_id, 'DEPENDS_ON')

                # 记录别名映射
                if name:
                    if file_id not in _alias_map:
                        _alias_map[file_id] = {}
                    _alias_map[file_id][name] = node_id
            else:
                print(f"跳过导入（不在项目内）: {spec}")

    # 类定义
    for m in re.finditer(r"class\s+([A-Za-z_$][\w$]*)", code):
        cls = m.group(1)
        cid = _class_id(file_id, cls)
        if cid:
            # 尝试提取类定义的完整代码
            start_pos = m.start()
            class_code = code[start_pos:]
            next_class = re.search(r"\n\s*class\s+", class_code[1:])
            if next_class:
                class_code = class_code[:next_class.start() + 1]

            add_node(cid, 'class', cls, code_snippet=class_code)
            add_edge(file_id, cid, 'CONTAINS')

    # 函数定义
    for m in re.finditer(r"\n\s*([A-Za-z_$][\w$]*)\s*\(.*?\)\s*\{", code):
        fn = m.group(1)
        fid = _function_id(file_id, fn)
        if fid:
            # 提取函数代码
            start_pos = m.start()
            func_code = code[start_pos:]
            brace_count = 0
            in_string = False
            for i, ch in enumerate(func_code):
                if ch in '"\'' and (i == 0 or func_code[i - 1] != '\\'):
                    in_string = not in_string
                if not in_string:
                    if ch == '{':
                        brace_count += 1
                    elif ch == '}':
                        brace_count -= 1
                        if brace_count == 0:
                            func_code = func_code[:i + 1]
                            break

            add_node(fid, 'function', fn, code_snippet=func_code)
            add_edge(file_id, fid, 'CONTAINS')

    # new表达式
    for m in re.finditer(r"new\s+([A-Za-z_$][\w$]*)", code):
        name = m.group(1)
        alias_path = _alias_map.get(file_id, {}).get(name)
        if alias_path:
            tgt = _class_id(alias_path, name)
            if tgt:
                add_node(tgt, 'class', name)
                add_edge(file_id, tgt, 'REFERENCES')


def export_graph_json(out_path: Path, base_dir: Opt[Path] = None):
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # 再次清理无效节点
    _clean_invalid_nodes()

    # 将节点 id 统一转为字符串，避免前端库对数字 id 的特殊处理
    # 同时统一做相对化
    def _rel(id_str: str) -> str:
        if not base_dir:
            return id_str
        head, tail = (id_str.split(':', 1) + [None])[:2] if ':' in id_str else (id_str, None)
        try:
            head_path = Path(head)
            if head_path.is_absolute():
                rel_head = os.path.relpath(head_path.resolve(), base_dir.resolve())
                return f"{rel_head}:{tail}" if tail is not None else rel_head
        except Exception:
            pass
        try:
            p = Path(id_str)
            if p.is_absolute():
                return os.path.relpath(p.resolve(), base_dir.resolve())
        except Exception:
            pass
        return id_str

    node_map = {}
    for node_id, info in graph['nodes'].items():
        rel_id = _rel(str(node_id))
        node_map[rel_id] = {'id': rel_id, **info}

    # 确保所有边的 source/target 都有对应节点；不自动创建site节点
    valid_edges = []
    for edge in graph['edges']:
        src = _rel(str(edge['from']))
        dst = _rel(str(edge['to']))
        if src in node_map and dst in node_map:
            valid_edges.append(edge)

    nodes = [{'data': data} for data in node_map.values()]
    edges = [{'data': {'source': _rel(str(e['from'])), 'target': _rel(str(e['to'])), 'relation': e['relation']}} for e in valid_edges]
    payload = {'nodes': nodes, 'edges': edges}
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"导出JSON到: {out_path}, 节点数: {len(nodes)}, 边数: {len(edges)}")


def export_graph_text(out_path: Path, base_dir: Opt[Path] = None):
    out_path.parent.mkdir(parents=True, exist_ok=True)

    def relativize_identifier(identifier: str) -> str:
        if not base_dir:
            return identifier
        base = str(base_dir.resolve())
        head, tail = (identifier.split(':', 1) + [None])[:2] if ':' in identifier else (identifier, None)
        try:
            head_path = Path(head)
            head_str = str(head_path)
            if head_str.startswith(base) or head_path.is_absolute():
                rel_head = os.path.relpath(head_path.resolve(), base_dir.resolve())
                return f"{rel_head}:{tail}" if tail is not None else rel_head
        except Exception:
            pass
        try:
            p = Path(identifier)
            p_str = str(p)
            if p_str.startswith(base) or p.is_absolute():
                return os.path.relpath(p.resolve(), base_dir.resolve())
        except Exception:
            pass
        return identifier

    lines = []
    nodes_items = sorted(graph['nodes'].items(), key=lambda kv: str(kv[0]))
    edges_items = list(graph['edges'])
    lines.append(f"Nodes ({len(nodes_items)}):")
    for node_id, info in nodes_items:
        nid = relativize_identifier(str(node_id))
        typ = info.get('type', '')
        name = info.get('name', '')
        # file/folder 节点的 name 转换为相对 base_dir
        if typ in ['file', 'folder']:
            name = relativize_identifier(name)
        lines.append(f"- {nid} | {typ} | {name}")
    lines.append("")
    lines.append(f"Edges ({len(edges_items)}):")
    for e in edges_items:
        src = relativize_identifier(str(e.get('from')))
        dst = relativize_identifier(str(e.get('to')))
        rel = e.get('relation', '')
        lines.append(f"- {rel}: {src} -> {dst}")
    out_path.write_text("\n".join(lines), encoding='utf-8')
    print(f"导出文本到: {out_path}")


def get_node_code_snippet(node_id: str) -> Optional[str]:
    """获取节点的代码片段"""
    if node_id in graph['nodes']:
        return graph['nodes'][node_id].get('code_snippet')
    return None


if __name__ == '__main__':
    # ArkTS/HarmonyOS 项目的标志文件：出现即视为一个项目根，不再深入其内部继续寻找子项目
    _PROJECT_MARKERS = ('oh-package.json5', 'build-profile.json5')

    def _find_project_roots(base: Path):
        roots = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in _EXCLUDED_DIR_NAMES]
            if any(marker in filenames for marker in _PROJECT_MARKERS):
                roots.append(Path(dirpath))
                dirnames[:] = []  # 项目内部（entry/library等子模块）交给 parse_project 一并扫描
        return roots

    repo_root = Path('repo')
    for project_path in _find_project_roots(repo_root):
        rel = project_path.relative_to(repo_root)
        output_name = str(rel).replace('/', '_').replace('\\', '_')
        output_path = Path('repo_graph') / f'{output_name}.json'

        if output_path.exists():
            continue

        try:
            print(f"\n处理项目: {rel}")
            parse_project(project_path, debug=False)
            export_graph_json(output_path)
            print(f"项目 {rel} 的图谱已生成!")
        except Exception as e:
            print(f'处理 {rel} 时出错: {e}')
