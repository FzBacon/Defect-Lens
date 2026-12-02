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


def is_test_related_path(rel_path):
    """
    判断相对路径是否属于HarmonyOS/ArkTS项目的测试代码。

    HarmonyOS工程（DevEco Studio默认模板）的测试代码约定：
    - 本地单元测试位于模块的 src/test/ 目录下（如 entry/src/test/ets/test/LocalUnit.test.ets）
    - 端到端/设备测试位于模块的 src/ohosTest/ 目录下（如 entry/src/ohosTest/ets/test/Ability.test.ets）
    - 测试文件名通常以 .test.ets / .test.ts（或 .spec.ets / .spec.ts）结尾

    仅按路径分段做精确匹配（而非子串匹配），避免像 Attestation、Latest、Contest 等
    含有“test”子串但并非测试代码的正常业务命名被误判。
    """
    normalized = rel_path.replace('\\', '/').strip('/')
    if not normalized:
        return False

    segments = normalized.split('/')
    test_dir_segments = {'test', 'ohostest', 'ohos_test'}
    if any(seg.lower() in test_dir_segments for seg in segments[:-1]):
        return True

    filename_lower = segments[-1].lower()
    test_filename_suffixes = ('.test.ets', '.test.ts', '.spec.ets', '.spec.ts')
    return filename_lower.endswith(test_filename_suffixes)


def get_referenced_prompt(save_directory, code_import):
    if len(code_import) == 0:
        return ""
    prompt = [
        """可以看到，这段代码调用了以下对象，它们的代码和文档如下："""
    ]
    for reference_item in code_import:
        document_file = save_directory + '/' + reference_item['file'][5:].replace('/', '_').replace('\\', '_') + '_' + reference_item['function'][
            'name'].strip() + '.txt'
        if os.path.exists(document_file):
            with open(document_file, 'r', encoding='utf-8') as f:
                document = f.read()
        else:
            document = '无'
        instance_prompt = (
                f"""对象: {reference_item['file']}\n文档: \n{document}\n原始代码：```\n{reference_item['function']['signature']}\n{reference_item['function']['content']}\n```"""
                + "=" * 10
        )
        prompt.append(instance_prompt)
    return "\n".join(prompt)


def generate_document(repo_name):
    target_directory = os.path.join('repo', repo_name)
    save_directory = os.path.join('repo_document_func', repo_name)
    log_path = os.path.join('log', repo_name, 'func_log.txt')
    logger = ""
    prompt_token_count = 0
    completion_token_count = 0
    if not os.path.exists(save_directory):
        os.makedirs(save_directory)
    if not os.path.exists(os.path.join('log', repo_name)):
        os.makedirs(os.path.join('log', repo_name))

    print(f"Deepseek starts to generate the documentation of classes or functions for {repo_name}...")

    meta_path = os.path.join('repo_doc_meta', repo_name + '.jsonl')
    if not os.path.exists(meta_path):
        print(f"Warning: Doc meta file not found: {meta_path}")
        return

    doc_meta = []
    with open(meta_path) as f:
        for line in f:
            doc_meta.append(json.loads(line))

    after_doc = []
    for doc in tqdm(doc_meta):
        file_path = doc['file_name']
        if not doc['node_meta']:
            continue
        for node_meta in doc['node_meta']:
            max_try = 5
            code_type = node_meta['type']
            parameters_or_attribute = "attributes" if code_type == "Class" else "parameters"
            code_name = node_meta['class_or_function']['name'].strip()
            code_signature = node_meta['class_or_function']['signature'].strip()
            code_content = node_meta['class_or_function']['content'].strip()
            code_import = node_meta['import']
            reference_letter = get_referenced_prompt(save_directory, code_import)
            if code_import:
                after_doc.append({'file_name': file_path, 'node_meta': {'type': code_type, 'class_or_function': {'signature': code_signature, 'content': code_content, 'name': code_name}, 'import': code_import}})
                continue
            prompt = doc_generation_instruction.format(file_path=file_path,
                                                       code_type_tell=code_type,
                                                       code_name=code_name,
                                                       code_content=code_signature + '\n\n' + code_content,
                                                       reference_letter=reference_letter,
                                                       combine_ref_situation="",
                                                       parameters_or_attribute=parameters_or_attribute,
                                                       has_relationship="")
            if os.path.exists(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt'):
                continue
            try:
                token_list = tokenizer.encode(prompt)
                if len(token_list) > 500000:
                    print(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt is too \033[91mlong\033[0m to be generated')
                    logger += save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt is too long to be generated\n'
                    logger += '\n' + '-' * 50 + '\n'
                    continue
            except:
                continue

            while max_try > 0:
                generated_text, prompt_tokens, completion_tokens, total_tokens = deepseek_chat(prompt)
                if generated_text is not None:
                    if isinstance(generated_text, int):
                        if generated_text == 400:
                            max_try = 0
                            print(file_path)
                            print(code_name)
                            print('------------------------------------------------------')
                            continue
                        else:
                            max_try -= 1
                            logger += save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt fails to be generated\n'
                            logger += '\n' + '-' * 50 + '\n'
                            print(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt \033[91mfails\033[0m to be generated')
                            print('Try again!')
                            time.sleep(600)
                    else:
                        max_try = 0
                        prompt_token_count += prompt_tokens
                        completion_token_count += completion_tokens
                        with open(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt', 'w', encoding='utf-8') as f:
                            f.write(generated_text)
                        logger += save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt is successfully generated\n'
                        logger += '-' * 50 + '\n'
                        print(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt is \033[92msuccessfully\033[0m generated')
                else:
                    max_try -= 1
                    logger += save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt fails to be generated\n'
                    logger += '\n' + '-' * 50 + '\n'
                    print(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt \033[91mfails\033[0m to be generated')
                    print('Try again!')
                time.sleep(5)

    print(f"Deepseek starts to generate the documentation of classes or functions (have imports) for {repo_name}...")
    if after_doc:
        first_loop = True
        while after_doc:
            for doc in tqdm(after_doc.copy()):
                max_try = 5
                import_list = doc['node_meta']['import']
                need_after = False
                for imp in import_list:
                    if not os.path.exists(save_directory + '/' + imp['file'][5:].replace('/', '_').replace('\\', '_') + '_' + imp['function']['name'].strip() + '.txt'):
                        print(save_directory + '/' + imp['file'][5:].replace('/', '_').replace('\\', '_') + '_' + imp['function']['name'].strip() + '.txt not exists')
                        need_after = True
                        break
                if need_after:
                    if first_loop:
                        continue
                    else:
                        need_after = False
                # 前置条件都满足
                if need_after is False:
                    file_path = doc['file_name']
                    if not doc['node_meta']:
                        after_doc.remove(doc)
                        continue
                    code_type = doc['node_meta']['type']
                    parameters_or_attribute = "attributes" if code_type == "Class" else "parameters"
                    code_name = doc['node_meta']['class_or_function']['name'].strip()
                    code_signature = doc['node_meta']['class_or_function']['signature'].strip()
                    code_content = doc['node_meta']['class_or_function']['content'].strip()
                    code_import = doc['node_meta']['import']
                    reference_letter = get_referenced_prompt(save_directory, code_import)
                    combine_ref_situation = "并结合它在项目中的调用情况，"
                    has_relationship = "并请从功能角度说明它与项目中被调用对象之间的关系。"
                    prompt = doc_generation_instruction.format(file_path=file_path,
                                                               code_type_tell=code_type,
                                                               code_name=code_name,
                                                               code_content=code_signature + '\n\n' + code_content,
                                                               reference_letter=reference_letter,
                                                               combine_ref_situation=combine_ref_situation,
                                                               parameters_or_attribute=parameters_or_attribute,
                                                               has_relationship=has_relationship)
                    if os.path.exists(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt'):
                        after_doc.remove(doc)
                        continue
                    try:
                        token_list = tokenizer.encode(prompt)
                        if len(token_list) > 500000:
                            print(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt is too \033[91mlong\033[0m to be generated')
                            logger += save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt is too long to be generated\n'
                            logger += '\n' + '-' * 50 + '\n'
                            after_doc.remove(doc)
                            continue
                    except Exception as e:
                        print(e)
                        after_doc.remove(doc)
                        continue
                    while max_try > 0:
                        # generated_text, prompt_tokens, completion_tokens, total_tokens = openai_chat(prompt)
                        generated_text, prompt_tokens, completion_tokens, total_tokens = deepseek_chat(prompt)
                        if generated_text is not None:
                            if isinstance(generated_text, int):
                                if generated_text == 400:
                                    max_try = 0
                                    print(file_path)
                                    print(code_name)
                                    print('------------------------------------------------------')
                                    after_doc.remove(doc)
                                    continue
                                else:
                                    max_try -= 1
                                    logger += save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt fails to be generated\n'
                                    logger += '\n' + '-' * 50 + '\n'
                                    print(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt \033[91mfails\033[0m to be generated')
                                    print('Try again!')
                                    time.sleep(600)
                            else:
                                max_try = 0
                                prompt_token_count += prompt_tokens
                                completion_token_count += completion_tokens
                                with open(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt', 'w', encoding='utf-8') as f:
                                    f.write(generated_text)
                                logger += save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt is successfully generated\n'
                                logger += '-' * 50 + '\n'
                                print(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt is \033[92msuccessfully\033[0m generated')
                        else:
                            max_try -= 1
                            logger += save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt fails to be generated\n'
                            logger += '\n' + '-' * 50 + '\n'
                            print(save_directory + '/' + file_path[5:].replace('/', '_').replace('\\', '_') + '_' + code_name + '.txt \033[91mfails\033[0m to be generated')
                            print('Try again!')
                        time.sleep(5)

                    after_doc.remove(doc)
            print("First loop is over.")
            first_loop = False
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(logger)
    print("Total number of prompt tokens is " + str(prompt_token_count))
    print("Total number of completion tokens is " + str(completion_token_count))
    print('-' * 100)


def generate_document_2(old_repo_path, new_repo_path):
    """
    old_repo_path: 原始项目相对路径，如 repo/dialoghub
    new_repo_path: 注入缺陷后的项目相对路径，如 repo_defect/dialoghub_1
    """
    old_repo_name = old_repo_path.replace('\\', '/').split('/')[-1]
    new_repo_name = new_repo_path.replace('\\', '/').split('/')[-1]

    target_directory = new_repo_path.replace('\\', '/')
    to_directory = os.path.join('repo_document_func', new_repo_name)
    log_path = os.path.join('log', new_repo_name, 'func_log.txt')
    logger = ""
    prompt_token_count = 0
    completion_token_count = 0
    if not os.path.exists(to_directory):
        os.makedirs(to_directory)
    if not os.path.exists(os.path.join('log', new_repo_name)):
        os.makedirs(os.path.join('log', new_repo_name))

    # 推导 code_structure JSON 路径并调用 DiffParser
    old_json_path = os.path.join('code_structure', old_repo_name + '.json')
    new_json_path = os.path.join('code_structure', new_repo_name + '.json')
    diff_parser = DiffParser()
    diff = diff_parser.diff_from_json_files(old_json_path, new_json_path)

    diff_file_list = diff['file']

    # 构建需要重新生成的文件集合（仅新增/修改的文件，不复制未变化文档）
    new_files = set()
    for diff_file in diff_file_list:
        if diff_file.startswith('-'):
            continue
        rel = diff_file.lstrip('+')
        if not is_test_related_path(rel):
            new_files.add(target_directory + '/' + rel)

    print(f"Deepseek starts to generate the documentation of classes or functions for {new_repo_name}...")
    print(f"Number of changed files to regenerate: {len(new_files)}")
    doc_meta = []
    meta_path = os.path.join('repo_doc_meta', new_repo_name + '.jsonl')
    with open(meta_path) as f:
        for line in f:
            doc_meta.append(json.loads(line))
    # file_name 格式如 "repo_defect\dialoghub_1\hadss_dialog\..."，去掉前两段得到项目内相对路径
    # 用于生成文档文件名，与旧版 file_path[5:] 等价但适配任意前缀
    def _doc_stem(fp: str) -> str:
        parts = fp.replace('\\', '/').split('/')
        clean = [p for p in parts if p and ':' not in p]
        return '_'.join(clean[2:]) if len(clean) > 2 else '_'.join(clean)

    after_doc = []
    for doc in tqdm(doc_meta):
        file_path = doc['file_name'].replace('\\', '/')
        if file_path not in new_files:
            continue
        if not doc['node_meta']:
            continue

        for node_meta in doc['node_meta']:
            max_try = 5
            code_type = node_meta['type']
            parameters_or_attribute = "attributes" if code_type == "Class" else "parameters"
            code_name = node_meta['class_or_function']['name'].strip()
            code_signature = node_meta['class_or_function']['signature'].strip()
            code_content = node_meta['class_or_function']['content'].strip()
            code_import = node_meta['import']
            reference_letter = get_referenced_prompt(to_directory, code_import)
            if code_import:
                after_doc.append({'file_name': file_path, 'node_meta': {'type': code_type, 'class_or_function': {'signature': code_signature, 'content': code_content, 'name': code_name}, 'import': code_import}})
                continue
            prompt = doc_generation_instruction.format(file_path=file_path,
                                                       code_type_tell=code_type,
                                                       code_name=code_name,
                                                       code_content=code_signature + '\n\n' + code_content,
                                                       reference_letter=reference_letter,
                                                       combine_ref_situation="",
                                                       parameters_or_attribute=parameters_or_attribute,
                                                       has_relationship="")
            doc_file = to_directory + '/' + _doc_stem(file_path) + '_' + code_name + '.txt'
            if os.path.exists(doc_file):
                continue
            try:
                token_list = tokenizer.encode(prompt)
                if len(token_list) > 500000:
                    print(doc_file + ' is too \033[91mlong\033[0m to be generated')
                    logger += doc_file + ' is too long to be generated\n'
                    logger += '\n' + '-' * 50 + '\n'
                    continue
            except:
                continue
            while max_try > 0:
                generated_text, prompt_tokens, completion_tokens, total_tokens = deepseek_chat(prompt)
                if generated_text is not None:
                    if isinstance(generated_text, int):
                        if generated_text == 400:
                            max_try = 0
                            print(file_path)
                            print(code_name)
                            print('------------------------------------------------------')
                            continue
                        else:
                            max_try -= 1
                            logger += doc_file + ' fails to be generated\n'
                            logger += '\n' + '-' * 50 + '\n'
                            print(doc_file + ' \033[91mfails\033[0m to be generated')
                            print('Try again!')
                            time.sleep(600)
                    else:
                        max_try = 0
                        prompt_token_count += prompt_tokens
                        completion_token_count += completion_tokens
                        with open(doc_file, 'w', encoding='utf-8') as f:
                            f.write(generated_text)
                        logger += doc_file + ' is successfully generated\n'
                        logger += '-' * 50 + '\n'
                        print(doc_file + ' is \033[92msuccessfully\033[0m generated')
                else:
                    max_try -= 1
                    logger += doc_file + ' fails to be generated\n'
                    logger += '\n' + '-' * 50 + '\n'
                    print(doc_file + ' \033[91mfails\033[0m to be generated')
                    print('Try again!')
                time.sleep(5)

    print(f"Deepseek starts to generate the documentation of classes or functions (have imports) for {new_repo_name}...")
    if after_doc:
        first_loop = True
        while after_doc:
            for doc in tqdm(after_doc.copy()):
                max_try = 5
                import_list = doc['node_meta']['import']
                need_after = False
                for imp in import_list:
                    imp_doc_file = to_directory + '/' + _doc_stem(imp['file']) + '_' + imp['function']['name'].strip() + '.txt'
                    if not os.path.exists(imp_doc_file):
                        print(imp_doc_file + ' not exists')
                        need_after = True
                        break
                if need_after:
                    if first_loop:
                        continue
                    else:
                        need_after = False
                if need_after is False:
                    file_path = doc['file_name'].replace('\\', '/')
                    if not doc['node_meta']:
                        after_doc.remove(doc)
                        continue
                    code_type = doc['node_meta']['type']
                    parameters_or_attribute = "attributes" if code_type == "Class" else "parameters"
                    code_name = doc['node_meta']['class_or_function']['name'].strip()
                    code_signature = doc['node_meta']['class_or_function']['signature'].strip()
                    code_content = doc['node_meta']['class_or_function']['content'].strip()
                    code_import = doc['node_meta']['import']
                    reference_letter = get_referenced_prompt(to_directory, code_import)
                    combine_ref_situation = "并结合它在项目中的调用情况，"
                    has_relationship = "并请从功能角度说明它与项目中被调用对象之间的关系。"
                    prompt = doc_generation_instruction.format(file_path=file_path,
                                                               code_type_tell=code_type,
                                                               code_name=code_name,
                                                               code_content=code_signature + '\n\n' + code_content,
                                                               reference_letter=reference_letter,
                                                               combine_ref_situation=combine_ref_situation,
                                                               parameters_or_attribute=parameters_or_attribute,
                                                               has_relationship=has_relationship)
                    doc_file = to_directory + '/' + _doc_stem(file_path) + '_' + code_name + '.txt'
                    if os.path.exists(doc_file):
                        after_doc.remove(doc)
                        continue
                    try:
                        token_list = tokenizer.encode(prompt)
                        if len(token_list) > 500000:
                            print(doc_file + ' is too \033[91mlong\033[0m to be generated')
                            logger += doc_file + ' is too long to be generated\n'
                            logger += '\n' + '-' * 50 + '\n'
                            after_doc.remove(doc)
                            continue
                    except Exception as e:
                        print(e)
                        after_doc.remove(doc)
                        continue
                    while max_try > 0:
                        generated_text, prompt_tokens, completion_tokens, total_tokens = deepseek_chat(prompt)
                        if generated_text is not None:
                            if isinstance(generated_text, int):
                                if generated_text == 400:
                                    max_try = 0
                                    print(file_path)
                                    print(code_name)
                                    print('------------------------------------------------------')
                                    after_doc.remove(doc)
                                    continue
                                else:
                                    max_try -= 1
                                    logger += doc_file + ' fails to be generated\n'
                                    logger += '\n' + '-' * 50 + '\n'
                                    print(doc_file + ' \033[91mfails\033[0m to be generated')
                                    print('Try again!')
                                    time.sleep(600)
                            else:
                                max_try = 0
                                prompt_token_count += prompt_tokens
                                completion_token_count += completion_tokens
                                with open(doc_file, 'w', encoding='utf-8') as f:
                                    f.write(generated_text)
                                logger += doc_file + ' is successfully generated\n'
                                logger += '-' * 50 + '\n'
                                print(doc_file + ' is \033[92msuccessfully\033[0m generated')
                        else:
                            max_try -= 1
                            logger += doc_file + ' fails to be generated\n'
                            logger += '\n' + '-' * 50 + '\n'
                            print(doc_file + ' \033[91mfails\033[0m to be generated')
                            print('Try again!')
                        time.sleep(5)

                    after_doc.remove(doc)
            print("First loop is over.")
            first_loop = False
    from_directory = os.path.join('repo_document_func', old_repo_name)
    if os.path.exists(from_directory):
        for doc_file in os.listdir(from_directory):
            src = os.path.join(from_directory, doc_file)
            dst = os.path.join(to_directory, doc_file)
            if not os.path.exists(dst):
                shutil.copy(src, dst)

    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(logger)
    print("Total number of prompt tokens is " + str(prompt_token_count))
    print("Total number of completion tokens is " + str(completion_token_count))
    print('-' * 100)


def move_element_to_first_new_list(lst, element):
    if element in lst:
        idx = lst.index(element)
        return [lst[idx]] + lst[:idx] + lst[idx + 1:]
    return lst.copy()


doc_generation_instruction = '''
你的任务是根据给定的代码对象生成技术文档。这份文档将用于企业项目的开发交付，帮助团队成员和后续维护者理解这段代码的作用和具体用法。
现在需要为一个{code_type_tell}生成文档，它的名称是"{code_name}"。\n\n
代码内容如下：\n
{code_content}\n\n
{reference_letter}\n\n
请基于目标对象本身的代码{combine_ref_situation}，生成一份详细的说明文档。\n\n
请先用加粗的一句话说明这个{code_type_tell}的功能，然后再展开详细分析（包含所有细节），作为这部分代码的文档内容。\n\n
标准格式如下：\n\n
**{code_name}**: {code_name}的功能是XXX。（只需要代码名称和一句话的功能描述）\n
**{parameters_or_attribute}**: 该{code_type_tell}的{parameters_or_attribute}。\n
· parameter1: XXX\n
· parameter2: XXX\n
· ...\n
**代码描述**: 该{code_type_tell}的描述。\n
（详细且准确的代码分析与描述...{has_relationship}）\n
**注意事项**: 使用该代码时需要注意的事项\n\n
请注意：\n
- 生成内容的任何部分都不应包含Markdown的分级标题和分隔线语法。\n
- 请主要使用中文撰写。如有必要，分析和描述中可以保留一些英文词汇以增强文档的可读性，因为函数名、变量名等标识符不需要翻译成中文。\n
'''

documentation_guideline = '''
请记住，你的读者是文档阅读者，因此要用确定的语气生成准确的内容，不要让他们察觉到你是根据代码片段和文档生成的。
避免任何猜测和不准确的描述！现在，请用专业的方式为目标对象提供中文文档。
'''

if __name__ == '__main__':
    # for repo_name in tqdm(os.listdir('repo')):
    #     repo_path = os.path.join('repo', repo_name)
    #     if not os.path.isdir(repo_path):
    #         continue
    #
    #     print(f"Processing repo: {repo_name}")
    #     generate_document(repo_name)

    defect_root = 'repo_defect'
    instances = sorted(
        [d for d in os.listdir(defect_root) if os.path.isdir(os.path.join(defect_root, d))],
        key=lambda x: (x.rsplit('_', 1)[0], int(x.rsplit('_', 1)[1]) if x.rsplit('_', 1)[-1].isdigit() else 0)
    )
    for instance_name in tqdm(instances):
        name_parts = instance_name.rsplit('_', 1)
        if len(name_parts) != 2 or not name_parts[1].isdigit():
            print(f"跳过非标准命名: {instance_name}")
            continue
        orig_name = name_parts[0]
        old_path = os.path.join('repo', orig_name)
        new_path = os.path.join(defect_root, instance_name)
        if not os.path.isdir(old_path):
            print(f"原始项目不存在，跳过: {old_path}")
            continue
        print(f"\n处理: {old_path} -> {new_path}")
        generate_document_2(old_path, new_path)
