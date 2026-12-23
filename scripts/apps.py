"""Which apps can use a skill: Claude, Codex and Antigravity.

A skill is stored once. The app whose folder holds it finds it there; every other app is pointed to it, so that an
update reaches all of them at once.

  Claude, Codex   a link in the skills folder of the app (on Windows a junction, which needs no special rights)
  Antigravity     an entry in its skills.json, because it does not follow links

Antigravity also finds whatever is stored in the folder of Codex itself, though not links there. Its guide does not say
so; it was found by asking version 2.37 which skills it sees. So files stay in the folder of Codex only while both apps
are on. When neither Claude nor Antigravity is to hold them, they are kept in Skill Manager's own library.

Taking a skill out of an app removes the link or the entry, never the files behind it. A second, separate copy that an
app has of its own is left alone.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from _common import claude_dir, ensure, is_link, read_json_strict, stamp, data_home, unlink, write_json

APPS = {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity"}


def _home() -> Path:
    return Path(os.environ.get("SKILL_MANAGER_APPS_HOME") or Path.home())


def folder(app: str) -> Path:
    """Where the app looks for the user's own skills."""
    return {"claude": claude_dir() / "skills", "codex": _home() / ".agents" / "skills",
            "antigravity": _home() / ".gemini" / "config" / "skills"}[app]


def installed(app: str) -> bool:
    if app == "claude":
        return claude_dir().is_dir()
    given = os.environ.get("SKILL_MANAGER_APPS")          # for the tests
    if given is not None:
        return app in given.split(",")
    if app == "codex":
        return Path(os.environ.get("CODEX_HOME") or _home() / ".codex").is_dir() or bool(shutil.which("codex"))
    places = [_home() / ".gemini" / "antigravity", _home() / ".gemini" / "antigravity-ide", Path("/Applications/Antigravity.app")]
    if os.environ.get("LOCALAPPDATA"):
        places.append(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "antigravity")
    return any(place.is_dir() for place in places)


def available() -> list:
    return [app for app in APPS if installed(app)]


def names(chosen) -> str:
    """Claude, Codex and Antigravity"""
    words = [APPS[app] for app in APPS if app in chosen]
    return " and ".join(filter(None, [", ".join(words[:-1]), words[-1]])) if words else "no app"


def library() -> Path:
    return data_home() / "library"


def holder(real: Path) -> str | None:
    """The app in whose folder the files are, or "library"."""
    parent = Path(real).parent.resolve()
    if parent == library().resolve():
        return "library"
    return next((app for app in APPS if folder(app).resolve() == parent), None)


def may_stay(real: Path, wanted) -> bool:
    """Whether files can stay where they are without an app seeing them that should not."""
    where = holder(real)
    return {"codex", "antigravity"} <= set(wanted) if where == "codex" else where not in APPS or where in wanted


def best_place(name: str, wanted) -> Path:
    """Where to keep the files of a skill for these apps."""
    return next((folder(app) for app in ("claude", "antigravity") if app in wanted), library()) / name


def origin_of(place: Path) -> Path:
    """The folder with the files, when `place` is only a link to a skill in another app's folder."""
    if is_link(place):
        real = place.resolve()
        if holder(real):
            return real
    return place


# --------------------------------------------------------------------------- Antigravity's list

def _list_file() -> Path:
    return folder("antigravity").parent / "skills.json"


def _entries(data) -> list:
    if not isinstance(data, dict) or not isinstance(data.get("entries", []), list):
        raise OSError(f"{_list_file()} is not in the expected form")
    return data.get("entries", [])


def _same(entry, real: Path) -> bool:
    path = entry.get("path") if isinstance(entry, dict) else None
    try:
        return isinstance(path, str) and Path(path).is_absolute() and Path(path).resolve() == real.resolve()
    except OSError:
        return False


def _listed(real: Path) -> bool:
    try:
        return any(_same(entry, real) for entry in _entries(read_json_strict(_list_file(), {})))
    except OSError:
        return False


def _write_list(real: Path, on: bool) -> None:
    """Add or remove one entry. Everything else in the file stays; a copy of it is kept before the first change."""
    path = _list_file()
    data = read_json_strict(path, {})
    entries = _entries(data)
    kept = [entry for entry in entries if not _same(entry, real)]
    if on:
        kept.append({"path": real.resolve().as_posix()})
    if kept == entries:
        return
    if path.exists() and not list((data_home() / "backups").glob("antigravity-skills-*.json")):
        shutil.copyfile(path, ensure(data_home() / "backups") / f"antigravity-skills-{stamp()}.json")
    write_json(path, {**data, "entries": kept})


# --------------------------------------------------------------------------- one skill in one app

def state(app: str, name: str, real: Path) -> str:
    """home: the files are here. on: pointed to them. own: the app has a different skill of this name. off."""
    place, real = folder(app) / name, Path(real)
    if place.is_dir():
        if place.resolve() == real.resolve():             # what is recorded may itself be a link that the user made
            return "on" if is_link(place) and os.path.normcase(place) != os.path.normcase(real) else "home"
        return "own"
    if app == "antigravity":
        if _listed(real):
            return "on"
        shared = folder("codex") / name
        if shared.is_dir() and not is_link(shared):
            return "on" if shared.resolve() == real.resolve() else "own"
    return "off"


def states(name: str, real: Path) -> dict:
    return {app: state(app, name, real) for app in APPS}


def using(name: str, real: Path) -> list:
    """The apps that use exactly these files."""
    return [app for app, now_ in states(name, real).items() if now_ in ("home", "on")]


def connect(app: str, name: str, real: Path) -> None:
    if state(app, name, real) != "off":
        return
    if app == "antigravity":
        return _write_list(real, True)
    place = folder(app) / name
    ensure(place.parent)
    if is_link(place):                                    # left over, and leads nowhere
        unlink(place)
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(real.resolve()), str(place))
    else:
        os.symlink(real.resolve(), place, target_is_directory=True)


def disconnect(app: str, name: str, real: Path) -> None:
    """Works also when the files have just been moved away. Never touches the files."""
    if app == "antigravity":
        _write_list(real, False)
    place = folder(app) / name
    if is_link(place) and place.resolve() == Path(real).resolve():
        unlink(place)
