import os
import json


class DiffParser:
    def diff_from_json(self, original_json: dict, defect_json: dict) -> dict:
        """
        比较两个 CodeParser 生成的 code_structure JSON，返回差异。

        输入的 JSON key 是带项目根前缀的绝对/相对路径，比较前先规范化为
        项目内相对路径（去掉根目录前缀），以便跨 repo/repo_defect 目录匹配。

        返回格式：
            {
                "file": [
                    "+rel/path.ets",   # 新增文件
                    "-rel/path.ets",   # 删除文件
                    "rel/path.ets",    # 内容有变化
                ],
                "function": [
                    "+rel/path.ets::BlockName",   # 新增 block
                    "-rel/path.ets::BlockName",   # 删除 block
                    "rel/path.ets::BlockName",    # block 内容有变化
                ]
            }
        """
        result = {"file": [], "function": []}

        orig_map = self._normalize_keys(original_json)
        defect_map = self._normalize_keys(defect_json)

        orig_keys = set(orig_map)
        defect_keys = set(defect_map)

        for rel in sorted(defect_keys - orig_keys):
            result["file"].append("+" + rel)
            for name in self._block_names(defect_map[rel]):
                result["function"].append(f"+{rel}::{name}")

        for rel in sorted(orig_keys - defect_keys):
            result["file"].append("-" + rel)
            for name in self._block_names(orig_map[rel]):
                result["function"].append(f"-{rel}::{name}")

        for rel in sorted(orig_keys & defect_keys):
            orig_blocks = orig_map[rel]
            defect_blocks = defect_map[rel]

            orig_by_name = self._blocks_by_name(orig_blocks)
            defect_by_name = self._blocks_by_name(defect_blocks)

            orig_names = set(orig_by_name)
            defect_names = set(defect_by_name)

            added = defect_names - orig_names
            removed = orig_names - defect_names
            common = orig_names & defect_names

            changed_blocks = [n for n in common if orig_by_name[n] != defect_by_name[n]]

            if added or removed or changed_blocks:
                result["file"].append(rel)
                for n in sorted(added):
                    result["function"].append(f"+{rel}::{n}")
                for n in sorted(removed):
                    result["function"].append(f"-{rel}::{n}")
                for n in sorted(changed_blocks):
                    result["function"].append(f"{rel}::{n}")

        return result

    def diff_from_json_files(self, original_json_path: str, defect_json_path: str) -> dict:
        with open(original_json_path, "r", encoding="utf-8") as f:
            original_json = json.load(f)
        with open(defect_json_path, "r", encoding="utf-8") as f:
            defect_json = json.load(f)
        return self.diff_from_json(original_json, defect_json)

    def _normalize_keys(self, json_data: dict) -> dict:
        """
        将 JSON 的 key（带根目录前缀的路径）规范化为项目内相对路径。
        例如 "repo\\dialoghub\\foo\\bar.ets" -> "foo/bar.ets"
             "repo_defect\\dialoghub_1\\foo\\bar.ets" -> "foo/bar.ets"
        策略：统一转正斜杠后，跳过前两个路径段（根目录 + 项目名）。
        """
        normalized = {}
        for key, value in json_data.items():
            rel = self._strip_root(key)
            normalized[rel] = value
        return normalized

    def _strip_root(self, path: str) -> str:
        parts = path.replace("\\", "/").split("/")
        # 跳过驱动器前缀（如 "E:"）以及 repo/repo_defect 和项目名两段
        clean = [p for p in parts if p and p != "." and ":" not in p]
        # clean[0] = repo 或 repo_defect, clean[1] = 项目名, clean[2:] = 真正的相对路径
        if len(clean) > 2:
            return "/".join(clean[2:])
        return "/".join(clean)

    def _block_names(self, blocks: dict) -> list:
        return [b.get("name", key) for key, b in blocks.items() if isinstance(b, dict)]

    def _blocks_by_name(self, blocks: dict) -> dict:
        result = {}
        for key, b in blocks.items():
            if not isinstance(b, dict):
                continue
            name = b.get("name", key)
            # 同名 block 取 content 作为比较依据
            result[name] = b.get("content", "")
        return result
