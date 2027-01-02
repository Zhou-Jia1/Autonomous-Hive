"""Stable operator hints. Never return provider response bodies, headers, URLs or exception text."""

from hive.provider import ProviderError

_CODES = {
    "capability_unsupported": "当前模型不支持本次输入或工具调用，请切换支持该能力的模型。",
    "context_limit": "本轮上下文过长，请减少附件或拆分问题。",
    "provider_config": "模型配置无效，请检查地址、模型和接口格式。",
    "context_format": "模型请求的消息格式不兼容，请检查接口格式。",
    "tool_format": "模型返回的工具调用格式不完整，未执行这次调用。",
    "tool_arguments": "模型生成的工具参数未通过校验，未执行这次调用。",
    "stream_format": "模型服务未按约定返回流式数据，请检查接口格式。",
    "stream_limit": "模型输出超过接收范围，请缩短单次回复。",
    "stream_incomplete": "模型回复流提前中断，可以从已保存的进度继续。",
    "upstream_error": "模型服务在生成回复时返回错误，请稍后继续。",
    "connect": "未能建立模型连接，请检查模型服务地址和网络。",
    "timeout": "等待模型服务超时，可以稍后继续。",
    "transport": "模型连接中断，请检查网络后继续。",
    "unavailable": "模型请求未完成，请稍后继续。",
}

_HTTP = {
    400: "模型服务拒绝了请求，请检查模型、接口格式和工具兼容性。",
    401: "模型服务认证失败，请检查模型密钥。",
    402: "模型服务要求付费，请检查账户余额和额度。",
    403: "模型服务拒绝访问，请检查账号是否有该模型的使用权。",
    404: "模型服务找不到请求的接口或模型，请核对地址和模型名称。",
    405: "模型服务不支持当前请求方式，请检查接口地址。",
    408: "模型服务请求超时，请稍后继续。",
    413: "发送给模型的内容过大，请缩减上下文或附件。",
    422: "模型服务无法处理请求，请检查消息和工具格式。",
    429: "模型服务限流或额度已用尽，请稍后继续或检查额度。",
}


def failure_code(error: ProviderError) -> str:
    status = error.status_code
    if type(status) is int and 300 <= status <= 599:
        return f"http_{status}"
    return error.code if error.code in _CODES else "unavailable"


def model_notice(code: str) -> str:
    if isinstance(code, str) and len(code) == 8 and code.startswith("http_") and code[5:].isascii() and code[5:].isdigit():
        status = int(code[5:])
        if 300 <= status <= 599:
            fallback = ("模型服务暂时不可用，请稍后继续。" if status >= 500 else
                        "模型服务返回了重定向，请核对接口地址。" if status < 400 else
                        "模型服务拒绝了请求，请检查连接配置。")
            return f"HTTP {status} · " + _HTTP.get(status, fallback)
    return _CODES.get(code, _CODES["unavailable"]) if isinstance(code, str) else _CODES["unavailable"]
