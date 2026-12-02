# DevEco Studio plugin

Defect Lens is designed to appear as a DevEco Studio Tool Window. DevEco Studio
uses the IntelliJ Platform plugin model, so the adapter hosts the built
`dist/` frontend in a JCEF panel and starts the bundled Python service for each
opened project.

The repository contains a real IntelliJ Platform tool-window adapter. DevEco
Studio's bundled JDK compiles and packages it, so no separate Gradle or Kotlin
installation is required for local acceptance.

## Build an installable ZIP

From the repository root, after building the frontend:

```powershell
npm run build
powershell -ExecutionPolicy Bypass -File .\plugin\build-plugin.ps1
```

The output is `plugin/build/defect-lens-dev.zip`. In DevEco Studio open
**File > Settings > Plugins**, click the gear menu, choose **Install Plugin from
Disk...**, select this ZIP, then restart the IDE. The **Defect Lens** tool window
appears on the right side of the IDE.

The adapter starts the bundled Python service, serves `frontend/index.html`
through the same dynamically allocated loopback origin, and injects the current
DevEco project path plus that API URL. The ZIP also contains `python-runtime/`
and `python-service/ArkTsRepair/`; no Python installation, Node.js, Vite server,
or fixed port is required for end users.
Set `-DdefectLens.frontendUrl=http://127.0.0.1:4173/` only when iterating on
the Vite development server.

The UI first calls `/api/prepare` to run the compiled ArkTS parser, optional
doc_meta metadata, function-level document generation and file-level
project-document generation. After the progress reaches 100%, `/api/analyze`
performs file/function localization and returns a Patch.
The settings dialog exposes independent API URL, API key and model fields for
the OpenAI-compatible and DeepSeek backends.

The archive is built against the IntelliJ APIs bundled with DevEco Studio
6.0.1.251 (build 243.24978). No IntelliJ runtime JARs are copied into the
plugin; DevEco supplies them at runtime.

## Local run

```bash
npm install
npm run dev
"C:\Users\27665\AppData\Local\Python\bin\python.exe" -m uvicorn backend.main:app --reload --port 8000
```

Open `http://localhost:4173` to preview the tool window. For source-level API
testing, run the Python service separately on port 8000; that port is a
development convention only and is not used by the packaged plugin.

## Troubleshooting a blank Tool Window

`4173` is only the Vite development preview. A connection refusal there is
expected when `npm run dev` is not running and does not affect the installed
plugin. The packaged adapter serves `frontend/index.html` from the plugin and
starts its bundled Python service on a dynamically selected loopback port.

After installing an updated ZIP, restart DevEco Studio before opening the
**Defect Lens** Tool Window so the new Java adapter and bundled resources are
loaded.

The plugin writes the Python service stdout/stderr and HTTP access log to
`%LOCALAPPDATA%\DefectLens\logs\python-*.log`. Settings and analysis history
are stored in `%LOCALAPPDATA%\DefectLens\user-data.json` and are shared by
future plugin sessions for the current Windows user.
Each embedded workflow stage is prefixed in the log, for example
`[python:generate_dependency_graph.py][stdout]` and
`[python:CodeParser.py]`, followed by its captured print output, duration and
success/failure status. The complete stage sequence is:

```text
generate_dependency_graph.py
DependencyGraph.py
CodeParser.py
doc_meta.py (when enabled; otherwise logged as SKIPPED)
generate_document_func.py
generate_document_file.py
retrieve_files.py
localization_file.py
graph_search_expand.py
localization_func.py
bug_repair.py
```

The preparation stages emit parser, graph, metadata, function-document and
file-document IO. The last five localization stages are the path-independent
embedded equivalents used by the local plugin API; their derived counts,
graph statistics, LLM request status and fallback patch output are written to
the same log without exposing API keys. When an LLM call succeeds, its returned
content is also recorded as one-line JSON (capped at 4,000 characters with a
`[truncated]` suffix when needed); Authorization headers and API keys are never
written to the log. When DeepSeek is configured, the function-document and
file-document stages use its saved URL, key and model for OpenAI-compatible
requests; failed enrichment keeps the local document and stops repeated calls
to the same broken gateway for that preparation task.
