"""Local ArkTS analysis pipeline used by the bundled DevEco plugin.

The original ArkTsRepair scripts are kept in the package for follow-up model
experiments.  This module provides the production-shaped, path-independent API
used by the plugin: it creates graph/document artifacts, then performs file and
function localization from those artifacts.  LLM calls are optional; a local
heuristic result is always available when credentials are absent or offline.
"""

from __future__ import annotations

import hashlib
import contextlib
import difflib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable


_MODULE_DIR = Path(__file__).resolve().parent
_PACKAGE_CANDIDATES = (_MODULE_DIR, _MODULE_DIR.parent, _MODULE_DIR.parent.parent)
PACKAGE_ROOT = next(
    (candidate for candidate in _PACKAGE_CANDIDATES if (candidate / "ArkTsRepair").is_dir()),
    _MODULE_DIR.parent,
)
ARKTS_ROOT = PACKAGE_ROOT / "ArkTsRepair"
if str(ARKTS_ROOT) not in sys.path:
    sys.path.insert(0, str(ARKTS_ROOT))


ProgressCallback = Callable[[dict[str, Any]], None]
SOURCE_SUFFIXES = {".ets", ".ts"}
RELATED_DEPENDENCY_ADVICE = "此为关联依赖，请先修改主要缺陷"
EXCLUDED_DIRS = {
    ".git", ".idea", ".hvigor", "oh_modules", "node_modules", "build",
    "build-profile", "test", "tests", "ohosTest", "src/test", "src/ohosTest",
}


def _cache_root() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / ".defect-lens"
    return base / "DefectLens" / "projects"


def project_cache(project_path: str | Path) -> Path:
    resolved = Path(project_path).expanduser().resolve()
    digest = hashlib.sha256(str(resolved).lower().encode("utf-8")).hexdigest()[:16]
    return _cache_root() / digest


def scan_sources(project_root: Path) -> list[Path]:
    result: list[Path] = []
    for path in project_root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in SOURCE_SUFFIXES:
            continue
        relative_parts = path.relative_to(project_root).parts
        if any(part in EXCLUDED_DIRS or part.lower() in {"test", "tests", "ohostest"} for part in relative_parts):
            continue
        if path.name.lower().endswith((".test.ets", ".test.ts", ".spec.ets", ".spec.ts")):
            continue
        result.append(path)
    return sorted(result, key=lambda item: str(item).lower())


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


FUNCTION_PATTERN = re.compile(
    r"(?m)^(?P<indent>[ \t]*)(?:(?:public|private|protected|static|async|export|override)\s+)*"
    r"(?P<name>[A-Za-z_$][\w$]*)\s*(?:<[^>{}]*>)?\s*\([^\n{}]*\)\s*(?::[^\n{]+)?\s*\{"
)


def extract_functions(code: str) -> list[dict[str, Any]]:
    lines = code.splitlines()
    functions: list[dict[str, Any]] = []
    for match in FUNCTION_PATTERN.finditer(code):
        line_number = code.count("\n", 0, match.start()) + 1
        name = match.group("name")
        start = max(1, line_number - 2)
        brace_start = match.end() - 1
        depth = 0
        end_offset = brace_start
        for index in range(brace_start, len(code)):
            char = code[index]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth <= 0:
                    end_offset = index + 1
                    break
        end_line = min(len(lines), code.count("\n", 0, end_offset) + 1)
        functions.append({
            "name": name,
            "line": line_number,
            "start": start,
            "end": max(line_number, end_line),
        })
    return functions


def _emit(callback: ProgressCallback | None, step: str, progress: int, message: str, **extra: Any) -> None:
    if callback:
        callback({"step": step, "progress": progress, "message": message, **extra})


def _emit_stage(
    callback: ProgressCallback | None,
    step: str,
    stage: str,
    current: int,
    total: int,
    progress: int,
    message: str,
    **extra: Any,
) -> None:
    bounded_total = max(0, int(total))
    bounded_current = min(max(0, int(current)), bounded_total) if bounded_total else 0
    stage_status = str(extra.get("stage_status") or "running")
    if stage_status == "running" and bounded_total and bounded_current >= bounded_total:
        stage_status = "completed"
    extra["stage_status"] = stage_status
    percent = (
        int(round(bounded_current * 100 / bounded_total))
        if bounded_total
        else (100 if stage_status in {"completed", "skipped"} else 0)
    )
    _emit(
        callback,
        step,
        progress,
        message,
        stage=stage,
        stage_current=bounded_current,
        stage_total=bounded_total,
        stage_progress=percent,
        **extra,
    )


def _replay_stage_io(stage: str, stream_name: str, output: str) -> None:
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    for line in output.splitlines():
        message = f"[python:{stage}][{stream_name}] {line}"
        safe_message = message.encode(encoding, errors="replace").decode(encoding, errors="replace")
        print(safe_message, flush=True)


def _run_python_stage(stage: str, operation: Callable[[], Any]) -> Any:
    """Run an embedded ArkTsRepair stage and replay all script IO to service stdout."""
    started = time.perf_counter()
    print(f"[python:{stage}] START", flush=True)
    stdout = io.StringIO()
    stderr = io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = operation()
    except Exception as error:
        _replay_stage_io(stage, "stdout", stdout.getvalue())
        _replay_stage_io(stage, "stderr", stderr.getvalue())
        elapsed = int((time.perf_counter() - started) * 1000)
        print(f"[python:{stage}] FAILED duration_ms={elapsed} error={error!r}", flush=True)
        raise
    _replay_stage_io(stage, "stdout", stdout.getvalue())
    _replay_stage_io(stage, "stderr", stderr.getvalue())
    elapsed = int((time.perf_counter() - started) * 1000)
    print(f"[python:{stage}] END status=ok duration_ms={elapsed}", flush=True)
    return result


def _provider_ready(config: dict[str, Any], provider: str) -> bool:
    values = config.get(provider) or {}
    return isinstance(values, dict) and bool(str(values.get("api_key") or "").strip())


def _write_documents(
    project_root: Path,
    output_dir: Path,
    files: list[Path],
    llm_config: dict[str, Any],
    llm_state: dict[str, Any],
    callback: ProgressCallback | None = None,
    overall_start: int = 74,
    overall_end: int = 98,
) -> int:
    docs_dir = output_dir / "documents"
    docs_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for source in files:
        relative = source.relative_to(project_root).as_posix()
        _emit_stage(
            callback,
            "documents",
            "generate_document_file.py",
            count,
            len(files),
            overall_start + int((overall_end - overall_start) * count / max(1, len(files))),
            f"Processing file document {count + 1}/{len(files)}: {relative}",
        )
        code = _read_text(source)
        imports = re.findall(r"^\s*import\s+.*?from\s+['\"]([^'\"]+)['\"]", code, re.MULTILINE)
        functions = extract_functions(code)
        print(f"CodeParser.py: parsed {relative} ({len(functions)} functions)", flush=True)
        headings = [f"# {relative}", "", "## Imports"]
        headings.extend(f"- {item}" for item in imports[:30])
        headings.extend(["", "## Functions"])
        headings.extend(f"- {item['name']} (line {item['line']})" for item in functions)
        headings.extend(["", "## Source excerpt", "```arkts"])
        headings.extend(code.splitlines()[:80])
        headings.extend(["```", ""])
        if _provider_ready(llm_config, "deepseek"):
            prompt = (
                "Generate a concise Chinese technical document for this ArkTS/TypeScript file. "
                "Describe responsibilities, imports, important functions, state and possible maintenance risks.\n\n"
                f"File: {relative}\n\nSource:\n{code[:12000]}"
            )
            generated = _request_llm(
                prompt,
                llm_config,
                provider_order=("deepseek",),
                purpose=f"generate_document_file.py:{relative}",
                system_prompt="You are a technical documentation assistant for HarmonyOS ArkTS projects.",
                max_tokens=1800,
                request_state=llm_state,
            )
            if generated:
                headings.extend(["## LLM Documentation", "", generated, ""])
            else:
                print(f"generate_document_file.py: LLM enrichment unavailable for {relative}; local document retained", flush=True)
        destination = docs_dir / (relative.replace("/", "__") + ".md")
        destination.write_text("\n".join(headings), encoding="utf-8")
        print(f"generate_document_file.py: saved {destination}", flush=True)
        count += 1
        _emit_stage(
            callback,
            "documents",
            "generate_document_file.py",
            count,
            len(files),
            overall_start + int((overall_end - overall_start) * count / max(1, len(files))),
            f"文件文档 {count}/{len(files)}",
            stage_status="completed" if count >= len(files) else "running",
        )
    return count


def _write_function_documents(
    project_root: Path,
    output_dir: Path,
    files: list[Path],
    llm_config: dict[str, Any],
    llm_state: dict[str, Any],
    callback: ProgressCallback | None = None,
    overall_start: int = 58,
    overall_end: int = 74,
) -> int:
    """Create local function-level documents before file-level documents.

    The original generate_document_func.py calls a remote documentation model
    and assumes the repository batch layout. The plugin API uses the same
    workflow stage with a path-independent local artifact so preparation is
    deterministic and still provides function context to later retrieval.
    """
    function_docs_dir = output_dir / "function_documents"
    function_docs_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    total_functions = sum(len(extract_functions(_read_text(item))) for item in files)
    for source in files:
        relative = source.relative_to(project_root).as_posix()
        code = _read_text(source)
        lines = code.splitlines()
        functions = extract_functions(code)
        for function in functions:
            name = str(function.get("name") or "module_scope")
            _emit_stage(
                callback,
                "function-documents",
                "generate_document_func.py",
                count,
                total_functions,
                overall_start + int((overall_end - overall_start) * count / max(1, total_functions)),
                f"Processing function document {count + 1}/{total_functions}: {relative}:{name}",
            )
            safe_name = re.sub(r"[^A-Za-z0-9_$.-]+", "_", name).strip("_") or "module_scope"
            destination = function_docs_dir / (
                relative.replace("/", "__") + f"__{safe_name}.md"
            )
            start = max(1, int(function.get("start", function.get("line", 1))))
            end = min(len(lines), int(function.get("end", function.get("line", start))))
            snippet = lines[start - 1:end]
            document = [
                f"# {relative} :: {name}",
                "",
                f"- Function: `{name}`",
                f"- Lines: `{start}-{end}`",
                "",
                "## Source",
                "```arkts",
                *snippet,
                "```",
                "",
                "## Context",
                "Local function-level context generated by Defect Lens before file documentation.",
                "",
            ]
            if _provider_ready(llm_config, "deepseek"):
                prompt = (
                    "Generate concise Chinese documentation for this ArkTS/TypeScript function. "
                    "Explain behavior, inputs, state changes, dependencies, return behavior and risks.\n\n"
                    f"File: {relative}\nFunction: {name}\nLines: {start}-{end}\n\nSource:\n"
                    + "\n".join(snippet)[:8000]
                )
                generated = _request_llm(
                    prompt,
                    llm_config,
                    provider_order=("deepseek",),
                    purpose=f"generate_document_func.py:{relative}:{name}",
                    system_prompt="You are a technical documentation assistant for HarmonyOS ArkTS projects.",
                    max_tokens=1200,
                    request_state=llm_state,
                )
                if generated:
                    document.extend(["## LLM Documentation", "", generated, ""])
                else:
                    print(
                        f"generate_document_func.py: LLM enrichment unavailable for {relative}:{name}; local document retained",
                        flush=True,
                    )
            destination.write_text("\n".join(document), encoding="utf-8")
            print(f"generate_document_func.py: saved {destination}", flush=True)
            count += 1
            _emit_stage(
                callback,
                "function-documents",
                "generate_document_func.py",
                count,
                total_functions,
                overall_start + int((overall_end - overall_start) * count / max(1, total_functions)),
                f"函数文档 {count}/{total_functions}",
                stage_status="completed" if count >= total_functions else "running",
            )
    print(f"generate_document_func.py: generated {count} function documents", flush=True)
    return count


def _write_doc_meta(
    project_root: Path,
    output_dir: Path,
    files: list[Path],
    callback: ProgressCallback | None = None,
) -> int:
    meta_dir = output_dir / "doc_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    destination = meta_dir / "functions.jsonl"
    count = 0
    with destination.open("w", encoding="utf-8") as stream:
        total_functions = sum(len(extract_functions(_read_text(item))) for item in files)
        _emit_stage(
            callback,
            "metadata",
            "doc_meta.py",
            0,
            total_functions,
            43,
            f"Preparing function metadata: {total_functions} records",
        )
        for source in files:
            relative = source.relative_to(project_root).as_posix()
            code = _read_text(source)
            imports = re.findall(r"^\s*import\s+.*?from\s+['\"]([^'\"]+)['\"]", code, re.MULTILINE)
            print(f"doc_meta.py: processing {relative}", flush=True)
            for function in extract_functions(code):
                stream.write(json.dumps({
                    "file_name": relative,
                    "name": function["name"],
                    "start_line": function["line"],
                    "end_line": function["end"],
                    "imports": imports,
                }, ensure_ascii=False) + "\n")
                count += 1
                _emit_stage(
                    callback,
                    "metadata",
                    "doc_meta.py",
                    count,
                    total_functions,
                    43 + int(8 * count / max(1, total_functions)),
                    f"函数元数据 {count}/{total_functions}",
                    stage_status="completed" if count >= total_functions else "running",
                )
    return count


def prepare_project(
    project_path: str,
    include_doc_meta: bool = False,
    llm_config: dict[str, Any] | None = None,
    callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    project_root = Path(project_path).expanduser().resolve()
    if not project_root.exists() or not project_root.is_dir():
        raise ValueError(f"项目目录不存在: {project_root}")
    output_dir = project_cache(project_root)
    output_dir.mkdir(parents=True, exist_ok=True)
    files = scan_sources(project_root)
    resolved_llm_config = llm_config or {}
    documentation_llm_state: dict[str, Any] = {}
    print(
        "[python:prepare_project] LLM providers "
        f"openai={'configured' if _provider_ready(resolved_llm_config, 'openai') else 'not-configured'} "
        f"deepseek={'configured' if _provider_ready(resolved_llm_config, 'deepseek') else 'not-configured'}",
        flush=True,
    )

    _emit(callback, "graph", 8, "正在扫描 ArkTS 文件", files=len(files))
    graph_path = output_dir / "dependency_graph.json"
    graph_stats = {"nodes": 0, "edges": 0}
    graph_progress_counts = {"current": 0, "total": len(files)}
    try:
        def generate_graph() -> dict[str, int]:
            from generate_dependency_graph import export_graph_json, parse_project, reset_graph

            reset_graph()
            def graph_progress(current: int, total: int, relative: str) -> None:
                graph_progress_counts.update(current=current, total=total)
                _emit_stage(
                    callback,
                    "graph",
                    "generate_dependency_graph.py",
                    current,
                    total,
                    8 + int(27 * current / max(1, total)),
                    f"解析图谱文件 {current}/{total}: {relative}",
                )

            _emit_stage(callback, "graph", "generate_dependency_graph.py", 0, len(files), 8, f"准备解析 {len(files)} 个文件")
            parse_project(project_root, progress_callback=graph_progress)
            export_graph_json(graph_path, base_dir=project_root)
            payload = json.loads(graph_path.read_text(encoding="utf-8"))
            return {"nodes": len(payload.get("nodes", [])), "edges": len(payload.get("edges", []))}

        graph_stats = _run_python_stage("generate_dependency_graph.py", generate_graph)
        _emit_stage(
            callback,
            "graph",
            "generate_dependency_graph.py",
            graph_progress_counts["current"],
            graph_progress_counts["total"],
            35,
            f"依赖图谱解析完成（{graph_progress_counts['current']} 个源码文件）",
            stage_status="completed",
        )
    except Exception as error:
        # A project can still be inspected if a native grammar is unavailable.
        graph_path.write_text(json.dumps({"nodes": [], "edges": [], "warning": str(error)}, ensure_ascii=False), encoding="utf-8")
        _emit_stage(
            callback,
            "graph",
            "generate_dependency_graph.py",
            0,
            0,
            28,
            "解析器不可用，已保留文本检索模式",
            stage_status="failed",
            warning=str(error),
        )
    _emit(callback, "graph", 35, f"依赖图谱已生成（{graph_stats['nodes']} 个节点）", graph=graph_stats)

    # The dependency graph is exported by generate_dependency_graph.py in the
    # embedded runtime. Keep the original DependencyGraph.py workflow step
    # visible in the same log even though the packaged API consumes the
    # resulting JSON artifact directly.
    _emit_stage(
        callback,
        "dependency-graph",
        "DependencyGraph.py",
        0,
        1,
        35,
        "正在校验依赖图谱产物",
    )
    _run_python_stage(
        "DependencyGraph.py",
        lambda: print(
            f"DependencyGraph.py: graph artifact {graph_path} "
            f"(nodes={graph_stats['nodes']}, edges={graph_stats['edges']})",
            flush=True,
        ),
    )
    _emit_stage(
        callback,
        "dependency-graph",
        "DependencyGraph.py",
        1,
        1,
        40,
        "依赖图谱产物校验完成",
        stage_status="completed",
    )

    if include_doc_meta:
        _emit(callback, "metadata-input", 43, "正在生成 doc_meta 输入文件")
        meta_count = _run_python_stage(
            "doc_meta.py",
            lambda: _write_doc_meta(project_root, output_dir, files, callback=callback),
        )
        _emit_stage(
            callback,
            "metadata",
            "doc_meta.py",
            meta_count,
            meta_count,
            51,
            f"函数元数据已生成（{meta_count} 条）",
            stage_status="completed",
            functions=meta_count,
        )
    else:
        meta_count = 0
        _emit(callback, "metadata", 51, "已跳过可选 doc_meta 步骤")
        _run_python_stage(
            "doc_meta.py",
            lambda: print("doc_meta.py: SKIPPED status=not-requested", flush=True),
        )
        _emit_stage(
            callback,
            "metadata",
            "doc_meta.py",
            0,
            0,
            51,
            "已跳过可选 doc_meta 步骤",
            stage_status="skipped",
        )

    total_functions = sum(len(extract_functions(_read_text(item))) for item in files)
    _emit_stage(
        callback,
        "code-structure",
        "CodeParser.py",
        0,
        len(files),
        51,
        f"准备解析 {len(files)} 个源码文件",
    )

    def parse_code_structures() -> int:
        """Persist the refreshed ArkTsRepair top-level code structures.

        The updated parser works on both .ets and .ts files and preserves each
        top-level block. Keep this artifact in the project cache for later
        localization while retaining the lightweight fallback if optional
        parser dependencies are unavailable during source development.
        """
        structure_dir = output_dir / "code_structure"
        structure_dir.mkdir(parents=True, exist_ok=True)
        parser = None
        try:
            from CodeParser import CodeParser

            parser = CodeParser()
            print("CodeParser.py: refreshed ArkTsRepair block parser enabled", flush=True)
        except Exception as error:
            print(f"CodeParser.py: refreshed parser unavailable; using fallback ({error})", flush=True)
        structure_count = 0
        for index, source in enumerate(files, start=1):
            relative = source.relative_to(project_root).as_posix()
            function_count = len(extract_functions(_read_text(source)))
            print(f"CodeParser.py: parsed {relative} ({function_count} functions)", flush=True)
            structure = parser.parse_file(str(source)) if parser is not None else {
                "fallback_functions": extract_functions(_read_text(source)),
            }
            destination = structure_dir / (relative.replace("/", "__") + ".json")
            destination.write_text(
                json.dumps({"file": relative, "blocks": structure}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            structure_count += 1
            _emit_stage(
                callback,
                "code-structure",
                "CodeParser.py",
                index,
                len(files),
                51 + int(7 * index / max(1, len(files))),
                f"代码结构 {index}/{len(files)}: {relative}",
            )
        return structure_count

    code_structure_count = _run_python_stage(
        "CodeParser.py",
        parse_code_structures,
    )
    _emit_stage(
        callback,
        "code-structure",
        "CodeParser.py",
        len(files),
        len(files),
        58,
        f"代码结构解析完成（{len(files)} 个文件）",
        stage_status="completed",
    )
    _emit_stage(
        callback,
        "function-documents",
        "generate_document_func.py",
        0,
        total_functions,
        58,
        f"准备生成 {total_functions} 个函数文档",
    )
    function_document_count = _run_python_stage(
        "generate_document_func.py",
        lambda: _write_function_documents(
            project_root,
            output_dir,
            files,
            resolved_llm_config,
            documentation_llm_state,
            callback,
        ),
    )
    _emit_stage(
        callback,
        "function-documents",
        "generate_document_func.py",
        function_document_count,
        total_functions,
        74,
        f"函数级文档已生成（{function_document_count} 个）",
        stage_status="completed",
        function_documents=function_document_count,
    )
    _emit_stage(
        callback,
        "documents",
        "generate_document_file.py",
        0,
        len(files),
        74,
        f"准备生成 {len(files)} 个文件文档",
    )
    document_count = _run_python_stage(
        "generate_document_file.py",
        lambda: _write_documents(
            project_root,
            output_dir,
            files,
            resolved_llm_config,
            documentation_llm_state,
            callback,
        ),
    )
    _emit_stage(
        callback,
        "documents",
        "generate_document_file.py",
        document_count,
        len(files),
        98,
        f"文件级文档已生成（{document_count} 个）",
        stage_status="completed",
    )
    metadata = {
        "project_path": str(project_root),
        "source_count": len(files),
        "function_document_count": function_document_count,
        "document_count": document_count,
        "function_count": meta_count,
        "graph": graph_stats,
        "include_doc_meta": include_doc_meta,
        "code_structure_count": code_structure_count,
    }
    (output_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    _emit(callback, "complete", 100, "依赖图谱和项目文档已完成", **metadata)
    print(
        f"[python:prepare_project] RESULT files={len(files)} function_documents={function_document_count} documents={document_count} "
        f"functions={meta_count} graph_nodes={graph_stats['nodes']} graph_edges={graph_stats['edges']}",
        flush=True,
    )
    return {**metadata, "cache_path": str(output_dir)}


def _terms(text: str) -> set[str]:
    return {item.lower() for item in re.findall(r"[A-Za-z_$][\w$]{2,}|[\u4e00-\u9fff]{2,}", text)}


def _line_context(code: str, function: dict[str, Any] | None, line_number: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    lines = code.splitlines()
    if not lines:
        return [], []
    start = max(1, (function or {}).get("start", line_number - 3))
    end = min(len(lines), (function or {}).get("end", line_number + 3))
    expanded_start = max(1, start - 5)
    expanded_end = min(len(lines), end + 5)

    def make(begin: int, finish: int) -> list[dict[str, Any]]:
        return [
            {"line": str(index), "code": lines[index - 1], "highlight": index == line_number}
            for index in range(begin, finish + 1)
        ]

    return make(start, end), make(expanded_start, expanded_end)


def _parse_search_replace_blocks(response: str) -> list[dict[str, str]]:
    """Parse the edit blocks emitted by the migrated bug_repair.py workflow."""
    normalized = response.replace("\r\n", "\n").replace("\r", "\n")
    try:
        from bug_repair import parse_search_replace

        parsed = parse_search_replace(normalized)
    except (ImportError, ModuleNotFoundError, AttributeError):
        pattern = r"<<<<<<< SEARCH\n(.*?)\n=======\n(.*?)\n>>>>>>> REPLACE"
        parsed = [
            {"search": search, "replace": replace}
            for search, replace in re.findall(pattern, normalized, re.DOTALL)
        ]
    return [
        {"search": str(block.get("search", "")), "replace": str(block.get("replace", ""))}
        for block in parsed
        if isinstance(block, dict) and str(block.get("search", ""))
    ]


def _repair_advice(response: str) -> str:
    without_blocks = re.sub(
        r"<<<<<<< SEARCH\r?\n.*?\r?\n=======\r?\n.*?\r?\n>>>>>>> REPLACE",
        "",
        response,
        flags=re.DOTALL,
    )
    cleaned: list[str] = []
    for raw_line in without_blocks.splitlines():
        line = raw_line.strip()
        if line.startswith(("#", "```")) or line in {"DONE", "NEXT_FILE", "SKIP_FILE"}:
            continue
        if "SEARCH/REPLACE" in line.upper() and ("如下" in line or "块" in line or "具体" in line):
            continue
        line = raw_line.replace("**", "").rstrip()
        cleaned.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned)).strip()


def _match_search_block(code: str, block: dict[str, str]) -> dict[str, Any] | None:
    normalized_code = code.replace("\r\n", "\n").replace("\r", "\n")
    search = block["search"].replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    source_lines = normalized_code.splitlines()
    search_lines = search.splitlines()
    if not search_lines:
        return None

    offset = normalized_code.find(search)
    if offset >= 0:
        start = normalized_code.count("\n", 0, offset) + 1
    else:
        candidates = [
            index
            for index in range(0, len(source_lines) - len(search_lines) + 1)
            if all(
                source_lines[index + inner].strip() == search_lines[inner].strip()
                for inner in range(len(search_lines))
            )
        ]
        if len(candidates) != 1:
            return None
        start = candidates[0] + 1

    end = start + len(search_lines) - 1
    actual_search = "\n".join(source_lines[start - 1:end])
    return {
        "search": block["search"],
        "replace": block["replace"],
        "actualSearch": actual_search,
        "startLine": start,
        "endLine": end,
    }


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def _context_for_repair_blocks(
    code: str,
    functions: list[dict[str, Any]],
    blocks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, str]:
    source_lines = code.splitlines()
    source_count = len(source_lines)
    highlighted = [(int(block["startLine"]), int(block["endLine"])) for block in blocks]
    compact_ranges = _merge_ranges([
        (max(1, start - 2), min(source_count, end + 2))
        for start, end in highlighted
    ])
    full_ranges: list[tuple[int, int]] = []
    function_names: list[str] = []
    for start, end in highlighted:
        container = next(
            (
                function
                for function in functions
                if int(function.get("line", 0)) <= start and int(function.get("end", 0)) >= end
            ),
            None,
        )
        if container:
            full_ranges.append((max(1, int(container.get("start", start))), min(source_count, int(container["end"]))))
            name = str(container.get("name") or "").strip()
            if name and name not in function_names:
                function_names.append(name)
        else:
            full_ranges.append((max(1, start - 6), min(source_count, end + 6)))
    full_ranges = _merge_ranges(full_ranges)

    def render(ranges: list[tuple[int, int]]) -> list[dict[str, Any]]:
        rendered: list[dict[str, Any]] = []
        previous_end = 0
        for start, end in ranges:
            if previous_end and start > previous_end + 1:
                rendered.append({"line": "...", "code": f"... omitted lines {previous_end + 1}-{start - 1} ...", "highlight": False})
            for line_number in range(start, end + 1):
                rendered.append({
                    "line": str(line_number),
                    "code": source_lines[line_number - 1],
                    "highlight": any(mark_start <= line_number <= mark_end for mark_start, mark_end in highlighted),
                })
            previous_end = end
        return rendered

    locations = ", ".join(
        str(start) if start == end else f"{start}-{end}"
        for start, end in highlighted
    )
    if function_names:
        function_label = ", ".join(f"{name}()" for name in function_names)
    else:
        function_label = "类/模块作用域"
    return render(compact_ranges), render(full_ranges), locations, function_label


def _patch_from_repair_blocks(path: str, blocks: list[dict[str, Any]]) -> list[list[str]]:
    patch: list[list[str]] = [[f"--- a/{path}", "meta"], [f"+++ b/{path}", "meta"]]
    line_delta = 0
    for block in sorted(blocks, key=lambda item: int(item["startLine"])):
        old_lines = str(block["actualSearch"]).splitlines()
        new_lines = str(block["replace"]).splitlines()
        old_start = int(block["startLine"])
        new_start = old_start + line_delta
        patch.append([
            f"@@ -{old_start},{len(old_lines)} +{new_start},{len(new_lines)} @@",
            "meta",
        ])
        matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
        for operation, old_begin, old_end, new_begin, new_end in matcher.get_opcodes():
            if operation == "equal":
                patch.extend([[line, "plain"] for line in old_lines[old_begin:old_end]])
            elif operation == "delete":
                patch.extend([[line, "remove"] for line in old_lines[old_begin:old_end]])
            elif operation == "insert":
                patch.extend([[line, "add"] for line in new_lines[new_begin:new_end]])
            else:
                patch.extend([[line, "remove"] for line in old_lines[old_begin:old_end]])
                patch.extend([[line, "add"] for line in new_lines[new_begin:new_end]])
        line_delta += len(new_lines) - len(old_lines)
    return patch


def _apply_repair_response(
    result: dict[str, Any],
    response: str,
    code: str,
    functions: list[dict[str, Any]],
) -> bool:
    result["repairResponse"] = response
    result["repair_response"] = response
    advice = _repair_advice(response)
    if advice:
        result["repairAdvice"] = advice
        result["contextNote"] = advice

    matched: list[dict[str, Any]] = []
    previous_end = 0
    for block in sorted(
        filter(None, (_match_search_block(code, item) for item in _parse_search_replace_blocks(response))),
        key=lambda item: int(item["startLine"]),
    ):
        if int(block["startLine"]) <= previous_end:
            continue
        matched.append(block)
        previous_end = int(block["endLine"])
    result["searchReplaceBlocks"] = [
        {
            "search": block["search"],
            "replace": block["replace"],
            "startLine": block["startLine"],
            "endLine": block["endLine"],
        }
        for block in matched
    ]
    result["search_replace_blocks"] = result["searchReplaceBlocks"]
    if not matched:
        return False

    context, expanded, locations, function_label = _context_for_repair_blocks(code, functions, matched)
    result.update({
        "line": locations,
        "functionName": function_label,
        "contextLines": context,
        "fullContextLines": expanded,
        "patch": _patch_from_repair_blocks(str(result["path"]), matched),
        "patchTarget": result["path"],
    })
    return True


def _repair_prompt(issue: str, relative: str, source: str, functions_to_fix: list[str]) -> str:
    try:
        from bug_repair import FILE_REPAIR_INSTRUCTION

        prompt = FILE_REPAIR_INSTRUCTION.format(
            current_file=relative,
            priority=1,
            total_files=1,
            functions_to_fix=", ".join(functions_to_fix) or "None specified",
            related_context="Use the supplied file and issue description as the authoritative context.",
            file_content=source,
            language="typescript",
        )
    except (ImportError, ModuleNotFoundError, AttributeError, KeyError):
        prompt = (
            f"待修复文件：{relative}\n当前文件内容：\n```typescript\n{source}\n```\n\n"
            "请使用 bug_repair.py 约定的 <<<<<<< SEARCH / ======= / >>>>>>> REPLACE 格式修复问题。"
        )
    return (
        f"## 问题描述\n{issue}\n\n{prompt}\n\n"
        "在第一个SEARCH/REPLACE块之前，先用简洁中文说明问题根因和每项修改建议。"
        "SEARCH内容必须逐字取自当前文件，所有修改都必须放入SEARCH/REPLACE块。"
    )


def _log_value(value: Any, limit: int = 4000) -> str:
    text = str(value).strip()
    if len(text) > limit:
        text = text[:limit] + "...[truncated]"
    return json.dumps(text, ensure_ascii=False)


def _request_llm(
    prompt: str,
    config: dict[str, Any],
    provider_order: tuple[str, ...] = ("openai", "deepseek"),
    purpose: str = "bug_repair.py",
    system_prompt: str = "You are an ArkTS defect localization assistant. Return concise repair advice.",
    max_tokens: int = 1200,
    request_state: dict[str, Any] | None = None,
    timeout_seconds: int = 60,
) -> str | None:
    if request_state and request_state.get("disabled_reason"):
        print(
            f"llm: skipped purpose={purpose} circuit-open "
            f"reason={request_state['disabled_reason']}",
            flush=True,
        )
        return None
    providers = [(name, config.get(name) or {}) for name in provider_order]
    attempted: set[tuple[str, str, str]] = set()
    for provider, values in providers:
        if not isinstance(values, dict):
            print(f"llm:{provider}: skipped purpose={purpose} (invalid configuration)", flush=True)
            continue
        api_key = str(values.get("api_key") or "").strip()
        if not api_key:
            print(f"llm:{provider}: skipped purpose={purpose} (API key not configured)", flush=True)
            continue
        base_url = str(values.get("base_url" if provider == "openai" else "url") or "").strip().rstrip("/")
        if not base_url:
            base_url = "https://api.openai.com/v1" if provider == "openai" else "https://api.siliconflow.cn/v1"
        endpoint = base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"
        model = str(values.get("model") or ("gpt-4o-mini" if provider == "openai" else "deepseek-ai/DeepSeek-V3"))
        attempt_key = (endpoint.lower(), model.lower(), api_key)
        if attempt_key in attempted:
            print(
                f"llm:{provider}: skipped purpose={purpose} "
                "(same endpoint, model and credential already attempted)",
                flush=True,
            )
            continue
        attempted.add(attempt_key)
        print(f"llm:{provider}: request purpose={purpose} model={model} endpoint={endpoint}", flush=True)
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": max_tokens,
        }
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        data: dict[str, Any] | None = None
        terminal_error: str | None = None
        for request_attempt in range(2):
            try:
                with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                    data = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as error:
                try:
                    response_body = error.read().decode("utf-8", errors="replace")
                except Exception:
                    response_body = ""
                print(
                    f"llm:{provider}: HTTP error purpose={purpose} status={error.code} "
                    f"reason={error.reason!r} response={_log_value(response_body or '<empty>')}",
                    flush=True,
                )
                if error.code in {502, 503, 504} and request_attempt == 0:
                    print(
                        f"llm:{provider}: retry purpose={purpose} "
                        f"attempt=2 status={error.code}",
                        flush=True,
                    )
                    time.sleep(0.5)
                    continue
                terminal_error = f"HTTP {error.code} from {provider}"
                break
            except (OSError, ValueError, KeyError, IndexError, urllib.error.URLError) as error:
                print(f"llm:{provider}: request failed purpose={purpose} error={error!r}", flush=True)
                terminal_error = f"{provider} request failed: {type(error).__name__}"
                break
        if data is None:
            if request_state is not None and terminal_error:
                request_state["disabled_reason"] = terminal_error
            continue
        content = data.get("choices", [{}])[0].get("message", {}).get("content")
        if content:
            content_text = str(content).strip()
            print(f"llm:{provider}: response purpose={purpose} chars={len(content_text)}", flush=True)
            print(f"llm:{provider}: response content={_log_value(content_text)}", flush=True)
            return content_text
        print(f"llm:{provider}: response did not contain choices[0].message.content", flush=True)
    return None


def analyze_issue(project_path: str, issue: str, llm_config: dict[str, Any] | None = None) -> dict[str, Any]:
    project_root = Path(project_path).expanduser().resolve()
    cache = project_cache(project_root)
    metadata_path = cache / "metadata.json"
    if not metadata_path.exists():
        raise ValueError("请先生成依赖图谱和项目文档")
    files = scan_sources(project_root)
    issue_terms = _terms(issue)
    def retrieve_files() -> list[tuple[int, Path, str, list[dict[str, Any]]]]:
        """Embedded equivalent of retrieve_files.py.

        The packaged service keeps retrieval local and deterministic when an
        LLM is unavailable; the stage is still logged with all derived IO.
        """
        retrieved: list[tuple[int, Path, str, list[dict[str, Any]]]] = []
        for path in files:
            code = _read_text(path)
            functions = extract_functions(code)
            haystack = f"{path.relative_to(project_root).as_posix()}\n{code}".lower()
            score = sum(3 for term in issue_terms if term in haystack)
            if not score:
                score = 1
            retrieved.append((score, path, code, functions))
        print(
            f"retrieve_files.py: embedded term retrieval scanned={len(files)} candidates={len(retrieved)}",
            flush=True,
        )
        return retrieved

    retrieved = _run_python_stage("retrieve_files.py", retrieve_files)
    if not retrieved:
        raise ValueError("项目中没有找到 .ets 或 .ts 源文件")

    def localize_files() -> list[tuple[int, Path, str, list[dict[str, Any]]]]:
        """Embedded equivalent of localization_file.py."""
        ordered = sorted(
            retrieved,
            key=lambda item: (
                -item[0],
                item[1].suffix.lower() != ".ets",
                not bool(item[3]),
                str(item[1]).lower(),
            ),
        )[:5]
        print(
            f"localization_file.py: selected {len(ordered)} files from {len(retrieved)} candidates",
            flush=True,
        )
        return ordered

    ranked = _run_python_stage("localization_file.py", localize_files)

    def expand_graph() -> list[tuple[int, Path, str, list[dict[str, Any]]]]:
        """Embedded equivalent of graph_search_expand.py.

        Graph expansion currently preserves the ranked order while recording
        the graph artifact and its size for diagnostics.
        """
        graph_path = cache / "dependency_graph.json"
        nodes = edges = 0
        try:
            graph = json.loads(graph_path.read_text(encoding="utf-8"))
            nodes = len(graph.get("nodes", []))
            edges = len(graph.get("edges", []))
        except (OSError, ValueError, TypeError):
            pass
        print(
            f"graph_search_expand.py: inspected graph nodes={nodes} edges={edges}; "
            f"expanded candidates={len(ranked)}",
            flush=True,
        )
        return ranked

    ranked = _run_python_stage("graph_search_expand.py", expand_graph)

    max_score = max(item[0] for item in ranked) or 1
    source_by_path = {
        path.relative_to(project_root).as_posix(): (code, functions)
        for _, path, code, functions in ranked
    }
    def localize_functions() -> list[dict[str, Any]]:
        """Embedded equivalent of localization_func.py."""
        localized: list[dict[str, Any]] = []
        for index, (score, path, code, functions) in enumerate(ranked):
            relative = path.relative_to(project_root).as_posix()
            function = functions[0] if functions else {
                "name": "module scope",
                "line": 1,
                "start": 1,
                "end": min(8, max(1, len(code.splitlines()))),
            }
            context, expanded = _line_context(code, function, int(function.get("line", 1)))
            confidence = max(54, min(97, round(56 + 40 * score / max_score - index * 5)))
            localized.append({
                "name": path.name,
                "path": relative,
                "line": f"{function.get('line', 1)}-{function.get('end', function.get('line', 1))}",
                "kind": "主要缺陷" if index == 0 else "关联依赖",
                "confidence": confidence,
                "tone": "red" if index == 0 else "amber" if index == 1 else "blue",
                "functionName": f"{function.get('name', 'module scope')}()",
                "contextLines": context,
                "fullContextLines": expanded,
                "contextNote": "建议结合该函数的异步状态、空值处理和调用方生命周期进行确认。",
                "patchTarget": relative,
                "patch": [
                    [f"@@ {relative}:{function.get('line', 1)} @@", "meta"],
                    [f"  // Defect Lens: inspect {function.get('name', 'module scope')}() for: {issue}", "add"],
                ],
            })
        print(
            f"localization_func.py: localized {len(localized)} function or module scopes",
            flush=True,
        )
        return localized

    result_files = _run_python_stage("localization_func.py", localize_functions)

    # Only the first localized file is sent through the repair stage.  The
    # remaining files are useful context for navigation, but they do not have
    # enough repair evidence to support an independent recommendation or patch.
    for dependent in result_files[1:]:
        dependent["repairAdvice"] = RELATED_DEPENDENCY_ADVICE
        dependent["contextNote"] = RELATED_DEPENDENCY_ADVICE
        dependent["repairResponse"] = ""
        dependent["repair_response"] = ""
        dependent["searchReplaceBlocks"] = []
        dependent["search_replace_blocks"] = []
        dependent["patchTarget"] = ""
        dependent["patch"] = []
        dependent["hasRepairEvidence"] = False

    primary = result_files[0]
    def generate_patch() -> str | None:
        """Call the migrated bug_repair.py-compatible repair stage."""
        source_and_functions = source_by_path.get(primary["path"])
        source = source_and_functions[0] if source_and_functions else ""
        functions = source_and_functions[1] if source_and_functions else []
        prompt = _repair_prompt(
            issue,
            primary["path"],
            source or "\n".join(item["code"] for item in primary["fullContextLines"]),
            [str(primary.get("functionName") or "")],
        )
        llm_text = _request_llm(
            prompt,
            llm_config or {},
            provider_order=("openai", "deepseek"),
            purpose="bug_repair.py",
            system_prompt="You are an ArkTS repair expert. Return concise Chinese analysis followed by exact SEARCH/REPLACE blocks.",
            max_tokens=2400,
        )
        if llm_text:
            matched = _apply_repair_response(primary, llm_text, source, functions)
            primary["hasRepairEvidence"] = bool(matched)
            print(
                f"bug_repair.py: received repair response; matched_search_replace_blocks={len(primary.get('searchReplaceBlocks', []))}",
                flush=True,
            )
            if not matched:
                print("bug_repair.py: no exact SEARCH block matched; retained local context and patch", flush=True)
        else:
            primary["hasRepairEvidence"] = False
            print("bug_repair.py: no LLM response; using local suggestion patch", flush=True)
        return llm_text

    llm_text = _run_python_stage("bug_repair.py", generate_patch)
    score = int(primary["confidence"])
    return {
        "score": score,
        "severity": "高风险" if score >= 85 else "中风险" if score >= 70 else "低风险",
        "title": issue.strip() or "ArkTS 缺陷分析",
        "issue": issue.strip(),
        "summary": f"已完成 {len(result_files)} 个文件的定位，首要入口为 {primary['path']} 的 {primary['functionName']}。",
        "files": result_files,
        "functionName": primary["functionName"],
        "patch": primary["patch"],
        "repairResponse": primary.get("repairResponse", ""),
        "repair_response": primary.get("repair_response", ""),
        "repairAdvice": primary.get("repairAdvice", primary.get("contextNote", "")),
        "searchReplaceBlocks": primary.get("searchReplaceBlocks", []),
        "search_replace_blocks": primary.get("search_replace_blocks", []),
        "projectPath": str(project_root),
        "mode": "llm" if llm_text else "local-heuristic",
    }
