"""Loopback HTTP server launched and owned by the DevEco plugin."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    from .arkts_pipeline import analyze_issue, prepare_project, project_cache
except ImportError:
    from arkts_pipeline import analyze_issue, prepare_project, project_cache


app = FastAPI(title="Defect Lens Local Service", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

_jobs: dict[str, dict[str, Any]] = {}
_jobs_lock = threading.Lock()
_user_data_lock = threading.Lock()
_user_data_dir = Path(
    os.environ.get("DEFECT_LENS_DATA_DIR")
    or os.environ.get("LOCALAPPDATA")
    or os.environ.get("APPDATA")
    or (Path.home() / ".local" / "share")
) / "DefectLens"
_user_data_file = _user_data_dir / "user-data.json"
_allowed_settings = {
    "openAiKey",
    "openAiBaseUrl",
    "openAiModel",
    "deepSeekKey",
    "deepSeekUrl",
    "deepSeekModel",
    "includeDocMeta",
}
_prepare_stages = [
    "generate_dependency_graph.py",
    "DependencyGraph.py",
    "doc_meta.py",
    "CodeParser.py",
    "generate_document_func.py",
    "generate_document_file.py",
]


def _history_issue(record: Any) -> str:
    if not isinstance(record, dict):
        return ""
    analysis = record.get("analysis")
    if isinstance(analysis, dict):
        issue = str(analysis.get("issue") or "").strip()
        if issue:
            return issue
        project_path = str(analysis.get("projectPath") or "").strip()
    else:
        project_path = ""
    project_root = Path(project_path).expanduser() if project_path else None
    if project_root:
        for ancestor in (project_root, *project_root.parents):
            statement_path = ancestor / "problem_statements" / f"{project_root.name}.txt"
            try:
                issue = statement_path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                continue
            if issue:
                return issue
    return ""


def _normalize_history(records: Any) -> list[Any]:
    if not isinstance(records, list):
        return []
    normalized: list[Any] = []
    for record in records:
        if not isinstance(record, dict):
            normalized.append(record)
            continue
        issue = _history_issue(record)
        normalized.append({**record, "title": issue or record.get("title", "")})
    return normalized


class PrepareRequest(BaseModel):
    project_path: str = Field(min_length=1)
    include_doc_meta: bool = False
    llm_config: dict[str, Any] = Field(default_factory=dict)


class AnalyzeRequest(BaseModel):
    issue: str = Field(min_length=1)
    project_path: str = Field(min_length=1)
    llm_config: dict[str, Any] = Field(default_factory=dict)
    # Kept for clients of the first prototype; credentials are never persisted.
    api_key: str | None = None


class SettingsRequest(BaseModel):
    settings: dict[str, Any] = Field(default_factory=dict)


class HistoryRequest(BaseModel):
    records: list[dict[str, Any]] = Field(default_factory=list)


def _read_user_data() -> dict[str, Any]:
    try:
        with _user_data_file.open("r", encoding="utf-8") as stream:
            value = json.load(stream)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _write_user_data(data: dict[str, Any]) -> None:
    _user_data_dir.mkdir(parents=True, exist_ok=True)
    temporary = _user_data_file.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, separators=(",", ":"))
    os.replace(temporary, _user_data_file)


def _update_job(job_id: str, event: dict[str, Any]) -> None:
    with _jobs_lock:
        if job_id in _jobs:
            job = _jobs[job_id]
            job.update(event)
            stage_name = event.get("stage")
            if stage_name:
                stages = job.setdefault("stages", [])
                stage = next((item for item in stages if item.get("name") == stage_name), None)
                if stage is None:
                    stage = {"name": stage_name, "status": "pending", "current": 0, "total": 0, "progress": 0}
                    stages.append(stage)
                stage.update({
                    "status": event.get("stage_status", "running"),
                    "current": event.get("stage_current", stage.get("current", 0)),
                    "total": event.get("stage_total", stage.get("total", 0)),
                    "progress": event.get("stage_progress", stage.get("progress", 0)),
                    "message": event.get("message", ""),
                })
            elif event.get("status") == "failed":
                running_stage = next(
                    (item for item in reversed(job.get("stages", [])) if item.get("status") == "running"),
                    None,
                )
                if running_stage:
                    running_stage["status"] = "failed"
                    running_stage["message"] = str(event.get("error") or "Stage failed")


def _saved_llm_config() -> dict[str, Any]:
    with _user_data_lock:
        data = _read_user_data()
    settings = data.get("settings", {})
    if not isinstance(settings, dict):
        settings = {}
    return {
        "openai": {
            "api_key": settings.get("openAiKey", ""),
            "base_url": settings.get("openAiBaseUrl", ""),
            "model": settings.get("openAiModel", ""),
        },
        "deepseek": {
            "api_key": settings.get("deepSeekKey", ""),
            "url": settings.get("deepSeekUrl", ""),
            "model": settings.get("deepSeekModel", ""),
        },
    }


def _resolve_llm_config(overrides: dict[str, Any] | None) -> dict[str, Any]:
    resolved = _saved_llm_config()
    for provider in ("openai", "deepseek"):
        values = (overrides or {}).get(provider, {})
        if isinstance(values, dict):
            resolved[provider] = {**resolved[provider], **values}
    return resolved


def _run_prepare(job_id: str, request: PrepareRequest) -> None:
    print(f"[backend:prepare] START job_id={job_id} project={request.project_path}", flush=True)
    try:
        result = prepare_project(
            request.project_path,
            include_doc_meta=request.include_doc_meta,
            llm_config=_resolve_llm_config(request.llm_config),
            callback=lambda event: _update_job(job_id, event),
        )
        _update_job(job_id, {"status": "completed", "progress": 100, "result": result})
        print(
            f"[backend:prepare] RESULT job_id={job_id} status=completed "
            f"files={result.get('source_count', 0)} documents={result.get('document_count', 0)}",
            flush=True,
        )
    except Exception as error:
        _update_job(job_id, {"status": "failed", "progress": 100, "error": str(error)})
        print(f"[backend:prepare] FAILED job_id={job_id} error={error!r}", flush=True)


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "defect-lens-local"}


@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    with _user_data_lock:
        data = _read_user_data()
    settings = data.get("settings", {})
    return {"settings": settings if isinstance(settings, dict) else {}}


@app.put("/api/settings")
async def save_settings(request: SettingsRequest) -> dict[str, Any]:
    incoming = {
        key: value
        for key, value in request.settings.items()
        if key in _allowed_settings and isinstance(value, (str, bool, int, float))
    }
    with _user_data_lock:
        data = _read_user_data()
        previous = data.get("settings", {})
        settings = {
            **(previous if isinstance(previous, dict) else {}),
            **incoming,
        }
        data["settings"] = settings
        _write_user_data(data)
    return {"saved": True, "settings": settings}


@app.get("/api/history")
async def get_history() -> dict[str, Any]:
    with _user_data_lock:
        data = _read_user_data()
    return {"records": _normalize_history(data.get("history", []))}


@app.put("/api/history")
async def save_history(request: HistoryRequest) -> dict[str, Any]:
    records = request.records[:50]
    with _user_data_lock:
        data = _read_user_data()
        data["history"] = records
        _write_user_data(data)
    return {"saved": True, "count": len(records)}


@app.post("/api/prepare")
async def start_prepare(request: PrepareRequest) -> dict[str, str]:
    job_id = uuid.uuid4().hex
    with _jobs_lock:
        _jobs[job_id] = {
            "job_id": job_id,
            "status": "running",
            "progress": 0,
            "step": "starting",
            "message": "准备开始",
            "project_path": request.project_path,
            "stages": [
                {"name": name, "status": "pending", "current": 0, "total": 0, "progress": 0, "message": ""}
                for name in _prepare_stages
            ],
        }
    threading.Thread(target=_run_prepare, args=(job_id, request), daemon=True).start()
    return {"job_id": job_id}


@app.get("/api/prepare/check")
async def prepare_check(project_path: str) -> dict[str, Any]:
    cache = project_cache(project_path)
    metadata = cache / "metadata.json"
    return {"prepared": metadata.exists(), "metadata": str(metadata) if metadata.exists() else None}


@app.get("/api/prepare/{job_id}")
async def prepare_status(job_id: str) -> dict[str, Any]:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="准备任务不存在")
        return dict(job)


@app.post("/api/analyze")
async def analyze(request: AnalyzeRequest) -> dict[str, Any]:
    print(f"[backend:analyze] START project={request.project_path} issue_length={len(request.issue)}", flush=True)
    config = _resolve_llm_config(request.llm_config)
    if request.api_key and not config.get("openai", {}).get("api_key"):
        config["openai"] = {**config.get("openai", {}), "api_key": request.api_key}
    try:
        result = analyze_issue(request.project_path, request.issue, config)
    except ValueError as error:
        print(f"[backend:analyze] FAILED validation error={error!r}", flush=True)
        raise HTTPException(status_code=400, detail=str(error)) from error
    print(
        f"[backend:analyze] RESULT mode={result.get('mode', 'unknown')} "
        f"files={len(result.get('files', []))} score={result.get('score', 0)}",
        flush=True,
    )
    return {"analysis": result, "mode": result.get("mode", "local-heuristic")}


def configure_frontend(frontend_dir: str) -> None:
    frontend = Path(frontend_dir).resolve()
    index = frontend / "index.html"
    assets = frontend / "assets"
    if not index.is_file() or not assets.is_dir():
        raise RuntimeError(f"Bundled frontend is incomplete: {frontend}")

    app.mount("/assets", StaticFiles(directory=assets), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    async def frontend_index() -> FileResponse:
        return FileResponse(index)


def main() -> None:
    parser = argparse.ArgumentParser(description="Defect Lens loopback service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--frontend-dir")
    args = parser.parse_args()
    import uvicorn

    if args.frontend_dir:
        configure_frontend(args.frontend_dir)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info", access_log=True)


if __name__ == "__main__":
    main()
