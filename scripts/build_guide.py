"""Make the standalone bilingual visual guide from the checked-in documentation."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
ASSETS = ROOT / "scripts" / "guide"
SHOT = re.compile(
    r'^### (\d+) · (.+)\n\n([^\n]+)\n\n<a href="(images/en/[-a-z0-9]+\.jpg)">'
    r'<img src="\4" width="(?:100%|310)" alt="[^"]+"></a>$',
    re.MULTILINE,
)
ENTRY = re.compile(r"^\| \*\*(.+?)\*\* \| (.+?)<br>(.+?) \|$", re.MULTILINE)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def identify(path: str) -> str:
    file = (DOCS / path).resolve()
    if not file.is_relative_to(ROOT) or not file.exists():
        raise ValueError(f"Invalid guide reference {path}")
    return file.relative_to(ROOT).as_posix()


def grouped(page: str, row: re.Pattern[str]):
    source = read(DOCS / page)
    headings = list(re.finditer(r"^## (.+)$", source, re.MULTILINE))
    for index, heading in enumerate(headings):
        stop = headings[index + 1].start() if index + 1 < len(headings) else len(source)
        section = source[heading.end():stop]
        records = row.findall(section)
        marker = "### " if row is SHOT else "| **"
        if not records or len(records) != sum(line.startswith(marker) for line in section.splitlines()):
            raise ValueError(f"Unrecognized layout in {page} / {heading[1]}")
        yield heading[1], records


def paired(base: str, pattern: re.Pattern[str]):
    left = grouped(f"{base}.md", pattern)
    right = grouped(f"{base}.zh-CN.md", pattern)
    for (en, rows), (zh, translations) in zip(left, right, strict=True):
        for english, chinese in zip(rows, translations, strict=True):
            yield [en, zh], english, chinese


def encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def digest(data: str) -> str:
    return encode(hashlib.sha256(data.encode()).digest())


def catalogue() -> dict:
    shots, features = [], []
    version = tomllib.loads(read(ROOT / "pyproject.toml"))["project"]["version"]
    for group, en, zh in paired("tour", SHOT):
        if en[0] != zh[0] or en[3] != zh[3] or int(en[0]) != len(shots) + 1:
            raise ValueError(f"Screenshot order differs at {en[0]}")
        raw = (ROOT / identify(en[3])).read_bytes()
        if not raw.startswith(b"\xff\xd8\xff") or not raw.endswith(b"\xff\xd9"):
            raise ValueError(f"Expected a JPEG at {en[3]}")
        shots.append(dict(group=group, name=[en[1], zh[1]], text=[en[2], zh[2]],
                          image="data:image/jpeg;base64," + encode(raw)))
    for group, en, zh in paired("features", ENTRY):
        references = []
        for links in (en[2], zh[2]):
            paths = re.findall(r"\]\(([^)]+)\)", links)
            if not paths:
                raise ValueError(f"Missing code reference for {en[0]}")
            references.append([identify(p) for p in paths])
        if [s.replace(".zh-CN.md", ".md").replace("replay-zh.png", "replay-en.png")
                for s in references[1]] != references[0]:
            raise ValueError(f"Source references differ at {en[0]}")
        features.append(dict(group=group, name=[en[0], zh[0]], text=[en[1], zh[1]], refs=references))
    if not shots or not features:
        raise ValueError("No screenshots or features found")
    return dict(version=version, shots=shots, features=features)


def render(data: dict) -> bytes:
    # Only textContent displays documentation. Escaping '<' keeps the payload inside its script.
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    script = read(ASSETS / "guide.js").replace("null /*DATA*/", payload)
    styles = read(ASSETS / "guide.css")
    page = (read(ASSETS / "template.html")
            .replace("{{SCRIPT_HASH}}", digest(script))
            .replace("{{STYLE_HASH}}", digest(styles))
            .replace("{{CSS}}", styles)
            .replace("{{SCRIPT}}", script))
    return page.encode("utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=ROOT / "output" / "guide")
    folder = parser.parse_args().directory
    data = catalogue()
    page = render(data)
    folder.mkdir(exist_ok=True, parents=True)
    with (folder / "Hive-guide.html").open("xb") as stream:
        stream.write(page)
    print(f"Hive-guide.html · {len(data['shots'])} screenshots · {len(data['features'])} features")


if __name__ == "__main__":
    main()
