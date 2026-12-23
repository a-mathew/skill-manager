"""The record of everything skill-manager has installed, and the actions that change it.

Every install writes down exactly what was added, so that uninstall can remove exactly that.
Nothing here deletes anything unless it is called with yes=True; without it, the functions
return a plan that can be shown to the user first.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import apps
from _common import (day, claude_dir, data_home, ensure, history, is_link, manifest, now, read_json, read_json_strict, remove_path,
                     safe_delete_target, skills_dir, slug, stamp, walk_files, within, write_json)


def _path() -> Path:
    return data_home() / "registry.json"


def load() -> dict:
    data = read_json_strict(_path(), {"version": 1, "items": {}})
    data.setdefault("items", {})
    return data


def save(data: dict) -> None:
    write_json(_path(), data)


def _find(data: dict, name: str):
    if name in data["items"]:
        return name
    lowered = {key.lower(): key for key in data["items"]}
    return lowered.get(name.lower())


def _changes(item: dict) -> dict:
    """Compare what is on disk now with what was recorded at install time."""
    location = Path(item.get("location") or "")
    if not location.is_dir():
        return {"present": False}
    recorded = item.get("manifest") or {}
    current = manifest(location)
    return {
        "present": True,
        "added": sorted(set(current) - set(recorded))[:50],
        "removed": sorted(set(recorded) - set(current))[:50],
        "changed": sorted(k for k in recorded if k in current and recorded[k] != current[k])[:50],
    }


def _present(item: dict) -> Path:
    """Where the files of a recorded skill are now."""
    return data_home() / "disabled" / item["name"] if item.get("state") == "disabled" else Path(item["location"])


def place(source: str, name: str | None = None, scope: str = "global", project: str | None = None,
          replace: bool = False, details: dict | None = None, yes: bool = False, use_in: list | None = None) -> dict:
    """Install a skill: copy its folder into the skills folder and record every file. use_in: the apps that get it.
    Copying a skill runs none of its code."""
    src = Path(source)
    if not (src / "SKILL.md").is_file():
        return {"ok": False, "error": f"No SKILL.md in {src}. Only a skill folder can be installed this way."}
    name = slug(name or src.name)
    data = load()
    previous = data["items"].get(name) or {}
    if use_in is not None and scope == "global" and not [app for app in use_in if app in apps.APPS]:
        return {"ok": False, "error": "Choose at least one app."}
    if previous and replace and previous.get("scope") == scope == "global" and previous.get("kind") == "skill":
        target = Path(previous["location"])                   # an update stays where it is, and so do the links to it
    elif scope == "global":
        target = apps.best_place(name, use_in or ["claude"])
        there = next((apps.folder(app) / name for app in use_in or ["claude"] if apps.state(app, name, target) != "off"), None)
        if there and there.exists():                          # present, but not on record: that one is meant
            target = there
    else:
        target = skills_dir(scope, project) / name
    if is_link(target):
        real = apps.origin_of(target)
        if real == target and target.exists():
            return {"ok": False, "error": f"{target} is a link to {target.resolve()}. Skill Manager does not replace what lies behind such a link."}
        target = real
    target_root = target.parent
    if previous and previous.get("kind", "skill") != "skill":
        return {"ok": False, "error": f"'{name}' is already the name of an installed {previous['kind']}. Choose another name."}
    # One name, one record: a copy kept elsewhere (another project, all projects, or switched off) counts as well.
    elsewhere = _present(previous) if previous else None
    present = [place_ for place_ in dict.fromkeys(filter(None, (target, elsewhere))) if place_.exists()]
    if present and not replace:
        return {"ok": False, "error": f"A skill named '{name}' already exists at {present[0]}.",
                "hint": "Use update, or install under another name with --name."}
    listing_ = [rel for rel, _ in walk_files(src)]        # skips the same folders as the checks do
    if not yes:
        return {"ok": True, "done": False, "name": name, "scope": scope, "will_copy_to": str(target),
                "files": len(listing_), "file_list": listing_[:60],
                "replaces": [str(place_) for place_ in present], "runs_during_install": "nothing",
                "note": "Nothing has been installed. Show this to the user and run again with --yes if they agree."}
    ensure(target_root)
    if is_link(target) and not target.exists():               # left over, and leads nowhere
        remove_path(target)
    # Copy next to the skills folder first and switch over in one move, so that an interruption never
    # leaves half a skill behind or loses the version that was there.
    staging = ensure(data_home() / "tmp") / f"placing-{name}-{stamp()}"
    copied, moved = 0, []
    try:
        for rel, full in walk_files(src):
            dest = staging / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(full, dest)
            copied += 1
        for number, old in enumerate(present):
            backup = ensure(data_home() / "backups") / (f"{name}-{stamp()}" + (f"-{number}" if number else ""))
            shutil.move(str(old), str(backup))
            moved.append((backup, old))
        shutil.move(str(staging), str(target))
    except OSError as error:
        remove_path(staging)
        for backup, old in reversed(moved):
            if backup.exists() and not old.exists():
                shutil.move(str(backup), str(old))
        return {"ok": False, "error": f"The copy failed ({error.__class__.__name__}: {error}). Everything was put back as it was."}
    details = details or {}
    item = {
        "name": name, "kind": "skill", "scope": scope, "state": "enabled",
        "location": str(target), "installed_at": now(),
        "source": details.get("source") or {}, "verdict": details.get("verdict") or {},
        "manifest": manifest(target), "sandbox": details.get("sandbox"),
        "rules": details.get("rules") or [], "extra_paths": details.get("extra_paths") or [],
        "commands_run": [], "quarantine": details.get("quarantine"), "reports": details.get("reports") or [],
        "apps": previous.get("apps"),
        "previous_versions": (previous.get("previous_versions") or []) +
                             [{"commit": (previous.get("source") or {}).get("commit"), "replaced_at": now(), "was_in": str(old),
                               "backup": str(backup), "quarantine": previous.get("quarantine"), "reports": previous.get("reports")} for backup, old in moved],
    }
    problems = []
    if scope == "global":
        for app in use_in if use_in is not None else (previous.get("apps") or []):
            try:
                apps.connect(app, name, target)
            except OSError as error:
                problems.append(f"{apps.APPS[app]}: {error}")
            if apps.state(app, name, target) == "own":
                problems.append(f"{apps.APPS[app]} has its own, separate copy")
        item["apps"] = apps.using(name, target)
    data["items"][name] = item
    save(data)
    history("install", name=name, kind="skill", location=str(target), commit=item["source"].get("commit"))
    return {"ok": True, "done": True, "name": name, "location": str(target), "files": copied,
            "backup_of_previous": str(moved[0][0]) if moved else None,
            "available_in": item["apps"], "not_available_in": problems or None, "note": "It appears in new sessions."}


def record(name: str, fields: dict) -> dict:
    """Create or update a record for anything that is not a plain skill copy (a program, a plugin)."""
    data = load()
    name = _find(data, name) or slug(name)
    item = data["items"].get(name, {"name": name, "installed_at": now(), "state": "enabled", "manifest": {},
                                    "extra_paths": [], "commands_run": [], "rules": [], "previous_versions": []})
    for key, value in fields.items():
        if key in ("extra_paths", "commands_run", "rules") and isinstance(value, list):
            item[key] = list(dict.fromkeys((item.get(key) or []) + value))
        else:
            item[key] = value
    location = Path(item.get("location") or "")
    if fields.get("location") and location.is_dir() and fields.get("track_files", True):
        item["manifest"] = manifest(location)
    item.pop("track_files", None)
    data["items"][name] = item
    save(data)
    history("record", name=name, kind=item.get("kind"))
    return {"ok": True, "item": _public(item)}


def _public(item: dict) -> dict:
    shown = {k: v for k, v in item.items() if k != "manifest"}
    shown["files_recorded"] = len(item.get("manifest") or {})
    return shown


def listing(project: str | None = None, check: bool = True) -> dict:
    """Everything recorded, plus skills found on disk that skill-manager did not install."""
    data = load()
    rows = []
    for name, item in sorted(data["items"].items()):
        row = {"name": name, "kind": item.get("kind"), "state": item.get("state"), "scope": item.get("scope"),
               "installed": day(item.get("installed_at")), "from": (item.get("source") or {}).get("url"),
               "version": ((item.get("source") or {}).get("commit") or "")[:10] or None,
               "verdict": (item.get("verdict") or {}).get("level"), "sandbox": bool(item.get("sandbox")),
               "location": item.get("location"), "adopted": bool(item.get("adopted"))}
        if check and item.get("kind") == "skill" and item.get("state") == "enabled":
            diff = _changes(item)
            if not diff["present"]:
                row["problem"] = "The folder is missing"
            elif diff["added"] or diff["removed"] or diff["changed"]:
                row["problem"] = ("Files changed since " + day(item.get("installed_at")) if item.get("adopted") else "Files differ from what was installed") + ": " + ", ".join(
                    f"{len(diff[kind])} {kind}" for kind in ("changed", "added", "removed") if diff[kind])
        rows.append(row)
    known = {Path(item.get("location") or "").resolve() for item in data["items"].values() if item.get("location")}
    named = {name.lower() for name, item in data["items"].items() if item.get("scope") != "project"}
    untracked, copies = [], []
    roots = [("global", apps.folder(app)) for app in apps.APPS] + ([("project", skills_dir("project", project))] if project else [])
    for scope, root in roots:
        if not root.is_dir():
            continue
        for folder in sorted(root.iterdir()):
            if not folder.is_dir() or not (folder / "SKILL.md").is_file() or folder.resolve() in known:
                continue
            known.add(folder.resolve())
            entry = {"name": folder.name, "scope": scope, "location": str(apps.origin_of(folder))}
            if scope == "global" and root != skills_dir() and folder.name.lower() in named:
                copies.append(entry)                          # another app's own copy of a skill that is already listed
                continue
            untracked.append(entry)
            if scope == "global":
                named.add(folder.name.lower())
    return {"ok": True, "tracked": rows, "not_tracked": untracked, "separate_copies": copies, "records_file": str(_path()),
            "note": "Skills under not_tracked were installed some other way. They can be checked, switched off and uninstalled like the others."}


def info(name: str) -> dict:
    data = load()
    key = _find(data, name)
    if not key:
        return {"ok": False, "error": f"Nothing recorded under '{name}'."}
    item = data["items"][key]
    return {"ok": True, "item": _public(item), "current_state": _changes(item) if item.get("kind") == "skill" else None}


def _on_disk(name: str, scope: str = "global", project: str | None = None) -> Path | None:
    """The folder of an installed skill, whatever its spelling. Only folders directly inside the skills folder count."""
    for root in [apps.folder(app) for app in apps.APPS] if scope == "global" else [skills_dir(scope, project)]:
        for folder in root.iterdir() if root.is_dir() else ():
            if folder.name.lower() == name.lower() and (folder / "SKILL.md").is_file():
                return apps.origin_of(folder)
    return None


def _describe(folder: Path, scope: str) -> dict:
    return {
        "name": folder.name, "kind": "skill", "scope": scope, "state": "enabled", "location": str(folder),
        "installed_at": now(), "adopted": True, "source": {}, "verdict": {}, "manifest": manifest(folder),
        "extra_paths": [], "commands_run": [], "rules": [], "previous_versions": [],
    }


def adopt(name: str, scope: str = "global", project: str | None = None, quiet: bool = False) -> dict:
    """Put a skill on record that was not installed by skill-manager. quiet: as part of another action, so no history line."""
    folder = _on_disk(name, scope, project)
    if not folder:
        return {"ok": False, "error": f"There is no installed skill called '{name}'."}
    data = load()
    if _find(data, folder.name):
        return {"ok": False, "error": f"'{folder.name}' is already on record."}
    data["items"][folder.name] = _describe(folder, scope)
    save(data)
    if not quiet:
        history("adopt", name=folder.name, location=str(folder))
    return {"ok": True, "name": folder.name, "files_recorded": len(data["items"][folder.name]["manifest"]),
            "note": "On record from now on. It has not been safety-checked yet; run check on it."}


def look(name: str, project: str | None = None) -> dict:
    """Like info, and also answers for a skill that is installed but not on record. Writes nothing."""
    found = info(name)
    if found["ok"]:
        return {**found, "recorded": True}
    for scope in ("global", "project") if project else ("global",):
        folder = _on_disk(name, scope, project)
        if folder:
            return {"ok": True, "item": _public(_describe(folder, scope)), "recorded": False,
                    "current_state": {"present": True, "added": [], "removed": [], "changed": []}}
    return found


def known(name: str, project: str | None = None) -> dict:
    """Make sure an installed skill is on record, so that it can be switched off or uninstalled. new: it was not before."""
    found = look(name, project)
    if not found["ok"]:
        return {"ok": False, "error": f"There is nothing called '{name}' here. Look up the name under Installed."}
    item = found["item"]
    if not found["recorded"]:
        outcome = adopt(item["name"], item["scope"], project, quiet=True)
        if not outcome["ok"]:
            return outcome
    return {"ok": True, "name": item["name"], "new": not found["recorded"]}


def release(name: str) -> None:
    """Take back a record that known() made, when nothing was done with it after all."""
    data = load()
    if (data["items"].get(name) or {}).get("adopted"):
        del data["items"][name]
        save(data)


def set_state(name: str, enabled: bool) -> dict:
    """Switch a skill off by moving its folder out of the skills folder, or back on again."""
    data = load()
    key = _find(data, name)
    if not key:
        return {"ok": False, "error": f"Nothing recorded under '{name}'."}
    item = data["items"][key]
    if item.get("kind") != "skill":
        return {"ok": False, "error": "Only skills can be switched off this way."}
    parked = ensure(data_home() / "disabled") / key
    home = Path(item["location"])
    shared = item.get("scope") != "project"
    problems = []
    if enabled:
        if item.get("state") == "enabled":
            return {"ok": True, "name": key, "state": "enabled", "unchanged": True, "note": "Already on."}
        if not parked.is_dir():
            return {"ok": False, "error": f"The parked copy is missing at {parked}."}
        if home.exists() or is_link(home):
            return {"ok": False, "error": f"Something already exists at {home}."}
        ensure(home.parent)
        shutil.move(str(parked), str(home))
        item["state"] = "enabled"
        for app in (item.get("apps") or []) if shared else ():
            try:
                apps.connect(app, key, home)
            except OSError as error:
                problems.append(f"{apps.APPS[app]}: {error}")
    else:
        if item.get("state") == "disabled":
            return {"ok": True, "name": key, "state": "disabled", "unchanged": True, "note": "Already off."}
        if not home.is_dir():
            return {"ok": False, "error": f"The skill folder is missing at {home}."}
        if shared:
            item["apps"] = apps.using(key, home)
        if parked.exists():
            remove_path(parked)
        real = home.resolve()
        shutil.move(str(home), str(parked))
        item["state"] = "disabled"
        problems = _disconnect_all(item, key, real)
    save(data)
    history("enable" if enabled else "disable", name=key)
    return {"ok": True, "name": key, "state": item["state"], "available_in": item.get("apps") if enabled else [], "problems": problems or None,
            "note": "Takes effect in new sessions."}


def _disconnect_all(item: dict, key: str, home: Path) -> list:
    """Take the links and entries of a skill away after its files have left. Returns what did not work."""
    problems = []
    for app in apps.APPS if item.get("scope") != "project" else ():
        try:
            apps.disconnect(app, key, home)
        except OSError as error:
            problems.append(f"{apps.APPS[app]}: {error}")
    return problems


def set_app(name: str, app: str, on: bool) -> dict:
    """Make a skill available in one app, or take it out of that app. The files exist once and are never copied.
    When the app whose folder holds them is switched off, they move to the folder of the next app that is still on."""
    data = load()
    key = _find(data, name)
    if not key:
        return {"ok": False, "error": f"Nothing recorded under '{name}'."}
    if app not in apps.APPS:
        return {"ok": False, "error": f"The app must be one of: {', '.join(apps.APPS)}."}
    item, label = data["items"][key], apps.APPS[app]
    if item.get("kind") != "skill" or item.get("scope") == "project":
        return {"ok": False, "error": f"{key} cannot be shared between apps. Only a skill that is installed for all projects can."}
    home, done = Path(item["location"]), {"ok": True, "name": key, "app": app}
    if item.get("state") == "disabled":
        if not on:
            return {**done, "available_in": [], "unchanged": True}
        if not apps.holder(home):
            return {"ok": False, "error": "Switch the skill on first."}
        before = {k: item.get(k) for k in ("location", "apps")}
        item.update(location=str(apps.best_place(key, [app])), apps=[app])
        save(data)
        outcome = set_state(key, True)
        if not outcome["ok"]:
            item.update(before)
            save(data)
            return outcome
        return {**done, "available_in": [app]}
    if not home.is_dir():
        return {"ok": False, "error": f"The skill folder is missing at {home}."}
    here = apps.state(app, key, home)
    if here == "own":
        return {"ok": False, "error": f"{label} has its own, separate copy of {key}. It is left alone."}
    using = apps.using(key, home)
    if on == (here != "off"):
        return {**done, "available_in": using, "unchanged": True}
    wanted = [a for a in apps.APPS if a in using and a != app or on and a == app]
    if home.resolve() == Path(__file__).resolve().parent.parent and not (wanted and apps.may_stay(home, wanted)):
        return {"ok": False, "error": f"Skill Manager itself is stored with {label}, so it stays on there."}
    if not wanted:
        outcome = set_state(key, False)
        return {**done, "available_in": []} if outcome["ok"] else outcome
    try:
        item["location"] = str(_arrange(key, home, using, wanted))
    except OSError as error:
        return {"ok": False, "error": f"That did not work ({error}). {key} is available in {apps.names(apps.using(key, home))}, as before."}
    item["apps"] = apps.using(key, Path(item["location"]))
    save(data)
    history("app-on" if on else "app-off", name=key, app=label)
    return {**done, "available_in": item["apps"], "location": item["location"], "note": "Takes effect in new sessions."}


def _arrange(key: str, home: Path, using: list, wanted: list) -> Path:
    """Make a skill available in exactly these apps. Moves the files only when they cannot stay. All of it, or nothing."""
    target = home if apps.may_stay(home, wanted) else apps.best_place(key, wanted)
    moved = False
    try:
        if target != home:
            for app in using:
                apps.disconnect(app, key, home)
            if target.exists():
                raise OSError(f"something already exists at {target}")
            ensure(target.parent)
            os.rename(home, target)
            moved = True
        for app in apps.APPS:
            now_ = apps.state(app, key, target)
            if app in wanted and now_ == "off":
                apps.connect(app, key, target)
            elif app not in wanted and now_ == "on":
                apps.disconnect(app, key, target)
        if set(apps.using(key, target)) != set(wanted):
            raise OSError("the apps did not take the change")
    except OSError:
        if moved:
            for app in apps.APPS:
                apps.disconnect(app, key, target)
            os.rename(target, home)
        for app in using:
            apps.connect(app, key, home)
        for app in apps.APPS:
            if app not in using and apps.state(app, key, home) == "on":
                apps.disconnect(app, key, home)
        raise
    return target


def leftovers(name: str) -> list:
    """Look in the usual places programs keep data for folders named after this item. Lists only."""
    wanted = re.sub(r"[^a-z0-9]", "", name.lower())
    if len(wanted) < 4:
        return []
    home = Path.home()
    places = [home / ".config", home / ".local" / "share", home / ".cache", home / ".local" / "state",
              home / "Library" / "Application Support", home / "Library" / "Caches", home]
    for variable in ("APPDATA", "LOCALAPPDATA"):
        if os.environ.get(variable):
            places.append(Path(os.environ[variable]))
            places.append(Path(os.environ[variable]) / "Programs")
    found = []
    own = [claude_dir().resolve()]
    for place_dir in places:
        try:
            entries = list(place_dir.iterdir())
        except OSError:
            continue
        for entry in entries:
            if re.sub(r"[^a-z0-9]", "", entry.name.lower()) != wanted or not entry.is_dir():
                continue
            if place_dir == home and not entry.name.startswith("."):
                continue  # directly in the home folder, only hidden settings folders count
            if entry.resolve() in own:
                continue
            found.append(str(entry))
    return sorted(set(found))


def _trail(item: dict, field: str) -> list:
    """The values of one field for the present version and every earlier one."""
    values = []
    for version in [item] + (item.get("previous_versions") or []):
        value = version.get(field)
        values += value if isinstance(value, list) else [value] if value else []
    return list(dict.fromkeys(values))


def _own_files(folder: Path, key: str) -> list:
    """Dated files of exactly this item: 'pdf-20261222-...' belongs to pdf, 'pdf-tools-20261222-...' does not."""
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.iterdir() if re.match(re.escape(key) + r"-\d{8}-\d{6}", path.name))


def remove(name: str, purge: bool = False, yes: bool = False, keep_copy: bool = True) -> dict:
    """Uninstall. Without yes=True this only reports what would be removed.

    Normal: removes the installed files and the record; a copy goes to the trash folder so it can be restored.
    Purge:  also removes the downloaded copy, saved reports, the sandbox, recorded data folders, backups and the
            trash copy. Nothing is kept.
    """
    data = load()
    key = _find(data, name)
    if not key:
        return {"ok": False, "error": f"Nothing recorded under '{name}'.",
                "hint": "Run list to see names. A skill that was not installed by skill-manager must be adopted first."}
    item = data["items"][key]
    home = data_home()
    steps, refused = [], []

    def plan(path, why, always=True):
        if not path:
            return
        target = Path(path)
        if not (target.exists() or target.is_symlink()):
            return
        if not safe_delete_target(target):
            refused.append({"path": str(target), "why": "too broad to delete safely"})
            return
        steps.append({"path": str(target), "why": why, "only_with_purge": not always})

    location = Path(item["location"]) if item.get("location") else None
    plan(location, "the installed files")
    plan(home / "disabled" / key, "the switched-off copy")
    for extra in item.get("extra_paths") or []:
        plan(extra, "a folder recorded as created by this item", always=purge)
    if purge:
        # Only what Skill Manager wrote itself, and nothing another installed item still refers to.
        # A local folder the user pointed at is theirs.
        def used_elsewhere(field, value):
            return any(value in _trail(other, field) for name_, other in data["items"].items() if name_ != key)

        for held in _trail(item, "quarantine"):
            if within(Path(held), home / "quarantine") and not used_elsewhere("quarantine", held):
                plan(held, "the downloaded copy kept for inspection", always=False)
                plan(held + ".about.json", "the note about that download", always=False)
        for report in _trail(item, "reports"):
            if within(Path(report), home / "reports") and not used_elsewhere("reports", report):
                plan(report, "a saved safety report", always=False)
        for folder, why in (("reports", "a saved safety report"), ("backups", "a backup of an earlier version"), ("trash", "an earlier trash copy")):
            for path in _own_files(home / folder, key):
                if str(path) not in {step["path"] for step in steps}:
                    plan(path, why, always=False)
        plan(home / "rules" / f"{key}.md", "its rule sheet", always=False)
    steps = [s for s in steps if purge or not s["only_with_purge"]]
    changes = _changes(item) if item.get("kind") == "skill" and item.get("state") == "enabled" else None
    possible = leftovers(key)
    recorded = {s["path"] for s in steps}
    possible = [p for p in possible if p not in recorded]
    using = apps.using(key, location) if location and location.is_dir() and item.get("kind") == "skill" and item.get("scope") != "project" else item.get("apps")
    summary = {
        "ok": True, "available_in": using, "name": key, "kind": item.get("kind"), "purge": purge, "will_remove": steps,
        "refused": refused, "sandbox": item.get("sandbox"),
        "changed_since_install": changes if changes and (changes.get("added") or changes.get("changed")) else None,
        "possible_leftovers": possible,
        "undo": None if purge else "A copy is kept in the trash folder; restore brings it back.",
    }
    if not yes:
        summary["done"] = False
        summary["note"] = ("Nothing has been removed yet. Show this list to the user, then run again with --yes. "
                           "possible_leftovers were NOT created through skill-manager: confirm each before deleting.")
        if item.get("sandbox"):
            summary["note"] += " The sandbox is removed separately with: sandbox destroy."
        return summary
    removed, failed = [], []
    real = location.resolve() if location else None
    for step in steps:
        target = Path(step["path"])
        try:
            if location and target == location and keep_copy and not purge and target.is_dir():
                trash = ensure(home / "trash") / f"{key}-{stamp()}"
                shutil.move(str(target), str(trash))
                summary["trash_copy"] = str(trash)
            else:
                remove_path(target)
            removed.append(step["path"])
        except OSError as error:
            failed.append({"path": step["path"], "error": str(error)})
    if not failed and location and item.get("kind") == "skill":
        failed += [{"path": problem.split(":")[0], "error": problem} for problem in _disconnect_all(item, key, real)]
        item["apps"] = using
    if not failed:
        trash_copy = summary.get("trash_copy")
        if trash_copy:
            data.setdefault("removed", {})[key] = {**item, "trash_copy": trash_copy, "removed_at": now()}
        else:
            data.get("removed", {}).pop(key, None)
        del data["items"][key]
        save(data)
    history("uninstall", name=key, purge=purge, removed=len(removed), failed=len(failed))
    summary.update({"done": not failed, "removed": removed, "failed": failed})
    summary.pop("will_remove", None)
    return summary


def plan_removal(name: str, purge: bool = False, project: str | None = None) -> dict:
    """What uninstalling would remove, for any installed skill. A record made for this answer is taken back."""
    found = known(name, project)
    if not found["ok"]:
        return found
    try:
        return remove(found["name"], purge)
    finally:
        if found["new"]:
            release(found["name"])


def delete_folder(path: str, yes: bool) -> dict:
    """Delete one leftover folder or file, after the same safety check uninstall uses."""
    target = Path(path).expanduser()
    if not (target.exists() or target.is_symlink()):
        return {"ok": False, "error": f"Nothing found at {target}."}
    if not safe_delete_target(target):
        return {"ok": False, "error": "That location is too broad or too important to delete through skill-manager.",
                "path": str(target)}
    files = sum(1 for _ in walk_files(target)) if target.is_dir() and not target.is_symlink() else 1
    if not yes:
        return {"ok": True, "done": False, "path": str(target), "files": files,
                "note": "Nothing has been deleted. Show the path to the user and run again with --yes if they agree. "
                        "This cannot be undone."}
    try:
        remove_path(target)
    except OSError as error:
        return {"ok": False, "error": str(error), "path": str(target)}
    history("delete-folder", path=str(target), files=files)
    return {"ok": True, "done": True, "path": str(target), "files": files}


def forget(name: str) -> dict:
    """Delete the copy an ordinary uninstall kept. After this it cannot be brought back."""
    data = load()
    gone = data.get("removed", {})
    key = _find({"items": gone}, name)
    if not key:
        return {"ok": False, "error": f"No kept copy of '{name}'."}
    copy = Path(gone[key].get("trash_copy") or "")
    if gone[key].get("trash_copy") and within(copy, data_home() / "trash") and copy.is_dir():
        remove_path(copy)
    del gone[key]
    save(data)
    history("forget", name=key)
    return {"ok": True, "name": key}


def restore(name: str) -> dict:
    """Bring back the most recently uninstalled copy from the trash folder."""
    data = load()
    gone = data.get("removed", {})
    key = name if name in gone else {k.lower(): k for k in gone}.get(name.lower())
    if not key:
        return {"ok": False, "error": f"No restorable copy of '{name}'. A full wipe (purge) cannot be undone."}
    item = gone[key]
    trash, home = Path(item.get("trash_copy", "")), Path(item["location"])
    if not trash.is_dir():
        return {"ok": False, "error": "The trash copy is no longer there."}
    if home.exists() or is_link(home):
        return {"ok": False, "error": f"Something already exists at {home}."}
    ensure(home.parent)
    shutil.move(str(trash), str(home))
    item.pop("trash_copy", None)
    item.pop("removed_at", None)
    item["state"] = "enabled"
    if item.get("kind") == "skill" and item.get("scope") != "project":
        for app in item.get("apps") or []:
            try:
                apps.connect(app, key, home)
            except OSError:
                pass                                          # the list shows where it is available
    data["items"][key] = item
    del gone[key]
    save(data)
    history("restore", name=key)
    return {"ok": True, "name": key, "location": str(home)}


def snapshot(label: str, roots: list) -> dict:
    """Record which files exist under some folders, so a later snapshot can show what an installer added."""
    listing_ = {}
    for root in roots:
        base = Path(root).expanduser()
        if not base.is_dir():
            continue
        for current, dirs, files in os.walk(base):
            depth = len(Path(current).relative_to(base).parts)
            if depth >= 3:
                dirs[:] = []
            for entry in dirs + files:
                full = Path(current) / entry
                try:
                    stat = full.lstat()
                    listing_[str(full)] = [stat.st_size, int(stat.st_mtime)]
                except OSError:
                    pass
    target = ensure(data_home() / "snapshots") / f"{slug(label)}.json"
    write_json(target, {"label": label, "taken_at": now(), "roots": [str(r) for r in roots], "entries": listing_})
    return {"ok": True, "saved": str(target), "entries": len(listing_)}


def snapshot_diff(before: str, after: str) -> dict:
    folder = data_home() / "snapshots"
    old = read_json(folder / f"{slug(before)}.json", None)
    new = read_json(folder / f"{slug(after)}.json", None)
    if not old or not new:
        return {"ok": False, "error": "One of the snapshots is missing."}
    added = sorted(set(new["entries"]) - set(old["entries"]))
    changed = sorted(k for k in new["entries"] if k in old["entries"] and new["entries"][k] != old["entries"][k]
                     and not Path(k).is_dir())
    top = []
    for path in added:
        if not any(within(Path(path), Path(parent)) for parent in top):
            top.append(path)
    return {"ok": True, "new": top[:200], "new_total": len(added), "changed": changed[:100],
            "note": "Record the folders under 'new' as extra_paths so uninstall can remove them."}


def tail_history(count: int = 30) -> dict:
    path = data_home() / "history.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-count:]
    except OSError:
        lines = []
    import json
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    return {"ok": True, "order": "most recent first", "events": events[::-1]}
