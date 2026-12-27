"""One extensible catalogue for built-ins, tested capabilities and scoped MCP tools."""

import importlib.util
import re
import shutil
from collections import Counter

CATEGORIES = {
    "security": {"label": "安全测试", "terms": "security audit evidence finding 安全 测试 审计 证据 覆盖 漏洞 候选"},
    "research": {"label": "联网研究", "terms": "search web news research 网页 搜索 新闻 调查 资料"},
    "files": {
        "label": "文件与归档",
        "terms": "file directory search copy move patch zip archive 文件 目录 搜索 复制 修改 压缩 解压",
    },
    "data": {
        "label": "数据与表格",
        "terms": "data csv excel xlsx sqlite sql table statistics 数据 表格 分析 统计 查询",
    },
    "documents": {
        "label": "文档与报告",
        "terms": "document pdf word docx report read write 文档 报告 阅读 生成",
    },
    "integration": {
        "label": "服务与业务接口",
        "terms": "http api service integration system crm erp 服务 接口 业务 集成",
    },
    "development": {
        "label": "编码与工程交付",
        "terms": "python code coding git swarm process build test 编程 编码 开发 工程 代码 执行 构建 测试 交付",
    },
    "utilities": {"label": "转换与校验", "terms": "json hash transform convert validate 转换 校验 摘要"},
    "discovery": {
        "label": "能力发现与扩展",
        "terms": "capability tool discover create extend 能力 工具 发现 扩展",
    },
    "mcp": {"label": "MCP 外部工具", "terms": "mcp external connector 外部 连接 工具"},
}
CORE = {
    "web.search": ("联网搜索", "research"),
    "web.read": ("网页正文阅读", "research"),
    "image.ocr": ("图片文字识别 OCR", "documents"),
    "files.read": ("读取文本文件", "files"),
    "files.write": ("写入文本文件", "files"),
    "files.list": ("列出任务文件", "files"),
    "artifacts.read": ("读取黑板证据", "research"),
    "evidence.search": ("检索已有证据", "research"),
    "http.request": ("授权 HTTP 调用", "integration"),
    "http.download": ("下载远程文件", "integration"),
    "json.query": ("JSON 路径查询", "utilities"),
    "python.run": ("隔离 Python 执行", "development"),
    "process.run": ("隔离命令执行", "development"),
    "capabilities.propose": ("提议并注册新能力", "discovery"),
    "capabilities.evaluate": ("真实验证并启用能力", "discovery"),
}
SUMMARIES = {
    "materials.list": "查看当前任务宇宙中上传的附件及完整性信息。",
    "materials.copy": "将附件复制到工蜂自己的工作区，原件独立保存。",
    "knowledge.search": "检索任务允许使用的知识资料，返回正文片段、页码与来源引用。",
    "knowledge.read": "按片段 ID 展开知识引用，并重新检查来源权限和完整性。",
    "web.search": "搜索当前公开网页，支持按域名查找官方来源。",
    "web.read": "读取网页正文、来源链接及页面声明的发布日期。",
    "image.ocr": "识别公开图片或任务图片中的中英文文字，保存原图校验值和文字坐标，供核验表格。",
    "files.read": "读取任务工作区中的 UTF-8 文本文件。",
    "files.write": "写入文本、代码、Markdown 和结构化数据文件。",
    "files.list": "列出当前任务工作区内可用的文件。",
    "files.stat": "查看文件大小、修改时间及 SHA-256 校验值。",
    "files.search": "按关键词检索文件内容，返回文件路径、行号及匹配片段。",
    "files.patch": "用精确文本锚点修改文件，匹配数量不符时停止修改。",
    "files.copy": "在任务工作区内复制文件，覆盖已有文件需要明确指定。",
    "files.move": "在任务工作区内移动或重命名文件。",
    "artifacts.read": "按需展开同一任务宇宙中的产物与工具证据。",
    "table.read": "分页读取 CSV 或 Excel 工作表，保留表头与行数据。",
    "table.write": "将结构化行数据生成 CSV 或 Excel 文件，文本按字面值写入。",
    "table.query": "用 SQL 对 CSV / Excel 表格做筛选、分组、排序、关联和统计分析。",
    "database.query": "对任务工作区中的 SQLite 数据库执行有时间及行数限制的只读查询。",
    "document.read": "提取 PDF、Word、文本及 Markdown 内容；扫描 PDF 需要另接 OCR 能力。",
    "document.create": "从标题和章节生成支持中文的 PDF 或 Word 报告。",
    "archive.pack": "选择任务文件或目录，生成 ZIP 压缩包。",
    "archive.unpack": "校验成员路径与体积后，在任务工作区解压 ZIP。",
    "hash.compute": "计算文本或文件的 SHA-256 / SHA-512 摘要，用于证据校验。",
    "http.request": "在授权域名和凭据范围内调用远程业务接口。",
    "http.download": "流式下载远程文件，避免把大型数据放入模型上下文。",
    "json.query": "按路径提取 JSON 字段或数组中的数据。",
    "python.run": "在隔离环境运行 Python，适合定制计算与数据处理。",
    "process.run": "在隔离环境运行命令、构建和测试。",
    "capabilities.propose": "根据当前任务提议带契约和测试案例的新能力。",
    "capabilities.evaluate": "按任务授权运行候选能力的真实测试，通过后启用并复用。测试可能产生实际副作用。",
    "capabilities.search": "根据任务意图检索授权范围内的能力，并挂载匹配的调用契约。",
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
        requirements.append({"name": "Docker 并行编码镜像 hive-swarm:633eab4", "ready": bool(shutil.which("docker"))})
    if item["name"] == "image.ocr":
        from hive.ocr import executable

        requirements.append({"name": "Windows OCR 与对应语言包", "ready": executable() is not None})
    if (
        item["name"] in {"python.run", "process.run"}
        or item.get("executor_kind") == "python"
        or item.get("mcp_transport") == "stdio"
    ):
        requirements.append({"name": "Docker 执行环境", "ready": bool(shutil.which("docker"))})
    modules = {
        "document.read": [("pypdf", "PDF 解析器"), ("docx", "Word 解析器")],
        "document.create": [("reportlab", "PDF 生成器"), ("docx", "Word 生成器")],
        "table.read": [("openpyxl", "Excel 处理器")],
        "table.write": [("openpyxl", "Excel 处理器")],
        "table.query": [("openpyxl", "Excel 处理器")],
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
        "usage_window": "最近 5000 条当前身份可见的操作",
    }
