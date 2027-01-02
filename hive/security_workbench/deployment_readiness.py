"""Evaluate manually recorded deployment observations without contacting a host."""

from __future__ import annotations

import re
from dataclasses import dataclass

UNKNOWN = ("unknown", "尚未核对")
ARCH = (("x64", "x64"), ("arm64", "ARM64"), ("other", "其他架构"))
AUTHORIZATION = (("granted", "有效"), ("denied", "拒绝"), ("expired", "已过期"))
PAGE = (("available", "页面可用"), ("unavailable", "页面不可用"))


@dataclass(frozen=True)
class Observation:
    key: str
    label: str
    hint: str
    choices: tuple[tuple[str, str], ...] = ()
    kind: str = "choice"
    default: str | None = None

    def definition(self) -> dict:
        field = {"key": self.key, "label": self.label, "hint": self.hint, "kind": self.kind}
        if self.kind == "choice":
            field["options"] = [{"value": value, "label": label} for value, label in (UNKNOWN, *self.choices)]
            field["default"] = self.default or "unknown"
        return field


FIELDS = (
    Observation("client_arch", "Windows 客户端架构", "以 Windows 系统信息所列架构为准。", ARCH),
    Observation("package_kind", "安装包类型", "从发布者的发行清单核对包类型。", (
        ("windows_setup", "Windows 安装程序"), ("archive", "压缩归档"), ("other", "其他包类型"),
    )),
    Observation("package_arch", "安装包架构", "以所选 Windows 安装包的发行清单为准。", ARCH),
    Observation("expected_sha256", "发布方 SHA-256", "从独立可信的发行记录取得，填写 64 位十六进制摘要。", kind="sha256"),
    Observation("actual_sha256", "本地文件 SHA-256", "填写已下载的完整安装包实际计算所得的摘要。", kind="sha256"),
    Observation("client_install", "Windows 客户端安装结果", "记录安装向导的完成状态，并核对系统中已出现对应应用。", (
        ("installed", "已完成安装"), ("failed", "安装失败"),
    )),
    Observation("client_launch", "客户端首次启动", "从已安装的应用启动并核对桌面主界面是否可用。", (
        ("ready", "已启动并进入主界面"), ("failed", "启动失败或界面不可用"),
    )),
    Observation("server_profile", "服务端发行配置", "附件所述发行件要求 Linux。本平台原生服务支持 Windows 或 Linux。", (
        ("linux_distribution", "Linux 服务端发行件"), ("native_hive", "蜂巢原生服务"),
    ), default="linux_distribution"),
    Observation("server_os", "服务端操作系统", "从部署环境的资产记录核对。", (
        ("linux", "Linux"), ("windows", "Windows"), ("other", "其他系统"),
    )),
    Observation("connection", "服务端连接", "记录本次维护人员对已授权服务端的连接结果。", (
        ("reachable", "连接成功"), ("unreachable", "连接失败"),
    )),
    Observation("authentication", "维护身份认证", "仅选择认证结果，凭据留在原凭据管理系统。", (
        ("accepted", "认证成功"), ("denied", "认证失败"),
    )),
    Observation("authorization_before", "重启前应用授权", "核对应用正式授权记录中的有效状态。", AUTHORIZATION),
    Observation("page_before", "重启前应用入口", "在同一服务实例核对预期应用页面。", PAGE),
    Observation("restart_confirmed", "同一服务的受控重启", "依据本次维护记录，确认两次采样针对同一部署目标并在期间实际完成受控重启。", (
        ("observed", "已确认受控重启"), ("not_observed", "未实施受控重启"),
    )),
    Observation("instance_before", "重启前服务实例 UUID", "来自服务启动日志，每次进程启动生成新 UUID。", kind="uuid"),
    Observation("instance_after", "重启后服务实例 UUID", "使用同一服务的新启动记录，固定机器 ID 不能用于此项。", kind="uuid"),
    Observation("authorization_after", "重启后应用授权", "重新从应用核对当前授权。", AUTHORIZATION),
    Observation("page_after", "重启后应用入口", "再次打开同一服务的预期应用页面。", PAGE),
    Observation("smoke_after", "重启后关键功能", "选择一项代表性只读业务操作，核对实际结果。", (
        ("passed", "功能验证通过"), ("failed", "功能验证失败"),
    )),
)
FIELD_BY_KEY = {field.key: field for field in FIELDS}
HEX = re.compile(r"[a-fA-F0-9]{64}")
UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")


def deployment_catalogue() -> dict:
    return {
        "schema_version": 1,
        "source": "manual_observations",
        "fields": [field.definition() for field in FIELDS],
    }


def _observations(body: dict) -> dict[str, str]:
    if type(body) is not dict or len(body) > len(FIELDS) or any(key not in FIELD_BY_KEY for key in body):
        raise ValueError("部署观察仅接受表单列出的字段。")
    normalized = {}
    for key, value in body.items():
        field = FIELD_BY_KEY[key]
        if type(value) is not str:
            raise ValueError(f"请检查“{field.label}”的输入类型。")
        if field.kind == "choice":
            if value != "unknown" and value not in {option[0] for option in field.choices}:
                raise ValueError(f"请选择“{field.label}”的有效选项。")
            if value != "unknown":
                normalized[key] = value
        else:
            pattern = HEX if field.kind == "sha256" else UUID
            if not pattern.fullmatch(value):
                raise ValueError(f"请检查“{field.label}”的格式。")
            if field.kind == "uuid" and value == "00000000-0000-0000-0000-000000000000":
                raise ValueError("服务实例 UUID 不能使用空标识。")
            normalized[key] = value.lower()
    return normalized


def _stage(key, label, status, code, guidance):
    return {"key": key, "label": label, "status": status, "code": code, "guidance": guidance}


def _package(values):
    key, label = "package", "Windows 安装包选择"
    package = values.get("package_kind")
    client, artifact = values.get("client_arch"), values.get("package_arch")
    if package in {"archive", "other"}:
        return _stage(key, label, "failed", "package_type", "到可信发行页选择标有 Windows 安装程序的发行件。")
    if "other" in (client, artifact) or (client and artifact and client != artifact):
        return _stage(key, label, "failed", "architecture", "核对受支持的 x64 或 ARM64 安装程序与客户端架构是否一致。")
    if not all((package, client, artifact)):
        return _stage(key, label, "unknown", "missing", "补充系统架构、安装包类型及发行件架构。")
    return _stage(key, label, "passed", "compatible", "记录的 Windows 安装程序与客户端架构一致。")


def _integrity(values):
    key, label = "integrity", "发行包完整性"
    expected, actual = values.get("expected_sha256"), values.get("actual_sha256")
    if not expected or not actual:
        return _stage(key, label, "unknown", "missing_digest", "需同时提供发布方可信摘要和本地文件摘要。")
    if expected != actual:
        return _stage(key, label, "failed", "digest_mismatch", "隔离当前文件，重新核对发行版本、来源及下载完整性。")
    return _stage(key, label, "passed", "digest_match", "录入的两份摘要一致，发布者身份仍依赖原发行记录。")


def _result_for(values, key, label, accepted, success, failures, pending):
    value = values.get(key)
    if value is None:
        return _stage(key, label, "unknown", "missing", pending)
    if value == accepted:
        return _stage(key, label, "passed", accepted, success)
    return _stage(key, label, "failed", value, failures[value])


def _authorization(values, key, label):
    return _result_for(values, key, label, "granted", "本次观察记录应用授权有效。",
                       {"denied": "请由管理员核对正式授权与所属环境后再验收。", "expired": "请通过正式渠道续期，再记录一次验收。"},
                       "补充应用授权结果，页面可访问不能代替授权记录。")


def _page(values, key, label):
    return _result_for(values, key, label, "available", "本次观察记录预期应用页面可用。",
                       {"unavailable": "核对服务状态、入口配置及浏览器所显示的应用。"}, "补充应用页面的实际访问结果。")


def _server(values, profile):
    key, label = "server_os", "发行配置与服务端系统"
    os_name = values.get("server_os")
    if os_name == "other":
        return _stage(key, label, "failed", "other", "请核对本次发行配置支持的服务端系统。")
    if profile == "unknown" or not os_name:
        return _stage(key, label, "unknown", "missing", "补充服务端发行配置及操作系统。")
    if profile == "linux_distribution" and os_name != "linux":
        return _stage(key, label, "failed", "windows", "此 Linux 服务端发行件需要 Linux 环境。")
    description = "系统与所选蜂巢原生服务配置相符。" if profile == "native_hive" else "已记录与 Linux 发行件相符的系统。"
    return _stage(key, label, "passed", os_name, description)


def _restart(values):
    key, label = "restart", "服务重启记录"
    before, after = values.get("instance_before"), values.get("instance_after")
    if values.get("restart_confirmed") == "not_observed":
        return _stage(key, label, "failed", "restart_not_performed", "尚未实施本次受控重启，请在维护窗口中复核。")
    if before and after and before == after:
        return _stage(key, label, "failed", "instance_unchanged", "两次记录指向同一启动实例，请核对重启记录及实例标识来源。")
    if not before or not after:
        return _stage(key, label, "unknown", "missing_instance", "补充同一服务重启前后的启动实例 UUID。")
    if values.get("restart_confirmed") != "observed":
        return _stage(key, label, "unknown", "restart_unconfirmed", "两个进程实例可能同时存在，需核对同一目标的受控重启记录。")
    return _stage(key, label, "passed", "instance_changed", "人工核对了同一目标的受控重启，且两份启动记录的实例 UUID 不同。")


def evaluate_deployment(body: dict) -> dict:
    values = _observations(body)
    stages = [
        _package(values),
        _integrity(values),
        _result_for(values, "client_install", "客户端安装", "installed", "已记录安装程序完成且已找到对应应用。",
                    {"failed": "核对发行包系统要求、安装日志及安装目录权限。"}, "核对安装完成状态及系统中的应用。"),
        _result_for(values, "client_launch", "首次桌面启动", "ready", "已记录桌面主界面可用。",
                    {"failed": "核对启动日志与所需运行库，记录桌面界面是否就绪。"}, "实际打开客户端并确认桌面主界面。"),
        _server(values, body.get("server_profile", "linux_distribution")),
        _result_for(values, "connection", "维护连接", "reachable", "维护人员记录连接成功。",
                    {"unreachable": "请管理员核对服务地址、端口、维护窗口及网络策略。"}, "补充维护连接的观察结果。"),
        _result_for(values, "authentication", "维护身份认证", "accepted", "维护人员记录身份认证成功。",
                    {"denied": "请核对账号有效期、登录方式和正式凭据的绑定关系。"}, "补充认证结果。"),
        _authorization(values, "authorization_before", "重启前授权"),
        _page(values, "page_before", "重启前入口"),
        _restart(values),
        _authorization(values, "authorization_after", "重启后授权"),
        _page(values, "page_after", "重启后入口"),
        _result_for(values, "smoke_after", "重启后功能验收", "passed", "维护人员已核对关键功能。",
                    {"failed": "请在应用维护流程中核对关键功能的预期输出与实际结果。"}, "请记录一次实际业务操作的验收结果。"),
    ]
    statuses = {stage["status"] for stage in stages}
    if "failed" in statuses:
        status, summary = "failed", "人工记录中存在失败项，请按对应阶段排查。"
    elif "unknown" in statuses:
        status, summary = "unknown", "人工记录尚不完整，需补充未核对项。"
    else:
        status, summary = "passed", "本次人工提供的部署观察均满足核对条件。"
    return {
        "schema_version": 1, "source": "manual_observations", "independently_verified": False,
        "status": status, "summary": summary, "stages": stages,
    }
