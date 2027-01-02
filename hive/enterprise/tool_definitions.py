"""Discoverable exact enterprise tools; a definition never grants authority."""
from hive.enterprise.tool_models import TOOL_INPUTS

TITLES = {
    "enterprise.supplier.options": "查看供应商业务选项",
    "enterprise.supplier.summary": "读取供应商治理概况",
    "enterprise.supplier.eligibility": "核对供应商新增业务资格",
    "enterprise.supplier.source.read": "读取供应商治理来源",
    "enterprise.supplier.source.preview": "预览供应商治理提案",
    "enterprise.supplier.source.create": "创建供应商治理提案",
    "enterprise.supplier.command.status": "恢复供应商原请求结果",
    "enterprise.materials.list": "列出业务来源原件",
    "enterprise.materials.read": "读取业务原件",
    "enterprise.materials.attach": "关联任务材料到业务提案",
    "enterprise.materials.status": "恢复业务原件上传结果",
    "enterprise.review.submit": "提交指定人工审批",
    "enterprise.review.read": "查看业务审批进度",
    "enterprise.review.status": "恢复原审批提交结果",
    "enterprise.supplier.source.apply": "应用已审批供应商提案",
}
SUMMARIES = {
    "enterprise.supplier.options": "只显示当前任务委托范围内的可读主档、采购和治理选项。",
    "enterprise.supplier.summary": "重核当前权限后读取已绑定供应商的资质、准入、风险和未结概况。",
    "enterprise.supplier.eligibility": "查询正式新增业务资格；查询结果不替代真实交易金额和数量的准入校验。",
    "enterprise.supplier.source.read": "读取已绑定来源的当前业务内容，核对首次依据与当前权限。",
    "enterprise.supplier.source.preview": "按正式业务契约预览提案，不创建来源或登记事实。",
    "enterprise.supplier.source.create": "按可持续引用的intent_id创建提案；相同意图使用相同原请求，不表示已经生效。",
    "enterprise.supplier.command.status": "使用原intent_id查询已发出请求；未知结果不换新意图重复创建。",
    "enterprise.materials.list": "读取已绑定来源的当前可读原件元数据。",
    "enterprise.materials.read": "校验实际原件并按页读取；不自动复制到普通任务工作区。",
    "enterprise.materials.attach": "校验本任务真实材料或生成文件，再关联到未提交提案；生成说明不冒充官方证明。",
    "enterprise.materials.status": "核对原上传意图，不使用新上传键重做未知请求。",
    "enterprise.review.submit": "提交委托中固定的人工审批定义；等待审核时停止重复提交，工具不能代替审核人批准。",
    "enterprise.review.read": "读取本委托来源的实际审批状态，批准、拒绝和待审分别处理。",
    "enterprise.review.status": "按原提交意图恢复确切流程，不按相似标题猜测。",
    "enterprise.supplier.source.apply": "仅在当前委托单独允许生效且指定人工审批真实完成后应用；保持原意图恢复。",
}
WRITE_TOOLS = frozenset({"enterprise.supplier.source.create", "enterprise.materials.attach",
                         "enterprise.review.submit", "enterprise.supplier.source.apply"})


def definitions():
    return [{"name": name, "title": TITLES[name], "category": "integration",
             "summary": SUMMARIES[name], "description": SUMMARIES[name],
             "read_only": name not in WRITE_TOOLS,
             "input_schema": model.model_json_schema()}
            for name, model in TOOL_INPUTS.items()]
