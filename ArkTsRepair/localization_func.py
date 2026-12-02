import os
import json
import time
import re
from openai import OpenAI
import pyarrow.parquet as pq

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
                 "content": "你是一个代码分析专家。你的任务是根据函数级文档识别与GitHub问题描述最相关的文件及其函数/类。"},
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


def find_function_docs_merged(file_path, orig_name, old_doc_dir, new_doc_dir):
    """
    从旧文档目录（原项目）和新文档目录（缺陷实例）中合并查找某文件的函数文档。
    新目录中的同名文档优先覆盖旧目录中的。

    旧目录文件名格式: <orig_name>_<path_underscored>_<func>.txt
    新目录文件名格式: <path_underscored>_<func>.txt
    """
    path_stem = file_path.replace('/', '_').replace('\\', '_')
    old_prefix = orig_name + '_' + path_stem
    new_prefix = path_stem

    # func_name -> (doc_path, func_name)
    merged = {}

    if old_doc_dir and os.path.exists(old_doc_dir):
        for filename in os.listdir(old_doc_dir):
            if filename.startswith(old_prefix) and filename.endswith('.txt'):
                func_name = filename[len(old_prefix):-4].lstrip('_')
                if func_name:
                    merged[func_name] = (os.path.join(old_doc_dir, filename), func_name)

    if new_doc_dir and os.path.exists(new_doc_dir):
        for filename in os.listdir(new_doc_dir):
            if filename.startswith(new_prefix) and filename.endswith('.txt'):
                func_name = filename[len(new_prefix):-4].lstrip('_')
                if func_name:
                    merged[func_name] = (os.path.join(new_doc_dir, filename), func_name)

    result = list(merged.values())
    print(f"    文件 {file_path} 合并后共 {len(result)} 个函数/类文档")
    return result



    """
    从图检索结果文件中查找指定repo和id的expand_files信息
    """
    with open(graph_results_file, 'r', encoding='utf-8') as f:
        for line in f:
            if line.strip():
                data = json.loads(line)
                if data.get('repo') == repo_name and str(data.get('repo_id')) == str(repo_id):
                    return data.get('expand_files', {})

    print(f"警告: 在{graph_results_file}中未找到{repo_name}/{repo_id}的图检索结果")
    return {}


def find_function_docs_for_file(file_path, repo_name, repo_id, func_doc_dir):
    """
    查找指定文件的所有函数级文档
    """
    function_docs = []

    # 构建文件对应的函数文档文件名前缀
    file_prefix = f"{repo_name.replace('/', '_')}_{repo_id}_{file_path.replace('/', '_')}"
    # file_prefix = f"lite_{repo_name.replace('/', '_')}_{repo_id}_{file_path.replace('/', '_')}"

    # 函数文档目录路径
    func_doc_repo_dir = os.path.join(func_doc_dir, repo_name, repo_id)

    if os.path.exists(func_doc_repo_dir):
        for filename in os.listdir(func_doc_repo_dir):
            if filename.startswith(file_prefix) and filename.endswith('.txt'):
                # 提取函数名/类名：去掉前缀和.txt
                function_name = filename[len(file_prefix):-4]  # -4去掉末尾的.txt
                if function_name and function_name[0] == '_':
                    function_name = function_name[1:]
                if function_name:  # 确保函数名不为空
                    doc_path = os.path.join(func_doc_repo_dir, filename)
                    function_docs.append((doc_path, function_name))
                    print(f"    找到函数文档: {function_name}")

    print(f"    文件 {file_path} 共找到 {len(function_docs)} 个函数/类文档")
    return function_docs


def read_function_doc(doc_path):
    """读取函数文档内容，只读取到 **注意事项** 或 **Note** 之前的部分"""
    try:
        with open(doc_path, 'r', encoding='utf-8') as f:
            content = f.read()

        # 找到 **注意事项** 或 **Note** 的位置，只读取之前的内容
        # 优先匹配中文标记
        note_markers = [
            '**注意事项**', '**Note**',
            '### 注意事项', '### Note',
            '## 注意事项', '## Note',
            '# 注意事项', '# Note',
            '注意事项:', 'Note:',
            '注意事项：', 'Note：'
        ]
        earliest_pos = len(content)

        for marker in note_markers:
            pos = content.find(marker)
            if pos != -1 and pos < earliest_pos:
                earliest_pos = pos

        # 如果找到了Note标记，截取之前的内容
        if earliest_pos < len(content):
            content = content[:earliest_pos].strip()

        return content
    except Exception as e:
        print(f"读取函数文档失败 {doc_path}: {e}")
        return None


def format_all_files_content(files_data):
    """
    格式化所有文件及其函数的信息

    Args:
        files_data: 字典，键为文件路径，值为{
            'file_context': 文件上下文,
            'functions_with_docs': [(func_name, doc_content), ...],
            'graph_related': [相关文件列表]
        }

    Returns:
        格式化的所有文件内容字符串
    """
    content_parts = []
    content_parts.append("# All Relevant Files and Their Functions\n")

    total_files = len(files_data)
    total_functions = sum(len(data['functions_with_docs']) for data in files_data.values())
    content_parts.append(f"Total files: {total_files}, Total functions with documentation: {total_functions}\n")

    for file_path, data in files_data.items():
        file_context = data['file_context']
        functions_with_docs = data['functions_with_docs']
        graph_related = data['graph_related']

        content_parts.append(f"## File: {file_path}")
        content_parts.append(f"**File Context:** {file_context}")

        if graph_related:
            content_parts.append(f"**Related files (from graph retrieval):** {', '.join(graph_related)}")

        content_parts.append("")

        if functions_with_docs:
            content_parts.append("### Functions in this file:")
            for func_name, doc_content in functions_with_docs:
                content_parts.append(f"#### {func_name}")
                content_parts.append(doc_content.strip())
                content_parts.append("")
        else:
            content_parts.append("### No function documentation found for this file.")

        content_parts.append("---\n")

    return "\n".join(content_parts)


def analyze_all_files(files_data, pr_info, problem_statement, image_assets, repo_name, repo_id, function_localization_prompt, use_graph_files=True, save_prompt=False):
    """
    一次性分析所有文件，包含定位到的可疑文件、图检索相关文件和PR相关文件
    """
    # 格式化所有文件的内容，PR信息已经整合在第三部分
    all_files_content = format_all_files_content_with_categories(files_data, pr_info, use_graph_files)

    # 统计信息
    suspicious_count = len(files_data['suspicious_files'])
    graph_count = len(files_data['graph_related_files']) if use_graph_files else 0
    pr_count = len(files_data['pr_files']) if pr_info else 0
    total_files = suspicious_count + graph_count + pr_count

    suspicious_functions = sum(len(data['functions_with_docs']) for data in files_data['suspicious_files'].values())
    graph_functions = sum(len(data['functions_with_docs']) for data in files_data['graph_related_files'].values()) if use_graph_files else 0
    pr_functions = sum(len(data['functions_with_docs']) for data in files_data['pr_files'].values()) if pr_info else 0
    total_functions = suspicious_functions + graph_functions + pr_functions

    # 构建统计信息字符串 - 避免f-string中的条件表达式问题
    stats_lines = []
    stats_lines.append(f"This analysis covers a total of {total_files} files across three parts:")
    stats_lines.append(f"- Part 1: {suspicious_count} suspicious files (from file localization) with {suspicious_functions} functions")

    if use_graph_files and graph_count > 0:
        stats_lines.append(f"- Part 2: {graph_count} graph-related files with {graph_functions} functions")
    elif not use_graph_files and graph_count > 0:
        stats_lines.append("- Part 2: Graph-related files: Not included (exceeded threshold)")
    else:
        stats_lines.append("- Part 2: No graph-related files")

    if pr_info and pr_count > 0:
        stats_lines.append(f"- Part 3: {pr_count} PR-related files (from PR #{pr_info['pr_id']}) with {pr_functions} functions")
    elif pr_info:
        stats_lines.append("- Part 3: No PR-related files with function documentation")

    stats_text = "\n".join(stats_lines)

    # 构建完整的prompt
    prompt = function_localization_prompt.format(
        problem_statement=problem_statement,
        all_files_content=all_files_content,
        statistics=stats_text
    )

    if save_prompt:
        save_prompt_to_file(prompt, repo_name, repo_id)

    # 调用LLM
    generated_text, prompt_tokens, completion_tokens, total_tokens = openai_chat(prompt, image_assets)

    return generated_text, prompt_tokens, completion_tokens, total_tokens


def format_all_files_content_with_categories(files_data, pr_info, use_graph_files=True):
    """
    格式化所有文件及其函数的信息，区分可疑文件、图检索文件和PR文件
    PR信息直接整合到文件列表中作为第三部分
    """
    content_parts = []
    content_parts.append("# All Files for Analysis\n")

    # 统计信息
    suspicious_count = len(files_data['suspicious_files'])
    graph_count = len(files_data['graph_related_files']) if use_graph_files else 0
    pr_count = len(files_data['pr_files']) if pr_info else 0

    suspicious_functions = sum(len(data['functions_with_docs']) for data in files_data['suspicious_files'].values())
    graph_functions = sum(len(data['functions_with_docs']) for data in files_data['graph_related_files'].values()) if use_graph_files else 0
    pr_functions = sum(len(data['functions_with_docs']) for data in files_data['pr_files'].values()) if pr_info else 0

    content_parts.append(f"## Overview")
    content_parts.append(f"- Total files: {suspicious_count + graph_count + pr_count}")
    content_parts.append(f"  - Part 1 - Suspicious files (from file localization): {suspicious_count} (with {suspicious_functions} functions)")

    if use_graph_files and graph_count > 0:
        content_parts.append(f"  - Part 2 - Graph-related files: {graph_count} (with {graph_functions} functions)")
    elif not use_graph_files and graph_count > 0:
        content_parts.append(f"  - Part 2 - Graph-related files: Disabled (exceeded threshold)")

    if pr_info and pr_count > 0:
        content_parts.append(f"  - Part 3 - PR-related files (from PR #{pr_info['pr_id']}): {pr_count} (with {pr_functions} functions)")

    content_parts.append("")

    # 第一部分：定位到的可疑文件
    if files_data['suspicious_files']:
        content_parts.append("## Part 1: Suspicious Files (from file localization)")
        content_parts.append("These files were identified as potentially relevant in the previous file localization step.\n")

        for file_path, data in files_data['suspicious_files'].items():
            file_context = data['file_context']
            functions_with_docs = data['functions_with_docs']
            graph_related = data['graph_related']

            content_parts.append(f"### File (Suspicious): {file_path}")
            content_parts.append(f"**File Context from Previous Analysis:** {file_context}")

            if graph_related and use_graph_files:
                content_parts.append(f"**Related files (from graph retrieval):** {', '.join(graph_related)}")

            content_parts.append("")

            if functions_with_docs:
                content_parts.append("#### Functions in this file:")
                for func_name, doc_content in functions_with_docs:
                    content_parts.append(f"##### {func_name}")
                    doc_preview = doc_content.strip()
                    content_parts.append(doc_preview)
                    content_parts.append("")
            else:
                content_parts.append("**No function documentation found for this file.**")

            content_parts.append("---\n")

    # 第二部分：图检索相关文件（如果启用）
    if use_graph_files and files_data['graph_related_files']:
        content_parts.append("## Part 2: Graph-Related Files")
        content_parts.append("These files are connected to the suspicious files through graph retrieval. They may contain related functions that could be relevant.\n")

        for file_path, data in files_data['graph_related_files'].items():
            functions_with_docs = data['functions_with_docs']
            graph_related = data['graph_related']

            content_parts.append(f"### File (Graph-Related): {file_path}")

            if graph_related:
                content_parts.append(f"**Also related to:** {', '.join(graph_related)}")

            content_parts.append("")

            if functions_with_docs:
                content_parts.append("#### Functions in this file:")
                for func_name, doc_content in functions_with_docs:
                    content_parts.append(f"##### {func_name}")
                    doc_preview = doc_content.strip()
                    content_parts.append(doc_preview)
                    content_parts.append("")
            else:
                content_parts.append("**No function documentation found for this file.**")

            content_parts.append("---\n")

    # 第三部分：PR相关文件（如果有）
    if pr_info and files_data['pr_files']:
        content_parts.append(f"## Part 3: PR-Related Files (from PR #{pr_info['pr_id']})")
        content_parts.append(f"This PR was identified as highly relevant to the current issue. Below are the files that were modified in PR #{pr_info['pr_id']}, along with their function documentation.\n")

        # 添加PR的详细信息作为上下文
        content_parts.append(f"### PR #{pr_info['pr_id']} Details:")
        content_parts.append(f"**Title:** {pr_info['title']}")
        content_parts.append("")
        content_parts.append("**PR Problem Statement:**")
        content_parts.append(pr_info['problem_statement'])
        content_parts.append("")
        content_parts.append("**PR Analysis:**")
        content_parts.append(pr_info['llm_analysis'])
        content_parts.append("")
        content_parts.append("---\n")

        # 列出PR中修改的文件
        for file_path, data in files_data['pr_files'].items():
            functions_with_docs = data['functions_with_docs']
            file_context = data['file_context']

            content_parts.append(f"### File (Modified in PR #{pr_info['pr_id']}): {file_path}")
            content_parts.append(f"**Context:** {file_context}")
            content_parts.append("")

            if functions_with_docs:
                content_parts.append("#### Functions in this file:")
                for func_name, doc_content in functions_with_docs:
                    content_parts.append(f"##### {func_name}")
                    doc_preview = doc_content.strip()
                    content_parts.append(doc_preview)
                    content_parts.append("")
            else:
                content_parts.append("**No function documentation found for this file.**")

            content_parts.append("---\n")

    return "\n".join(content_parts)


def save_prompt_to_file(prompt, repo_name, repo_id):
    """
    保存prompt到文件
    """
    prompt_dir = 'localization_func_prompts/'
    os.makedirs(prompt_dir, exist_ok=True)

    prompt_file = os.path.join(prompt_dir, f"{repo_name.replace('/', '_')}_{repo_id}.txt")

    with open(prompt_file, 'w', encoding='utf-8') as f:
        f.write(prompt)
    print(f"    函数定位Prompt已保存到: {prompt_file}")


def parse_graph_results(graph_results_file):
    """
    解析图检索结果的jsonl文件，返回完整字典
    """
    graph_results = {}

    with open(graph_results_file, 'r', encoding='utf-8') as f:
        for line in f:
            if line.strip():
                data = json.loads(line)
                repo = data.get('repo')
                repo_id = data.get('repo_id')
                expand_files = data.get('expand_files', {})

                if repo and repo_id is not None:
                    key = (repo, str(repo_id))
                    graph_results[key] = expand_files

    return graph_results


def process_repository_combined(repo_name, repo_id, file_loc_file, graph_results_dict, func_doc_dir, pr_judgement_dir, pr_history_dir, problem_statement, image_assets, function_localization_prompt, graph_file_threshold=35, save_prompt=False, old_doc_dir=None, new_doc_dir=None, orig_name=None):
    """
    处理单个仓库的函数定位（一次性分析所有文件，包含图检索文件的函数文档和相关的PR信息）

    Args:
        repo_name: 仓库名称
        repo_id: 仓库ID
        file_loc_file: 文件定位结果文件路径
        graph_results_dict: 图检索结果字典
        func_doc_dir: 函数文档目录
        pr_judgement_dir: PR判断结果目录
        pr_history_dir: PR历史数据目录
        problem_statement: 问题描述
        image_assets: 图片资源
        function_localization_prompt: prompt模板
        graph_file_threshold: 图检索文件数量阈值，超过此值则忽略图检索文件
        save_prompt: 是否保存prompt

    Returns:
        按照指定格式的结果字典: {'a.js': [], 'c.js': ['function_1', ...], ...}
    """
    # 1. 读取文件定位结果
    with open(file_loc_file, 'r', encoding='utf-8') as f:
        file_loc_result = json.load(f)

    # 2. 获取相关文件列表（定位到的可疑文件）
    relevant_files_info = {}
    if 'analysis' in file_loc_result and 'relevant_files' in file_loc_result['analysis']:
        for item in file_loc_result['analysis']['relevant_files']:
            file_path = item['file_path']
            explanation = item.get('relevance_explanation', '')
            relevant_files_info[file_path] = explanation

    if not relevant_files_info:
        print(f"警告: {file_loc_file} 中没有找到相关文件信息")
        return None

    print(f"从文件定位结果中读取到 {len(relevant_files_info)} 个相关文件")

    # 3. 获取图检索的expand_files信息
    key = (repo_name, repo_id)
    expand_files_dict = graph_results_dict.get(key, {})

    # 4. 获取PR信息（如果有）
    pr_info = get_pr_info(repo_name, repo_id, pr_judgement_dir, pr_history_dir, func_doc_dir)
    if pr_info:
        print(f"\n找到相关PR信息: PR #{pr_info['pr_id']} - {pr_info['title']}")
        print(f"PR中包含 {len(pr_info['commit_files'])} 个修改文件")
        if pr_info['files_with_functions']:
            print(f"其中 {pr_info['files_with_functions']} 个文件有函数文档")

    # 5. 收集所有需要分析的文件
    # 使用集合来去重
    all_files_to_analyze = set()

    # 5.1 添加定位到的可疑文件
    for file_path in relevant_files_info.keys():
        all_files_to_analyze.add(file_path)

    # 5.2 添加图检索的相关文件
    all_graph_files = set()
    for file_path, graph_files in expand_files_dict.items():
        for graph_file in graph_files:
            all_graph_files.add(graph_file)
            all_files_to_analyze.add(graph_file)

    # 5.3 添加PR中的修改文件
    all_pr_files = set()
    if pr_info:
        for file_path in pr_info['commit_files']:
            all_pr_files.add(file_path)
            all_files_to_analyze.add(file_path)

    # 5.4 检查图检索文件数量是否超过阈值
    use_graph_files = len(all_graph_files) <= graph_file_threshold

    print(f"定位到的可疑文件: {len(relevant_files_info)} 个")
    print(f"图检索相关文件: {len(all_graph_files)} 个")
    if pr_info:
        print(f"PR相关文件: {len(all_pr_files)} 个")

    if not use_graph_files:
        print(f"⚠️ 图检索文件数量 ({len(all_graph_files)}) 超过阈值 ({graph_file_threshold})，将忽略图检索文件，只分析定位到的可疑文件和PR文件")
        # 只保留定位文件和PR文件
        all_files_to_analyze = set(relevant_files_info.keys())
        if pr_info:
            all_files_to_analyze.update(all_pr_files)
    else:
        print(f"✓ 图检索文件数量 ({len(all_graph_files)}) 在阈值内，将包含图检索文件进行分析")

    print(f"去重后需要分析的总文件数: {len(all_files_to_analyze)} 个")

    # 6. 收集所有文件的信息
    files_data = {
        'suspicious_files': {},  # 定位到的可疑文件
        'graph_related_files': {},  # 图检索相关文件（如果启用）
        'pr_files': {}  # PR相关文件（如果有）
    }

    suspicious_files_with_functions = 0
    graph_files_with_functions = 0
    pr_files_with_functions = 0
    total_functions_suspicious = 0
    total_functions_graph = 0
    total_functions_pr = 0

    # 6.1 先收集定位到的可疑文件信息
    print("\n收集定位到的可疑文件信息:")
    for file_path, file_context in relevant_files_info.items():
        print(f"\n  [可疑文件] {file_path}")

        # 查找该文件的所有函数文档
        function_docs = find_function_docs_merged(file_path, orig_name, old_doc_dir, new_doc_dir)

        # 读取有文档的函数内容
        functions_with_docs = []
        for doc_path, func_name in function_docs:
            doc_content = read_function_doc(doc_path)
            if doc_content:
                functions_with_docs.append((func_name, doc_content))

        # 获取该文件的图检索相关文件（用于上下文）
        graph_related = expand_files_dict.get(file_path, [])
        # 如果图检索被禁用，则不提供相关文件信息
        if not use_graph_files:
            graph_related = []

        if functions_with_docs:
            suspicious_files_with_functions += 1
            total_functions_suspicious += len(functions_with_docs)

        files_data['suspicious_files'][file_path] = {
            'file_context': file_context,
            'functions_with_docs': functions_with_docs,
            'graph_related': graph_related,
            'is_suspicious': True
        }

    # 6.2 如果启用了图检索，收集图检索相关文件的信息
    if use_graph_files:
        print("\n收集图检索相关文件信息:")
        for file_path in all_graph_files:
            # 如果文件已经在可疑文件中，跳过（避免重复收集）
            if file_path in files_data['suspicious_files']:
                continue

            print(f"\n  [图检索文件] {file_path}")

            # 查找该文件的所有函数文档
            function_docs = find_function_docs_merged(file_path, orig_name, old_doc_dir, new_doc_dir)

            # 读取有文档的函数内容
            functions_with_docs = []
            for doc_path, func_name in function_docs:
                doc_content = read_function_doc(doc_path)
                if doc_content:
                    functions_with_docs.append((func_name, doc_content))

            # 获取该文件的图检索相关文件（反向查找，可能有用）
            graph_related = expand_files_dict.get(file_path, [])

            if functions_with_docs:
                graph_files_with_functions += 1
                total_functions_graph += len(functions_with_docs)

            files_data['graph_related_files'][file_path] = {
                'file_context': '',  # 图检索文件没有上下文信息
                'functions_with_docs': functions_with_docs,
                'graph_related': graph_related,
                'is_suspicious': False
            }
    else:
        print("\n⚠️ 图检索文件已禁用，不收集相关文件信息")

    # 6.3 收集PR相关文件的信息（如果有）
    if pr_info:
        print("\n收集PR相关文件信息:")
        for file_path in all_pr_files:
            # 如果文件已经在可疑文件或图检索文件中，跳过（避免重复收集）
            if file_path in files_data['suspicious_files'] or file_path in files_data['graph_related_files']:
                continue

            print(f"\n  [PR文件] {file_path}")

            # 查找该文件的所有函数文档
            function_docs = find_function_docs_merged(file_path, orig_name, old_doc_dir, new_doc_dir)

            # 读取有文档的函数内容
            functions_with_docs = []
            for doc_path, func_name in function_docs:
                doc_content = read_function_doc(doc_path)
                if doc_content:
                    functions_with_docs.append((func_name, doc_content))

            if functions_with_docs:
                pr_files_with_functions += 1
                total_functions_pr += len(functions_with_docs)

            files_data['pr_files'][file_path] = {
                'file_context': f"This file was modified in PR #{pr_info['pr_id']}: {pr_info['title']}",
                'functions_with_docs': functions_with_docs,
                'graph_related': [],  # PR文件没有图检索信息
                'is_suspicious': False,
                'pr_info': {
                    'pr_id': pr_info['pr_id'],
                    'title': pr_info['title'],
                    'problem_statement': pr_info['problem_statement'],
                    'llm_analysis': pr_info['llm_analysis']
                }
            }

    # 打印统计信息
    print(f"\n{'=' * 50}")
    print("文件收集统计:")
    print(f"定位到的可疑文件: {len(files_data['suspicious_files'])} 个")
    print(f"  ├─ 有函数文档的文件: {suspicious_files_with_functions}")
    print(f"  └─ 函数总数: {total_functions_suspicious}")

    if use_graph_files:
        print(f"图检索相关文件: {len(files_data['graph_related_files'])} 个")
        print(f"  ├─ 有函数文档的文件: {graph_files_with_functions}")
        print(f"  └─ 函数总数: {total_functions_graph}")
    else:
        print(f"图检索相关文件: 已禁用 (超过阈值 {graph_file_threshold})")

    if pr_info:
        print(f"PR相关文件: {len(files_data['pr_files'])} 个")
        print(f"  ├─ 有函数文档的文件: {pr_files_with_functions}")
        print(f"  └─ 函数总数: {total_functions_pr}")

    print(f"{'=' * 50}")

    # 7. 如果没有找到任何函数文档，仍然继续（但prompt中会提示）
    if suspicious_files_with_functions == 0 and (not use_graph_files or graph_files_with_functions == 0) and (not pr_info or pr_files_with_functions == 0):
        print("警告: 所有文件都没有找到函数文档，但仍将继续分析")

    # 8. 一次性分析所有文件
    print("\n开始综合分析所有文件...")
    analysis_result, prompt_tokens, completion_tokens, total_tokens = analyze_all_files(
        files_data=files_data,
        pr_info=pr_info,  # 传递PR信息
        problem_statement=problem_statement,
        image_assets=image_assets,
        repo_name=repo_name,
        repo_id=repo_id,
        function_localization_prompt=function_localization_prompt,
        use_graph_files=use_graph_files,  # 传递图检索启用状态
        save_prompt=save_prompt
    )

    if analysis_result and analysis_result != 'ERROR':
        # 尝试解析JSON结果
        try:
            json_start = analysis_result.find('{')
            json_end = analysis_result.rfind('}') + 1
            if json_start >= 0 and json_end > json_start:
                json_str = analysis_result[json_start:json_end]
                analysis_json = json.loads(json_str)

                # 按照指定格式构建结果
                # 格式: {'a.js': [], 'c.js': ['function_1', ...], ...}
                formatted_result = {}

                # 获取所有被标记为相关的文件
                relevant_files_dict = analysis_json.get('relevant_files', {})

                # 遍历每个文件
                for file_path, functions in relevant_files_dict.items():
                    # 只添加被LLM认为可疑的文件
                    if functions:  # 如果有函数列表
                        formatted_result[file_path] = functions
                    else:  # 如果文件可疑但没有特定函数
                        formatted_result[file_path] = []

                # 同时包含分析过程的详细信息
                complete_result = {
                    "cot_reasoning": analysis_json.get('cot_reasoning', {}),
                    "relevant_files": formatted_result,
                    "summary": analysis_json.get('summary', ''),
                    "pr_info_used": pr_info if pr_info else None,
                    "config": {
                        "graph_file_threshold": graph_file_threshold,
                        "graph_files_used": use_graph_files,
                        "graph_files_count": len(all_graph_files) if use_graph_files else 0,
                        "pr_files_used": pr_info is not None,
                        "pr_files_count": len(all_pr_files) if pr_info else 0
                    },
                    "token_usage": {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": total_tokens
                    },
                    "statistics": {
                        "total_files_analyzed": len(files_data['suspicious_files']) +
                                                (len(files_data['graph_related_files']) if use_graph_files else 0) +
                                                (len(files_data['pr_files']) if pr_info else 0),
                        "suspicious_files_count": len(files_data['suspicious_files']),
                        "graph_files_count": len(files_data['graph_related_files']) if use_graph_files else 0,
                        "pr_files_count": len(files_data['pr_files']) if pr_info else 0,
                        "suspicious_files_with_functions": suspicious_files_with_functions,
                        "graph_files_with_functions": graph_files_with_functions if use_graph_files else 0,
                        "pr_files_with_functions": pr_files_with_functions if pr_info else 0,
                        "total_functions_available": total_functions_suspicious +
                                                     (total_functions_graph if use_graph_files else 0) +
                                                     (total_functions_pr if pr_info else 0)
                    }
                }

                print(f"    分析成功，使用了 {total_tokens} tokens")
                print(f"    识别到 {len(formatted_result)} 个可疑文件")

                return complete_result
            else:
                print(f"    无法解析JSON响应")
                return None
        except Exception as e:
            with open('localization_func/PrismJS/prism/3442.txt', 'w', encoding='utf-8') as f:
                f.write(analysis_result)
            print(f"    解析响应失败: {e}")
            return None
    else:
        print(f"    分析失败")
        return None


def get_pr_info(repo_name, repo_id, pr_judgement_dir, pr_history_dir, func_doc_dir):
    """
    获取PR信息

    Args:
        repo_name: 仓库名称
        repo_id: 仓库ID
        pr_judgement_dir: PR判断结果目录
        pr_history_dir: PR历史数据目录
        func_doc_dir: 函数文档目录

    Returns:
        PR信息字典，如果没有相关PR则返回None
    """
    # 构建PR判断结果文件路径
    pr_judgement_file = os.path.join(pr_judgement_dir, repo_name, f"{repo_id}.json")

    if not os.path.exists(pr_judgement_file):
        print(f"PR判断结果不存在: {pr_judgement_file}")
        return None

    try:
        with open(pr_judgement_file, 'r', encoding='utf-8') as f:
            pr_judgement = json.load(f)

        # 检查是否有相关PR
        if not pr_judgement.get('analysis', {}).get('has_related_pr', False):
            print("PR判断结果中没有相关PR")
            return None

        related_pr_id = pr_judgement['analysis'].get('related_pr_id')
        if not related_pr_id:
            print("PR判断结果中没有指定related_pr_id")
            return None

        # 构建PR历史数据文件路径
        repo_name_safe = repo_name.replace('/', '_')
        pr_history_file = os.path.join(pr_history_dir, f"{repo_name_safe}.jsonl")

        if not os.path.exists(pr_history_file):
            print(f"PR历史数据不存在: {pr_history_file}")
            return None

        # 查找对应的PR
        with open(pr_history_file, 'r', encoding='utf-8') as f:
            for line in f:
                if line.strip():
                    pr_data = json.loads(line)
                    if pr_data.get('pr_id') == related_pr_id:
                        # 找到PR，收集信息
                        commit_files = pr_data.get('commit_files', [])

                        # 统计有函数文档的文件数量
                        files_with_functions = 0
                        for file_path in commit_files:
                            function_docs = find_function_docs_for_file(file_path, repo_name, repo_id, func_doc_dir)
                            if function_docs:
                                files_with_functions += 1

                        pr_info = {
                            'pr_id': related_pr_id,
                            'title': pr_data.get('title', ''),
                            'problem_statement': pr_data.get('problem_statement', ''),
                            'llm_analysis': pr_data.get('llm_analysis', ''),
                            'commit_files': commit_files,
                            'files_with_functions': files_with_functions,
                            'total_files': len(commit_files)
                        }

                        print(f"找到PR #{related_pr_id}: {pr_info['title']}")
                        return pr_info

            print(f"在PR历史数据中未找到PR #{related_pr_id}")
            return None

    except Exception as e:
        print(f"读取PR信息失败: {e}")
        return None


function_localization_prompt = '''请分析GitHub问题描述和所有提供的文件及其函数级文档，识别与问题最相关的文件和函数。

## GitHub 问题描述

{problem_statement}

## 所有待分析文件

{all_files_content}

{statistics}

## 分析步骤（请按照以下步骤思考）：

1. **问题理解**：问题描述的核心是什么？识别错误消息、异常行为和功能需求。

2. **关键概念提取**：提取问题描述中提到的重要技术概念、组件名称、功能、API或错误模式。

3. **文件和函数相关性分析**：对于所有三个部分的每个文件，分析其文档并确定：
   - 为解决该问题，该文件是否可能被修改？
   - 该文件中哪些具体函数与问题最相关？
   - 特别关注第一部分的可疑文件，因为它们是在前一步文件定位中识别出来的
   - 考虑第二部分的图检索相关文件，因为它们可能包含支持或依赖的函数
   - 特别关注第三部分的PR相关文件，因为它们包含来自高度相关历史PR的已验证解决方案

4. **跨文件依赖关系**：考虑文件之间的关系：
   - 可疑文件中的函数如何相互交互？
   - 图检索相关文件中是否有应该与可疑文件一起修改的函数？
   - PR修改的文件与当前可疑文件有什么关系？PR中的哪些模式可以应用？

5. **最终选择**：
   - 从所有三个部分中识别与问题相关的所有文件
   - 对于每个有函数文档的相关文件，识别应该修改的具体函数
   - 没有函数文档的文件仍然可以列为相关（函数列表为空）

## 输出要求

请按照以下JSON格式提供你的分析：

```json
{{
  "cot_reasoning": {{
    "step1_problem_understanding": "核心问题的简要总结",
    "step2_key_concepts": "从问题中提取的关键技术概念列表",
    "step3_relevance_analysis": "如何跨所有三个部分评估文件和函数相关性的说明",
    "step4_dependency_analysis": "文件和函数如何可能交互"
  }},
  "relevant_files": {{
    "path/to/suspicious/file1.js": ["functionName1", "functionName2"],
    "path/to/suspicious/file2.js": [],
    "path/to/graph/related/file3.js": ["ClassName", "methodName"],
    "path/to/pr/related/file4.js": ["fixedFunction"]
  }},
  "summary": "与问题最相关的文件和函数的一句话总结"
}}
```
## 重要提示：
* 只包含与问题真正相关的文件
* 如果文件相关但没有特定的函数文档，则用空列表 [] 包含它
* 如果文件有函数文档但没有一个函数是相关的，则完全不要包含该文件
* 在分析中考虑所有三个部分（可疑文件、图检索相关文件和PR相关文件）
* 如果没有文件相关，则为 relevant_files 返回空对象 {{}}
'''


def build_graph_results_dict(orig_name, suspicious_files, graph_root="repo_graph"):
    """
    从 repo_graph/<orig_name>.json 中，找出每个可疑文件通过 IMPORTS/CALLS/REFERENCES
    关系直接相连的其他文件节点，构建 expand_files_dict。
    """
    graph_path = os.path.join(graph_root, orig_name + ".json")
    if not os.path.exists(graph_path):
        return {}

    with open(graph_path, "r", encoding="utf-8") as f:
        graph_data = json.load(f)

    # 构建文件节点集合
    file_nodes = set()
    for node in graph_data.get("nodes", []):
        if node.get("data", {}).get("type") == "file":
            file_nodes.add(node["data"]["id"])

    # 构建邻接关系：文件 -> 相关文件（通过边中的 source/target 反推文件）
    # 节点 ID 格式：文件路径（文件节点）或 文件路径:符号名（函数/类节点）
    def file_of(node_id):
        return node_id.split(":")[0] if ":" in node_id else node_id

    expand_files_dict = {}
    expand_relations = {"IMPORTS", "CALLS", "REFERENCES"}

    for edge in graph_data.get("edges", []):
        relation = edge.get("data", {}).get("relation", "")
        if relation not in expand_relations:
            continue
        src = edge["data"]["source"]
        tgt = edge["data"]["target"]
        src_file = file_of(src)
        tgt_file = file_of(tgt)
        if src_file == tgt_file or tgt_file not in file_nodes:
            continue
        if src_file in suspicious_files:
            expand_files_dict.setdefault(src_file, set()).add(tgt_file)

    return {k: list(v) for k, v in expand_files_dict.items()}


def main():
    DEFECT_ROOT = "repo_defect"
    PROBLEM_DIR = "problem_statements"
    FILE_LOC_DIR = "localization_file"
    FUNC_DOC_ROOT = "repo_document_func"
    OUTPUT_DIR = "localization_func"
    SAVE_PROMPT = False
    SKIP_EXISTING = True
    GRAPH_FILE_THRESHOLD = 35

    total_repos_processed = 0
    total_files_analyzed = 0
    total_functions_found = 0
    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_tokens = 0

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    instances = sorted(
        [d for d in os.listdir(DEFECT_ROOT) if os.path.isdir(os.path.join(DEFECT_ROOT, d))],
        key=lambda x: (x.rsplit('_', 1)[0], int(x.rsplit('_', 1)[1]) if x.rsplit('_', 1)[-1].isdigit() else 0)
    )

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

        file_loc_file = os.path.join(FILE_LOC_DIR, instance_name + '.json')
        if not os.path.exists(file_loc_file):
            print(f"文件定位结果不存在，跳过: {file_loc_file}")
            continue

        output_file = os.path.join(OUTPUT_DIR, instance_name + '.json')

        if SKIP_EXISTING and os.path.exists(output_file):
            print(f"函数定位结果已存在，跳过: {output_file}")
            try:
                with open(output_file, 'r', encoding='utf-8') as f:
                    existing_result = json.load(f)
                if 'token_usage' in existing_result:
                    total_prompt_tokens += existing_result['token_usage'].get('prompt_tokens', 0)
                    total_completion_tokens += existing_result['token_usage'].get('completion_tokens', 0)
                    total_tokens += existing_result['token_usage'].get('total_tokens', 0)
            except Exception:
                pass
            continue

        with open(problem_file, 'r', encoding='utf-8') as f:
            problem_statement = f.read().strip()

        # 读取文件定位结果，提取可疑文件列表用于图检索扩展
        with open(file_loc_file, 'r', encoding='utf-8') as f:
            file_loc_data = json.load(f)
        suspicious_files = set()
        if 'analysis' in file_loc_data and 'relevant_files' in file_loc_data['analysis']:
            for item in file_loc_data['analysis']['relevant_files']:
                suspicious_files.add(item['file_path'])

        graph_results_dict = {}
        expand_files = build_graph_results_dict(orig_name, suspicious_files)
        if expand_files:
            graph_results_dict[(instance_name, "")] = expand_files
            print(f"图检索: 从 {len(suspicious_files)} 个可疑文件扩展出 {sum(len(v) for v in expand_files.values())} 个相关文件")

        old_doc_dir = os.path.join(FUNC_DOC_ROOT, orig_name)
        new_doc_dir = os.path.join(FUNC_DOC_ROOT, instance_name)

        print(f"\n处理: {instance_name}")

        result = process_repository_combined(
            repo_name=instance_name,
            repo_id="",
            file_loc_file=file_loc_file,
            graph_results_dict={},
            func_doc_dir=FUNC_DOC_ROOT,
            pr_judgement_dir="pr_judgement",
            pr_history_dir="repo_history",
            problem_statement=problem_statement,
            image_assets=[],
            function_localization_prompt=function_localization_prompt,
            graph_file_threshold=GRAPH_FILE_THRESHOLD,
            save_prompt=SAVE_PROMPT,
            old_doc_dir=old_doc_dir,
            new_doc_dir=new_doc_dir,
            orig_name=orig_name,
        )

        if result:
            with open(output_file, 'w', encoding='utf-8') as f:
                json.dump(result, f, indent=2, ensure_ascii=False)

            print(f"函数定位结果已保存到: {output_file}")
            total_repos_processed += 1
            total_files_analyzed += result['statistics']['total_files_analyzed']
            total_functions_found += sum(len(funcs) for funcs in result['relevant_files'].values())
            total_prompt_tokens += result['token_usage']['prompt_tokens']
            total_completion_tokens += result['token_usage']['completion_tokens']
            total_tokens += result['token_usage']['total_tokens']

            print(f"分析 {result['statistics']['total_files_analyzed']} 个文件，"
                  f"识别 {len(result['relevant_files'])} 个可疑文件，"
                  f"使用 {result['token_usage']['total_tokens']} tokens")

            time.sleep(5)
        else:
            print(f"处理失败，跳过: {instance_name}")

    print("\n" + "=" * 60)
    print("函数定位完成，统计信息:")
    print(f"处理实例数: {total_repos_processed}")
    print(f"定位可疑文件数: {total_files_analyzed}")
    print(f"定位可疑函数总数: {total_functions_found}")
    print(f"Total prompt tokens: {total_prompt_tokens}")
    print(f"Total completion tokens: {total_completion_tokens}")
    print(f"总计 token 数: {total_prompt_tokens + total_completion_tokens}")
    print("=" * 60)


if __name__ == "__main__":
    main()
