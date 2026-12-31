"""One extensible catalogue for built-ins, tested capabilities and scoped MCP tools."""

import importlib.util
import re
import shutil
from collections import Counter

CATEGORIES = {
    "security": {"label": "Security testing", "terms": "security audit evidence finding 安全 测试 审计 证据 覆盖 漏洞 候选"},
    "research": {"label": "Web research", "terms": "search web news research 网页 搜索 新闻 调查 资料"},
    "files": {
        "label": "Files and archives",
        "terms": "file directory search copy move patch zip archive 文件 目录 搜索 复制 修改 压缩 解压",
    },
    "data": {
        "label": "Data and spreadsheets",
        "terms": "data csv excel xlsx sqlite sql table statistics 数据 表格 分析 统计 查询",
    },
    "documents": {
        "label": "Documents and reports",
        "terms": "document pdf word docx report read write 文档 报告 阅读 生成",
    },
    "integration": {
        "label": "Services and APIs",
        "terms": "http api service integration system crm erp 服务 接口 业务 集成",
    },
    "development": {
        "label": "Coding and engineering",
        "terms": "python code coding git swarm process build test 编程 编码 开发 工程 代码 执行 构建 测试 交付",
    },
    "utilities": {"label": "Conversion and validation", "terms": "json hash transform convert validate 转换 校验 摘要"},
    "discovery": {
        "label": "Capability discovery and extensions",
        "terms": "capability tool discover create extend 能力 工具 发现 扩展",
    },
    "mcp": {"label": "External MCP tools", "terms": "mcp external connector 外部 连接 工具"},
}
CORE = {
    "web.search": ("Web search", "research"),
    "web.read": ("Read web page", "research"),
    "image.ocr": ("Image OCR", "documents"),
    "files.read": ("Read text file", "files"),
    "files.write": ("Write text file", "files"),
    "files.list": ("List task files", "files"),
    "artifacts.read": ("Read blackboard evidence", "research"),
    "evidence.search": ("Search existing evidence", "research"),
    "http.request": ("Authorized HTTP request", "integration"),
    "http.download": ("Download remote file", "integration"),
    "json.query": ("Query JSON path", "utilities"),
    "python.run": ("Sandboxed Python", "development"),
    "process.run": ("Sandboxed command", "development"),
    "capabilities.propose": ("Propose and register capability", "discovery"),
    "capabilities.evaluate": ("Verify and enable capability", "discovery"),
}
SUMMARIES = {
    "materials.list": "List task attachments and their integrity information.",
    "materials.copy": "Copy an attachment into a worker's workspace while preserving the original.",
    "knowledge.search": "Search authorized knowledge sources for text excerpts, page numbers and references.",
    "knowledge.read": "Expand a reference by snippet ID and recheck access and integrity.",
    "web.search": "Search public pages, optionally filtering by domain for official sources.",
    "web.read": "Read page content, source URL and any publication date declared by the page.",
    "image.ocr": "Extract Chinese and English text from public or task images. Preserve image checksums and text coordinates for table verification.",
    "files.read": "Read a UTF-8 text file from the task workspace.",
    "files.write": "Write text, code, Markdown or structured data to a file.",
    "files.list": "List files in the task workspace.",
    "files.stat": "Inspect file size, modification time and SHA-256 digest.",
    "files.search": "Search file contents by keyword. Return file paths, line numbers and matching excerpts.",
    "files.patch": "Patch a file using exact text anchors. Stop if the match count differs from the expected count.",
    "files.copy": "Copy files within the task workspace. Overwriting an existing file requires explicit permission.",
    "files.move": "Move or rename files within the task workspace.",
    "artifacts.read": "Expand artifacts and tool evidence from this task tree on demand.",
    "table.read": "Read a CSV or Excel sheet in pages, preserving headers and rows.",
    "table.write": "Write structured rows to a CSV or Excel file, treating text as literal values.",
    "table.query": "Filter, group, sort, join and aggregate CSV or Excel data with SQL.",
    "database.query": "Run a read-only query on a workspace SQLite database with time and row limits.",
    "document.read": "Extract content from PDF, Word, text and Markdown files. Scanned PDFs require a separate OCR tool.",
    "document.create": "Create a PDF or Word report from a title and sections, with Chinese text support.",
    "archive.pack": "Bundle selected task files or directories into a ZIP archive.",
    "archive.unpack": "Validate entry paths and sizes before extracting a ZIP in the task workspace.",
    "hash.compute": "Compute SHA-256 or SHA-512 digests of text or files to check evidence.",
    "http.request": "Call a remote API within the authorized domains and credential scope.",
    "http.download": "Stream a remote file to disk to keep large payloads out of the model context.",
    "json.query": "Extract JSON fields or array elements by path.",
    "python.run": "Run Python in an isolated environment for custom computation and data processing.",
    "process.run": "Run commands, builds and tests in an isolated environment.",
    "capabilities.propose": "Propose a new capability with a contract and test cases for the current task.",
    "capabilities.evaluate": "Test a candidate capability under the task grant. Successful tests enable reuse. Tests can have real side effects.",
    "capabilities.search": "Find authorized capabilities for the task and load matching tool contracts.",
}


def metadata(item, source):
    item = dict(item)
    fallback = CORE.get(item["name"], (item["name"], "integration"))
    item.update(
        source=source, title=item.get("title", fallback[0]), category=item.get("category", fallback[1])
    )
    item["summary"] = SUMMARIES.get(item["name"], item.get("description", ""))
    requirements = []
    if item["name"] == "coding.run":
        requirements.append({"name": "Parallel coding Docker image hive-swarm:633eab4", "ready": bool(shutil.which("docker"))})
    if item["name"] == "image.ocr":
        from hive.ocr import executable

        requirements.append({"name": "Windows OCR with the appropriate language packs", "ready": executable() is not None})
    if (
        item["name"] in {"python.run", "process.run"}
        or item.get("executor_kind") == "python"
        or item.get("mcp_transport") == "stdio"
    ):
        requirements.append({"name": "Docker runtime", "ready": bool(shutil.which("docker"))})
    modules = {
        "document.read": [("pypdf", "PDF parser"), ("docx", "Word parser")],
        "document.create": [("reportlab", "PDF generator"), ("docx", "Word generator")],
        "table.read": [("openpyxl", "Excel support")],
        "table.write": [("openpyxl", "Excel support")],
        "table.query": [("openpyxl", "Excel support")],
    }
    for module, title in modules.get(item["name"], []):
        requirements.append({"name": title, "ready": importlib.util.find_spec(module) is not None})
    if source == "mcp":
        item.update(title=f"{item['mcp_server_name']} / {item['mcp_tool_name']}", category="mcp")
    item["requirements"] = requirements
    active = source != "custom" or item.get("status") == "active"
    item["available"] = active and all(requirement["ready"] for requirement in requirements)
    item["availability"] = (
        "ready" if item["available"] else "dependency_missing" if active else item.get("status", "candidate")
    )
    return item


def score(item, query):
    terms = query if isinstance(query, tuple) else query_terms(query)
    title = f"{item.get('title', '')} {item['name']}".lower()
    text = f"{title} {item.get('description', '')} {CATEGORIES.get(item.get('category'), {}).get('terms', '')}".lower()
    return sum(5 if term in title else 1 if term in text else 0 for term in terms)


def search(items, query="", category=None, limit=8):
    terms = query_terms(query)
    ranked = [
        (score(item, terms), item) for item in items if not category or item.get("category") == category
    ]
    ranked = [(rank, item) for rank, item in ranked if rank or not query]
    ranked.sort(key=lambda pair: (-pair[0], pair[1]["name"]))
    return [item for _, item in ranked[:limit]]


def query_terms(query):
    return tuple(dict.fromkeys(re.findall(r"[a-z0-9_.-]+|[\u4e00-\u9fff]", query[:4000].lower())))[:128]


def catalogue_response(tools, principal):
    definitions = tools.definitions(principal)
    operations = tools.store.query("operations", principal, limit=5000, order_by=[("created_at", "desc")])
    calls = Counter(item["name"] for item in operations)
    successes = Counter(item["name"] for item in operations if item["status"] == "completed")
    for item in definitions:
        item["usage"] = {"calls": calls[item["name"]], "completed": successes[item["name"]]}
    return {
        "items": definitions,
        "categories": [{"id": key, "label": value["label"]} for key, value in CATEGORIES.items()],
        "usage_window": "Latest 5,000 actions visible to this account",
    }
