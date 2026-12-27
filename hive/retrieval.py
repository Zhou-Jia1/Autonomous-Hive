"""Deterministic lexical features for the shared experience index."""

import hashlib
import re


def terms(text):
    return {
        term if len(term) <= 128 else "sha256:" + hashlib.sha256(term.encode()).hexdigest()
        for term in re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]", text.lower())
    }


def memory_terms(document):
    return terms(" ".join(str(document.get(key, "")) for key in ("problem", "solution", "applicability")))
