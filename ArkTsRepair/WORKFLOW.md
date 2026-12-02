# ArkTsRepair 工作流程文档

## 概述

ArkTsRepair 是一个基于 LLM 的 HarmonyOS/ArkTS 代码 Bug 自动修复系统。系统通过多阶段流水线处理 GitHub Issue，从文件检索到最终生成修复补丁。

在 DevEco Studio 插件中，LLM 服务配置由设置页保存到当前 Windows 用户的
`%LOCALAPPDATA%\DefectLens\user-data.json`，不会写入 ArkTS 项目或安装包；下次打开
插件会自动恢复。Python 服务的阶段输出和 LLM 返回正文（最多 4000 字符）写入
`%LOCALAPPDATA%\DefectLens\logs\python-*.log`，日志不会包含 Authorization/API Key。

---

## 快速开始

### 第一次使用（完整设置）

```bash
# 1. 安装依赖 python 3.9+
pip install tree-sitter openai pyarrow pillow tiktoken networkx pyvis matplotlib tqdm

# 2. 编译 ArkTS 解析器（只需一次）
python build.py

# 3. 生成依赖图谱（用于主流程）
python generate_dependency_graph.py  # 生成 repo_graph/*.json（包含函数级关系）

# 4. 如果需要运行 doc_meta.py，先生成它的输入文件
python CodeParser.py         # 生成 code_structure/*.json
python DependencyGraph.py    # 生成 dependency_graph/*.json
python doc_meta.py           # 生成 repo_doc_meta/*.jsonl

# 5. 生成函数级文档（用于文件级文档和函数上下文）
python generate_document_func.py   # 生成 repo_document_func/*.txt

# 6. 生成项目文档（用于文件检索和定位阶段）
python generate_document_file.py   # 生成 doc_content/*.txt

# 7. 处理 Issue（使用 Python API）
# 见下方"运行完整流程示例"
```


## 完整工作流程

```
[前置步骤：一次性设置]
    ↓
build.py → 编译 Tree-sitter ArkTS 解析器
    ↓
    生成 build/my-languages.so
    ↓
[0. 准备阶段：每个项目运行一次]
    ↓
generate_dependency_graph.py → 生成依赖图谱（文件级 + 函数级）
    ↓
    生成 repo_graph/{repo}.json
    ↓
    （可选分支：用于 doc_meta.py）
    ↓
CodeParser.py → 解析代码结构（生成 code_structure/*.json）
    ↓
DependencyGraph.py → 解析 import 关系（生成 dependency_graph/*.json）
    ↓
doc_meta.py → 生成函数调用元数据（生成 repo_doc_meta/*.jsonl）
    ↓
    （主流程继续）
    ↓
generate_document_func.py → 生成函数级文档
    ↓
    生成 repo_document_func/{repo}/{id}/*.txt
    ↓
generate_document_file.py → 生成代码文档
    ↓
    生成 doc_content/{repo}/{id}/*.txt
    ↓
[1. 文件检索阶段：每个 Issue 运行]
    ↓
retrieve_files.py → LLM 检索相关文件
    ↓
[2. 文件定位阶段]
    ↓
localization_file.py → 精确定位可疑文件
    ↓
[3. 图扩展阶段]
    ↓
graph_search_expand.py → 基于图谱扩展相关文件
    ↓
[4. 函数定位阶段]
    ↓
localization_func.py → 定位具体函数/类
    ↓
[5. 修复生成阶段]
    ↓
bug_repair.py → 生成修复补丁
```

## 阶段 0：准备阶段（每个项目运行一次）

### 0.1 生成依赖图谱（主流程必需）

**文件：** `generate_dependency_graph.py`

**功能：** 解析代码文件，构建完整的依赖关系图谱（文件级 + 函数级）。

**依赖：**
- `build/my-languages.so` - 编译好的 ArkTS 解析器
- **注意：** 该脚本是独立实现，不导入 `DependencyGraph.py`

**输入：**
- 源代码文件（.ets, .ts）
- 项目根目录路径

**输出：**
- JSON 格式图谱（`repo_graph/{repo_name}_{repo_id}.json`）

**运行示例：**
```bash
# 首先确保已经编译了 Tree-sitter 解析器
python build.py

# 然后生成依赖图谱
python generate_dependency_graph.py
```

**处理流程：**
```python
1. 使用 Tree-sitter 解析每个文件
2. 提取 import 语句（DEPENDS_ON 关系）
3. 解析类、函数、接口定义（创建节点）
4. 分析函数调用（CALLS 关系）
5. 分析继承关系（EXTENDS 关系）
6. 分析引用关系（REFERENCES 关系）
7. 保存为 JSON 图谱
8. 自动过滤测试文件
```

**图谱结构：**
```json
{
  "nodes": [
    {
      "data": {
        "id": "entry/src/main/ets/pages/Index.ets",
        "type": "file",
        "name": "Index.ets"
      }
    },
    {
      "data": {
        "id": "entry/src/main/ets/pages/Index.ets:build",
        "type": "function",
        "name": "build",
        "code_snippet": "..."
      }
    }
  ],
  "edges": [
    {
      "data": {
        "source": "entry/src/main/ets/pages/Index.ets",
        "target": "entry/src/main/ets/common/Constants.ets",
        "relation": "DEPENDS_ON"
      }
    }
  ]
}
```

**关系类型：**
- `DEPENDS_ON` - 文件依赖（import）
- `CALLS` - 函数调用
- `EXTENDS` - 类继承
- `IMPLEMENTS` - 接口实现
- `REFERENCES` - 引用关系
- `CONTAINS` - 包含关系（文件包含类/函数）

**节点类型：**
- `folder` - 文件夹节点
- `file` - 文件节点
- `function` - 函数节点
- `class` - 类节点
- `variable` - 变量节点

---

### 0.2 生成函数级文档（主流程必需）

**文件：** `generate_document_func.py`

**功能：** 根据 `doc_meta.py` 生成的函数/类结构，为每个函数或类生成函数级文档，供后续文件级文档和定位阶段使用。

**输入：**
- 函数/类元数据（`repo_doc_meta/{repo_name}/{repo_id}.jsonl`）
- ArkTS 源代码

**输出：**
- 函数级文档（`repo_document_func/{repo_name}/{repo_id}/*.txt`）

**运行示例：**
```bash
python generate_document_func.py
```

插件内置 API 会在此阶段生成路径无关的本地函数文档；没有配置 LLM 时也会保留源码上下文，不阻塞后续文件文档生成。

---

### 0.3 生成代码文档（主流程必需）

**文件：** `generate_document_file.py`

**功能：** 为仓库中的每个代码文件生成结构化文档。

**依赖：**
- `repo_document_func/` - 预先生成的函数级文档（需要单独准备）
- `dependency_graph/*.json` 或 `repo_doc_meta/*.jsonl` - 用于获取导入信息

**输入：**
- 函数级文档（`repo_document_func/{repo_name}/{repo_id}/*.txt`）
- 依赖信息（`dependency_graph/` 或 `repo_doc_meta/`）

**输出：**
- 文档文件（`doc_content/{repo_name}/{repo_id}/{文件名}.txt`）

**文档结构：**
```
## File Overview
文件整体功能描述

## Core Functionalities
核心功能列表

## Key Variables and Constants
关键变量和常量

## Code Structure
### Imports
### Classes
### Functions
### Exports
```

**运行示例：**
```bash
# 确保已经有函数级文档
# 然后生成文件级文档
python generate_document_file.py
```

---

### 0.4 生成函数调用元数据

**文件：** `doc_meta.py`

**功能：** 生成函数调用和导入关系的元数据文件。

**依赖关系：**
```
CodeParser.py (生成 code_structure/*.json)
    ↓
DependencyGraph.py (生成 dependency_graph/*.json)
    ↓
doc_meta.py (生成 repo_doc_meta/*.jsonl)
```

**为什么是可选的：**
- 主流程使用 `generate_dependency_graph.py` 生成的 `repo_graph/*.json`（更完整）
- `doc_meta.py` 提供更细粒度的函数级别依赖分析
- 用于函数调用链分析、跨文件函数引用追踪等高级场景

**运行步骤：**
```bash
# 步骤1：运行 CodeParser.py 生成代码结构
python CodeParser.py
# 输出: code_structure/{repo}.json

# 步骤2：运行 DependencyGraph.py 生成依赖图谱
python DependencyGraph.py
# 输出: dependency_graph/{repo}.json

# 步骤3：运行 doc_meta.py 生成元数据
python doc_meta.py
# 输出: repo_doc_meta/{repo_name}/{repo_id}.jsonl
```

**输出格式：**
```json
{
  "file_name": "entry/src/main/ets/pages/Index.ets",
  "node_meta": [
    {
      "type": "Function",
      "class_or_function": {
        "name": "aboutToAppear",
        "content": "aboutToAppear() { ... }",
        "node_type": "function_declaration"
      },
      "import": [
        {
          "file": "entry/src/main/ets/common/Constants.ets",
          "function": {
            "name": "APP_NAME",
            "content": "export const APP_NAME = 'MyApp';",
            "node_type": "lexical_declaration"
          }
        }
      ]
    }
  ]
}
```

---

## 阶段 1：文件检索阶段

**文件：** `retrieve_files.py`

**功能：** 使用 LLM 从整个代码库中检索与 Issue 相关的文件。

**输入：**
- GitHub Issue 描述
- （可选）Issue 附带的截图
- 代码文档（来自阶段 0.1）

**处理流程：**
```python
1. 读取 Issue 描述和截图
2. 提取关键词（中文）
3. 基于关键词过滤候选文件
4. 调用 LLM 分析文件相关性
5. 返回 Top-K 相关文件列表
```

**输出：**
- 检索到的文件路径列表（已过滤测试文件）

**Prompt 语言：** 中文

**测试文件过滤：**
- 过滤 `src/test/`, `src/ohosTest/` 目录
- 过滤 `.test.ets`, `.test.ts` 后缀文件

**运行示例：**
```python
from retrieve_files import retrieve_files_with_llm

retrieved_files = retrieve_files_with_llm(
    issue_description="应用启动时崩溃",
    screenshots=["screenshot1.png"],
    repo_name="example/repo",
    repo_id="12345"
)
```

---

## 阶段 2：文件定位阶段

**文件：** `localization_file.py`

**功能：** 从检索到的文件中精确定位最可疑的文件。

**输入：**
- GitHub Issue 描述
- Issue 截图
- 检索到的文件列表（来自阶段 1）
- 文件文档内容

**处理流程：**
```python
1. 过滤测试文件
2. 根据文件数量动态选择文档详细程度：
   - ≤ 50 个文件：使用 File Overview + Core Functionalities
   - > 50 个文件：仅使用 File Overview
3. 构建分析 prompt（中文）
4. 调用 LLM 进行相关性分析
5. 返回 Top-5 可疑文件
```

**核心函数：**
```python
analyze_suspicious_files_direct(
    problem_statement,      # Issue 描述
    image_assets,          # 截图列表
    retrieved_files_list,  # 检索文件列表
    repo_name,
    repo_id,
    doc_content_dir,
    file_count_threshold=50
)
```

**输出格式（JSON）：**
```json
{
  "analysis": {
    "problem_understanding": "问题理解...",
    "key_concepts": ["概念1", "概念2"],
    "file_analysis": [...]
  },
  "top_5_files": [
    {
      "file_path": "entry/src/main/ets/pages/Index.ets",
      "relevance_score": 95,
      "reason": "包含崩溃相关的初始化逻辑"
    }
  ]
}
```

**Prompt 语言：** 中文

**运行示例：**
```python
from localization_file import analyze_suspicious_files_direct

result, prompt_tokens, completion_tokens, total_tokens, all_paths = \
    analyze_suspicious_files_direct(
        problem_statement="应用启动崩溃",
        image_assets=["data:image/png;base64,..."],
        retrieved_files_list=retrieved_files,
        repo_name="example/repo",
        repo_id="12345",
        doc_content_dir="doc_content"
    )
```

---

## 阶段 3：图扩展阶段

**文件：** `graph_search_expand.py`

**功能：** 基于依赖图谱扩展相关文件，发现间接相关的代码。

**输入：**
- 可疑文件列表（来自阶段 2）
- 依赖图谱（来自阶段 0.1）

**处理流程：**
```python
1. 加载依赖图谱
2. 对每个可疑文件：
   a. 查找直接依赖（DEPENDS_ON）
   b. 查找被依赖关系（反向边）
   c. 查找函数调用关系（CALLS）
   d. 查找继承关系（EXTENDS）
3. 合并去重
4. 过滤测试文件
```

**扩展策略：**
- **1-hop 扩展**：直接相邻的文件
- **关系过滤**：只关注强相关关系（DEPENDS_ON, CALLS, EXTENDS）
- **测试过滤**：排除测试文件

**输出：**
- 扩展后的文件列表

**运行示例：**
```python
from graph_search_expand import expand_files_by_graph

expanded_files = expand_files_by_graph(
    suspicious_files=["entry/src/main/ets/pages/Index.ets"],
    graph_path="repo_graph/example_repo_12345.json"
)
```

---

## 阶段 4：函数定位阶段

**文件：** `localization_func.py`

**功能：** 在文件内定位具体的函数、类或方法。

**输入：**
- GitHub Issue 描述
- Issue 截图
- 可疑文件列表（来自阶段 2）
- 图扩展文件列表（来自阶段 3）
- PR 相关文件列表（可选）
- 函数级文档

**处理流程：**
```python
1. 分类文件来源（可疑文件、图扩展文件、PR 文件）
2. 读取函数级文档
3. 构建分析 prompt（中文）
4. 调用 LLM 分析函数相关性
5. 返回 Top-10 函数/类
```

**核心函数：**
```python
analyze_function_level(
    problem_statement,
    image_assets,
    suspicious_files,      # 可疑文件
    graph_retrieved_files, # 图扩展文件
    pr_related_files,      # PR 相关文件
    repo_name,
    repo_id,
    func_doc_dir
)
```

**输出格式（JSON）：**
```json
{
  "analysis": {
    "problem_understanding": "问题理解...",
    "key_concepts": ["概念1", "概念2"],
    "file_function_analysis": [...],
    "cross_file_dependencies": "跨文件依赖分析..."
  },
  "top_functions": [
    {
      "file_path": "entry/src/main/ets/pages/Index.ets",
      "function_name": "aboutToAppear",
      "relevance_score": 98,
      "reason": "应用启动时的初始化函数"
    }
  ]
}
```

**Prompt 语言：** 中文

**运行示例：**
```python
from localization_func import analyze_function_level

result, prompt_tokens, completion_tokens, total_tokens = \
    analyze_function_level(
        problem_statement="应用启动崩溃",
        image_assets=["data:image/png;base64,..."],
        suspicious_files=top_5_files,
        graph_retrieved_files=expanded_files,
        pr_related_files=[],
        repo_name="example/repo",
        repo_id="12345",
        func_doc_dir="function_docs"
    )
```

---

## 阶段 5：修复生成阶段

**文件：** `bug_repair.py`

**功能：** 基于定位结果生成 Bug 修复补丁。

**输入：**
- GitHub Issue 描述
- Issue 截图
- 定位的函数/类列表（来自阶段 4）
- 依赖图谱（来自阶段 0.1）
- 源代码文件

**处理流程：**
```python
1. 从图谱中提取相关代码片段
2. 分析文件间依赖关系
3. 确定修复顺序（拓扑排序）
4. 对每个文件生成修复：
   a. 构建上下文（依赖代码）
   b. 调用 LLM 生成修复
   c. 验证修复格式
5. 返回完整补丁
```

**核心类：**
```python
class GraphSearcher:
    """从图谱中检索代码和关系"""
    
    def get_all_related_code_fragments(file_path, elements)
        """获取文件及其元素的完整代码"""
    
    def extract_file_relationships(suspicious_files)
        """提取文件间关系（imports, calls, inherits, references）"""

class BugRepairAgent:
    """Bug 修复代理"""
    
    def determine_fix_order(files, relationships)
        """确定修复顺序（拓扑排序）"""
    
    def generate_fix_for_file(file_path, issue, context)
        """为单个文件生成修复"""
```

**文件关系提取：**
- **imports** - 文件依赖关系（通过 DEPENDS_ON 边）
- **calls** - 函数调用关系（通过 CALLS 边）
- **inherits** - 继承关系（通过 EXTENDS 边）
- **references** - 引用关系（通过 REFERENCES 边）

**修复顺序决策：**
```python
# 拓扑排序：被依赖的文件先修复
# 例如：B 依赖 A，则先修复 A，再修复 B
A.ets (被依赖) → B.ets (依赖 A) → C.ets (依赖 B)
```

**输出格式（JSON）：**
```json
{
  "fixes": [
    {
      "file_path": "entry/src/main/ets/pages/Index.ets",
      "original_code": "原始代码...",
      "fixed_code": "修复后代码...",
      "explanation": "修复说明...",
      "dependencies": ["Constants.ets"]
    }
  ],
  "fix_order": ["Constants.ets", "Index.ets"],
  "summary": "总体修复说明"
}
```

**Prompt 语言：** 中文

**运行示例：**
```python
from bug_repair import BugRepairAgent

# 1. 初始化图搜索器
searcher = GraphSearcher(graph_data)

# 2. 提取代码和关系
code_fragments = searcher.get_all_related_code_fragments(
    file_path="entry/src/main/ets/pages/Index.ets",
    elements=["aboutToAppear", "Index"]
)

relationships = searcher.extract_file_relationships(suspicious_files)

# 3. 生成修复
agent = BugRepairAgent(graph_data)
fixes = agent.generate_fixes(
    issue_description="应用启动崩溃",
    screenshots=["data:image/png;base64,..."],
    localized_results=top_functions,
    relationships=relationships
)
```

---

---

---

## 运行完整流程示例

```python

# ============================================
# 开始处理 Issue
# ============================================

# 1. 准备阶段（只需运行一次）
python generate_dependency_graph.py  # 生成依赖图谱
python generate_document_func.py     # 生成函数级文档
python generate_document_file.py     # 生成代码文档

# 2. 加载 Issue 数据
issue_description = "应用启动时立即崩溃"
screenshots = ["screenshot1.png"]
repo_name = "example/HarmonyOSApp"
repo_id = "12345"

# 3. 文件检索
from retrieve_files import retrieve_files_with_llm
retrieved_files = retrieve_files_with_llm(
    issue_description, screenshots, repo_name, repo_id
)

# 4. 文件定位
from localization_file import analyze_suspicious_files_direct
file_result, _, _, _, _ = analyze_suspicious_files_direct(
    issue_description, screenshots, retrieved_files, 
    repo_name, repo_id, "doc_content"
)
top_5_files = [f['file_path'] for f in file_result['top_5_files']]

# 5. 图扩展
from graph_search_expand import expand_files_by_graph
expanded_files = expand_files_by_graph(
    top_5_files, f"repo_graph/{repo_name}_{repo_id}.json"
)

# 6. 函数定位
from localization_func import analyze_function_level
func_result, _, _, _ = analyze_function_level(
    issue_description, screenshots,
    top_5_files, expanded_files, [],
    repo_name, repo_id, "function_docs"
)

# 7. 生成修复
from bug_repair import BugRepairAgent
import json

graph_path = f"repo_graph/{repo_name}_{repo_id}.json"
with open(graph_path, 'r', encoding='utf-8') as f:
    graph_data = json.load(f)

agent = BugRepairAgent(graph_data)
fixes = agent.generate_fixes(
    issue_description,
    screenshots,
    func_result['top_functions'],
    {}  # relationships 会自动提取
)

# 8. 输出结果
print("修复顺序:", fixes['fix_order'])
for fix in fixes['fixes']:
    print(f"\n文件: {fix['file_path']}")
    print(f"说明: {fix['explanation']}")
```

---

## 目录结构

运行完整流程后，项目目录结构如下：

```
ArkTsRepair/
├── build/
│   └── my-languages.so          # 编译好的 ArkTS 解析器
├── vendor/
│   └── tree-sitter-arkts/       # ArkTS 语法定义
├── doc_content/                  # 代码文档
│   └── {repo_name}/
│       └── {repo_id}/
│           ├── file1.txt
│           ├── file2.txt
│           └── ...
├── repo_graph/                   # 依赖图谱
│   └── {repo_name}_{repo_id}.json
├── function_docs/                # 函数级文档（可选）
│   └── ...
├── build.py                      # 编译解析器
├── CodeParser.py                 # 代码解析器
├── DependencyGraph.py            # 依赖分析器
├── generate_document_func.py      # 生成函数级文档
├── generate_document_file.py     # 生成文件级文档
├── generate_dependency_graph.py  # 生成图谱
├── retrieve_files.py             # 文件检索
├── localization_file.py          # 文件定位
├── graph_search_expand.py        # 图扩展
├── localization_func.py          # 函数定位
└── bug_repair.py                 # Bug 修复
```
