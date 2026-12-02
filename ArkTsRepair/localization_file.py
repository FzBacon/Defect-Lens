import os
import json
import math
import time
from openai import OpenAI
import pyarrow.parquet as pq
from PIL import Image
import base64
import tiktoken
import re

# Credentials are supplied by the caller/environment; never commit them here.
os.environ.setdefault("OPENAI_API_KEY_1", "")
os.environ.setdefault("OPENAI_BASE_URL_1", "https://api.openai.com/v1")


def openai_chat(prompt, images):
    client = OpenAI(
        api_key=os.environ.get("OPENAI_API_KEY_1"),
        base_url=os.environ.get("OPENAI_BASE_URL_1")
    )
    content = [{"type": "text", "text": prompt}]
    for image in images:
        content.append({"type": "image_url", "image_url": {"url": image}, "detail": "high"})
    try:
        completion = client.chat.completions.create(
            model="deepseek-ai/DeepSeek-V4-Pro",
            max_tokens=4096,
            temperature=0.1,
            messages=[
                {"role": "system",
                 "content": "你是一个代码分析专家。你的任务是根据代码文档识别与GitHub问题描述最相关的文件。"},
                {"role": "user", "content": content}
            ]
        )
        prompt_tokens = completion.usage.prompt_tokens
        completion_tokens = completion.usage.completion_tokens
        total_tokens = completion.usage.total_tokens
        return completion.choices[0].message.content, prompt_tokens, completion_tokens, total_tokens
    except Exception as e:
        print(e)
        return 'ERROR', 0, 0, 0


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


def save_prompt_to_file(prompt, repo_name, repo_id):
    """
    保存prompt到文件

    Args:
        prompt: 要保存的prompt内容
        repo_name: 仓库名称
        repo_id: 仓库ID
    """
    prompt_dir = 'localization_file_prompts/' + repo_name

    os.makedirs(prompt_dir, exist_ok=True)
    prompt_file = os.path.join(prompt_dir, f"{repo_id}.txt")

    with open(prompt_file, 'w', encoding='utf-8') as f:
        f.write(prompt)
    print(f"Prompt已保存到: {prompt_file}")


def analyze_suspicious_files_direct(problem_statement, image_assets, retrieved_files_list, repo_name, repo_id, doc_content_dir, file_count_threshold=50, save_prompt=False, doc_dir_override=None):
    """
    直接使用内存中的数据进行分析，不生成中间JSON文件

    Args:
        problem_statement: GitHub问题描述
        retrieved_files_list: LLM检索出的文件路径列表（直接的文件路径，无需转换）
        repo_name: 仓库名称 (如 "bpmn-io/bpmn-js")
        repo_id: 仓库ID
        doc_content_dir: 文档内容目录
        file_count_threshold: 文件数量阈值，超过此值只使用File Overview

    Returns:
        LLM返回的分析结果
    """

    # 1. 过滤测试文件
    retrieved_actual_paths = [path for path in retrieved_files_list if not is_test_related_path(path)]
    filtered_count = len(retrieved_files_list) - len(retrieved_actual_paths)
    if filtered_count > 0:
        print(f"LLM检索: 过滤掉 {filtered_count} 个测试文件")
    print(f"LLM检索: 原始 {len(retrieved_files_list)} 个文件，过滤后 {len(retrieved_actual_paths)} 个文件")

    # 2. 使用过滤后的文件列表
    all_paths = sorted(list(set(retrieved_actual_paths)))
    print(f"待分析文件总数: {len(all_paths)} 个")

    # 3. 构建文件内容
    retrieved_files_content = format_files_content_dynamic(all_paths, repo_name, repo_id, doc_content_dir, file_count_threshold, doc_dir_override=doc_dir_override)

    # 4. 构建prompt并调用LLM
    prompt = file_localization_instruction.format(problem_statement=problem_statement, code_files=retrieved_files_content)

    if save_prompt:
        save_prompt_to_file(prompt, repo_name, repo_id)

    # 调用LLM
    generated_text, prompt_tokens, completion_tokens, total_tokens = openai_chat(prompt, image_assets)

    return generated_text, prompt_tokens, completion_tokens, total_tokens, all_paths


def format_files_content_dynamic(file_paths, repo_name, repo_id, doc_content_dir, threshold=50, doc_dir_override=None):
    """
    根据文件数量动态读取文件内容并格式化为字符串

    Args:
        file_paths: 文件路径列表
        repo_name: 仓库名称
        repo_id: 仓库ID
        doc_content_dir: 文档内容目录
        threshold: 文件数量阈值，超过此值只使用File Overview

    Returns:
        格式化的文件内容字符串
    """
    total_files = len(file_paths)
    content_parts = []

    # 用于存储有文档和没有文档的文件
    files_with_doc = []
    files_without_doc = []

    # 根据文件数量决定内容详细程度
    if total_files > threshold:
        content_level = "overview_only"  # 只包含File Overview
        level_desc = f"只包含File Overview（文件数量>{threshold}）"
    else:
        content_level = "overview_and_core"  # 包含File Overview和Core Functionalities
        level_desc = f"包含File Overview和Core Functionalities（文件数量≤{threshold}）"

    print(f"文件数量: {total_files}, 采用策略: {level_desc}")

    def _doc_path(fp):
        if doc_dir_override:
            # 文档文件名格式为 <项目名>_<项目内相对路径下划线>.txt
            prefix = os.path.basename(doc_dir_override)
            return os.path.join(doc_dir_override, prefix + '_' + fp.replace('/', '_').replace('\\', '_') + '.txt')
        file_name_for_doc = f"{repo_name.replace('/', '_')}_{repo_id}_{fp.replace('/', '_')}.txt"
        return doc_content_dir + '/' + repo_name + '/' + repo_id + '/' + file_name_for_doc

    # 先分类文件：有文档的和没有文档的
    for file_path in file_paths:
        if os.path.exists(_doc_path(file_path)):
            files_with_doc.append(file_path)
        else:
            files_without_doc.append(file_path)

    # 1. 先添加没有文档的文件（只显示路径）
    if files_without_doc:
        content_parts.append("=== Files without doc (path only) ===\n")
        for file_path in files_without_doc:
            content_parts.append(f"### {file_path}")
        content_parts.append("")  # 空行分隔

    # 2. 再添加有文档的文件（包含文档内容）
    if files_with_doc:
        content_parts.append("=== Files with doc ===\n")
        for file_path in files_with_doc:
            doc_file_path = _doc_path(file_path)

            with open(doc_file_path, 'r', encoding='utf-8') as f:
                content = f.read()

            # 根据级别提取内容（不保留section标题）
            extracted_content = extract_content_by_level(content, content_level, keep_headers=False)

            content_parts.append(f"### {file_path}\n{extracted_content.strip()}\n")

    if not content_parts:
        return "None"

    print(f"【文件统计】共检索到 {total_files} 个文件，其中 {len(files_with_doc)} 个有文档，{len(files_without_doc)} 个无文档。{level_desc}")
    return "\n".join(content_parts)


def extract_content_by_level(content, level, keep_headers=False):
    """
    根据级别从文档中提取相应部分

    Args:
        content: 完整的文档内容
        level: 内容级别 ("overview_only" 或 "overview_and_core")
        keep_headers: 是否保留section标题

    Returns:
        提取后的内容
    """
    if level == "full_content":  # 保留这个选项但不会使用
        return content

    # 按行分割内容
    lines = content.split('\n')
    extracted_lines = []

    # 定义section标记（支持不同数量的*和中英文）
    overview_markers = [
        '**文件概述**', '**File Overview**',
        '### 文件概述', '### File Overview',
        '## 文件概述', '## File Overview',
        '# 文件概述', '# File Overview',
        '文件概述', 'File Overview'
    ]
    core_markers = [
        '**核心功能**', '**Core Functionalities**',
        '### 核心功能', '### Core Functionalities',
        '## 核心功能', '## Core Functionalities',
        '# 核心功能', '# Core Functionalities',
        '核心功能', 'Core Functionalities'
    ]

    # 状态标记
    in_overview = False
    in_core = False
    overview_started = False
    core_started = False

    for line in lines:
        # 检查是否进入Overview部分
        if not overview_started:
            for marker in overview_markers:
                if marker in line:
                    in_overview = True
                    overview_started = True
                    # 根据keep_headers决定是否添加标题行
                    if keep_headers:
                        extracted_lines.append(line)
                    break
            if in_overview:
                continue

        # 如果已经在Overview部分
        elif in_overview:
            # 检查是否遇到下一个section
            next_section = False
            for marker in overview_markers + core_markers:
                if marker in line and (line.strip().startswith(('#', '*')) or line.strip() == marker):
                    next_section = True
                    break

            if next_section:
                in_overview = False
                # 如果只需要Overview，到这里就结束
                if level == "overview_only":
                    break
                # 如果需要Core，继续处理
                else:
                    # 检查是否是Core部分
                    for marker in core_markers:
                        if marker in line:
                            in_core = True
                            core_started = True
                            # 根据keep_headers决定是否添加标题行
                            if keep_headers:
                                extracted_lines.append(line)
                            break
            else:
                extracted_lines.append(line)

        # 如果在Core部分
        elif in_core:
            # 检查是否遇到下一个section
            next_section = False
            for marker in overview_markers + core_markers:
                if marker in line and (line.strip().startswith(('#', '*')) or line.strip() == marker):
                    next_section = True
                    break

            if next_section:
                in_core = False
                break
            else:
                extracted_lines.append(line)

    # 如果提取结果为空，返回提示
    if not extracted_lines:
        return "None"

    return '\n'.join(extracted_lines)


def parse_retrieve_results_for_repo(retrieve_results_file):
    """
    从LLM检索结果文件中读取文件路径列表

    Args:
        retrieve_results_file: retrieve_files目录下的结果文件路径

    Returns:
        文件路径列表（相对于项目根目录）
    """
    try:
        with open(retrieve_results_file, 'r', encoding='utf-8') as f:
            result = json.load(f)
        return result.get('selected_files', [])
    except Exception as e:
        print(f"读取检索结果失败 {retrieve_results_file}: {e}")
        return []




file_localization_instruction = '''请分析PR问题描述和代码文件，识别与问题最相关的前5个文件。

## GitHub 问题描述

{problem_statement}

## 代码文件

{code_files}

## 分析步骤（请按照以下步骤思考）：

1. **问题理解**：问题描述的核心是什么？识别错误消息、异常行为和功能需求。

2. **关键概念提取**：提取问题描述中提到的重要技术概念、组件名称、功能、API或错误模式。

3. **文件相关性分析**：对于每个检索到的文件，分析其文档并确定：
   - 该文件的功能与问题的契合程度如何？
   - 该文件是否包含与问题中提到的组件、功能或API相关的代码？
   - 为解决所描述的问题，该文件是否可能被修改？
   - 文件的目的或职责是否与问题上下文匹配？

4. **前5名选择**：选择与问题描述最密切相关的最多5个文件。按相关性排序（最相关的排在前面）。如果相关文件少于5个，则只包含那些显示出有意义相关性的文件。

## 输出要求

请按照以下JSON格式提供你的分析：

```json
{{
  "cot_reasoning": {{
    "step1_problem_understanding": "核心问题的简要总结",
    "step2_key_concepts": "从问题中提取的关键技术概念列表",
    "step3_relevance_analysis": "如何评估文件相关性的简要说明"
  }},
  "relevant_files": [
    {{
      "file_path": "path/to/file1.js",
      "relevance_explanation": "为什么这个文件与问题描述相关"
    }},
    {{
      "file_path": "path/to/file2.js",
      "relevance_explanation": "为什么这个文件与问题描述相关"
    }}
  ],
  "summary": "与问题最相关的文件的一句话总结"
}}
'''

if __name__ == '__main__':
    DEFECT_ROOT = "repo_defect"
    PROBLEM_DIR = "problem_statements"
    RETRIEVE_DIR = "retrieve_files"
    DOC_FILE_ROOT = "repo_document_file"
    OUTPUT_DIR = "localization_file"
    FILE_COUNT_THRESHOLD = 50
    SAVE_PROMPT = False

    prompt_token_count = 0
    completion_token_count = 0

    instances = sorted(
        [d for d in os.listdir(DEFECT_ROOT) if os.path.isdir(os.path.join(DEFECT_ROOT, d))],
        key=lambda x: (x.rsplit('_', 1)[0], int(x.rsplit('_', 1)[1]) if x.rsplit('_', 1)[-1].isdigit() else 0)
    )

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    for instance_name in instances:
        name_parts = instance_name.rsplit('_', 1)
        if len(name_parts) != 2 or not name_parts[1].isdigit():
            print(f"跳过非标准命名: {instance_name}")
            continue
        orig_name = name_parts[0]

        problem_file = os.path.join(PROBLEM_DIR, instance_name + '.txt')
        if not os.path.exists(problem_file):
            print(f"问题描述文件不存在，跳过: {problem_file}")
            continue

        retrieve_file = os.path.join(RETRIEVE_DIR, instance_name + '.json')
        if not os.path.exists(retrieve_file):
            print(f"检索结果文件不存在，跳过: {retrieve_file}")
            continue

        output_file = os.path.join(OUTPUT_DIR, instance_name + '.json')
        if os.path.exists(output_file):
            print(f"文件定位结果已存在: {output_file}")
            continue

        with open(problem_file, 'r', encoding='utf-8') as f:
            problem_statement = f.read().strip()

        retrieved_files = parse_retrieve_results_for_repo(retrieve_file)
        print(f"\n处理: {instance_name}，LLM检索: 找到 {len(retrieved_files)} 个文件")

        doc_dir_override = os.path.join(DOC_FILE_ROOT, orig_name)

        max_try = 3
        while max_try > 0:
            generated_text, prompt_tokens, completion_tokens, total_tokens, all_paths = analyze_suspicious_files_direct(
                problem_statement=problem_statement,
                image_assets=[],
                retrieved_files_list=retrieved_files,
                repo_name=orig_name,
                repo_id="",
                doc_content_dir=DOC_FILE_ROOT,
                file_count_threshold=FILE_COUNT_THRESHOLD,
                save_prompt=SAVE_PROMPT,
                doc_dir_override=doc_dir_override,
            )

            if generated_text and generated_text != 'ERROR':
                try:
                    json_start = generated_text.find('{')
                    json_end = generated_text.rfind('}') + 1
                    if json_start >= 0 and json_end > json_start:
                        json_str = generated_text[json_start:json_end]
                        json.loads(json_str)

                        result = {
                            "analysis": json.loads(json_str),
                            "retrieved_files": all_paths,
                            "token_usage": {
                                "prompt_tokens": prompt_tokens,
                                "completion_tokens": completion_tokens,
                                "total_tokens": total_tokens
                            },
                            "config": {
                                "file_count_threshold": FILE_COUNT_THRESHOLD
                            }
                        }

                        with open(output_file, 'w', encoding='utf-8') as f:
                            json.dump(result, f, indent=2, ensure_ascii=False)
                        print(f'文件定位 - {output_file} is \033[92msuccessfully\033[0m generated')
                        print(f"Prompt tokens: {prompt_tokens}, Completion tokens: {completion_tokens}")

                        prompt_token_count += prompt_tokens
                        completion_token_count += completion_tokens
                        max_try = 0
                    else:
                        raise ValueError("No JSON found in response")
                except Exception as e:
                    print(f"Invalid JSON response: {e}")
                    max_try -= 1
            else:
                max_try -= 1
            time.sleep(5)

        if max_try == 0 and not os.path.exists(output_file):
            print(f"处理失败，跳过: {instance_name}")

    print("\n" + "=" * 50)
    print("文件定位统计:")
    print(f"Total number of prompt tokens: {prompt_token_count}")
    print(f"Total number of completion tokens: {completion_token_count}")
    print(f"总计 token 数: {prompt_token_count + completion_token_count}")
    print("=" * 50)
