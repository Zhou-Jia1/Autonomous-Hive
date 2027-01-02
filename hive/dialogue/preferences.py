"""Account-private, user-controlled preferences. No inference from tool or model content."""

import re
import unicodedata
from collections import Counter

from hive.transaction_primitives import lock_key, stable_id
from hive.store import AccessError, ConflictError

PREFERENCES = "chat_preferences"
_COMMAND = re.compile(
    r"(?i)^\s*(?:please\s+)?(?:remember(?:\s+that)?(?=[\s,:])|(?:请)?记住|请记下)[\s,:：，]+(.+)$", re.DOTALL
)
_SECRET = re.compile(
    r"(?i)(?:\b(?:password|secret|token|authorization|bearer|cookie|api[ _-]?key|private[ _-]?key)\b"
    r"|(?:sk|ghp|github_pat|tvly)[-_][\w-]{8,}|://\S+:\S+@|-----BEGIN|密钥|密码|令牌|验证码"
    r"|(?:\d[ -]?){13,}|[a-z0-9+/_-]{32,})"
)
_HABITS = {
    "Lead with the conclusion.": ("conclusion first", "start with the conclusion", "先给结论", "结论先行"),
    "Use a comparison table when helpful.": ("in a table", "as a table", "用表格", "表格对比"),
    "Include sources for factual claims.": ("include sources", "cite sources", "附上来源", "标明来源"),
    "Keep the answer concise.": ("keep it short", "be concise", "简明扼要", "简短回答"),
}


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def sensitive(text):
    return bool(_SECRET.search(unicodedata.normalize("NFKC", text)))


def command(text):
    match = _COMMAND.fullmatch(text)
    return match[1].strip() if match else None


def profile(user):
    return stable_id("personal-conversation", user.tenant_id, user.user_id)


def items(store, c, user):
    rows = c.execute(
        "SELECT * FROM documents WHERE kind=? AND tenant_id=? AND owner_id=? AND scope='private' "
        "ORDER BY updated_at DESC, id DESC",
        (PREFERENCES, user.tenant_id, user.user_id),
    )
    return [p for row in rows if (p := store._document(row)).get("content")]


def preference_lock(store, c, user):
    lock_key(store, c, "preference/" + profile(user))


def save(store, c, user, content, key):
    preference_lock(store, c, user)
    content = content.strip()
    if not content or len(content) > 600 or sensitive(content):
        raise ValueError("Use a short preference without credentials or other sensitive information.")
    identifier = stable_id("preference", profile(user), key)
    digest = stable_id("content", identifier, content)
    existing = c.execute(
        "SELECT 1 FROM documents WHERE kind=? AND id=?", (PREFERENCES, identifier)
    ).fetchone()
    if existing:
        old = store._get(c, PREFERENCES, identifier, user)
        if old.get("initial") != digest:
            raise ConflictError("This request key was already used for a different preference.")
        return "known"
    if any(normalized(p["content"]) == normalized(content) for p in items(store, c, user)):
        return "known"
    store._create(c, PREFERENCES, {"content": content, "initial": digest}, user, "private", None, identifier)
    return "saved"


def edit(store, user, identifier, version, content=None):
    with store._transaction() as c:
        actor = store._admit(c, user)
        preference_lock(store, c, actor)
        item = store._get(c, PREFERENCES, identifier, actor, write=True)
        if item["owner_id"] != actor.user_id or item["scope"] != "private" or not item.get("content"):
            raise AccessError("This preference is unavailable.")
        if content is not None:
            content = content.strip()
            if not content or len(content) > 600 or sensitive(content):
                raise ValueError("Use a short preference without credentials or other sensitive information.")
            if any(
                other["id"] != identifier and normalized(other["content"]) == normalized(content)
                for other in items(store, c, actor)
            ):
                raise ConflictError("That preference is already saved.")
        return store._update(c, item, actor, {"content": content}, expected_version=version)["version"]


def overview(store, user, offset):
    with store._read_snapshot() as c:
        user = store._read_actor(c, user)
        saved = items(store, c, user)
        existing = {normalized(p["content"]) for p in saved}
        counts = Counter()
        rows = c.execute(
            "SELECT " + store._json_text_field("goal") + " AS prompt FROM documents "
            "WHERE kind='tasks' AND tenant_id=? AND owner_id=? AND scope='private' AND "
            + store._json_text_field("chat_session")
            + " IS NOT NULL AND "
            + store._json_text_field("memory_action")
            + " IS NULL ORDER BY created_at DESC,id DESC LIMIT 250",
            (user.tenant_id, user.user_id),
        )
        for row in rows:
            value = normalized(row["prompt"] or "")
            if not sensitive(value):
                counts.update(
                    label for label, patterns in _HABITS.items() if any(p in value for p in patterns)
                )
        return {
            "items": [{k: p[k] for k in ("id", "content", "version")} for p in saved[offset : offset + 40]],
            "next_offset": offset + 40 if len(saved) > offset + 40 else None,
            "suggestions": [
                {"content": label, "count": count}
                for label, count in counts.most_common()
                if count >= 2 and normalized(label) not in existing
            ]
            if offset == 0
            else [],
        }


def recall(store, c, user, goal):
    saved = items(store, c, user)

    def terms(value):
        value = normalized(value)
        return set(re.findall(r"[a-z0-9]{3,}", value)) | set(re.findall(r"(?=([\u4e00-\u9fff]{2}))", value))

    words = terms(goal)
    ranked = sorted(saved, key=lambda p: len(terms(p["content"]) & words), reverse=True)
    result = []
    for entry in saved[:2] + ranked:
        if entry["content"] not in result and not sensitive(entry["content"]):
            result.append(entry["content"])
        if len(result) >= 6:
            break
    return result
