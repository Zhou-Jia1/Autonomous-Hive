"""Private, user-directed work preferences for console conversations.

Only user-authored messages can teach a preference. Repetition produces a
suggestion, never a new grant, tool instruction or background schedule.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from datetime import UTC, datetime

from hive.store import AccessError, NotFoundError
from hive.platform_v1.contracts import PlatformError

from .feature_models import MemoryCreate, Source, aware
from .features import KINDS

_EXPLICIT = re.compile(r"^(?:(?:请|帮我|请帮我)?记住(?:我的偏好|我的习惯|这点|以下内容)?[：:，,\s]*|remember(?: that)?[：:,\s]+)(.+)$", re.I)
_HABIT = re.compile(r"^(?:我(?:的工作习惯是|习惯|偏好|喜欢)|(?:以后|今后|每次|往后)(?:请|都|默认|回答|回复|用|写|做|先)|默认(?:用|以|先|按))")
_SENSITIVE = re.compile(
    r"密码|口令|验证码|密钥|私钥|令牌|身份证|银行卡|密码箱|登录凭据|访问凭证|"
    r"\b(?:bearer|cookie|secret|password|passwd|token|authorization|api[ _-]?key)\b|"
    r"(?:sk-|ghp_|gho_|tvly-|AKIA)[\w-]{6,}|[a-z\d_\-]{30,}|(?:\d[ -]?){10,}|://[^/\s]*@",
    re.I,
)
# A bounded vocabulary turns observed formatting habits into editable suggestions.
# Raw transcripts and identities are never copied into the suggestions.
_PATTERNS = (
    (r"(?:先给|先说|先写|先列|先看)(?:出)?(?:结论|结果|重点)|结论先行", "先给结论，再说明依据。"),
    (r"(?:用|整理成|列成|做成|生成|以)(?:一张)?表格", "比较多个选项时，优先用表格展示。"),
    (r"(?:带上|标注|附上|给出|注明|列出)(?:数据|参考|原始)?(?:出处|来源|链接|引用)", "涉及外部资料时，附上可核查的来源链接。"),
    (r"(?:用|请用|使用|改成)(?:简体)?中文(?:答|回|写|输出|说明|解释)", "优先使用简体中文回复。"),
    (r"简短一点|简洁一点|简短回答|说重点|精简一下|简洁回答", "保持简洁，优先说明关键结果。"),
)


def preference(text: str) -> tuple[str | None, str | None]:
    cleaned = text.strip()
    match = _EXPLICIT.fullmatch(cleaned)
    if not match and not _HABIT.match(cleaned):
        return None, None
    value = (match.group(1) if match else cleaned).strip()
    if not value or len(value) > 400 or "\n" in value or re.search(r"[?？]", value):
        return None, None
    if _SENSITIVE.search(unicodedata.normalize("NFKC", value)):
        return None, "sensitive"
    if not match and not re.search(r"回答|回复|输出|结论|表格|格式|语言|中文|英文|语气|报告|习惯|简洁|偏好|称呼|先给|默认|来源", value):
        return None, None
    return value, "explicit" if match else "habit"


def _terms(text):
    normalized = unicodedata.normalize("NFKC", text[:4000]).casefold()
    words = set(re.findall(r"[a-z0-9_]{2,}", normalized))
    for span in re.findall(r"[\u3400-\u9fff]+", normalized):
        words.update(span[i:i+2] for i in range(len(span) - 1))
    return words


def ranked_memories(features, user, assistant_id, question=""):
    """Private, source-checked references. Rank Chinese text without sending it elsewhere."""
    items = []
    now = datetime.now(UTC)
    # Fetch only this profile, with one read snapshot even for a long-lived account.
    with features.store._read_snapshot() as c:
        features._references(user, assistant_id, c=c)
        for item in features.service._rows(c, user, KINDS["memories"], assistant_id=assistant_id):
            if item.get("deleted_at") or (item.get("expires_at") and aware(item["expires_at"]) <= now):
                continue
            if not features.store._parent_readable(c, item, user):
                continue
            try:
                if item.get("session_id"):
                    features._references(user, assistant_id, item["session_id"], c=c)
                features._source(user, item["source"], assistant_id, item.get("session_id"), c=c)
            except (AccessError, NotFoundError, PlatformError):
                continue
            items.append(item)
    items.sort(key=lambda m: (m["updated_at"], m["id"]), reverse=True)
    if not question:
        return items
    terms = _terms(question)
    # Keep two fresh corrections even if the follow-up contains only "继续".
    matches = sorted(items[2:], key=lambda m: len(terms & _terms(m["content"])) * m["confidence"], reverse=True)
    return items[:2] + matches


def remember_turn(service, c, user, session, message):
    """Commit the memory and its source with the turn, including on retries."""
    value, intent = preference(message["content"])
    if not value:
        return intent
    aid = session["assistant_id"]
    service.lock(c, user, "console-preferences:" + aid)
    for old in service._rows(c, user, KINDS["memories"], assistant_id=aid):
        if not old.get("deleted_at") and not old.get("expires_at") and old["content"] == value:
            return "known"
    data = MemoryCreate(
        assistant_id=aid, content=value,
        # This is the user's own instruction, not a quotation of a generated reply.
        # Point to the private session for authority, keeping provenance separate
        # so reading this turn cannot recursively demand access to itself.
        source=Source(kind="manual", session_id=session["id"]),
    ).model_dump()
    data["source"] = service.features._source(user, data["source"], aid, None, c=c)
    data.update(history=[], deleted_at=None, learned_from=intent, origin_message_id=message["id"])
    service.store._create(c, KINDS["memories"], data, user, "private", None)
    return "saved"


def suggestions(service, user, assistant_id, memories):
    """No second transcript store. Only approved, fixed text can become a suggestion."""
    store = service.store
    content = store._json_text_field("content")
    session = store._json_text_field("session_id")
    counts = Counter()
    with store._read_snapshot() as c:
        rows = c.execute(
            f"SELECT substr({content},1,600) AS excerpt, {session} AS sid FROM documents "
            "WHERE kind='assistant_messages' AND tenant_id=? AND owner_id=? AND "
            + store._json_text_field("assistant_id") + "=? AND " + store._json_text_field("role")
            + "='user' ORDER BY created_at DESC,id DESC LIMIT 80",
            (user.tenant_id, user.user_id, assistant_id),
        )
        allowed = {}
        for row in rows:
            sid = row["sid"]
            if sid not in allowed:
                try:
                    source = service.get_session(user, sid, c=c)
                    allowed[sid] = source.get("console_chat") and not source.get("context")
                except (AccessError, NotFoundError):
                    allowed[sid] = False
            text = row["excerpt"] or ""
            if not allowed[sid] or _SENSITIVE.search(text) or re.search(r"不要|不用|不想|禁止|别用|不再|不可", text):
                continue
            for expression, suggestion in _PATTERNS:
                if re.search(expression, text):
                    counts[suggestion] += 1
    seen = {m["content"] for m in memories}
    return [{"content": s, "count": n} for s, n in counts.most_common() if n >= 2 and s not in seen]
