"""Exercise the files a reader opens, including the local-only content policy."""
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def build(folder: Path):
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/build_guide.py"), str(folder)],
        cwd=folder.parent, check=True,
    )
    return (folder / "Hive-guide.html").read_bytes()


def test_visual_guide_is_reproducible_and_self_contained(tmp_path):
    page = build(tmp_path / "first")
    assert page == build(tmp_path / "second")
    html = page.decode()
    assert '<html lang="en">' in html
    assert "connect-src 'none'" in html and "default-src 'none'" in html
    assert html.count("<script>") == 1
    for kind in ("script", "style"):
        block = html.split(f"<{kind}>", 1)[1].split(f"</{kind}>", 1)[0]
        digest = base64.b64encode(hashlib.sha256(block.encode()).digest()).decode()
        assert f"{kind}-src 'sha256-{digest}'" in html
    payload = html.split("const data = ", 1)[1].split(";\n", 1)[0]
    data = json.loads(payload)
    assert len(data["shots"]) == len(list((ROOT / "docs/images/en").glob("*.jpg")))
    files = {p.read_bytes() for p in (ROOT / "docs/images/en").glob("*.jpg")}
    for shot in data["shots"]:
        assert shot["image"].startswith("data:image/jpeg;base64,")
        files.remove(base64.b64decode(shot["image"].split(",", 1)[1], validate=True))
    assert not files
    for item in data["features"] + data["shots"]:
        for field in ("name", "text", "group"):
            english, chinese = item[field]
            assert english and not re.search(r"[\u4e00-\u9fff]", english)
            assert re.search(r"[\u4e00-\u9fff]", chinese)
    assert any("hive/enterprise/swarm_publication.py" in row["refs"][0] for row in data["features"])


def test_english_entry_points_keep_their_original_urls():
    for page in ("README", "docs/replay", "docs/tour", "docs/features"):
        default = (ROOT / f"{page}.md").read_bytes()
        assert default == (ROOT / f"{page}.en.md").read_bytes()
        assert f"{Path(page).name}.zh-CN.md" in default.decode()
        assert (ROOT / f"{page}.zh-CN.md").is_file()
