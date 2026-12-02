import os
import json
from typing import Dict, List, Set


def build_document_file_dict(repo_base: str = "repo",
                             doc_base: str = "repo_document_file",
                             output_dir: str = "document_file_dict") -> None:
    """
    构建文档-文件映射字典（文档名 -> 文件路径）

    Args:
        repo_base: 项目仓库基础目录
        doc_base: 文档文件基础目录
        output_dir: 输出字典目录
    """
    # 确保输出目录存在
    os.makedirs(output_dir, exist_ok=True)

    # 支持的源代码文件扩展名（ArkTS源文件为.ets，声明文件可能为.ts）
    code_extensions = {'.ets'}

    print("开始构建文档-文件映射字典...")
    print("文档名 -> 文件路径")
    print("遍历所有项目中的每一个代码文件...")

    total_files_count = 0
    total_mapped_count = 0
    total_projects_count = 0

    # 使用你提供的遍历结构
    for repo in os.listdir(repo_base):
        repo_path = os.path.join(repo_base, repo)
        if not os.path.isdir(repo_path):
            continue

        for repo_sub in os.listdir(repo_path):
            repo_sub_path = os.path.join(repo_path, repo_sub)
            if not os.path.isdir(repo_sub_path):
                continue

            for repo_id in os.listdir(repo_sub_path):
                repo_id_path = os.path.join(repo_sub_path, repo_id)
                if not os.path.isdir(repo_id_path):
                    continue

                total_projects_count += 1
                print(f"\n[{total_projects_count}] 处理项目: {repo}/{repo_sub}/{repo_id}")

                # 构建映射字典（文档名 -> 文件路径）
                mapping = {}

                # 对应的文档目录
                doc_dir = os.path.join(doc_base, repo, repo_sub, repo_id)

                # 获取文档目录中的所有文档文件
                doc_files = set()
                if os.path.exists(doc_dir):
                    for doc_file in os.listdir(doc_dir):
                        if doc_file.endswith('.txt'):
                            doc_files.add(doc_file)

                # 收集项目中的所有代码文件
                project_files = _find_all_code_files(repo_id_path, code_extensions)

                if not project_files:
                    print(f"  项目中没有找到代码文件")
                    _save_mapping(mapping, repo, repo_sub, repo_id, output_dir)
                    continue

                print(f"  找到 {len(project_files)} 个代码文件")
                print(f"  找到 {len(doc_files)} 个文档文件")

                project_file_count = 0
                project_mapped_count = 0

                # 遍历项目中的每一个代码文件
                for file_path in project_files:
                    project_file_count += 1
                    total_files_count += 1

                    # 获取相对于项目根的路径
                    rel_path = os.path.relpath(file_path, repo_id_path)
                    rel_path = rel_path.replace('\\', '/')  # 统一使用斜杠

                    # 将相对路径转换为文档文件名格式
                    doc_filename = f"{repo}_{repo_sub}_{repo_id}_{rel_path.replace('/', '_')}.txt"
                    # doc_filename = f"lite_{repo}_{repo_sub}_{repo_id}_{rel_path.replace('/', '_')}.txt"

                    # 检查文档文件是否存在
                    if doc_filename in doc_files:
                        # 关键修改：文档名 -> 文件路径
                        mapping[doc_filename] = rel_path
                        project_mapped_count += 1
                        total_mapped_count += 1

                # 保存映射
                _save_mapping(mapping, repo, repo_sub, repo_id, output_dir)
                print(f"  统计: {len(project_files)} 个代码文件，{project_mapped_count} 个有文档映射")
                if project_mapped_count > 0:
                    print(f"  映射关系: {project_mapped_count} 个文档 -> 文件映射")

    print("\n" + "=" * 80)
    print("映射构建完成！")
    print("=" * 80)
    print(f"总项目数: {total_projects_count}")
    print(f"总代码文件数: {total_files_count}")
    print(f"有文档映射的文件数: {total_mapped_count}")
    print(f"无文档映射的文件数: {total_files_count - total_mapped_count}")
    if total_files_count > 0:
        print(f"文档覆盖率: {total_mapped_count / total_files_count * 100:.1f}%")
    print(f"字典文件保存在: {output_dir}/")
    print("=" * 80)


def _find_all_code_files(root_path: str, extensions: Set[str]) -> List[str]:
    """
    查找指定扩展名的所有代码文件

    Args:
        root_path: 根目录
        extensions: 文件扩展名集合

    Returns:
        代码文件路径列表
    """
    code_files = []

    for root, dirs, files in os.walk(root_path):
        # 遍历每一个文件
        for file in files:
            file_lower = file.lower()
            if any(file_lower.endswith(ext) for ext in extensions):
                full_path = os.path.join(root, file)
                code_files.append(full_path)

    return code_files


def _save_mapping(mapping: Dict, repo: str, repo_sub: str, repo_id: str, output_dir: str) -> None:
    """保存映射字典到JSON文件"""
    filename = f"{repo}_{repo_sub}_{repo_id}.json"
    output_path = os.path.join(output_dir, filename)

    # 按键（文档名）排序，方便查看
    sorted_mapping = {k: mapping[k] for k in sorted(mapping.keys())}

    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(sorted_mapping, f, indent=2, ensure_ascii=False)

    print(f"  映射已保存: {output_path}")


def find_file_by_document(doc_filename: str, dict_file: str) -> str:
    """
    根据文档文件名查找对应的文件路径

    Args:
        doc_filename: 文档文件名（如：alibaba-fusion_next_94_docs_badge_theme_index.jsx.txt）
        dict_file: 字典文件路径

    Returns:
        文件路径，如果没有则返回空字符串
    """
    if not os.path.exists(dict_file):
        return ""

    with open(dict_file, 'r', encoding='utf-8') as f:
        mapping = json.load(f)

    return mapping.get(doc_filename, "")


def list_all_documents(dict_file: str, max_display: int = 20) -> None:
    """
    列出所有文档及其对应的文件

    Args:
        dict_file: 字典文件路径
        max_display: 最大显示数量
    """
    if not os.path.exists(dict_file):
        print(f"文件不存在: {dict_file}")
        return

    with open(dict_file, 'r', encoding='utf-8') as f:
        mapping = json.load(f)

    print(f"\n项目: {os.path.basename(dict_file)}")
    print(f"总文档数: {len(mapping)}")

    if mapping:
        print(f"\n前 {min(len(mapping), max_display)} 个文档映射:")
        for i, (doc_filename, file_path) in enumerate(list(mapping.items())[:max_display]):
            print(f"\n  {i + 1}. 文档: {doc_filename}")
            print(f"     文件: {file_path}")

        if len(mapping) > max_display:
            print(f"\n  ... 还有 {len(mapping) - max_display} 个文档未显示")
    else:
        print("没有文档映射")


def extract_project_info_from_docname(doc_filename: str) -> Dict:
    """
    从文档文件名中提取项目信息

    Args:
        doc_filename: 文档文件名

    Returns:
        包含项目信息的字典
    """
    if not doc_filename.endswith('.txt'):
        return {}

    # 移除.txt后缀
    base_name = doc_filename[:-4]

    # 分割下划线
    parts = base_name.split('_')

    if len(parts) < 4:  # 至少需要 repo_repo_sub_repo_id_... 格式
        return {}

    # 前三个部分是项目标识
    repo = parts[0]
    repo_sub = parts[1]
    repo_id = parts[2]

    # 剩余部分是文件路径（下划线格式）
    file_path_parts = parts[3:]

    # 将下划线转换回路径格式
    file_path = '/'.join(file_path_parts)

    return {
        'repo': repo,
        'repo_sub': repo_sub,
        'repo_id': repo_id,
        'file_path': file_path,
        'doc_filename': doc_filename
    }


def batch_find_files(doc_filenames: List[str], dict_dir: str = "document_file_dict") -> Dict[str, str]:
    """
    批量查找文件路径

    Args:
        doc_filenames: 文档文件名列表
        dict_dir: 字典目录

    Returns:
        文档名到文件路径的映射
    """
    results = {}

    # 先按项目分组
    doc_by_project = {}
    for doc_filename in doc_filenames:
        info = extract_project_info_from_docname(doc_filename)
        if info:
            project_key = f"{info['repo']}_{info['repo_sub']}_{info['repo_id']}"
            if project_key not in doc_by_project:
                doc_by_project[project_key] = []
            doc_by_project[project_key].append(doc_filename)

    # 分别查找每个项目
    for project_key, project_docs in doc_by_project.items():
        dict_file = os.path.join(dict_dir, f"{project_key}.json")

        if not os.path.exists(dict_file):
            continue

        with open(dict_file, 'r', encoding='utf-8') as f:
            mapping = json.load(f)

        for doc_filename in project_docs:
            if doc_filename in mapping:
                results[doc_filename] = mapping[doc_filename]

    return results


def main():
    """主函数"""
    print("=" * 80)
    print("文档-文件映射字典构建工具")
    print("映射方向：文档名 -> 文件路径")
    print("=" * 80)

    # 配置参数
    repo_base = "repo"
    doc_base = "repo_document_file"
    output_dir = "document_file_dict"

    print(f"项目目录: {repo_base}")
    print(f"文档目录: {doc_base}")
    print(f"输出目录: {output_dir}")
    print("=" * 80)

    # 构建映射字典
    build_document_file_dict(repo_base, doc_base, output_dir)


def test_batch_lookup():
    """测试批量查找功能"""
    print("\n" + "=" * 80)
    print("测试批量查找功能")
    print("=" * 80)

    # 假设有一些文档文件名
    test_docs = [
        "OpenHarmony_applications_app_94_entry_src_main_ets_pages_Index.ets.txt",
        "OpenHarmony_applications_app_94_entry_src_main_ets_common_utils_Logger.ets.txt",
        "OpenHarmony_applications_app_123_entry_src_main_ets_model_UserModel.ets.txt"
    ]

    results = batch_find_files(test_docs)

    print(f"查询 {len(test_docs)} 个文档:")
    for doc in test_docs:
        if doc in results:
            print(f"\n✓ {doc}")
            print(f"  文件: {results[doc]}")
        else:
            print(f"\n✗ {doc}")
            print(f"  未找到映射")


if __name__ == "__main__":
    main()
    # test_batch_lookup()  # 可以取消注释测试批量查找