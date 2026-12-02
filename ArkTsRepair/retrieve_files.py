import os
import json
import time
import re
from openai import OpenAI


# Credentials are supplied by the caller/environment; never commit them here.
os.environ.setdefault("OPENAI_API_KEY_1", "")
os.environ.setdefault("OPENAI_BASE_URL_1", "https://api.openai.com/v1")


def openai_chat(messages):
    """
    多轮会话调用，直接传入 messages 列表。
    """
    client = OpenAI(
        api_key=os.environ.get("OPENAI_API_KEY_1"),
        base_url=os.environ.get("OPENAI_BASE_URL_1"),
    )
    try:
        completion = client.chat.completions.create(
            model="deepseek-ai/DeepSeek-V4-Flash",
            max_tokens=4096,
            messages=messages,
        )
        prompt_tokens = completion.usage.prompt_tokens
        completion_tokens = completion.usage.completion_tokens
        total_tokens = completion.usage.total_tokens
        return completion.choices[0].message.content, prompt_tokens, completion_tokens, total_tokens
    except Exception as e:
        print(e)
        return None, 0, 0, 0


def is_test_related_path(path):
    """
    判断路径（目录或文件）是否属于HarmonyOS/ArkTS项目的测试代码。
    与 generate_document_file.py 的过滤逻辑保持一致。

    HarmonyOS工程（DevEco Studio默认模板）的测试代码约定：
    - 本地单元测试位于模块的 src/test/ 目录下（如 entry/src/test/ets/test/LocalUnit.test.ets）
    - 端到端/设备测试位于模块的 src/ohosTest/ 目录下（如 entry/src/ohosTest/ets/test/Ability.test.ets）
    - 测试文件名通常以 .test.ets / .test.ts（或 .spec.ets / .spec.ts）结尾

    仅按路径分段做精确匹配（而非子串匹配），避免像 Attestation、Latest、Contest 等
    含有"test"子串但并非测试代码的正常业务命名被误判。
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


def get_directory_structure(root_dir, indent=""):
    """
    递归生成目录树字符串（只包含 .ets 文件，跳过测试相关目录和文件）。
    """
    structure = f"{indent}{os.path.basename(root_dir)}/\n"
    indent += "    "
    try:
        items = sorted(os.listdir(root_dir))
    except PermissionError:
        return structure
    for item in items:
        item_path = os.path.join(root_dir, item)
        if os.path.isdir(item_path):
            if is_test_related_path(item):
                continue
            structure += get_directory_structure(item_path, indent)
        else:
            if is_test_related_path(item):
                continue
            if item.endswith((".ets", ".ts")):
                structure += f"{indent}{item}\n"
    return structure


def get_top_level_dirs_structure(root_dir, indent=""):
    """
    只展开一级目录（不递归文件），用于第一轮粗筛。
    每个子目录后标注包含的 .ets 文件数量，帮助 LLM 判断规模。
    """
    structure = f"{indent}{os.path.basename(root_dir)}/\n"
    indent += "    "
    try:
        items = sorted(os.listdir(root_dir))
    except PermissionError:
        return structure
    for item in items:
        item_path = os.path.join(root_dir, item)
        if os.path.isdir(item_path):
            if is_test_related_path(item):
                continue
            # 统计该目录下 .ets 文件总数（递归统计时也要过滤测试文件）
            ets_count = 0
            for root, dirs, files in os.walk(item_path):
                # 过滤掉测试相关的子目录
                dirs[:] = [d for d in dirs if not is_test_related_path(d)]
                # 只统计非测试文件
                ets_count += sum(1 for f in files if f.endswith((".ets", ".ts")) and not is_test_related_path(f))
            structure += f"{indent}{item}/  [{ets_count} 个 .ets/.ts 文件]\n"
        else:
            if is_test_related_path(item):
                continue
            if item.endswith((".ets", ".ts")):
                structure += f"{indent}{item}\n"
    return structure


def parse_directory_list(llm_response):
    """
    从 LLM 返回文本中解析出目录名列表。
    支持 JSON 数组格式或逐行列举格式。
    """
    # 尝试解析 JSON
    json_match = re.search(r"\[.*?\]", llm_response, re.S)
    if json_match:
        try:
            dirs = json.loads(json_match.group())
            return [d.strip().strip("/") for d in dirs if isinstance(d, str)]
        except json.JSONDecodeError:
            pass
    # 逐行解析（去掉前缀符号如 -、*、序号等）
    dirs = []
    for line in llm_response.splitlines():
        line = re.sub(r"^[\s\-\*\d\.]+", "", line).strip().strip("/")
        if line and "/" not in line and not line.startswith("#"):
            dirs.append(line)
    return dirs


def parse_file_list(llm_response, root_dir):
    """
    从 LLM 返回文本中解析出文件路径列表（相对于 root_dir）。
    支持 JSON 数组或逐行枚举，文件路径以 .ets 结尾。
    """
    # 尝试解析 JSON
    json_match = re.search(r"\[.*?\]", llm_response, re.S)
    if json_match:
        try:
            files = json.loads(json_match.group())
            return [f.strip() for f in files if isinstance(f, str) and f.endswith((".ets", ".ts"))]
        except json.JSONDecodeError:
            pass
    # 逐行解析
    files = []
    for line in llm_response.splitlines():
        line = re.sub(r"^[\s\-\*\d\.]+", "", line).strip()
        if line.endswith((".ets", ".ts")):
            # 统一路径分隔符
            line = line.replace("\\", "/")
            files.append(line)
    return files


def retrieve_related_files(repo_dir, problem_statement, top_k_dirs=3, top_k_files=5):
    """
    两阶段文件召回：
      第一阶段：把项目顶层目录结构（不展开具体文件）喂给 LLM，让它选出最相关的 top_k_dirs 个子目录。
      第二阶段：把选中目录下的完整文件树喂给 LLM，让它精选出 top_k_files 个最相关文件。
    两个阶段在同一个会话 (messages) 中进行，共享上下文。

    Args:
        repo_dir: 项目根目录路径
        problem_statement: 问题/缺陷描述
        top_k_dirs: 第一阶段选取的目录数量上限
        top_k_files: 第二阶段选取的文件数量上限

    Returns:
        dict: {
            'selected_files': [文件相对路径列表],
            'stage1_dirs': [第一阶段选中的目录名],
            'token_usage': {'prompt': ..., 'completion': ..., 'total': ...},
            'stage1_response': ...,
            'stage2_response': ...,
        }
    """
    total_prompt_tokens = 0
    total_completion_tokens = 0

    # ── 第一阶段：目录级粗筛 ────────────────────────────────────────────
    top_level_tree = get_top_level_dirs_structure(repo_dir)

    stage1_user_prompt = STAGE1_PROMPT.format(
        problem_statement=problem_statement,
        directory_tree=top_level_tree,
        top_k_dirs=top_k_dirs,
    )

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": stage1_user_prompt},
    ]

    print("【第一阶段】目录级粗筛...")
    stage1_response, pt, ct, tt = openai_chat(messages)
    total_prompt_tokens += pt
    total_completion_tokens += ct

    if stage1_response is None:
        print("第一阶段调用失败")
        return None

    print(f"第一阶段响应:\n{stage1_response}\n")

    selected_dirs = parse_directory_list(stage1_response)
    print(f"解析到的相关目录: {selected_dirs}")

    # 把第一阶段的回答追加到会话历史
    messages.append({"role": "assistant", "content": stage1_response})

    # ── 第二阶段：文件级精筛 ────────────────────────────────────────────
    # 展开选中目录的完整文件树
    if selected_dirs:
        expanded_tree_parts = []
        for d in selected_dirs:
            dir_path = os.path.join(repo_dir, d)
            if os.path.isdir(dir_path):
                expanded_tree_parts.append(get_directory_structure(dir_path, ""))
            else:
                # 目录名可能带了多级，兼容处理
                expanded_tree_parts.append(f"（未找到目录：{d}）\n")
        expanded_tree = "\n".join(expanded_tree_parts)
    else:
        # 第一阶段未能解析出目录，直接用完整树兜底
        print("第一阶段未解析到目录，使用完整目录树作为兜底")
        expanded_tree = get_directory_structure(repo_dir)

    stage2_user_prompt = STAGE2_PROMPT.format(
        expanded_tree=expanded_tree,
        top_k_files=top_k_files,
    )

    messages.append({"role": "user", "content": stage2_user_prompt})

    print("【第二阶段】文件级精筛...")
    stage2_response, pt, ct, tt = openai_chat(messages)
    total_prompt_tokens += pt
    total_completion_tokens += ct

    if stage2_response is None:
        print("第二阶段调用失败")
        return None

    print(f"第二阶段响应:\n{stage2_response}\n")

    selected_files = parse_file_list(stage2_response, repo_dir)
    print(f"解析到的相关文件: {selected_files}")

    return {
        "selected_files": selected_files,
        "stage1_dirs": selected_dirs,
        "token_usage": {
            "prompt": total_prompt_tokens,
            "completion": total_completion_tokens,
            "total": total_prompt_tokens + total_completion_tokens,
        },
        "stage1_response": stage1_response,
        "stage2_response": stage2_response,
    }


# ── Prompt 模板 ──────────────────────────────────────────────────────────────

SYSTEM_PROMPT = "你是一名专业的 ArkTS 代码分析专家，擅长根据问题描述快速定位到项目中最相关的代码文件。"

STAGE1_PROMPT = """你正在帮助分析一个 ArkTS 项目中的缺陷或需求问题。

## 问题描述

{problem_statement}

## 项目顶层目录结构

以下是项目的顶层目录结构（每个目录后标注了其中包含的 .ets/.ts 文件数量，未展开具体文件）：

{directory_tree}

## 你的任务

请仔细阅读问题描述，根据目录名称和层级关系，判断哪些子目录最有可能包含与该问题相关的代码文件。

请选出最多 {top_k_dirs} 个最相关的目录，并简要说明选择理由。

## 输出格式

请先用 1-2 句话概括问题的核心，然后输出一个 JSON 数组，仅包含你选出的目录名（相对于项目根目录，只需目录名，不含路径分隔符），例如：

["pages", "components", "utils"]
"""

STAGE2_PROMPT = """很好。下面是你刚才选出的相关目录中所有 .ets/.ts 文件的完整列表：

{expanded_tree}

## 你的任务

请根据问题描述，从以上文件中精选出最多 {top_k_files} 个最有可能需要修改或与问题直接相关的文件。

判断标准：
- 文件名/路径与问题描述中的模块、组件、功能名称吻合
- 文件所在目录与问题涉及的功能层次对应
- 如果某个文件明显是工具类、公共库，只在确实与问题相关时才选入

## 输出格式

请先简要说明每个文件被选入的理由（一句话），然后输出一个 JSON 数组，包含文件的相对路径（相对于你刚才看到的各目录根），例如：

["pages/HomePage.ets", "components/SearchBar.ets", "utils/fileHelper.ts"]
"""


if __name__ == "__main__":
    DEFECT_ROOT = "repo_defect"
    PROBLEM_DIR = "problem_statements"
    OUTPUT_DIR = "retrieve_files"
    TOP_K_DIRS = 5
    TOP_K_FILES = 20
    SKIP_EXISTING = True
    MAX_TRY = 3

    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_processed = 0

    instances = sorted(
        [d for d in os.listdir(DEFECT_ROOT) if os.path.isdir(os.path.join(DEFECT_ROOT, d))],
        key=lambda x: (x.rsplit('_', 1)[0], int(x.rsplit('_', 1)[1]) if x.rsplit('_', 1)[-1].isdigit() else 0)
    )

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    for instance_name in instances:
        problem_file = os.path.join(PROBLEM_DIR, instance_name + '.txt')
        if not os.path.exists(problem_file):
            print(f"问题描述文件不存在，跳过: {problem_file}")
            continue

        repo_dir = os.path.join(DEFECT_ROOT, instance_name)
        output_file = os.path.join(OUTPUT_DIR, instance_name + '.json')

        if SKIP_EXISTING and os.path.exists(output_file):
            print(f"结果已存在，跳过: {output_file}")
            try:
                with open(output_file, 'r', encoding='utf-8') as f:
                    existing = json.load(f)
                usage = existing.get('token_usage', {})
                total_prompt_tokens += usage.get('prompt', 0)
                total_completion_tokens += usage.get('completion', 0)
            except Exception:
                pass
            continue

        with open(problem_file, 'r', encoding='utf-8') as f:
            problem_statement = f.read().strip()

        print(f"\n处理: {instance_name}")
        max_try = MAX_TRY
        result = None
        while max_try > 0:
            result = retrieve_related_files(
                repo_dir=repo_dir,
                problem_statement=problem_statement,
                top_k_dirs=TOP_K_DIRS,
                top_k_files=TOP_K_FILES,
            )
            if result is not None:
                break
            max_try -= 1
            print(f"调用失败，剩余重试次数: {max_try}")
            time.sleep(5)

        if result:
            with open(output_file, 'w', encoding='utf-8') as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
            print(f"结果已保存: {output_file}")
            print(f"召回文件数: {len(result['selected_files'])}，Token 用量: {result['token_usage']}")
            total_prompt_tokens += result['token_usage']['prompt']
            total_completion_tokens += result['token_usage']['completion']
            total_processed += 1
        else:
            print(f"处理失败，跳过: {instance_name}")

        time.sleep(5)

    print("\n" + "=" * 60)
    print(f"处理完成，共处理 {total_processed} 个实例")
    print(f"Total prompt tokens: {total_prompt_tokens}")
    print(f"Total completion tokens: {total_completion_tokens}")
    print(f"总计 token 数: {total_prompt_tokens + total_completion_tokens}")
    print("=" * 60)
