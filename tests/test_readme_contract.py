"""Pin README funnel links, EN/ZH parity, companion links, and zero-leak checks in CI."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")
ASSET_RE = re.compile(r"""(?:src|srcset)=["']([^"']+)["']""")
HEADING_RE = re.compile(r"^(#{1,6})\s+", re.M)
LOCAL_PATH_RE = re.compile(r"[A-Za-z]:[/\\](?:Users|Myfile|ALL IN AI)")
TOKEN_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")
CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

# SHA-256[:24] digests of private tokens (no plaintext private tokens stored in repo).
FORBIDDEN_TOKEN_SHA24 = frozenset({
    "91bea8b4a534bbf3ef307084",
    "67b2bba4a14dd2e922c1d046",
    "13bcd8434aad314be7342211",
    "5d07983a4b0c21b82d535a21",
    "97007f76ef1d1b70c90c180e",
    "b7b88b0c808ffb92f58d527a",
    "495a09eb2ce44f44be5a5c21",
    "f12816529a075aac580db293",
    "d0aec73887634666f212d3f2",
    "59bed6f53b32e566d56829fb",
    "4a2c0064bcaf0c4627f09542",
    "da13bd91a4314809f2924184",
    "f7ed2c8e26d5ce466035aba9",
    "d0f269d79d4bb4d62e2e29e8",
    "03c793376e3d7ffbdd79f95d",
    "5e42bb783cf205d12e69d730",
})


def _sha24(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:24]


def _check_links(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for target in LINK_RE.findall(text) + ASSET_RE.findall(text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        resolved = (path.parent / target).resolve()
        assert resolved.exists(), f"{path.name}: broken relative link -> {target}"


def test_bilingual_readme_links_and_parity():
    en = ROOT / "README.md"
    zh = ROOT / "README.zh-CN.md"
    assert en.is_file() and zh.is_file()

    _check_links(en)
    _check_links(zh)

    en_text = en.read_text(encoding="utf-8")
    zh_text = zh.read_text(encoding="utf-8")

    assert "README.zh-CN.md" in en_text
    assert "README.md" in zh_text
    assert "https://github.com/kongtou20070406/proofline" in en_text
    assert "https://github.com/kongtou20070406/proofline" in zh_text
    assert "https://github.com/tommy0103/obelisk" in en_text
    assert "https://github.com/tommy0103/obelisk" in zh_text
    assert "legacy/v6" in en_text and "legacy/v6" in zh_text

    en_headings = HEADING_RE.findall(en_text)
    zh_headings = HEADING_RE.findall(zh_text)
    assert en_headings == zh_headings, f"Heading mismatch: {en_headings} vs {zh_headings}"


def test_tracked_files_free_of_personal_leaks():
    tracked = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files"], text=True, encoding="utf-8"
    ).splitlines()
    for rel in tracked:
        path = ROOT / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        assert not LOCAL_PATH_RE.search(text), f"{rel} leaks a local filesystem path"
        low = text.lower()
        for tok in set(TOKEN_RE.findall(low)) | set(re.findall(r"[a-z0-9]+", low)):
            assert _sha24(tok) not in FORBIDDEN_TOKEN_SHA24, f"{rel} contains private token {tok!r}"
        for run in CJK_RUN_RE.findall(text):
            for i in range(len(run) - 1):
                bg = run[i : i + 2]
                assert _sha24(bg) not in FORBIDDEN_TOKEN_SHA24, f"{rel} contains private CJK token"
