import os
import json
import shutil
import openai
from openai import OpenAI
import requests
from tqdm import tqdm
import time
from pathlib import Path
from DiffParser import DiffParser
import transformers

_MODULE_DIR = Path(__file__).resolve().parent
tokenizer = transformers.AutoTokenizer.from_pretrained(
    str(_MODULE_DIR / 'deepseek_v4_tokenizer'),
    trust_remote_code=True,
)


def deepseek_chat(prompt):
    url = os.environ.get(
        "DEEPSEEK_URL",
        "https://api.siliconflow.cn/v1/chat/completions",
    )

    payload = {
        "model": os.environ.get("DEEPSEEK_MODEL", "deepseek-ai/DeepSeek-V4-Flash"),
        "messages": [
            {"role": "system", "content": "你是一名专业的AI文档助手，负责为企业软件项目生成准确、简洁的中文技术文档。"},
            {"role": "user", "content": prompt}
        ],
        "stream": False,
        "max_tokens": 4096,
        "frequency_penalty": 0.1,  # 轻微惩罚重复，避免冗余表述
        "temperature": 0,  # 最确定性输出
        "response_format": {"type": "text"},
        "top_p": 0.95  # 限制采样范围，提高稳定性
    }
    headers = {
        "Authorization": f"Bearer {os.environ.get('DEEPSEEK_API_KEY', '')}",
        "Content-Type": "application/json"
    }

    try:
        response = requests.request("POST", url, json=payload, headers=headers)
        if response.status_code == 200:
            response_dict = json.loads(response.text)
            usage = response_dict['usage']
            prompt_tokens = usage['prompt_tokens']  # 提示文本消耗的 Token 数量
            completion_tokens = usage['completion_tokens']  # 生成文本消耗的 Token 数量
            total_tokens = usage['total_tokens']  # 总共消耗的 Token 数量
            return response_dict['choices'][0]['message']['content'], prompt_tokens, completion_tokens, total_tokens
        else:
            print("Response status code:", response.status_code)
            return int(response.status_code), 0, 0, 0
    except Exception as e:
        print("An unexpected error occurred:", e)
        return None, 0, 0, 0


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


def get_directory_structure(root_dir, target_file, indent=""):
    """
    递归打印目录结构，并为特定文件添加星号标记
    :param root_dir: 根目录路径
    :param target_file: 需要标记的目标文件名
    :param indent: 缩进字符串，用于显示层级关系
    """
    directory_structure = f"{indent}{os.path.basename(root_dir)}/\n"

    indent += "    "

    if not os.path.exists(root_dir):
        return directory_structure

    for item in os.listdir(root_dir):
        item_path = os.path.join(root_dir, item)
        if os.path.isdir(item_path):
            if is_test_related_path(item):
                continue
            directory_structure += get_directory_structure(item_path, target_file, indent)
        else:
            if is_test_related_path(item):
                continue
            if item.endswith(('.ets', '.ts')):
                if item == target_file:
                    directory_structure += f"{indent}*{item}\n"
                else:
                    directory_structure += f"{indent}{item}\n"
    return directory_structure


def load_file_imports_map(repo_name):
    """
    汇总某个repo下，每个文件所依赖（导入）的对象，用于生成文件级文档时提供依赖上下文。
    优先使用DependencyGraph.py产出的依赖图；若不存在，则回退到repo_doc_meta中每个函数/类记录的import信息。
    """
    file_imports_map = {}

    doc_meta = []
    meta_path = os.path.join('repo_doc_meta', repo_name + '.jsonl')
    if os.path.exists(meta_path):
        with open(meta_path, 'r', encoding='utf-8') as f:
            for line in f:
                doc_meta.append(json.loads(line))

    dependency_graph_path = os.path.join('dependency_graph', repo_name + '.json')
    import_data = None
    if os.path.exists(dependency_graph_path):
        with open(dependency_graph_path, 'r', encoding='utf-8') as f:
            import_data = json.load(f)

    for doc in doc_meta:
        file_path = doc['file_name'].replace('\\', '/')
        file_imports_map[file_path] = []
        if import_data:
            for link in import_data.get('links', []):
                if link.get('source') == doc['file_name']:
                    file_imports_map[file_path].append(link.get('target'))
        else:
            for node_meta in doc.get('node_meta', []):
                if node_meta.get('import'):
                    file_imports_map[file_path].extend(node_meta['import'])

    return file_imports_map


def build_file_level_prompt(repo_name, file_name, code_description, file_imports_map):
    """
    结合项目目录结构和文件依赖关系，构造用于生成文件级文档的prompt。
    """
    file_type = file_name.split('.')[-1]
    relative_file_path = file_name.replace('_', '/')
    target_directory = os.path.join('repo', repo_name)

    project_structure = get_directory_structure(target_directory, relative_file_path.split('/')[-1])

    full_file_path = os.path.join(target_directory, relative_file_path).replace('\\', '/')
    imports_list = file_imports_map.get(full_file_path, [])

    if imports_list:
        imports_text = ""
        for i, imp in enumerate(imports_list, 1):
            if isinstance(imp, str):
                imports_text += f"{i}. '{imp}'\n"
            else:
                imp_file = imp.get('file', 'unknown')
                imp_func_obj = imp.get('function', 'unknown')
                imp_func = imp_func_obj.get('name', 'unknown') if isinstance(imp_func_obj, dict) else imp_func_obj
                imports_text += f"{i}. 来自 '{imp_file}': {imp_func}\n"
    else:
        imports_text = "未发现明确的外部依赖。"

    return doc_generation_instruction.format(
        project_structure=project_structure,
        file_path=relative_file_path,
        file_type=file_type,
        imports_list=imports_text,
        code_description=code_description
    )


def _build_func_doc_meta(func_doc_path: str) -> dict:
    """从函数文档目录读取所有 txt，按文件名分组，提取代码描述段落。"""
    func_doc_meta = {}
    for func_doc in sorted(os.listdir(func_doc_path)):
        stem = func_doc[:-4] if func_doc.endswith('.txt') else func_doc
        # 以 .ets 或 .ts 扩展名作为文件名和函数名的分割点
        for ext in ('.ets', '.ts'):
            idx = stem.rfind(ext)
            if idx != -1:
                cur_file_name = stem[:idx + len(ext)]
                func_name = stem[idx + len(ext):].lstrip('_')
                break
        else:
            # 不含源码扩展名时回退到旧逻辑
            str_list = stem.split("_")
            cur_file_name = '_'.join(str_list[:-1]).rstrip('_')
            func_name = str_list[-1]
        file_name = cur_file_name

        with open(os.path.join(func_doc_path, func_doc), 'r', encoding='utf-8') as f:
            func_doc_text = ""
            flag = False
            for line in f.readlines():
                if line.startswith('**代码描述**:'):
                    flag = True
                if flag:
                    if line.startswith('**注意事项**:'):
                        break
                    func_doc_text += line.strip() + '\n'

        if file_name not in func_doc_meta:
            func_doc_meta[file_name] = [{'func_or_class_name': func_name, 'code_description': func_doc_text}]
        else:
            func_doc_meta[file_name].append({'func_or_class_name': func_name, 'code_description': func_doc_text})
    return func_doc_meta


def _generate_file_docs(func_doc_meta: dict, file_imports_map: dict,
                        to_directory: str, repo_name: str, filter_names: set = None):
    """遍历 func_doc_meta，对 filter_names 中的文件（None 表示全部）调用 LLM 生成文件级文档。"""
    for file_name in tqdm(func_doc_meta.keys()):
        if filter_names is not None and file_name not in filter_names:
            continue
        max_try = 5
        code_description = ""
        for idx, func in enumerate(func_doc_meta[file_name], 1):
            code_description += str(idx) + '. ' + func['code_description'] + '\n'
        prompt = build_file_level_prompt(repo_name, file_name, code_description, file_imports_map)
        output_file = os.path.join(to_directory, file_name + '.txt')
        if os.path.exists(output_file):
            continue
        try:
            token_list = tokenizer.encode(prompt)
            if len(token_list) > 128000:
                print(f"{output_file} is too \033[91mlong\033[0m to be generated")
                continue
        except Exception:
            continue
        while max_try > 0:
            generated_text, prompt_tokens, completion_tokens, total_tokens = deepseek_chat(prompt)
            if generated_text is not None:
                if isinstance(generated_text, int):
                    if generated_text == 400:
                        max_try = 0
                        print(file_name)
                        print('------------------------------------------------------')
                    else:
                        max_try -= 1
                        print(f"{output_file} \033[91mfails\033[0m to be generated")
                        print('Try again!')
                        time.sleep(600)
                else:
                    max_try = 0
                    with open(output_file, 'w', encoding='utf-8') as f:
                        f.write(generated_text)
                    print(f"{output_file} is \033[92msuccessfully\033[0m generated")
            else:
                max_try -= 1
                print(f"{output_file} \033[91mfails\033[0m to be generated")
                print('Try again!')
            time.sleep(5)



def generate_document(repo_name):
    func_doc_path = os.path.join('repo_document_func', repo_name)
    if not os.path.exists(func_doc_path):
        print(f"Warning: Function document path not found: {func_doc_path}")
        return

    func_doc_meta = _build_func_doc_meta(func_doc_path)
    save_directory = os.path.join('repo_document_file', repo_name)
    if not os.path.exists(save_directory):
        os.makedirs(save_directory)

    file_imports_map = load_file_imports_map(repo_name)
    print(f"Deepseek starts to generate the documentation of files for {repo_name}...")
    _generate_file_docs(func_doc_meta, file_imports_map, save_directory, repo_name)
    print('-' * 100)


def generate_document_2(old_repo_path, new_repo_path):
    """
    old_repo_path: 原始项目相对路径，如 repo/dialoghub
    new_repo_path: 注入缺陷后的项目相对路径，如 repo_defect/dialoghub_1
    """
    old_repo_name = old_repo_path.replace('\\', '/').split('/')[-1]
    new_repo_name = new_repo_path.replace('\\', '/').split('/')[-1]

    from_directory = os.path.join('repo_document_file', old_repo_name)
    to_directory = os.path.join('repo_document_file', new_repo_name)
    if not os.path.exists(to_directory):
        os.makedirs(to_directory)

    # 推导 code_structure JSON 路径并调用 DiffParser
    old_json_path = os.path.join('code_structure', old_repo_name + '.json')
    new_json_path = os.path.join('code_structure', new_repo_name + '.json')
    diff_parser = DiffParser()
    diff = diff_parser.diff_from_json_files(old_json_path, new_json_path)

    diff_file_list = diff['file']

    # 构建需要重新生成的文件名集合（文档文件名格式，下划线分隔的项目内相对路径）
    changed_doc_names = set()
    for diff_file in diff_file_list:
        if diff_file.startswith('-'):
            continue
        rel = diff_file.lstrip('+')
        if not is_test_related_path(rel):
            changed_doc_names.add(rel.replace('/', '_').replace('\\', '_'))

    print(f"Deepseek starts to generate the documentation of files for {new_repo_name}...")
    print(f"Number of changed files to regenerate: {len(changed_doc_names)}")

    func_doc_path = os.path.join('repo_document_func', new_repo_name)
    if not os.path.exists(func_doc_path):
        print(f"Warning: Function document path not found: {func_doc_path}")
        return

    func_doc_meta = _build_func_doc_meta(func_doc_path)
    file_imports_map = load_file_imports_map(new_repo_name)
    _generate_file_docs(func_doc_meta, file_imports_map, to_directory, new_repo_name, changed_doc_names)

    if os.path.exists(from_directory):
        for doc_file in os.listdir(from_directory):
            src = os.path.join(from_directory, doc_file)
            dst = os.path.join(to_directory, doc_file)
            if not os.path.exists(dst):
                shutil.copy(src, dst)

    print('-' * 100)


def move_element_to_first_new_list(lst, element):
    if element in lst:
        idx = lst.index(element)
        return [lst[idx]] + lst[:idx] + lst[idx + 1:]
    return lst.copy()


doc_generation_instruction = '''
你的任务是从多个角度分析一个代码文件在项目中的架构作用和整体功能。这份文档将用于企业项目的开发交付，帮助团队成员和后续维护者快速理解该文件在项目中的位置和作用。\n\n
**项目上下文**：
- 项目结构树：
{project_structure}

- 当前文件路径：{file_path}
- 文件类型：{file_type}

**文件依赖关系**：
- 该文件引用（导入）的对象：
{imports_list}

**内部组成**：
该文件中各函数、类的代码描述如下：
{code_description}

请基于以上信息，为该文件生成一份详细的架构说明文档，标准格式如下：\n\n
**文件概述**：用一句话说明该文件的核心目标，它解决了什么问题或提供了什么能力；再结合文件路径、依赖关系推断它在项目架构中所处的层次（如工具层、服务层、控制层、数据访问层等）以及与其他模块的关系；最后指出1-2个从代码描述中能看出的显著设计或实现特点（如"纯函数"、"使用工厂模式"、"无状态服务"等）。\n\n
**核心功能**：基于`code_description`，将该文件提供的主要功能进行分类归纳描述。请先说明"该文件主要提供以下关键功能："，随后用条目或简短段落分别说明。请把相关的函数/类归为一组，描述每一类**做什么**，而不是逐个说明每个函数**如何实现**。\n\n
**使用指引**：说明项目中的其他部分应在何时、何处引入并使用该文件，如依赖关系能看出典型调用者可加以说明；指出该文件依赖的关键外部库及其用途；简要描述该文件通常以何种方式被集成（如"在服务初始化时实例化"、"作为mixin使用"、"在API路由处理函数中调用"等）。\n\n
请注意：\n
- 生成内容的任何部分都不应包含Markdown的分级标题和分隔线语法。\n
- 请主要使用中文撰写。如有必要，分析和描述中可以保留一些英文词汇以增强文档的可读性，因为函数名、变量名等标识符不需要翻译成中文。\n
'''

if __name__ == '__main__':
    for repo_name in tqdm(os.listdir('repo')):
        repo_path = os.path.join('repo', repo_name)
        if not os.path.isdir(repo_path):
            continue

        print(f"Processing repo: {repo_name}")
        generate_document(repo_name)

    # defect_root = 'repo_defect'
    # instances = sorted(
    #     [d for d in os.listdir(defect_root) if os.path.isdir(os.path.join(defect_root, d))],
    #     key=lambda x: (x.rsplit('_', 1)[0], int(x.rsplit('_', 1)[1]) if x.rsplit('_', 1)[-1].isdigit() else 0)
    # )
    # for instance_name in tqdm(instances):
    #     name_parts = instance_name.rsplit('_', 1)
    #     if len(name_parts) != 2 or not name_parts[1].isdigit():
    #         print(f"跳过非标准命名: {instance_name}")
    #         continue
    #     orig_name = name_parts[0]
    #     old_path = os.path.join('repo', orig_name)
    #     new_path = os.path.join(defect_root, instance_name)
    #     if not os.path.isdir(old_path):
    #         print(f"原始项目不存在，跳过: {old_path}")
    #         continue
    #     print(f"\n处理: {old_path} -> {new_path}")
    #     generate_document_2(old_path, new_path)
