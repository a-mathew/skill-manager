"""One skill as a ZIP file for a website that cannot read this computer: Gemini, ChatGPT or Claude.

Only makes the file. The user uploads it. Hidden files and key files are never put in, because the file leaves the computer.
"""
from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path

import scan
from _common import ensure, history, slug, walk_files

SITES = {"gemini": "Gemini", "chatgpt": "ChatGPT", "claude": "Claude"}
WHERE = {"gemini": "On gemini.google.com: Customize, Skills, Create, Upload.",
         "chatgpt": "On chatgpt.com: Skills, Create, Upload from your computer. OpenAI lists this for Business, Enterprise, Healthcare and Edu accounts only.",
         "claude": "On claude.ai: Customize, Skills, the plus sign, Create skill, Upload a skill. Code execution must be switched on in the settings."}
# From Google's help page for skills, December 2026.
GEMINI_TYPES = set(".docx .pdf .rtf .tex .log .md .rst .txt .markdown .odt .csv .ods .xlsx .odp .pptx .jpg .png .svg .gif .heic .ico .jpeg .tif .webp "
                   ".py .sh .ipynb .js .css .html .htm .json .toml .xml .yaml .yml".split())
GEMINI_LIMIT = 100_000_000
SECRET = re.compile(r"(^|/)(id_(rsa|dsa|ecdsa|ed25519)|credentials(\.json)?|secrets?\.(json|ya?ml|toml))$|\.(pem|key|p12|pfx|kdbx)$", re.I)
JUNK = re.compile(r"(\.pyc|(^|/)Thumbs\.db|(^|/)desktop\.ini)$", re.I)
ONLINE = re.compile(r"\b(import requests|from requests|urllib\.request|import httpx|import aiohttp|http\.client|fetch\(|axios|curl |wget |Invoke-WebRequest)")


def target_folder() -> Path:
    given = os.environ.get("SKILL_MANAGER_EXPORTS")
    if given:
        return ensure(Path(given))
    downloads = Path.home() / "Downloads"
    return downloads if downloads.is_dir() else Path.home()


def _files(folder: Path) -> tuple:
    inside, left_out = [], []
    for rel, full in walk_files(folder):
        hidden = any(part.startswith(".") for part in rel.split("/"))
        (left_out if hidden or SECRET.search(rel) or JUNK.search(rel) else inside).append((rel, full))
    return inside, left_out


def check(folder: Path, name: str, site: str) -> dict:
    """What would go in, and what may not work on that website."""
    inside, left_out = _files(Path(folder))
    remarks = []
    claude_only = scan.claude_only(folder) if site != "claude" else []
    if claude_only:
        remarks.append(f"The guide relies on things only Claude has: {', '.join(claude_only)}. Parts of it may not work.")
    if site == "gemini":
        online = [rel for rel, full in inside if full.suffix.lower() in (".py", ".sh", ".js") and ONLINE.search(full.read_text(encoding="utf-8", errors="replace"))]
        other = [rel for rel, _ in inside if Path(rel).suffix.lower() not in GEMINI_TYPES]
        if online:
            remarks.append(f"Gemini does not run programs that need the internet. This one seems to: {_some(online)}.")
        if other:
            remarks.append(f"Google does not list these file types as supported: {_some(other)}. If the upload is refused, they are the likely reason.")
        if sum(full.stat().st_size for _, full in inside) > GEMINI_LIMIT:
            remarks.append("It is larger than the 100 MB that Gemini accepts.")
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
            remarks.append("Gemini wants the name in small letters with hyphens. Change the name in SKILL.md if the upload is refused.")
    return {"files": len(inside), "left_out": [rel for rel, _ in left_out], "remarks": remarks}


def _some(names: list) -> str:
    return ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")


def make(folder: Path, name: str, site: str) -> dict:
    """Write the ZIP. Gemini wants SKILL.md at the top; the others get the skill's folder with everything in it."""
    folder, result = Path(folder), check(folder, name, site)
    inside, _ = _files(folder)
    base, number = f"{slug(name)}-for-{site}", 1
    path = target_folder() / f"{base}.zip"
    while path.exists():
        number += 1
        path = target_folder() / f"{base}-{number}.zip"
    top = "" if site == "gemini" else slug(name) + "/"
    try:
        with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as archive:
            for rel, full in inside:
                archive.write(full, top + rel)
    except (OSError, ValueError) as error:
        path.unlink(missing_ok=True)
        return {"ok": False, "error": f"The file could not be written: {error}"}
    history("pack", name=name, site=SITES[site], saved=str(path))
    return {"ok": True, "name": name, "for": SITES[site], "file": str(path), "bytes": path.stat().st_size, "upload": WHERE[site], **result}
