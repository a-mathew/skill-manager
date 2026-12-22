"""Who made a skill or a plugin, and how that is known.

A skill can claim anything about itself, so its own words never put it into Anthropic's group. Only these do:
  - Skill Manager downloaded it from Anthropic's own account on GitHub,
  - it is a plugin that Claude took from a directory in that account, and the directory names Anthropic as its maker,
  - the records of the Claude app say that Anthropic supplied it.
A claim that cannot be confirmed is shown as a claim. Everything here only reads.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from _common import claude_dir, read_json

GROUPS = (("anthropic", "From Anthropic"), ("others", "From others"), ("own", "Your own, or maker not stated"))


def _owner(url: str) -> tuple | None:
    """(account, project) of a GitHub address; None for anything else, look-alike addresses included."""
    match = re.match(r"^(?:https?://(?:www\.)?github\.com/|git@github\.com:)([\w.-]+)/([\w.-]+?)(?:\.git)?(?:[/#?].*)?$", url or "", re.I)
    return match.groups() if match else None


def _official(url: str) -> bool:
    found = _owner(url)
    return bool(found) and found[0].lower() == "anthropics"


def _short(url: str) -> str:
    found = _owner(url)
    return "github.com/" + "/".join(found) if found else re.sub(r"^https?://", "", url or "")[:80]


def _text(value) -> str:
    """A name as somebody wrote it: one line, no quotes, not too long."""
    if isinstance(value, dict):
        value = value.get("name") or value.get("url") or ""
    return re.sub(r"^https?://(www\.)?", "", " ".join(str(value or "").split()).strip("\"' "))[:60].rstrip("/ ")


def _claim(folder: Path) -> str:
    """The maker a skill names in its own header."""
    try:
        text = (Path(folder) / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    end = text.find("\n---", 3)
    if not text.startswith("---") or end < 0:
        return ""
    for pattern in (r"^\s*(?:author|maintainer|publisher|vendor)[ \t]*:[ \t]*(\S.*)$", r"^\s*author[ \t]*:[ \t]*\n\s+name[ \t]*:[ \t]*(\S.*)$",
                    r"^\s*(?:repository|homepage)[ \t]*:[ \t]*(\S.*)$"):
        match = re.search(pattern, text[3:end], re.M | re.I)
        if match:
            return _text(match.group(1))
    return ""


def _claimed(by: str) -> dict:
    """What to show for a maker that only the thing itself names. Anthropic's name gets a warning, because it is worth misusing."""
    if "anthropic" in by.lower():
        return {"group": "others", "by": by, "alert": f"Says it is by {by}. That could not be confirmed.", "how": "It says so itself. That could not be confirmed."}
    return {"group": "others", "by": by, "line": f"Says it is by {by}", "how": "It says so itself. That has not been confirmed."}


def skill(folder: Path, source: dict | None = None) -> dict:
    """group, by, how, and what the list shows: line or alert."""
    url = (source or {}).get("url") or ""
    if _official(url):
        return {"group": "anthropic", "by": "Anthropic", "how": f"Skill Manager downloaded it from {_short(url)}."}
    if re.match(r"^(https?://|git@|ssh://)", url):
        found = _owner(url)
        return {"group": "others", "by": f"github.com/{found[0]}" if found else _short(url), "line": f"From {_short(url)}", "how": f"Skill Manager downloaded it from {_short(url)}."}
    by = _claim(folder)
    return _claimed(by) if by else {"group": "own", "by": None, "how": "The skill names no maker, and Skill Manager did not download it."}


def _contents(folder: Path) -> dict:
    """What a plugin brings along."""
    info = read_json(folder / ".claude-plugin" / "plugin.json", {})
    info = info if isinstance(info, dict) else {}
    hooks = info.get("hooks") or (folder / "hooks" / "hooks.json").is_file()
    servers = info.get("mcpServers") or read_json(folder / ".mcp.json", {})
    servers = (servers.get("mcpServers") or servers) if isinstance(servers, dict) else servers
    return {"info": info, "skills": sorted(p.parent.name for p in folder.glob("skills/*/SKILL.md")), "agents": len(list(folder.glob("agents/*.md"))),
            "commands": len(list(folder.glob("commands/*.md"))), "hooks": bool(hooks), "connectors": len(servers) if isinstance(servers, dict) else 1 if servers else 0}


def _plugin(name: str, folder: Path, by: str, repo: str, official: bool, on: bool | None, version: str = "", kept: str = "Claude Code", mine: bool = False, about: str = "") -> dict:
    inside = _contents(folder)
    said = _text(inside["info"].get("author"))
    row = {"id": f"plugin:{name}:{kept}", "name": name, "kind": "plugin", "on": on, "version": str(version or inside["info"].get("version") or ""), "folder": str(folder), "kept": kept,
           "about": " ".join(str(about or inside["info"].get("description") or "").split())[:220], **{k: inside[k] for k in ("skills", "agents", "commands", "hooks", "connectors")}}
    if official:
        return {**row, "group": "anthropic", "by": "Anthropic", "how": f"It comes from {_short(repo)}, and that directory names Anthropic as its maker."}
    if mine:
        return {**row, "group": "own", "by": None, "line": "You uploaded it to Claude", "how": "The Claude app has it on record as your own upload."}
    by = by or said
    if not by:
        return {**row, "group": "others" if repo else "own", "by": None, "line": f"From {_short(repo)}" if repo else None, "how": f"It comes from {_short(repo)}, which names no maker." if repo else "It names no maker."}
    if "anthropic" in by.lower():
        return {**row, **_claimed(by)}
    return {**row, "group": "others", "by": by, "line": f"By {by}", "how": f"It is listed in {_short(repo)}, which names {by} as its maker." if repo else "It says so itself. That has not been confirmed."}


def _from_code() -> list:
    """The plugins of Claude Code, from its own records."""
    base = claude_dir() / "plugins"
    records, markets = read_json(base / "installed_plugins.json", {}), read_json(base / "known_marketplaces.json", {})
    switches = read_json(claude_dir() / "settings.json", {}).get("enabledPlugins") or {}
    found = []
    for key, copies in (records.get("plugins") or {}).items():
        name, _, market = key.partition("@")
        copy = max(copies, key=lambda c: str(c.get("lastUpdated") or "")) if isinstance(copies, list) and copies else copies or {}
        folder = Path(copy.get("installPath") or "")
        if not copy.get("installPath") or not folder.is_dir():
            continue
        place = markets.get(market) or {}
        source = place.get("source") or {}
        repo = f"https://github.com/{source.get('repo')}" if source.get("source") == "github" else str(source.get("url") or "")
        catalogue = read_json(Path(place.get("installLocation") or base / "none") / ".claude-plugin" / "marketplace.json", {})
        entry = next((p for p in catalogue.get("plugins") or [] if p.get("name") == name), {})
        by = _text(entry.get("author"))
        official = _official(repo) and by == "Anthropic" and isinstance(entry.get("source"), str) and entry["source"].startswith("./")
        found.append(_plugin(name, folder, by, repo, official, switches.get(key), copy.get("version"), about=entry.get("description") or ""))
    return found


def _app_folders() -> list:
    """Where the Claude app keeps what it supplies. Not documented by Anthropic: when nothing is found there, nothing is shown."""
    given = os.environ.get("SKILL_MANAGER_APP_FOLDER")
    if given is not None:
        return [Path(given)] if given else []
    home, local, roaming = Path.home(), os.environ.get("LOCALAPPDATA"), os.environ.get("APPDATA")
    places = [p for p in Path(local, "Claude-Data").glob("*") if p.is_dir()] if local else []
    return places + ([Path(roaming, "Claude")] if roaming else []) + [home / "Library/Application Support/Claude", home / ".config/Claude"]


def _latest(pattern: str) -> tuple:
    """The newest record of this kind. There is one per account, and an old one may be left over."""
    files = [f for place in _app_folders() for f in place.glob(pattern)]
    newest = max(files, key=lambda f: f.stat().st_mtime, default=None)
    data = read_json(newest, {}) if newest else {}
    return (newest.parent, data) if newest and isinstance(data, dict) else (None, {})


def _from_app() -> list:
    """What the Claude app supplies: its own skills as one entry, and the plugins added there."""
    found = []
    folder, data = _latest("local-agent-mode-sessions/skills-plugin/*/*/manifest.json")
    supplied = [s for s in data.get("skills") or [] if s.get("enabled")]
    for group, kind in (("anthropic", "Skills of the Claude app"), ("own", "Skills added in the Claude app")):
        names = sorted(str(s.get("name")) for s in supplied if (s.get("creatorType") == "anthropic") == (group == "anthropic"))
        if names:
            found.append({"id": f"app:{group}", "name": kind, "kind": "app", "on": True, "version": "", "folder": str(folder), "kept": "the Claude app", "about": ", ".join(names), "skills": names,
                          "agents": 0, "commands": 0, "hooks": False, "connectors": 0, "group": group, "by": "Anthropic" if group == "anthropic" else None,
                          "how": "The Claude app has them on record as supplied by Anthropic." if group == "anthropic" else "The Claude app has them on record as not supplied by Anthropic."})
    folder, data = _latest("rpm/*/*/manifest.json")
    for plugin in data.get("plugins") or []:
        place = folder / str(plugin.get("id"))
        if place.parent != folder or not place.is_dir():
            continue
        repo, by = str(plugin.get("upstreamRepoUrl") or ""), _text(read_json(place / ".claude-plugin" / "plugin.json", {}).get("author"))
        official = plugin.get("marketplaceKind") == "anthropic_catalog" and _official(repo) and by == "Anthropic"
        found.append(_plugin(str(plugin.get("name")), place, by, repo, official, None, kept="the Claude app", mine=bool(plugin.get("isOwnUpload"))))
    return found


def plugins() -> list:
    """Everything that Claude itself manages. A record in a form that is not understood is left out, never guessed at."""
    found = []
    for source in (_from_code, _from_app):
        try:
            found += source()
        except (OSError, AttributeError, TypeError, ValueError, KeyError):
            continue
    return sorted(found, key=lambda p: (p["kind"] != "app", p["name"].lower()))


def plugin(name: str) -> dict | None:
    """The plugin with this name, or the one that brings a skill with this name."""
    wanted, every = (name or "").lower(), plugins()
    return next((p for p in every if wanted in (p["id"].lower(), p["name"].lower())), None) or next((p for p in every if wanted.split(":")[-1] in [s.lower() for s in p["skills"]]), None)
