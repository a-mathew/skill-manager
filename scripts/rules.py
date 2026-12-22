"""Leak-protection rules for Claude.

These are 'deny' entries in Claude Code's settings. They stop Claude's own file tools from opening
the places where passwords, keys and logins are kept, whatever an installed skill tells it to do.

What they do not do: they do not restrain a separate program once it is running by itself, and a
script that Claude runs can still open files on its own. The sandbox is the tool for that.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from _common import claude_dir, data_home, ensure, history, now, read_json, read_json_strict, stamp, write_json

EVERYWHERE = [
    ("Read(~/.ssh/**)", "SSH keys (used to log in to servers and GitHub)"),
    ("Read(~/.aws/**)", "Amazon cloud logins"),
    ("Read(~/.azure/**)", "Microsoft cloud logins"),
    ("Read(~/.config/gcloud/**)", "Google cloud logins"),
    ("Read(~/.kube/**)", "Kubernetes cluster logins"),
    ("Read(~/.gnupg/**)", "Encryption and signing keys"),
    ("Read(~/.docker/config.json)", "Docker registry logins"),
    ("Read(~/.netrc)", "Saved site passwords"),
    ("Read(~/.npmrc)", "npm publishing token"),
    ("Read(~/.pypirc)", "Python package publishing token"),
    ("Read(~/.git-credentials)", "Saved Git passwords"),
    ("Read(~/.config/gh/hosts.yml)", "GitHub command-line login"),
    ("Read(~/.claude/.credentials.json)", "Claude login"),
]
WINDOWS = [
    ("Read(~/AppData/Local/Google/Chrome/User Data/**)", "Chrome saved passwords and cookies"),
    ("Read(~/AppData/Local/Microsoft/Edge/User Data/**)", "Edge saved passwords and cookies"),
    ("Read(~/AppData/Local/BraveSoftware/**)", "Brave saved passwords and cookies"),
    ("Read(~/AppData/Roaming/Mozilla/Firefox/**)", "Firefox saved passwords and cookies"),
    ("Read(~/AppData/Roaming/gh/**)", "GitHub command-line login"),
]
LINUX = [
    ("Read(~/.config/google-chrome/**)", "Chrome saved passwords and cookies"),
    ("Read(~/.config/chromium/**)", "Chromium saved passwords and cookies"),
    ("Read(~/.config/BraveSoftware/**)", "Brave saved passwords and cookies"),
    ("Read(~/.mozilla/**)", "Firefox saved passwords and cookies"),
    ("Read(~/.local/share/keyrings/**)", "System password store"),
]
MAC = [
    ("Read(~/Library/Keychains/**)", "System password store"),
    ("Read(~/Library/Application Support/Google/Chrome/**)", "Chrome saved passwords and cookies"),
    ("Read(~/Library/Application Support/Firefox/**)", "Firefox saved passwords and cookies"),
    ("Read(~/Library/Cookies/**)", "Browser cookies"),
]
# Stricter: also blocks key files inside your own projects. Useful, but Claude will then refuse to
# open a project's .env file even when you ask it to, until the rule is removed.
STRICT = [
    ("Read(//**/.env)", "Project key files (.env), anywhere"),
    ("Read(//**/.env.*)", "Project key files (.env.local and similar), anywhere"),
    ("Read(//**/*.pem)", "Certificate and key files"),
    ("Read(//**/*.p12)", "Certificate bundles"),
    ("Read(//**/*.pfx)", "Certificate bundles"),
    ("Read(//**/id_rsa)", "SSH keys stored outside the usual folder"),
    ("Read(//**/id_ed25519)", "SSH keys stored outside the usual folder"),
    ("Edit(~/.ssh/**)", "Prevents adding a login key"),
    ("Edit(~/.bashrc)", "Prevents changing what runs when a terminal opens"),
    ("Edit(~/.zshrc)", "Prevents changing what runs when a terminal opens"),
    ("Edit(~/.profile)", "Prevents changing what runs at login"),
    ("Edit(~/.gitconfig)", "Prevents changing Git's behaviour"),
]


def rule_set(level: str = "core") -> list:
    platform = WINDOWS if sys.platform == "win32" else MAC if sys.platform == "darwin" else LINUX
    rules = EVERYWHERE + platform
    if level == "strict":
        rules = rules + STRICT
    return rules


def _settings(path: str | None) -> Path:
    return Path(path) if path else claude_dir() / "settings.json"


def status(path: str | None = None) -> dict:
    settings = read_json(_settings(path), {})
    present = set((settings.get("permissions") or {}).get("deny") or [])
    applied = read_json(data_home() / "rules-applied.json", {"rules": []})
    core = [rule for rule, _ in rule_set("core")]
    strict = [rule for rule, _ in STRICT]
    return {"ok": True, "settings_file": str(_settings(path)),
            "core_in_place": sum(rule in present for rule in core), "core_total": len(core),
            "strict_in_place": sum(rule in present for rule in strict), "strict_total": len(strict),
            "added_by_skill_manager": applied.get("rules", []),
            "limits": "These rules bind Claude's own file tools. They do not restrain a program running by itself, "
                      "and a script Claude runs can still open files directly. Use the sandbox for that."}


def apply(level: str = "core", path: str | None = None, yes: bool = False) -> dict:
    """Add the rules to Claude's settings. Without yes=True, only shows what would be added."""
    target = _settings(path)
    settings = read_json_strict(target, {})
    if not isinstance(settings, dict):
        return {"ok": False, "error": f"{target} could not be read as settings; nothing was changed."}
    permissions = settings.setdefault("permissions", {})
    deny = list(permissions.get("deny") or [])
    wanted = rule_set(level)
    missing = [(rule, why) for rule, why in wanted if rule not in deny]
    plan = {"ok": True, "level": level, "settings_file": str(target),
            "would_add": [{"rule": rule, "protects": why} for rule, why in missing],
            "already_present": len(wanted) - len(missing)}
    if level == "strict":
        plan["side_effect"] = ("Claude will refuse to open .env and key files in your own projects too, "
                               "even when you ask, until those lines are removed from the settings file.")
    if not yes:
        plan["done"] = False
        plan["note"] = "Nothing has been changed. Show this to the user and run again with --yes if they agree."
        return plan
    if not missing:
        plan["done"] = True
        plan["note"] = "All of these rules were already in place."
        return plan
    backup = None
    if target.exists():
        backup = ensure(data_home() / "backups") / f"settings-{stamp()}.json"
        shutil.copyfile(target, backup)
    permissions["deny"] = deny + [rule for rule, _ in missing]
    write_json(target, settings)
    applied = read_json(data_home() / "rules-applied.json", {"rules": []})
    applied["rules"] = sorted(set(applied.get("rules", [])) | {rule for rule, _ in missing})
    applied["last_changed"] = now()
    applied["settings_file"] = str(target)
    write_json(data_home() / "rules-applied.json", applied)
    history("rules-apply", level=level, added=len(missing))
    plan.update({"done": True, "added": len(missing), "backup_of_settings": str(backup) if backup else None,
                 "note": "Rules take effect in new Claude sessions."})
    plan.pop("would_add", None)
    return plan


def undo(path: str | None = None) -> dict:
    """Take out the lines skill-manager added, and only those. Rules the user wrote stay.

    Reached only from the window, when the user presses the button there. There is no command for it, so
    that text in a downloaded project cannot talk an assistant into taking the protection away."""
    applied = read_json_strict(data_home() / "rules-applied.json", {"rules": []})
    ours = set(applied.get("rules") or [])
    target = _settings(path or applied.get("settings_file"))
    settings = read_json_strict(target, {})
    permissions = settings.get("permissions") if isinstance(settings, dict) else None
    deny = list((permissions or {}).get("deny") or [])
    keep = [rule for rule in deny if rule not in ours]
    if len(keep) == len(deny):
        return {"ok": True, "removed": 0, "note": "None of the rules added by Skill Manager are in place."}
    backup = ensure(data_home() / "backups") / f"settings-{stamp()}.json"
    shutil.copyfile(target, backup)
    if keep:
        permissions["deny"] = keep
    else:
        permissions.pop("deny", None)
        if not permissions:
            settings.pop("permissions", None)
    write_json(target, settings)
    write_json(data_home() / "rules-applied.json", {"rules": [], "last_changed": now(), "settings_file": str(target)})
    history("rules-undo", removed=len(deny) - len(keep))
    return {"ok": True, "removed": len(deny) - len(keep), "kept": len(keep), "backup_of_settings": str(backup)}


def how_to_remove(path: str | None = None) -> dict:
    """Removing protection is left to the user on purpose; this only says how."""
    applied = read_json(data_home() / "rules-applied.json", {"rules": []})
    return {"ok": True, "settings_file": str(_settings(path)), "lines_added_by_skill_manager": applied.get("rules", []),
            "note": "The user can remove them with one button in the window (go rules). Without the window: open the "
                    "settings file and delete those lines from the 'deny' list under 'permissions'. "
                    "An assistant must not remove them."}
