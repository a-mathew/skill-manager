"""Whole commands, run inside the window.

The helper draws every screen and reacts to every button itself, so the assistant is needed only for the one
thing a program cannot do: reading the downloaded code and judging it.

  begin()   install, scan, test, update, check: download, look up, check. Returns the leads to read up on.
  report()  the assistant's judgement goes in; report, options, install and the last screen follow.
  home() and the small commands need no assistant at all; the user's click in the window is the approval.

Pause   (stop) halts the running step. The user can continue, keep the download for later, or cancel.
Cancel  (abort, cancel) ends the command and deletes the download, its reports and its notes.
Close   ends the command, installs nothing, and keeps the download.

Whatever deletes something, or ends a command halfway, asks "Are you sure?" first (sure). Pause does not: it can be
taken back. The window's own process refuses such a button until that question has been answered.
"""
from __future__ import annotations

import os
import re
import secrets
import shlex
import threading
import time
import traceback
from pathlib import Path

import apps
import fetch
import origin
import pack
import registry
import rules
import sandbox
import scan
import wizard
from _common import (CANCEL, IS_WINDOWS, Problem, claude_dir, data_home, day, ensure, history, manifest, moment, now, read_json,
                     remove_path, skills_dir, slug, stamp, within, write_json)

VERDICT = {"safe": "Looks safe to install", "caution": "Install only with precautions", "danger": "Do not install",
           "unknown": "Could not check enough to say"}
SHORT = {"safe": "looks safe", "caution": "use with precautions", "danger": "not safe", "unknown": "not fully checked"}
STEPS = {"install": ["Download", "Safety check", "Report", "Options", "Install", "Finished"],
         "update": ["Download", "Safety check", "Report", "Options", "Install", "Finished"],
         "scan": ["Download", "Safety check", "Report"], "check": ["Safety check", "Report"],
         "test": ["Download", "Safety check", "Trial", "Report"]}
NAV = [{"id": "installed", "label": "Installed", "icon": "installed"}, {"id": "scan", "label": "Scan for threats", "icon": "scan"},
       {"id": "context", "label": "Context use", "icon": "context"}, {"id": "downloads", "label": "Downloads", "icon": "downloads"},
       {"id": "rules", "label": "Protection", "icon": "rules"}, {"id": "history", "label": "History", "icon": "history"},
       {"id": "help", "label": "Help", "icon": "help"}]
WORDS = {"install": "installation", "update": "update", "scan": "check", "check": "check", "test": "trial"}
STOP = {"id": "stop", "label": "Pause", "hint": "Halt here. You can continue afterwards."}
CLOSE = {"id": "close", "label": "Close", "primary": True}
DONE = {"id": "done", "label": "Close", "leaves": True}            # ends the command and closes the window at once
HERE = Path(__file__).resolve().parent.parent
SESSION = 200_000                    # tokens; the size of session the shares on the context page are measured against
LEVELS = {"serious": "Serious", "look": "Worth a look", "minor": "Minor"}
READER = {"codex": "Codex", "antigravity": "Antigravity"}.get(os.environ.get("SKILL_MANAGER_ASSISTANT", ""), "Claude")      # who runs this and reads the code
READ = {"id": "read", "label": f"Read with {READER}", "hint": f"{READER} opens the files and judges them. This can take several minutes and counts towards your {READER} usage."}
LIMITS = "A check lowers the risk. It cannot prove that software is safe."


class Ended(Exception):
    """The command is over; carries what the assistant is told."""

    def __init__(self, **result):
        super().__init__()
        self.result = result


class NoWindow:
    """Stands in when there is no window, so that the same steps run for the chat."""
    key = 0

    def show(self, _screen): pass
    def update(self, **_fields): pass
    def leave(self): pass

    def take(self, patience=0.5):
        time.sleep(patience)


# --------------------------------------------------------------------------- what is kept between two calls

def _session_file(ident: str) -> Path:
    return ensure(data_home() / "sessions") / f"{slug(ident)}.json"


def _load(ident) -> dict | None:
    return read_json(_session_file(ident), None) if ident else None


def _save(session: dict) -> None:
    write_json(_session_file(session["id"]), session)


def _clean_up(session: dict) -> int:
    """Delete what this command downloaded and wrote. A folder of the user's own is never touched."""
    files = 0
    if session.get("download"):
        files = fetch.discard(session["download"]).get("files", 0)
    for path in session.get("reports") or []:
        if within(Path(path), data_home() / "reports"):
            remove_path(Path(path))
    remove_path(_session_file(session["id"]))
    session.update(download=None, reports=[])
    return files


# --------------------------------------------------------------------------- screens used in several places

def _plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def sure(title: str, text: str, yes: str, no: str = "Go back", danger: bool = True, when: dict | None = None) -> dict:
    """The question a button asks before it does anything. `when` limits it to certain choices on the screen."""
    return {"title": title, "text": text, "yes": yes, "no": no, "danger": danger, **({"when": when} if when else {})}


def _steps(session: dict) -> list:
    """The steps on the left. A folder that is already on the computer is opened, not downloaded."""
    return [("Open folder" if step == "Download" and session.get("local") else step) for step in STEPS[session["mode"]]]


def _unchanged(session: dict) -> str:
    return (f"{session.get('replaces') or session.get('name') or 'The skill'} stays as it is." if session["mode"] in ("update", "check") else "Nothing has been installed.")


def _ending(session: dict, ident: str = "cancel", label: str = "Cancel", busy: bool = False, **more) -> dict:
    """The button that ends a command and deletes what it downloaded."""
    word = WORDS[session["mode"]]
    if session.get("download"):
        lost = "The downloaded files and their reports will be deleted. If you want them later, go back and close the window instead."
    elif session.get("local"):
        lost = "Your own folder is not touched."
    else:
        lost = "" if session["mode"] == "check" else "What has been downloaded so far will be deleted."
    return {"id": ident, "label": label, "hint": "End now and delete the download." if not session.get("local") and session["mode"] != "check" else "End now.", **more,
            "sure": sure(f"Are you sure you want to cancel the {word}?", f"{_unchanged(session)} {lost}".strip(), f"Cancel {word}", "Keep going" if busy else "Go back")}


def _closing(session: dict) -> dict:
    """Asked when the window is closed halfway."""
    kept = " The download is kept, and you find it under Downloads." if session.get("download") else ""
    return sure("Are you sure you want to close?", f"The {WORDS[session['mode']]} ends here. {_unchanged(session)}{kept}", "Close", danger=False)


def _refreshed() -> str:
    return f"Refreshed at {time.strftime('%H:%M:%S')}."


def _about(tokens: int) -> str:
    return f"{max(10, round(tokens, -1 if tokens < 1000 else -2)):,}"


def _brings(plugin: dict) -> str:
    """What comes with a plugin, in one line."""
    names = plugin["skills"]
    listed = f" ({', '.join(names)})" if 1 < len(names) <= 4 and plugin["kind"] == "plugin" else ""
    parts = [_plural(len(names), "skill") + listed if names else None] + [_plural(plugin[key], word) for key, word in (("agents", "agent"), ("commands", "command"), ("connectors", "connector")) if plugin[key]]
    parts = [part for part in parts + ["automatic actions" if plugin["hooks"] else None] if part] or ["no skills"]
    return ("Plugin with " if plugin["kind"] == "plugin" else "") + (", ".join(parts[:-1]) + " and " if len(parts) > 1 else "") + parts[-1]


def _context(use: dict) -> str:
    """How much context a skill takes, in one line."""
    if not use["always"]:
        return f"None until you call it yourself, then about {_about(use['used'])} tokens"
    return f"About {_about(use['always'])} tokens in every session, about {_about(use['used'])} more when it is used"


def _cancelled(files: int) -> dict:
    text = "Nothing was installed." + (f" The download ({_plural(files, 'file')}) and its reports have been deleted." if files else "")
    return {"title": "Cancelled", "status": "done", "blocks": [{"type": "text", "text": text}], "buttons": [CLOSE]}


def _stopped(session: dict) -> dict:
    kept = ("The download is complete and stored on this computer." if session.get("download") else
            "Your own folder has not been changed." if session.get("local") else "The download was not finished, and nothing of it is kept.")
    return {"title": "Paused", "status": "ask", "session": session["id"],
            "blocks": [{"type": "text", "text": f"Nothing is running and nothing has been installed. {kept}"}],
            "closeSure": _closing(session),
            "buttons": [_ending(session, "abort", "Cancel", danger=True)] + ([{"id": "keep", "label": "Keep for later"}] if session.get("download") else []) +
                       [{"id": "resume", "label": "Continue", "primary": True}]}


def _reading(session: dict) -> dict:
    return {"title": f"{session.get('reader') or READER} is reading the code", "status": "working", "statusText": "Reading", "session": session["id"],
            "blocks": [{"type": "text", "text": "The automatic checks are finished. Their results are leads, and many are false alarms, "
                                                f"so {session.get('reader') or READER} now opens the files behind them. The report follows here."},
                       {"type": "note", "text": "Nothing is installed without your approval."}],
            "closeSure": _closing(session), "buttons": [STOP, _ending(session, "abort", "Cancel", True)]}


def idle_button(show, screen: dict, button: str) -> None:
    """A button pressed while the assistant is reading and no command is waiting for it."""
    session = _load(screen.get("session"))
    if not session:
        return
    if button == "abort":
        files = _clean_up(session)
        _save({**session, "state": "aborted"})
        show(_cancelled(files))
    elif button == "stop":
        _save({**session, "state": "stopped"})
        show(_stopped(session))
    elif button == "resume":
        _save({**session, "state": "review"})
        show(_reading(session))
    elif button in ("keep", "close"):
        _save({**session, "state": "closed"})
        if button == "keep":
            show({"title": "Kept for later", "status": "done", "buttons": [CLOSE],
                  "blocks": [{"type": "text", "text": "Nothing was installed. The download is stored under Downloads."}]})


# --------------------------------------------------------------------------- the commands

def _taken(name: str, homes: list) -> bool:
    return registry.info(name)["ok"] or any((home / slug(name)).exists() for home in homes)


def _free(name: str, homes: list) -> str:
    number, candidate = 2, name
    while _taken(candidate, homes):
        candidate, number = f"{name}-{number}", number + 1
    return candidate


class Flow:
    def __init__(self, win=None):
        self.win = win or NoWindow()
        self.chat = win is None
        self.session: dict = {}
        self.did: list = []

    # ---- talking to the user

    def ask(self, screen: dict) -> dict:
        if self.session and "nav" not in screen:
            screen = {"closeSure": _closing(self.session), **screen}
        answer = self.win.ask(screen)
        if answer["button"] in ("close", "timeout", "replaced"):
            if answer["button"] == "timeout":
                self.win.show({"title": "No answer", "status": "done", "buttons": [CLOSE], "blocks": [
                    {"type": "text", "text": "Skill Manager stopped waiting. Nothing further was changed."}]})
            raise Ended(ended=answer["button"], did=self.did, download_kept=bool(self.session.get("download")))
        return answer

    def tell(self, title: str, blocks: list, status: str = "done", buttons: list | None = None) -> None:
        if self.inside:
            return
        self.win.show({"title": title, "status": status, "blocks": blocks, "buttons": buttons or [CLOSE],
                       "current": 99 if status == "done" else self.current})

    current = 0
    jump = None
    inside = False

    def abort(self) -> None:
        files = _clean_up(self.session) if self.session else 0
        self.win.show(_cancelled(files))
        raise Ended(cancelled=True, download_deleted=bool(files), did=self.did)

    def work(self, title: str, text: str, job):
        """Run job(progress) while the window stays usable: Pause, Cancel and Close act within a second."""
        def progress(label, percent=None):
            blocks = [{"type": "text", "text": text}]
            if percent is not None:
                blocks.append({"type": "progress", "percent": percent, "label": label})
            self.win.update(blocks=blocks, statusText="Working" if percent is not None else label)

        while True:
            CANCEL.clear()
            box = {}

            def runner():
                try:
                    box["result"] = job(progress)
                except Problem as problem:
                    box["error"] = str(problem)
                except Exception as error:  # noqa: BLE001 - shown to the user, not swallowed
                    box["error"] = f"{error.__class__.__name__}: {error}"

            self.win.show({"title": title, "status": "working", "current": self.current, "closeSure": _closing(self.session),
                           "buttons": [STOP, _ending(self.session, "abort", "Cancel", True)], "blocks": [{"type": "text", "text": text}], "statusText": "Working"})
            thread = threading.Thread(target=runner, daemon=True)
            thread.start()
            pressed = None
            while thread.is_alive() and not pressed:
                pressed = (self.win.take(0.4) or {}).get("button")
            if pressed:
                CANCEL.set()
                thread.join()
                CANCEL.clear()
                if pressed == "stop":
                    pressed = self.ask({**_stopped(self.session), "current": self.current})["button"]
                    if pressed == "resume":
                        continue
                if pressed == "abort":
                    self.abort()
                if pressed == "keep":
                    self.tell("Kept for later", [{"type": "text", "text": "Nothing was installed. The download is stored under Downloads."}])
                raise Ended(ended=pressed, download_kept=bool(self.session.get("download")), did=self.did)
            if "error" in box:
                raise Problem(box["error"])
            return box["result"]

    # ---- first half: download and check

    def begin(self, mode: str, target: str, only: str | None = None, ref: str | None = None, project: str | None = None,
              budget: int = 420, force: bool = False, use_login: bool = False, sandbox_first: bool = False) -> dict:
        session = self.session = {"id": secrets.token_hex(4), "mode": mode, "reader": READER, "state": "checking", "reports": [], "download": None,
                                  "project": project or self._project(), "sandbox_first": sandbox_first}
        for note in (data_home() / "sessions").glob("*.json"):       # notes of commands nobody came back to
            if time.time() - note.stat().st_mtime > 7 * 86400:
                remove_path(note)
        if mode not in ("check", "update"):
            own = fetch.parse_target(target)
            session["local"] = own["path"] if own["kind"] == "local" and not fetch.reopen(target) else None      # a stored download is still one
        steps = _steps(session)
        self.win.show({"heading": f"{mode.capitalize()} " + re.split(r"[\\/]", target.rstrip("\\/"))[-1], "steps": steps, "title": "Starting", "status": "working"})
        if mode == "test" and not self._sandbox_ready():
            raise Problem("There is no sandbox on this computer, so nothing can be tried out safely. "
                          "On Windows it needs WSL with Ubuntu; on Ubuntu it needs the package bubblewrap.")
        item = None
        if mode in ("check", "update"):
            found = registry.look(target, self._project())
            if not found["ok"]:
                raise Problem(_missing(target))
            item = found["item"]
            if mode == "update" and item.get("state") == "disabled":
                raise Problem(f"'{item['name']}' is switched off. Switch it on first, then look for a newer version.")
        if mode == "check":
            place = Path(item["location"]) if item.get("state") == "enabled" else data_home() / "disabled" / item["name"]
            if not place.is_dir():
                raise Problem(f"The folder of '{item['name']}' is missing: {place}")
            got = {"ok": True, "path": str(place), "target_path": str(place), "target_is_a_skill": (place / "SKILL.md").is_file(),
                   "suggested_name": item["name"], "skills_found": [], "url": (item.get("source") or {}).get("url"),
                   "commit": (item.get("source") or {}).get("commit"), "files": item["files_recorded"]}
            session["background"] = {}
        else:
            got = self._download(session, target, item, ref, force, use_login)
        root = Path(got["path"])
        chosen = [Path(got["target_path"]).resolve().relative_to(root.resolve()).as_posix()] if got["target_path"] != got["path"] else []
        if item:
            chosen = chosen if chosen != ["."] else []
        elif not got["target_is_a_skill"] and got.get("skills_found"):
            chosen = self._pick(got["skills_found"], only)
        session.update(root=str(root), only=chosen, url=got.get("url"), ref=got.get("ref"), commit=got.get("commit"),
                       commit_date=got.get("commit_date"), replaces=item["name"] if item and mode == "update" else None)
        session["skills"] = [{"path": folder, "name": (item or {}).get("name") or next(
            (s["name"] for s in got.get("skills_found") or [] if s["folder"] == folder), got["suggested_name"])}
            for folder in (chosen or (["."] if (root / "SKILL.md").is_file() else [s["folder"] for s in got.get("skills_found") or []]))
            if (root / folder / "SKILL.md").is_file()]
        session["name"] = (item or {}).get("name") or (session["skills"][0]["name"] if len(session["skills"]) == 1 else got["suggested_name"])

        self.current = steps.index("Safety check")
        inventory, scanner = self.work("Checking the files", "Every file is read without running any of it. "
                                       f"The scanner then looks for known warning signs, for at most {max(1, budget // 60)} minutes.",
                                       lambda progress: self._check(root, chosen, budget if mode != "test" else 0, progress))
        saved = ensure(data_home() / "reports") / f"{slug(session['name'])}-{stamp()}-scan.json"
        write_json(saved, {"target": str(root), "only": chosen, "inventory": inventory, "scanner": scanner})
        session["reports"].append(str(saved))
        coverage = scanner.get("coverage") or {}
        session["checked"] = (f"{_plural(inventory['files'], 'file')} by the built-in checks" +
                              (f", {coverage['files_scanned']} of {coverage['files_planned']} by the scanner" if coverage else ""))
        session["skipped"] = inventory["folders_not_checked"][:10]
        session["state"] = "review"
        _save(session)
        history("scan", name=session["name"], path=str(root), saved=str(saved))
        self.current += 1
        self.win.show({**_reading(session), "current": self.current})
        leads = self._leads(session, inventory, scanner, item, saved)
        self.win.leave()
        return leads

    def _download(self, session, target, item, ref, force, use_login) -> dict:
        mode = session["mode"]
        source = (item or {}).get("source") or {}
        if item:
            if not source.get("url"):
                raise Problem(f"There is no address on record for '{item['name']}', so there is nowhere to look for a newer version.")
            fixed = re.fullmatch(r"[0-9a-f]{7,40}", source.get("ref") or "")        # one exact version was asked for at the time
            target, ref = source["url"], ref or (None if fixed else source.get("ref"))
        kept = None if item else fetch.reopen(target)

        def job(progress):
            if item:
                progress("Looking for a newer version")
                newest = fetch.latest_commit(target, ref)
                if newest and newest == source.get("commit"):
                    return {"same": True}
            if kept:
                got = kept
            else:
                progress("Opening the folder" if session.get("local") else "Downloading")
                got = fetch.fetch(target, ref, force, use_login)
                if not got["ok"]:
                    raise Problem(" ".join(filter(None, [got.get("error"), got.get("hint")])))
            if got["kind"] == "local":
                session["local"] = got["path"]
            else:
                session["download"] = got["path"]
            if item and source.get("subpath"):
                inner = Path(got["path"]) / source["subpath"]
                if not (inner / "SKILL.md").is_file():
                    raise Problem(f"The newer version of the project no longer contains '{source['subpath']}'.")
                got.update(target_path=str(inner), target_is_a_skill=True)
            if got["kind"] == "github" and not CANCEL.is_set():
                progress("Looking up who made it")
                session["background"] = fetch.trust(got["url"])
            return got

        text = ("The copy you kept earlier is used. " if kept else "The project goes into a holding folder with everything that could "
                "run switched off. ") + "Your GitHub login is " + ("used, because you asked for it." if use_login else "not used.")
        if session.get("local"):
            text = "Your folder is read where it is. Nothing in it is run or changed."
        got = self.work("Looking for a newer version" if item else "Opening the folder" if session.get("local") else "Downloading", text, job)
        if got.get("same"):
            self.tell("Up to date", [{"type": "text", "text": f"You already have the newest version of {item['name']}."}])
            raise Ended(up_to_date=item["name"])
        if got.get("problem"):
            raise Problem(got["problem"])
        return got

    def _pick(self, skills: list, only: str | None) -> list:
        """A project can hold several skills. Checking only the wanted ones saves time and gives each its own verdict."""
        if only == "everything":
            return []
        if only:
            wanted = [part.strip().strip("/").lower() for part in only.split(",")]
            chosen = [s["folder"] for s in skills if s["name"].lower() in wanted or s["folder"].lower() in wanted]
            if not chosen:
                raise Problem(f"None of the skills in this project is called '{only}'. It has: " + ", ".join(s["name"] for s in skills[:20]))
            return [c for c in chosen if c != "."]
        if len(skills) == 1:
            return [skills[0]["folder"]] if skills[0]["folder"] != "." else []
        if self.chat:
            raise Ended(choose=[s["name"] for s in skills], next="Ask which are wanted, then: go install "
                        f"\"{Path(self.session['download']).name if self.session['download'] else self.session['local']}\" --only NAME,NAME  (or --only everything)")
        answer = self.ask({"title": "Which parts do you want?", "status": "ask", "current": 0,
                           "blocks": [{"type": "text", "text": f"This project contains {len(skills)} skills. Only what you choose is checked and offered for installation."}],
                           "options": [{"type": "check", "id": s["folder"], "label": s["name"], "hint": s["folder"], "value": len(skills) <= 3} for s in skills] +
                                      [{"type": "check", "id": "*", "label": "The whole project", "hint": "Checks every file. Takes longer."}],
                           "buttons": [_ending(self.session), {"id": "next", "label": "Continue", "primary": True}]})
        if answer["button"] == "cancel":
            self.abort()
        picked = [s["folder"] for s in skills if answer["options"].get(s["folder"])]
        if answer["options"].get("*"):
            return []
        return picked or self._pick(skills, None)

    def _check(self, root: Path, only: list, budget: int, progress) -> tuple:
        progress("Reading every file")
        inventory = scan.inventory(str(root), only=only)
        if not budget:
            return inventory, {"available": False}
        first = {e["file"] for entry in inventory["checks"].values() if entry["level"] in ("high", "medium")
                 for e in entry["examples"] if e.get("level") in ("high", "medium")} | {e["file"] for e in inventory["runs_automatically"]}
        progress("Starting the scanner", 0)
        return inventory, scan.scanner(str(root), budget=budget, first=first, only=only, progress=lambda done, total: progress(
            f"Scanner: {done} of {_plural(total, 'file')}", 100 * done / max(1, total)))

    def _leads(self, session: dict, inventory: dict, scanner: dict, item: dict | None, saved: Path) -> dict:
        """What the assistant needs to judge the project, and no more. The complete results are in the saved file."""
        background = session.get("background") or {}
        facts = background.get("facts") or {}
        result = {
            "ok": True, "session": session["id"], "window": not self.chat, "mode": session["mode"], "name": session["name"], "folder": session["root"],
            "what_it_is": inventory["what_it_is"], "files": inventory["files"],
            "skills": [{**s, **({"description": d["description"][:200], "programs": d["has_scripts"], "asks_to_preapprove": d["allowed_tools"],
                                 "links_outside_its_folder": d["links_outside_folder_count"]} if d else {})}
                       for s in session["skills"] for d in [next((x for x in inventory["skills"] if x["folder"] == s["path"]), None)]],
            "background": {k: facts[k] for k in ("stars", "age_days", "owner_account_age_days", "contributors_seen", "latest_release") if facts.get(k) is not None},
            "background_warnings": background.get("warnings"),
            "leads": [f"{entry['level']} {name} x{entry['count']}: " + " | ".join(f"{e['file']}:{e['line']} {e['text'][:110]}" for e in entry["examples"][:3])
                      for name, entry in inventory["checks"].items() if entry["level"] in ("high", "medium")][:14],
            "minor_leads": [name for name, entry in inventory["checks"].items() if entry["level"] == "low"],
            "runs_automatically": [f"{e['file']} ({e['when']}): {e['runs'][:120]}" for e in inventory["runs_automatically"]][:12],
            "setup_code_in_add_ons": inventory["add_ons"]["run_setup_code_on_install"][:12],
            "ready_made_programs": [b["file"] for b in inventory["programs_already_built"]][:12],
            "contacts": [h["host"] for h in inventory["internet_addresses"]][:15],
            "folders_not_checked": inventory["folders_not_checked"][:10],
            "full_results": str(saved)}
        if scanner.get("available"):
            coverage, grouped = scanner["coverage"], {}
            for f in scanner["serious_findings"]:
                grouped.setdefault((f["severity"], f["id"], f["category"]), []).append(f"{f['file']}:{f['line']}")
            result["scanner"] = {"checked": f"{coverage['files_scanned']}/{coverage['files_planned']} files", "counts": scanner["counts"],
                                 "serious": [f"{sev} {cid} {cat}: " + ", ".join(where[:3]) + (f" +{len(where) - 3}" if len(where) > 3 else "")
                                             for (sev, cid, cat), where in grouped.items()][:15]}
        elif session["mode"] != "test":
            result["scanner"] = scanner.get("note")
        texts = [rel for rel, full in scan._files(Path(session["root"]), session["only"]) if scan._scannable(rel, full)]
        if item and session["mode"] == "update":
            new, old = manifest(Path(session["root"]) / session["skills"][0]["path"]), item_manifest(item["name"])
            result["changed"] = {"changed": sorted(k for k in new if k in old and new[k] != old[k])[:40], "new": sorted(set(new) - set(old))[:40],
                                 "gone": sorted(set(old) - set(new))[:40]}
            result["read"] = result["changed"]["changed"] + result["changed"]["new"]
        elif session["skills"] and len(texts) <= 60:
            result["read"] = texts
        if self.chat:
            result["next"] = "No window: judge the code (references/review.md), report in the chat, and install with: place --session " + session["id"] + " (references/chat.md)"
        else:
            result["next"] = f"Read the code (references/review.md), write the judgement file, then: go report --file FILE --session {session['id']}"
        return result

    # ---- second half: report, options, install

    def report(self, review: dict, session: dict) -> dict:
        self.session = session
        state, mode = session.get("state"), session["mode"]
        if state == "aborted":
            remove_path(_session_file(session["id"]))
            return {"ok": True, "cancelled": True, "download_deleted": not session.get("local") or None}
        if state == "closed":
            return {"ok": True, "ended": "close", "download_kept": bool(session.get("download"))}
        steps = _steps(session)
        self.win.show({"heading": f"{mode.capitalize()} {session['name']}", "steps": steps, "title": "Report", "status": "working"})
        if state == "stopped":
            self.current = steps.index("Report")
            button = self.ask({**_stopped(session), "current": self.current})["button"]
            if button == "abort":
                self.abort()
            if button == "keep":
                self.tell("Kept for later", [{"type": "text", "text": "Nothing was installed. The download is stored under Downloads."}])
                return {"ok": True, "ended": "keep", "download_kept": True}
        parts = self._parts(review, session)
        level = review["verdict"]
        trial = None
        if mode == "test":
            trial = self._trial(review, parts[0]["path"] if parts else ".")
        result = self._report_loop(review, parts, level, trial)
        remove_path(_session_file(session["id"]))
        return {"ok": True, **result}

    @staticmethod
    def _parts(review: dict, session: dict) -> list:
        given = {p["name"]: p for p in review.get("parts") or []}
        return [{**s, "verdict": given.get(s["name"], review)["verdict"], "reason": given.get(s["name"], review).get("reason", "")}
                for s in session["skills"]]

    def _report_loop(self, review, parts, level, trial) -> dict:
        session, mode = self.session, self.session["mode"]
        can_install = [p for p in parts if p["verdict"] != "danger"] if level != "danger" else []
        plan = review.get("install_plan") if level != "danger" else None
        delete = {"id": "cancel", "label": "Delete download", "sure": sure("Are you sure you want to delete the download?",
                  "The downloaded files and their reports will be deleted. You can download the project again at any time.", "Delete")}
        self.current = STEPS[mode].index("Report")
        if mode in ("install", "update"):
            if level == "danger" or not (can_install or plan):
                buttons = [{"id": "keep", "label": "Keep download"}, {**delete, "primary": True}] if session.get("download") else [{**DONE, "primary": True}]
            else:
                buttons = [_ending(session), {"id": "next", "label": "Continue", "primary": True}]
        elif mode == "check":
            self._known(session["name"])
            registry.record(session["name"], {"verdict": {"level": level, "summary": review.get("reason", ""), "checked_at": now()}})
            buttons = ([{"id": "uninstall", "label": "Uninstall", "danger": True}, {"id": "off", "label": "Switch off"}] if level in ("caution", "danger") else []) + \
                      [{**DONE, "primary": True}]
        else:
            buttons = ([delete] if session.get("download") else []) + \
                      ([{"id": "next", "label": "Install"}] if can_install else []) + [{**DONE, "primary": True}]
        while True:
            button = self.ask({"title": "Safety report", "status": "ask", "current": self.current, "blocks": self._report_blocks(review, parts, trial) + (
                               [{"type": "note", "text": "The download stays under Downloads until you delete it."}] if mode in ("scan", "test") and session.get("download") else
                               [{"type": "note", "text": "This folder was already on your computer. Skill Manager does not change or delete it."}] if session.get("local") else []),
                               "buttons": buttons})["button"]
            if button == "cancel":
                self.abort()
            if button in ("done", "keep"):
                kept = bool(session.get("download"))
                self.tell("Finished", [{"type": "text", "text": "Nothing was installed." + (" The download is stored under Downloads." if kept else "")
                                        if mode != "check" else f"The result has been recorded for {session['name']}."}])
                return {"installed": [], "download_kept": kept, "trial": session.get("trial")} if mode != "check" else {"checked": session["name"]}
            if button == "off":
                outcome = registry.set_state(session["name"], False)
                if not outcome["ok"]:
                    raise Problem(outcome["error"])
                self.tell("Switched off", [{"type": "text", "text": f"{session['name']} is off in new sessions. It has not been deleted."}])
                return {"switched_off": session["name"]}
            if button == "uninstall":
                return self.uninstall(session["name"])
            if plan and not can_install:
                return self._approve_plan(plan)
            done = self._options(review, can_install)
            if done:
                return done

    def _report_blocks(self, review, parts, trial) -> list:
        session = self.session
        facts = ((session.get("background") or {}).get("facts")) or {}
        blocks = [{"type": "verdict", "level": "caution" if review["verdict"] == "unknown" else review["verdict"], "label": VERDICT[review["verdict"]],
                   "text": review.get("reason", "")}]
        if len(parts) > 1:
            blocks.append({"type": "rows", "items": [{"title": p["name"], "name": p["name"], "detail": f"{VERDICT[p['verdict']]}. {p['reason']}"} for p in parts]})
        if trial:
            blocks += trial
        concerns = [f if isinstance(f, dict) else dict(zip(("level", "title", "detail"), f)) for f in review.get("findings") or []]
        if concerns:
            blocks += [{"type": "heading", "text": "What to know"}, {"type": "findings", "items": concerns}]
        rows = []
        if facts:
            years = (facts.get("age_days") or 0) / 365
            age = f"{years:.0f} years old" if years >= 2 else _plural(max(1, (facts.get("age_days") or 0) // 30), "month") + " old"
            rows += [["Made by", (facts.get("full_name") or "").split("/")[0]], ["Project", f"{age}, {facts.get('stars') or 0:,} stars on GitHub"]]
        if session.get("commit"):
            rows.append(["Version", session["commit"][:10] + (f", from {day(session['commit_date'])}" if session.get("commit_date") else "")])
        rows.append(["Checked", session.get("checked", "")])
        blocks += [{"type": "heading", "text": "Details"}, {"type": "facts", "items": rows}]
        missing = list(review.get("not_checked") or [])
        if session.get("skipped"):
            missing.append("Folders that are left out and will not be installed: " + ", ".join(session["skipped"][:4]))
        if missing:
            blocks += [{"type": "heading", "text": "Not checked"}, {"type": "list", "items": missing}]
        return blocks + [{"type": "note", "text": LIMITS}]

    def _options(self, review: dict, parts: list, warning: str = "") -> dict | None:
        session, everything = self.session, parts
        before = session.get("answers") or {}
        project = session.get("project")
        old = session.get("replaces")
        options = []
        if len(parts) > 1:
            options += [{"type": "check", "id": "part:" + p["path"], "label": p["name"], "hint": VERDICT[p["verdict"]], "value": before.get("part:" + p["path"], True)} for p in parts]
        if project and not old:
            options.append({"type": "radio", "id": "scope", "label": "Projects", "value": before.get("scope", "global"), "choices": [
                {"id": "global", "label": "All projects", "hint": "In the apps you tick below."}, {"id": "project", "label": "This project only, in Claude", "hint": project}]})
        if not old:
            options += [{"type": "check", "id": "app:" + app, "group": "Available in" if number == 0 and not project else "For all projects, use it in" if number == 0 else None, "app": app, "label": apps.APPS[app],
                         "value": before.get("app:" + app, app == "claude")} for number, app in enumerate(apps.available())]
        homes = [apps.folder(app) for app in apps.available()] + ([skills_dir("project", project)] if project else [])
        taken = [p["name"] for p in parts if _taken(p["name"], homes)] if not old else []
        if taken:
            options.append({"type": "radio", "id": "same", "label": f"You already have a skill called {', '.join(taken)}", "value": before.get("same", "replace"), "choices": [
                {"id": "replace", "label": "Replace it", "hint": "A copy of the present version is kept."},
                {"id": "beside", "label": "Install next to it", "hint": "The new one is called " + ", ".join(_free(name, homes) for name in taken) + "."}]})
        if review.get("try") and self._sandbox_ready() and not session.get("tried"):
            options.append({"type": "check", "id": "sandbox", "group": "Trial", "label": "Try it in a sandbox first", "value": before.get("sandbox", session.get("sandbox_first", False)),
                            "hint": "Runs it in a closed-off copy with fake passwords and no internet, and shows what it did."})
        state = rules.status()
        if state["core_in_place"] < state["core_total"]:
            options.append({"type": "check", "id": "rules", "group": "Protection", "label": "Stop Claude from opening saved passwords and keys", "value": before.get("rules", False),
                            "hint": f"Adds {state['core_total'] - state['core_in_place']} lines to Claude's settings file. You can undo this under Protection."})
        uses = [scan.context(str(Path(session["root"]) / p["path"]), p["name"]) for p in parts]
        count = sum(sum(1 for _ in scan._files(Path(session["root"]), [p["path"]] if p["path"] != "." else None)) for p in parts)
        limited = sorted({words for p in parts for words in scan.claude_only(Path(session["root"]) / p["path"])}) if not old and len(apps.available()) > 1 else []
        answer = self.ask({"title": "Options", "status": "ask", "statusText": warning, "current": STEPS["install"].index("Options") if session["mode"] != "scan" else self.current, "options": options,
                           "blocks": [] if len(parts) > 1 else [{"type": "text", "text": f"{parts[0]['name']} is ready to install."}],
                           "after": [{"type": "facts", "items": ([["Outside Claude", f"May work only partly. The guide uses {', '.join(limited)}"]] if limited else []) + [["Files", str(count)], ["Runs during install", "Nothing"],
                                      ["Context", _context({k: sum(u[k] for u in uses) for k in uses[0]}) + (", all together" if len(uses) > 1 else "")]] +
                                      ([["Present version", "A copy is kept"]] if old else [])}],
                           "buttons": [_ending(session), {"id": "back", "label": "Go back"},
                                       {"id": "install", "label": "Update" if old else "Install", "primary": True}]})
        chosen = session["answers"] = answer["options"]
        if answer["button"] == "cancel":
            self.abort()
        if answer["button"] == "back":
            return None
        if len(parts) > 1:
            parts = [p for p in parts if chosen.get("part:" + p["path"])]
            if not parts:
                return self._options(review, [p for p in self._parts(review, session) if p["verdict"] != "danger"])
        if not old and chosen.get("scope", "global") == "global" and not any(chosen.get("app:" + app) for app in apps.APPS):
            return self._options(review, everything, "Tick at least one app.")
        if chosen.get("sandbox"):
            shown = self._trial(review, parts[0]["path"])
            session["tried"] = True
            again = self.ask({"title": "What happened in the sandbox", "status": "ask", "current": self.current, "blocks": shown,
                              "buttons": [_ending(session), {"id": "install", "label": "Install", "primary": True}]})
            if again["button"] == "cancel":
                self.abort()
        return self._install(parts, review, chosen)

    def _install(self, parts: list, review: dict, chosen: dict) -> dict:
        session = self.session
        scope = chosen.get("scope", "global")
        done, failed = [], []
        previous = registry.info(session["replaces"])["item"] if session.get("replaces") else {}
        for part in parts:
            name, replace = part["name"], bool(session.get("replaces")) or chosen.get("same") == "replace"
            scope = previous.get("scope", scope)
            where = str(Path(previous["location"]).parents[2]) if previous.get("scope") == "project" else session.get("project")
            homes = [apps.folder(app) for app in apps.APPS] + ([skills_dir("project", where)] if where else [])
            use_in = [app for app in apps.APPS if chosen.get("app:" + app)] if scope == "global" and not session.get("replaces") else None
            if replace and not registry.info(name)["ok"]:         # present, but never recorded: record it, so that a copy is kept
                for other in ("global", "project") if where else ("global",):
                    if (other != scope or scope == "global") and registry._on_disk(name, other, where):
                        registry.adopt(name, other, where)
            if chosen.get("same") == "beside":
                name = _free(name, homes)
            details = {"source": {"url": session.get("url"), "ref": session.get("ref"), "commit": session.get("commit"),
                                  "subpath": part["path"] if part["path"] != "." else None},
                       "verdict": {"level": part["verdict"], "summary": part["reason"], "checked_at": now()}, "quarantine": session.get("download"), "reports": session.get("reports")}
            try:
                outcome = registry.place(str(Path(session["root"]) / part["path"]), name, scope, where, replace, details, yes=True, use_in=use_in)
            except (OSError, Problem) as error:
                outcome = {"ok": False, "error": str(error)}
            (done if outcome["ok"] else failed).append({"name": name, "location": outcome.get("location"), "error": outcome.get("error"), "apps": outcome.get("available_in"), "without": outcome.get("not_available_in")})
        added = None
        if chosen.get("rules") and done:
            added = rules.apply("core", yes=True).get("added", 0)
        blocks = []
        if done:
            names = " and ".join(filter(None, [", ".join(f"{d['name']}" for d in done[:-1]), f"{done[-1]['name']}"]))
            blocks += [{"type": "text", "text": f"{names} {'is' if len(done) == 1 else 'are'} available in new sessions of {apps.names(done[0]['apps'] or ['claude'])}."},
                       {"type": "facts", "items": [["Installed in", str(Path(done[0]["location"]).parent)]] +
                        [["Context" + (f", {d['name']}" if len(done) > 1 else ""), _context(scan.context(d["location"], d["name"]))] for d in done] +
                        ([["Protection", f"{added} rules added"]] if added is not None else []) + ([["Download", "Stored under Downloads"]] if session.get("download") else [])}]
        without = [f"{d['name']}: {problem}" for d in done for problem in d["without"] or []]
        if without:
            blocks += [{"type": "heading", "text": "Not available everywhere"}, {"type": "list", "items": without}]
        if failed:
            blocks += [{"type": "heading", "text": "Not installed"}, {"type": "findings", "items": [{"level": "high", "title": f["name"], "detail": f["error"]} for f in failed]}]
        if done:
            blocks += [{"type": "heading", "text": "To remove"}, {"type": "code", "text": "\n".join(f"{'$' if READER == 'Codex' else '/'}skill-manager uninstall {d['name']}" for d in done)}]
        self.tell("Installed" if done and not failed else "Partly installed" if done else "Not installed", blocks, "done" if done else "error")
        return {"installed": [{"name": d["name"], "location": d["location"], "available_in": d["apps"]} for d in done], "failed": [{"name": f["name"], "error": f["error"]} for f in failed],
                "rules_added": added, "trial": session.get("trial"), "download_kept": bool(session.get("download"))}

    def _approve_plan(self, plan: list) -> dict:
        """Plugins, connectors and programs: the assistant carries out the plan after this yes, and only this plan."""
        answer = self.ask({"title": "What installing it does", "status": "ask", "current": STEPS["install"].index("Options"),
                           "blocks": [{"type": "text", "text": "Unlike a skill, this has to run its own setup on your computer. These are the exact steps."},
                                      {"type": "code", "text": "\n".join(plan)}],
                           "buttons": [_ending(self.session), {"id": "go", "label": "Run these steps", "primary": True}]})
        if answer["button"] == "cancel":
            self.abort()
        self.win.show({"title": "Installing", "status": "working", "statusText": f"{READER} is carrying out the steps", "current": STEPS["install"].index("Install"),
                       "blocks": [{"type": "code", "text": "\n".join(plan)}]})
        return {"approved_plan": plan, "folder": self.session["root"], "download_kept": True,
                "next": "references/other-kinds.md. Run only these steps, record what was added, then: go say --file SCREEN"}

    # ---- the sandbox

    def _sandbox_ready(self) -> bool:
        if "sandbox_ready" not in self.session:
            state = sandbox.dispatch("status", None, None, [], False, True, 60, False, [], False)
            self.session["sandbox_ready"] = bool(state.get("available") and state.get("works", True))
        return self.session["sandbox_ready"]

    def _trial(self, review: dict, path: str) -> list:
        commands = [c if isinstance(c, list) else shlex.split(c) for c in review.get("try") or []][:4]
        if not commands:
            raise Problem("There is nothing in this project that could be tried in the sandbox: it consists of text only.")
        box = f"trial-{self.session['id']}"

        def call(action, command=(), **extra):
            return sandbox.dispatch(action, box, extra.get("src"), list(command), False, True, 120, False, [], False)

        def job(progress):
            progress("Making a closed-off copy")
            made = call("create", src=str(Path(self.session["root"]) / path))
            if not made.get("ok"):
                raise Problem("The sandbox could not be prepared: " + str(made.get("error")))
            try:
                runs = []
                for command in commands:
                    progress("Running " + " ".join(command)[:80])
                    runs.append((command, call("run", command)))
                return runs
            finally:
                CANCEL.clear()                    # the box is removed even after Pause
                call("destroy")

        self.current = max(self.current, STEPS[self.session["mode"]].index("Trial") if self.session["mode"] == "test" else 0)
        runs = self.work("Trying it in a sandbox", "It runs in a closed-off copy that holds fake passwords and has no internet connection. "
                         "Nothing in it can reach your own files.", job)
        flags = sorted({flag for _, run in runs for flag in run.get("red_flags") or []})
        broken = [" ".join(c) for c, run in runs if not run.get("ok")]
        failed = [" ".join(c) for c, run in runs if run.get("ok") and (run.get("timed_out") or run.get("exit_code") != 0)]
        unseen = any(run.get("ok") and not (run.get("behaviour") or {}).get("available") for _, run in runs)
        looked = sorted({place.replace("/home/user/", "~/") for _, run in runs
                         for field in ("opened_fake_secrets", "looked_for_secret_locations") for place in (run.get("behaviour") or {}).get(field) or {}})
        self.session["trial"] = {"commands": [" ".join(c) for c, _ in runs], "red_flags": flags, "did_not_start": broken, "ended_with_error": failed,
                                 "looked_for_passwords_in": looked}
        rows = []
        for command, run in runs:
            seen = run.get("behaviour") or {}
            started = [Path(p).name for p in seen.get("programs_started") or {}]
            rows += [["Command", " ".join(command)],
                     ["Ended", "after 2 minutes, stopped" if run.get("timed_out") else "normally" if run.get("exit_code") == 0 else f"with error code {run.get('exit_code')}"],
                     ["Looked for passwords", ", ".join(sorted({p.replace("/home/user/", "~/") for f in ("opened_fake_secrets", "looked_for_secret_locations") for p in seen.get(f) or {}})[:4]) or "No"],
                     ["Wrote elsewhere", ", ".join(list(seen.get("wrote_outside_its_folder") or {})[:4]) or "No"],
                     ["Tried the internet", ", ".join(list(seen.get("internet_contacts") or {})[:4]) or "No"],
                     ["Programs started", ", ".join(dict.fromkeys(started[:8])) or "None"]]
        if flags:
            result = {"type": "verdict", "level": "danger", "label": "It did something it should not", "text": " ".join(flags)}
        elif looked:
            result = {"type": "verdict", "level": "caution", "label": "It looked for saved passwords or keys",
                      "text": "Some tools do this for a good reason. This one should have one that fits its purpose."}
        elif broken or failed or unseen:
            result = {"type": "verdict", "level": "caution", "label": "The trial shows little",
                      "text": "Its behaviour could not be recorded." if unseen and not (broken or failed) else "It did not run to the end, so what it would have done next was not seen."}
        else:                                         # no green mark: a short trial cannot vouch for anything
            result = {"type": "text", "text": "Trial in the sandbox: it ran to the end, and nothing unusual was seen."}
        return [result, {"type": "facts", "items": rows},
                {"type": "note", "text": "A short trial cannot show everything. A program may behave differently later."}]

    # ---- commands that need no assistant

    def _project(self) -> str | None:
        here = Path.cwd().resolve()
        outside = here not in (Path.home().resolve(), Path(here.anchor)) and not within(here, claude_dir())
        return str(here) if outside else None

    def _known(self, name: str) -> dict:
        found = registry.known(name, self._project())
        if not found["ok"]:
            raise Problem(found["error"] if registry.look(name, self._project())["ok"] else _missing(name))
        return found

    def uninstall(self, name: str, purge: bool = False) -> dict:
        found, result = self._known(name), {"cancelled": True}
        try:
            result = self._uninstall(found["name"], purge)
        finally:
            if found["new"] and result.get("cancelled"):
                registry.release(found["name"])
        return result

    def _uninstall(self, name: str, purge: bool) -> dict:
        plan = registry.remove(name, purge=True)
        if not plan["ok"]:
            raise Problem(plan["error"])
        name = plan["name"]
        changed = plan.get("changed_since_install") or {}
        edits = len(changed.get("changed") or []) + len(changed.get("added") or [])
        blocks = [{"type": "facts", "items": [["Will be removed", s["path"]] for s in plan["will_remove"] if s["why"] in ("the installed files", "the switched-off copy")][:4]}]
        if registry.info(name)["item"].get("adopted"):
            blocks.append({"type": "text", "text": "Skill Manager did not install this skill, so it cannot be downloaded again from here. If it is your own work, keep the copy."})
        elif edits:
            blocks.append({"type": "text", "text": f"You changed or added {_plural(edits, 'file')} since it was installed. Those changes go with it."})
        extras = [s for s in plan["will_remove"] if s["why"] not in ("the installed files", "the switched-off copy")]
        answer = self.ask({"heading": f"Uninstall {name}", "title": f"Uninstall {name}", "status": "ask", "steps": ["Options", "Finished"], "current": 0, "blocks": blocks, "closeSure": None,
                           "options": [{"type": "radio", "id": "how", "label": "How thoroughly", "value": "purge" if purge else "copy", "choices": [
                               {"id": "copy", "label": "Remove it, and keep a copy", "hint": "You can bring it back with Restore."},
                               {"id": "purge", "label": "Remove every trace", "hint": "This cannot be undone. " + (f"Also deletes {_plural(len(extras), 'item')}: downloads, reports and older versions." if extras else "")}]}] +
                                      [{"type": "check", "id": "left:" + path, "label": "Also delete " + path, "value": False, "adds": f"Also deletes {path}. This cannot be undone.",
                                        "hint": "The name matches, but Skill Manager did not create this folder. Tick it only if you recognise it. This cannot be undone."}
                                       for path in plan["possible_leftovers"]],
                           "buttons": [{"id": "cancel", "label": "Cancel"}, {"id": "go", "label": "Uninstall", "primary": True, "danger": True, "sure": [
                               sure(f"Are you sure you want to remove every trace of {name}?", "The skill and everything kept with it (downloads, reports, older versions) will be deleted. "
                                    "**This cannot be undone.**", "Remove everything", when={"how": "purge"}),
                               sure(f"Are you sure you want to uninstall {name}?", "It will no longer be available in new sessions of any app." + _own_copies(name) + " A copy is kept, so you can restore it later.", "Uninstall")]}]})
        if answer["button"] == "cancel":
            self.tell("Cancelled", [{"type": "text", "text": f"{name} is still installed."}])
            return {"cancelled": True}
        purge = answer["options"].get("how") == "purge"
        outcome = registry.remove(name, purge=purge, yes=True)
        if plan.get("sandbox"):
            sandbox.dispatch("destroy", plan["sandbox"], None, [], False, True, 60, False, [], False)
        failed = [f"{f['path']}: {f['error']}" for f in outcome["failed"]] + [f"{r['path']}: this location is too broad to delete safely" for r in outcome["refused"]]
        gone = []
        for path in plan["possible_leftovers"]:
            if answer["options"].get("left:" + path):
                deleted = registry.delete_folder(path, True)
                (gone if deleted["ok"] else failed).append(path if deleted["ok"] else f"{path}: {deleted['error']}")
        blocks = [{"type": "text", "text": f"{name} has been removed." + ("" if purge else " A copy is kept, so Restore can bring it back.")}] if outcome["done"] else []
        if gone:
            blocks.append({"type": "list", "items": ["Deleted " + path for path in gone]})
        if failed:
            blocks += [{"type": "heading", "text": "Could not be deleted"}, {"type": "list", "items": failed}]
        self.tell("Uninstalled" if outcome["done"] else "Not completely removed", blocks, "done" if outcome["done"] else "error")
        self.did += ([f"uninstalled {name}"] if outcome["done"] else [f"could not completely uninstall {name}"]) + ["deleted " + path for path in gone]
        return {"uninstalled": name if outcome["done"] else None, "copy_kept": bool(outcome.get("trash_copy")), "also_deleted": gone, "failed": failed}

    def small(self, command: str, name: str) -> dict:
        """enable, disable, restore, adopt: one step, reversible, asked for by name."""
        act = {"enable": lambda: registry.set_state(self._known(name)["name"], True), "disable": lambda: registry.set_state(self._known(name)["name"], False),
               "restore": lambda: registry.restore(name), "adopt": lambda: self._adopt(name)}[command]
        words = {"enable": ("Switched on", "is on in new sessions."), "disable": ("Switched off", "is off in new sessions. It has not been deleted."),
                 "restore": ("Restored", "is back, and available in new sessions."), "adopt": ("On record", "is on record. From now on you are told when its files change. It has not been checked for safety yet.")}[command]
        outcome = act()
        if not outcome["ok"]:
            raise Problem(outcome["error"])
        self.tell(words[0], [{"type": "text", "text": f"{outcome['name']} {words[1]}"}])
        return {command: outcome["name"]}

    def _adopt(self, name: str) -> dict:
        project = self._project()
        outcome = registry.adopt(name)
        if not outcome["ok"] and project and (skills_dir("project", project) / name / "SKILL.md").is_file():
            outcome = registry.adopt(name, "project", project)
        return outcome

    def home(self, page: str = "installed") -> dict:
        try:
            return self._home(page)
        except Ended as end:
            if end.result.get("ended") == "close" and not self.session:       # closing a list is its normal end
                return {"did": self.did}
            raise

    def _home(self, page: str) -> dict:
        status = ""
        while True:
            screen, react = getattr(self, "_page_" + page)()
            answer = self.ask({"heading": "Skill Manager", "steps": [], "nav": NAV, "navNow": page, "status": "ask", "statusText": status,
                               "refresh": page != "help", **screen})
            status = ""
            if answer["button"] == "refresh":                 # the page is built again from what is on the disk now
                status = _refreshed()
            elif answer["button"] == "nav":
                page = answer["row"] if answer["row"] in {n["id"] for n in NAV} else "installed"
            elif answer["button"] == "done":                  # the window has closed itself by now; this is for a tab that could not
                self.tell("Finished", [{"type": "text", "text": "You can close this window."}])
                return {"did": self.did}
            else:
                try:
                    outcome = react(answer)
                except Problem as problem:
                    outcome = str(problem)
                if isinstance(outcome, dict):
                    return outcome
                status = outcome or ""
                page, self.jump = self.jump or page, None

    def _switch(self, name: str, on: bool) -> str:
        found = self._known(name)
        outcome = registry.set_state(found["name"], on)
        if not outcome["ok"]:
            if found["new"]:
                registry.release(found["name"])
            return outcome["error"]
        if not outcome.get("unchanged"):
            self.did.append(f"switched {'on' if on else 'off'} {name}")
        problems = f" This did not work: {'; '.join(outcome['problems'])}." if outcome.get("problems") else ""
        where = f"on in {apps.names(outcome.get('available_in') or ['claude'])}" if on else "off"
        return f"{name} is {where}. This takes effect in new sessions.{_own_copies(found['name'])}{problems}"

    def _use_in(self, name: str, app: str) -> str:
        """The switch of one app was pressed: on if it was off, and the other way round."""
        found = self._known(name)
        item = registry.info(found["name"])["item"]
        on = item.get("state") == "disabled" or apps.state(app, found["name"], Path(item["location"])) == "off"
        outcome = registry.set_app(found["name"], app, on)
        if not outcome["ok"]:
            if found["new"]:
                registry.release(found["name"])
            return outcome["error"]
        self.did.append(f"made {name} available in {apps.APPS[app]}" if on else f"took {name} out of {apps.APPS[app]}")
        limited = scan.claude_only(registry._present(registry.load()["items"][found["name"]])) if on and app != "claude" else []
        return (f"{name} is now {'on' if on else 'off'} in {apps.APPS[app]}. This takes effect in new sessions." +
                (f" It may work only partly there: the guide uses {', '.join(limited)}." if limited else ""))

    @staticmethod
    def _apps_of(name: str, folder: Path, on: bool, scope: str | None) -> list:
        """The switches for one skill: one for each app on this computer, and for any other app that has it."""
        if scope == "project":
            return []
        found = apps.states(name, folder) if on else dict.fromkeys(apps.APPS, "off")
        own = folder.resolve() == HERE
        return [{"id": "app:" + app, "app": app, "label": apps.APPS[app], "on": found[app] != "off", "own": found[app] == "own", "fixed": own and found[app] == "home"}
                for app in apps.APPS if found[app] != "off" or apps.installed(app)]

    def _page_installed(self):
        data, items = registry.listing(self._project()), registry.load()
        gone, rows = items.get("removed") or {}, []
        for row in data["tracked"]:
            on, item, verdict = row["state"] == "enabled", items["items"][row["name"]], row["verdict"]
            maker = origin.skill(registry._present(item), item.get("source")) if row["kind"] == "skill" else origin.skill(Path("-"), item.get("source"))
            notes = [maker.get("line"), None if on else "Switched off", "This project only" if row["scope"] == "project" else None,
                     f"Installed {row['installed']}, {SHORT.get(verdict, 'not checked yet')}" if not row["adopted"] else f"Read before: {SHORT[verdict]}" if verdict in SHORT else None]
            rows.append({"name": row["name"], "title": row["name"], "about": scan.about(registry._present(item)) if row["kind"] == "skill" else None, "detail": ". ".join(filter(None, notes)) or None,
                         "group": maker["group"], "alert": ". ".join(filter(None, [(maker.get("alert") or "").rstrip("."), row.get("problem")])) or None,
                         "attention": bool(row.get("problem") or maker.get("alert")) or verdict in ("caution", "danger"), "actions": self._row_actions(row["name"], on, row["kind"] == "skill", shared=row["scope"] != "project"),
                         "apps": self._apps_of(row["name"], registry._present(item), on, row["scope"]) if row["kind"] == "skill" else []})
        for s in data["not_tracked"]:
            maker = origin.skill(Path(s["location"]))
            rows.append({"name": s["name"], "title": s["name"], "about": scan.about(Path(s["location"])), "detail": ". ".join(filter(None, [maker.get("line"), "This project only" if s["scope"] == "project" else None])) or None,
                         "group": maker["group"], "alert": maker.get("alert"), "attention": bool(maker.get("alert")), "actions": self._row_actions(s["name"], True, location=s["location"], shared=s["scope"] != "project"),
                         "apps": self._apps_of(s["name"], Path(s["location"]), True, s["scope"])})
        for row in rows:
            if row["actions"] and len(row["actions"]) == 1:
                row["detail"] = "This is Skill Manager itself."
        plugins = [{"name": p["id"], "title": p["name"], "about": p["about"] or None, "group": p["group"], "alert": p.get("alert"), "attention": bool(p.get("alert")),
                    "detail": ". ".join(filter(None, [p.get("line"), _brings(p), "Switched off" if p["on"] is False else None])), "actions": [{"id": "plugin", "label": "Details"}]} for p in _plugins(data)]
        every = sorted(plugins + rows, key=lambda r: (not r["name"].startswith("app:"), r["title"].lower()))
        groups = [(title, [r for r in every if r["group"] == group]) for group, title in origin.GROUPS]
        key = [{"type": "apps-key", "text": "Press a symbol to switch a skill on or off in that app.", "own": "The app has its own, separate copy" if any(a["own"] for r in rows for a in r.get("apps") or []) else None, "items": [{"app": app, "label": apps.APPS[app]} for app in apps.available()]}] if any(r.get("apps") for r in rows) else []
        after = key + self._find(rows + plugins, "Search everything installed") + [block for title, members in groups if members for block in (
                 {"type": "heading", "text": f"{title} ({len(members)})"}, {"type": "rows", "items": members})] if rows or plugins else [{"type": "text", "text": "Nothing is installed yet. Paste a GitHub link above to begin; you see a safety report before anything is installed."}]
        if gone:
            after += [{"type": "heading", "text": "Uninstalled, copy kept"}, {"type": "rows", "items": [
                {"name": n, "title": n, "detail": "Uninstalled " + day(i.get("removed_at")), "actions": [{"id": "restore", "label": "Restore"}, {"id": "forget", "label": "Delete copy", "danger": True, "sure":
                    sure(f"Are you sure you want to delete the copy of {n}?", "It can then no longer be restored. **This cannot be undone.**", "Delete copy")}]}
                for n, i in gone.items()]}]

        def react(answer):
            button, name = answer["button"], answer["row"]
            if button == "add":
                link = answer["options"].get("link", "").strip()
                return self.begin("install", link) if link else "Paste a link first."
            if button in ("on", "off"):
                return self._switch(name, button == "on")
            if button.startswith("app:") and button[4:] in apps.APPS:
                return self._use_in(name, button[4:])
            if button == "restore":
                outcome = registry.restore(name)
                if outcome["ok"]:
                    self.did.append(f"restored {name}")
                return f"{name} is back." if outcome["ok"] else f"{name} could not be restored. {outcome['error']}"
            if button == "forget":
                outcome = registry.forget(name)
                if outcome["ok"]:
                    self.did.append(f"deleted the kept copy of {name}")
                return "The copy has been deleted." if outcome["ok"] else outcome["error"]
            if button == "remove":
                self.inside = True                        # back to the list afterwards, not to a last screen
                try:
                    result = self.uninstall(name)
                finally:
                    self.inside = False
                if result.get("cancelled"):
                    return f"{name} is still installed."
                return f"{name} has been uninstalled." if not result["failed"] else "Could not be deleted: " + "; ".join(result["failed"])
            if button == "more":
                return self._details(name)
            if button == "plugin":
                return self._show_plugin(name)
            return ""

        return {"title": "Installed", "options": [{"type": "text", "id": "link", "label": "Install something new", "hint": "GitHub link or owner/name",
                                                   "button": {"id": "add", "label": "Check and install"}, "empty": "Paste a link first."}],
                "after": after, "buttons": [DONE]}, react

    @staticmethod
    def _row_actions(name: str, on: bool, skill: bool = True, location: str | None = None, shared: bool = False) -> list:
        """The same buttons for every skill. Where the app symbols do the switching, only "Switch on" is needed besides them. Skill Manager itself is left out: switched off, nothing could switch it on again."""
        more = {"id": "more", "label": "Details"}
        if skill and name == HERE.name and (location is None or Path(location).resolve() == HERE):
            return [more]
        return ([{"id": "off" if on else "on", "label": "Switch off" if on else "Switch on"}] if skill and not (shared and on) else []) + [more, {"id": "remove", "label": "Uninstall", "danger": True}]

    @staticmethod
    def _find(rows: list, label: str) -> list:
        """A search field, once a list is long enough to need one."""
        return [{"type": "find", "label": label, "attention": sum(1 for r in rows if r.get("attention"))}] if len(rows) > 5 else []

    def _details(self, name: str):
        status = ""
        while True:
            found = registry.look(name, self._project())
            if not found["ok"]:
                if status:
                    return f"{name} is no longer installed."
                raise Problem(_missing(name))
            answer = self._show_details(found, status)
            if answer["button"].startswith("app:") and answer["button"][4:] in apps.APPS:
                status = self._use_in(found["item"]["name"], answer["button"][4:])
            elif answer["button"] in ("on", "off"):
                status = self._switch(found["item"]["name"], answer["button"] == "on")
            elif answer["button"] == "pack":
                status = self._pack(found["item"]["name"])
                if self.jump:
                    return ""
            elif answer["button"] == "refresh":
                status = _refreshed()
            else:
                break
        if answer["button"] == "nav":
            self.jump = answer["row"]
        return self.begin({"read": "check"}.get(answer["button"], answer["button"]), found["item"]["name"]) if answer["button"] in ("read", "update") else ""

    def _pack(self, name: str) -> str:
        """A ZIP for a website. The user picks the website, sees what may not work there, and uploads the file."""
        folder, site = registry._present(registry.look(name, self._project())["item"]), "gemini"
        answer = self.ask({"title": f"Prepare {name} for a website", "status": "ask", "nav": NAV, "navNow": "installed",
                           "blocks": [{"type": "text", "text": "The websites cannot read skills from this computer. This makes a ZIP file that you upload there yourself. Hidden files and key files are left out."}],
                           "options": [{"type": "radio", "id": "site", "label": "For which website", "value": site, "choices": [
                               {"id": key, "app": {"gemini": "gemini", "chatgpt": "codex", "claude": "claude"}[key], "label": label, "hint": pack.WHERE[key]} for key, label in pack.SITES.items()]}],
                           "after": [{"type": "note", "text": "Whatever you upload is stored by that website. Do not upload skills with private information."}],
                           "buttons": [{"id": "back", "label": "Go back"}, {"id": "make", "label": "Make the file", "primary": True}]})
        if answer["button"] != "make":
            self.jump = answer["row"] if answer["button"] == "nav" else None
            return ""
        site = answer["options"].get("site") if answer["options"].get("site") in pack.SITES else site
        outcome = pack.make(folder, name, site)
        if not outcome["ok"]:
            return outcome["error"]
        self.did.append(f"made a ZIP of {name} for {pack.SITES[site]}")
        shown = [{"type": "facts", "items": [["File", outcome["file"]], ["Contains", _plural(outcome["files"], "file")], ["Next", outcome["upload"]]]}]
        if outcome["remarks"]:
            shown += [{"type": "heading", "text": "What may not work there"}, {"type": "list", "items": outcome["remarks"]}]
        if outcome["left_out"]:
            shown += [{"type": "heading", "text": "Left out"}, {"type": "list", "items": outcome["left_out"][:10]}]
        answer = self.ask({"title": f"The file for {pack.SITES[site]} is ready", "status": "ask", "nav": NAV, "navNow": "installed", "blocks": shown,
                           "buttons": [{"id": "back", "label": "Go back", "primary": True}]})
        self.jump = answer["row"] if answer["button"] == "nav" else None
        return ""

    def _show_plugin(self, name: str) -> str:
        """What Claude itself manages: who made it and what it brings along. Switching and removing is done in Claude."""
        status = ""
        while True:
            item = origin.plugin(name)
            if not item:
                return "That is no longer installed."
            rows = [["Made by", item["by"] or "Not stated"], ["How this is known", item["how"]], ["Version", item["version"]], ["State", {True: "Switched on", False: "Switched off"}.get(item["on"])],
                    ["Contains", _brings(item)], ["Location", item["folder"]]]
            more = f" and {len(item['skills']) - 40} more" if len(item["skills"]) > 40 else ""
            answer = self.ask({"title": item["name"], "status": "ask", "statusText": status, "refresh": True, "nav": NAV, "navNow": "installed", "blocks": [{"type": "facts", "items": [r for r in rows if r[1]]}] +
                               ([{"type": "heading", "text": "Skills"}, {"type": "text", "text": ", ".join(item["skills"][:40]) + more + "."}] if item["skills"] else []) +
                               [{"type": "note", "text": _managed(item) if item["kind"] == "plugin" else "They come with the Claude app and are updated by it."}],
                               "buttons": [{"id": "back", "label": "Go back"}]})
            if answer["button"] != "refresh":
                break
            status = _refreshed()
        self.jump = answer["row"] if answer["button"] == "nav" else None
        return ""

    def _show_details(self, found: dict, status: str) -> dict:
        item, state = found["item"], found.get("current_state") or {}
        source, verdict = item.get("source") or {}, item.get("verdict") or {}
        differs = [f"{word}: {', '.join(state[key][:6])}" for key, word in (("changed", "Changed"), ("added", "Added"), ("removed", "Missing")) if state.get(key)]
        maker = origin.skill(registry._present(item) if item.get("kind") == "skill" else Path("-"), source)
        rows = [["Made by", maker["by"] or "Not stated"], ["How this is known", maker["how"]]] + ([["Version", source["commit"][:10]]] if source.get("commit") else []) + [
                ["Location", item.get("location") or ""],
                ["Safety report", (SHORT[verdict["level"]].capitalize() if verdict.get("level") in SHORT else "Not checked yet") + (f", {day(verdict['checked_at'])}" if verdict.get("checked_at") else "")],
                ["Files", f"{item['files_recorded']}" + ("" if differs or not found.get("recorded") else f", unchanged since {day(item.get('installed_at'))}")]]
        if item.get("kind") == "skill" and registry._present(item).is_dir():
            use = scan.context(str(registry._present(item)), item["name"])
            rows.append(["Context", _context(use) + (f", and up to {_about(use['extra'])} if it opens its further guide files" if use["extra"] else "")])
        skill, on = item.get("kind") == "skill" and registry._present(item).is_dir(), item.get("state") != "disabled"
        switches = self._apps_of(item["name"], registry._present(item), on, item.get("scope")) if skill else []
        limited = scan.claude_only(registry._present(item)) if len(switches) > 1 else []
        own = [a["label"] for a in switches if a["own"]]
        shared = [{"type": "heading", "text": "Available in"}, {"type": "apps", "name": item["name"], "items": switches}] if switches else []
        if own:
            shared.append({"type": "note", "text": f"{' and '.join(own)} {'has' if len(own) == 1 else 'have'} a separate copy with the same name. It can be different, and Skill Manager leaves it alone."})
        if limited:
            shared.append({"type": "note", "text": f"Outside Claude it may work only partly: the guide uses {', '.join(limited)}."})
        if skill:
            shared.append({"type": "rows", "items": [{"name": item["name"], "title": "Use it on a website", "detail": "Makes a ZIP file that you can upload to Gemini, ChatGPT or Claude.", "actions": [{"id": "pack", "label": "Prepare"}]}]})
        itself = skill and registry._present(item).resolve() == HERE
        return self.ask({"title": item["name"], "status": "ask", "statusText": status, "refresh": True, "nav": NAV, "navNow": "installed", "blocks": shared + [{"type": "facts", "items": rows}] +
                           ([{"type": "text", "text": verdict["summary"]}] if verdict.get("summary") else []) +
                           ([{"type": "heading", "text": f"Changed since {day(item.get('installed_at'))}"}, {"type": "list", "items": differs}] if differs else []),
                           "buttons": [{"id": "back", "label": "Go back"}] + ([{"id": "off" if on else "on", "label": "Switch off" if on else "Switch on"}] if skill and not itself else []) +
                                      [READ] + ([{"id": "update", "label": "Look for update", "primary": True}] if source.get("url") else [])})

    def _skills(self) -> list:
        """Every skill on this computer that belongs to the user or the project, with its folder."""
        data, items = registry.listing(self._project(), check=False), registry.load()["items"]
        found = [{"name": row["name"], "folder": registry._present(items[row["name"]]), "on": row["state"] == "enabled", "tracked": True, "claude": row["scope"] == "project" or apps.state("claude", row["name"], registry._present(items[row["name"]])) != "off",
                  "verdict": items[row["name"]].get("verdict") or {}} for row in data["tracked"] if row["kind"] == "skill"]
        found += [{"name": s["name"], "folder": Path(s["location"]), "on": True, "tracked": False, "verdict": {}, "claude": s["scope"] == "project" or apps.state("claude", s["name"], Path(s["location"])) != "off"} for s in data["not_tracked"]]
        return [s for s in found if (s["folder"] / "SKILL.md").is_file()]

    def _page_scan(self):
        skills = [(s, scan.quick(str(s["folder"]))) for s in self._skills() if s["folder"].resolve() != HERE]
        skills.sort(key=lambda x: (scan.RANK[x[1]["level"]], x[0]["name"].lower()))
        rows = []
        for skill, found in skills:
            verdict, level, first = skill["verdict"], found["level"], (found["signs"] or [{}])[0]
            notes = ["Switched off." if not skill["on"] else None, "No warning signs." if level == "none" else None,
                     f"Read on {day(verdict['checked_at'])}: {SHORT[verdict['level']]}." if verdict.get("level") in SHORT and verdict.get("checked_at") else None]
            signs = f"{LEVELS[level]}: " + ", ".join(sign["text"] for sign in found["signs"][:3]) + (f", and {len(found['signs']) - 3} more" if len(found["signs"]) > 3 else "") + "." if level != "none" else None
            rows.append({"name": skill["name"], "title": skill["name"], "detail": " ".join(filter(None, notes + [signs if level == "minor" else None])) or None,
                         "alert": signs if level in ("serious", "look") else None, "grave": level == "serious", "attention": level in ("serious", "look"),
                         "quote": first["places"][0] if first.get("places") else None,
                         "actions": ([{"id": "lines", "label": "What to do"}] if found["signs"] else []) + [READ]})
        count = {level: sum(1 for _, found in skills if found["level"] == level) for level in scan.RANK}
        parts = [f"{count['serious']} serious" if count["serious"] else "nothing serious", f"{count['look']} worth a look" if count["look"] else None,
                 f"{count['minor']} with a minor remark" if count["minor"] else None, f"{count['none']} without any sign" if count["none"] else None]
        copies = [c["name"] for c in registry.listing(self._project(), check=False)["separate_copies"]]
        apart = (" Plugins are not included." if origin.plugins() else "") + (f" Not looked at: separate copies that another app has of {', '.join(copies)}." if copies else "")
        result = f"The automatic check has just looked through {_plural(len(rows), 'skill')}: {', '.join(filter(None, parts))}.{apart}"

        def react(answer):
            if answer["button"] == "scan":
                link = answer["options"].get("link", "").strip().strip('"')
                return self.begin("scan", link) if link else "Paste a link or a folder first."
            if answer["button"] == "read":
                return self.begin("check", answer["row"])
            if answer["button"] == "lines":
                return self._show_signs(answer["row"])
            return ""

        return {"title": "Scan for threats", "options": [{"type": "text", "id": "link", "label": "Check something new, without installing it", "hint": "GitHub link, owner/name, or a folder",
                                                          "button": {"id": "scan", "label": "Scan"}, "empty": "Paste a link or a folder first."}],
                "after": ([{"type": "heading", "text": "Already installed"}, {"type": "text", "text": result}] + self._find(rows, "Search skills") + [{"type": "rows", "items": rows}] if rows else []) +
                         [{"type": "note", "text": "The automatic check is free and searches for known patterns. A sign is a reason to look, not proof of a threat. " + READ["label"] + " opens the files and judges them; "
                                                   f"that can take several minutes and counts towards your {READER} usage." + " Skill Manager leaves itself out, because it contains the patterns it searches for."}],
                "buttons": [DONE]}, react

    def _show_signs(self, name: str):
        """Every warning sign in one skill: the exact line, how serious it is, and what to do about it."""
        status = ""
        while True:
            skill = next((s for s in self._skills() if s["name"] == name), None)
            if not skill:
                return f"{name} is no longer installed."
            found = scan.quick(str(skill["folder"]))
            level, read = found["level"], skill["verdict"].get("level")
            advice = {"serious": ("danger", "Do not use this skill until it has been read", "Switch it off, or have it read now. Signs like these are common in harmful software, but there can be an honest reason."),
                      "look": ("caution", "Have this skill read before you rely on it", "The check found something that is fine in some skills and not in others. The lines are below."),
                      "minor": ("safe", "Probably nothing to do", "Only the guide text mentions this; no program in the skill does it. If the lines below fit what the skill is for, you can leave it."),
                      "none": ("safe", "No warning signs", "The automatic check found nothing. It only knows common patterns.")}[level]
            blocks = [{"type": "verdict", "level": advice[0], "label": advice[1], "text": advice[2]}]
            if read in SHORT:
                blocks.append({"type": "text", "text": f"It was read on {day(skill['verdict'].get('checked_at'))}: {SHORT[read]}. {skill['verdict'].get('summary') or ''}".strip()})
            blocks.append({"type": "findings", "items": [
                {"level": {"serious": "high", "look": "medium", "minor": "low"}[sign["level"]], "title": f"{LEVELS[sign['level']]}: {sign['text']}", "detail": sign["why"], "lines": sign["places"],
                 "more": f"and {_plural(sign['more'], 'more place')}" if sign["more"] > 0 else None} for sign in found["signs"]]})
            answer = self.ask({"title": name, "status": "ask", "statusText": status, "refresh": True, "nav": NAV, "navNow": "scan", "blocks": blocks if found["signs"] else blocks[:-1],
                               "buttons": [{"id": "back", "label": "Go back"}, {"id": "off" if skill["on"] else "on", "label": "Switch off" if skill["on"] else "Switch on"}, {**READ, "primary": level in ("serious", "look")}]})
            if answer["button"] == "refresh":
                status = _refreshed()
            elif answer["button"] in ("on", "off"):
                status = self._switch(name, answer["button"] == "on")
            elif answer["button"] == "read":
                return self.begin("check", name)
            else:
                self.jump = answer["row"] if answer["button"] == "nav" else None
                return ""

    def _page_context(self):
        skills = [(s, scan.context(str(s["folder"]), s["name"])) for s in self._skills() if not s["on"] or s["claude"]]
        skills = sorted(((s, u if s["on"] else {**u, "always": 0}) for s, u in skills), key=lambda x: (-x[1]["always"], -x[1]["used"], x[0]["name"]))
        total, most = sum(u["always"] for _, u in skills), max([u["always"] for _, u in skills] or [1])
        part = 100 * total / SESSION
        size = f"about {part:.0f}%" if part >= 1 else "less than 1%"
        opinion = ("That is little. There is no need to switch anything off." if part < 2 else "That is noticeable. Switching off skills you rarely use gives Claude more room." if part < 5 else
                   "That is a lot. Switch off the skills you rarely use, starting at the top of the list.")
        rows = [{"name": s["name"], "title": s["name"], "share": 100 * u["always"] / max(1, most), "attention": u["used"] > SESSION / 20,
                 "alert": f"Long guide: takes {100 * u['used'] / SESSION:.0f}% of a session each time it is used." if u["used"] > SESSION / 20 else None,
                 "actions": [] if s["folder"].resolve() == HERE else [{"id": "off" if s["on"] else "on", "label": "Switch off" if s["on"] else "Switch on"}],
                 "detail": (f"Every session: {_about(u['always'])}. " if u["always"] else "Switched off. " if not s["on"] else "Every session: none. ") + f"When used: {_about(u['used'])}" +
                           (f", further files: up to {_about(u['extra'])}." if u["extra"] else ".")} for s, u in skills]
        return {"title": "Context use", "blocks": [
                    {"type": "text", "text": "Context is what Claude keeps in mind at one time, measured in tokens. A printed page is about 1,000 tokens."}] + ([
                    {"type": "text", "text": ("Your one skill takes" if len(skills) == 1 else f"Your {len(skills)} skills take") + f" about {_about(total)} tokens in every session, because Claude always sees each name and description. "
                                             f"The full guide is added only when a skill is used. In a session of {SESSION:,} tokens this is {size}. {opinion}"}] + self._find(rows, "Search skills") + [{"type": "rows", "items": rows}] if skills else [{"type": "text", "text": "There are no skills to measure yet."}]) + [
                    {"type": "note", "text": "These are estimates. With many skills, Claude Code shortens the descriptions, so the real figure can be lower. Skills that belong to plugins are not included. "
                                             "The command /skill-doctor in Claude Code also shows how often each skill is used."}],
                "buttons": [DONE]}, lambda answer: self._switch(answer["row"], answer["button"] == "on") if answer["button"] in ("on", "off") else ""

    def _page_downloads(self):
        rows = fetch.downloads()
        again = "Installed skills are not affected. You can download the project again at any time."
        items = [{"name": r["folder"], "title": r["name"], "detail": ", ".join(filter(None, [f"Downloaded {day(r['downloaded_at'])}" if r.get("downloaded_at") else None,
                  _plural(r["files"], "file") if r.get("files") else None, f"{r['bytes'] / 1e6:.1f} MB" if r.get("bytes") else None])),
                  "actions": [{"id": "use", "label": "Check and install"}, {"id": "delete", "label": "Delete", "danger": True, "sure":
                      sure(f"Are you sure you want to delete the download of {r['name']}?", again, "Delete")}]} for r in rows]

        def react(answer):
            if answer["button"] == "use":
                return self.begin("install", answer["row"])
            if answer["button"] == "delete":
                path = next((r["path"] for r in rows if r["folder"] == answer["row"]), None)
                outcome = fetch.discard(path) if path else {"ok": False}
                if not outcome["ok"]:
                    return "That download could not be deleted completely." if path else "That download is no longer there."
                self.did.append(f"deleted the download of {_short(answer['row'])}")
                return f"Deleted {_plural(outcome['files'], 'file')}."
            if answer["button"] == "all":
                outcomes = [fetch.discard(r["path"]) for r in rows]
                gone = [o for o in outcomes if o["ok"]]
                if gone:
                    self.did.append(f"deleted {len(gone)} of {_plural(len(rows), 'download')}")
                return f"Deleted {_plural(sum(o['files'] for o in gone), 'file')}." + ("" if len(gone) == len(rows) else f" {_plural(len(rows) - len(gone), 'download')} could not be deleted completely.")
            return ""

        return {"title": "Downloads", "buttons": ([{"id": "all", "label": "Delete all", "danger": True, "sure":
                sure(f"Are you sure you want to delete all {len(rows)} downloads?", again.replace("project", "projects"), "Delete all")}] if len(rows) > 1 else []) + [DONE],
                "blocks": [{"type": "text", "text": "Projects that were downloaded for checking. They are stored here and nothing in them runs."}, {"type": "rows", "items": items}] if rows else
                          [{"type": "text", "text": "There are no stored downloads. When you close an installation without finishing it, its download is kept here."}]}, react

    def _page_rules(self):
        state = rules.status()
        ours = len(state["added_by_skill_manager"])
        missing = state["core_total"] - state["core_in_place"]
        blocks = [{"type": "verdict", "level": "safe" if not missing else "caution", "label": "Claude is blocked from opening saved passwords and keys" if not missing
                   else "No protection rules are in place" if missing == state["core_total"] else f"{missing} of {state['core_total']} rules are missing",
                   "text": "The rules stop Claude from opening the places where browsers, Git, cloud services and Claude itself keep logins, whatever a skill tells it to do."},
                  {"type": "note", "text": "A program that Claude starts could still open them. That is what the check and the sandbox are for."}]
        if ours:
            blocks.append({"type": "text", "text": f"Skill Manager added {_plural(ours, 'rule')}. You can take them out again at any time; rules you wrote yourself stay."})

        def react(answer):
            if answer["button"] == "add":
                level = "strict" if answer["options"].get("strict") else "core"
                plan = rules.apply(level)
                listed = [f"{r['protects']}" for r in plan["would_add"]]
                if not listed:
                    return "These rules are already in place."
                if self._agree(f"Add {_plural(len(listed), 'rule')}?", "Claude will refuse to open these. A copy of the settings file is kept.", "Add rules", list(dict.fromkeys(listed))):
                    done = rules.apply(level, yes=True)
                    if done["added"]:
                        self.did.append(f"added {done['added']} protection rules")
                    return f"{_plural(done['added'], 'rule')} added. This takes effect in new Claude sessions."
            if answer["button"] == "undo":
                done = rules.undo()
                if done["removed"]:
                    self.did.append(f"removed {done['removed']} protection rules")
                return f"{_plural(done['removed'], 'rule')} removed. This takes effect in new Claude sessions."
            return ""

        more = state["strict_in_place"] < state["strict_total"]
        return {"title": "Protection", "blocks": blocks, "options": [{"type": "check", "id": "strict", "label": "Also protect key files inside my own projects", "value": False,
                "hint": "Claude will then refuse to open .env and key files even when you ask it to."}] if more else [],
                "buttons": ([{"id": "undo", "label": "Undo", "danger": True, "sure": sure("Are you sure you want to remove the protection rules?",
                    "Claude and the skills it uses will again be able to open saved passwords and keys. Rules you wrote yourself stay, and a copy of the settings file is kept.", "Remove rules")}] if ours else []) + [DONE] + ([{"id": "add", "label": "Add rules", "primary": bool(missing)}] if missing or more else [])}, react

    def _agree(self, title: str, text: str, yes: str, items: list) -> bool:
        answer = self.ask({"title": title, "status": "ask", "blocks": [{"type": "text", "text": text}, {"type": "list", "items": items}],
                         "buttons": [{"id": "no", "label": "Go back"}, {"id": "yes", "label": yes, "primary": True}]})
        if answer["button"] == "nav":
            self.jump = answer["row"]
        return answer["button"] == "yes"

    def _page_history(self):
        rows = [{"title": _event(e), "detail": moment(e.get("at"))} for e in registry.tail_history(60)["events"]]
        return {"title": "History", "blocks": [{"type": "rows", "items": rows}] if rows else [{"type": "text", "text": "Nothing has happened yet."}],
                "buttons": [DONE]}, lambda answer: ""

    def _page_help(self):
        return {"title": "Help", "buttons": [DONE], "blocks": [
            {"type": "text", "text": "Type these after /skill-manager in Claude, or after $skill-manager in Codex. Without a command, this window opens."},
            {"type": "facts", "items": [[c, w] for c, w in HELP]}]}, lambda answer: ""


HELP = [("install LINK", "Download, check, and install after your approval"), ("scan LINK", "Check only"), ("scan", "Look for threats in all installed skills"), ("test LINK", "Try it in a sandbox"),
        ("list", "Everything installed, and in which apps"), ("info NAME", "Where one item came from, and its last report"), ("update NAME", "Look for a newer version and check it"),
        ("check NAME", "Check an installed item again"), ("disable NAME", "Switch it off without deleting it"), ("enable NAME", "Switch it on again"),
        ("uninstall NAME", "Remove it, with or without keeping a copy"), ("restore NAME", "Bring back the kept copy"), ("adopt NAME", "Put a skill on record, so that you are told when its files change"),
        ("context", "How much context each skill uses"), ("downloads", "Stored downloads"), ("rules", "Protect saved passwords and keys, or undo that"), ("history", "What Skill Manager has done")]
EVENTS = {"install": "Installed {name}", "uninstall": "Uninstalled {name}", "enable": "Switched on {name}", "disable": "Switched off {name}", "restore": "Restored {name}",
          "adopt": "Put {name} on record", "app-on": "Made {name} available in {app}", "app-off": "Took {name} out of {app}", "pack": "Made a ZIP of {name} for {site}", "forget": "Deleted the kept copy of {name}", "scan": "Checked {name}", "fetch": "Downloaded {name}", "record": "Updated the record of {name}",
          "discard-download": "Deleted the download of {name}", "delete-folder": "Deleted the folder {name}", "rules-apply": "Added {added} protection rules", "rules-undo": "Removed {removed} protection rules",
          "sandbox-create": "Prepared a sandbox", "sandbox-run": "Ran a program in a sandbox", "sandbox-destroy": "Removed a sandbox", "run-clean": "Ran an approved command"}


def _short(path: str) -> str:
    """The name a person knows a folder by: without where it is, and without the time that is added to a download."""
    return re.sub(r"-\d{8}-\d{6}.*$", "", re.split(r"[\\/]", str(path).rstrip("\\/"))[-1])


def _own_copies(name: str) -> str:
    """A reminder about copies that Skill Manager does not manage under this name, as a sentence."""
    item = (registry.load()["items"].get(name) or {})
    own = [app for app, state in apps.states(name, registry._present(item)).items() if state == "own"] if item.get("kind") == "skill" and item.get("scope") != "project" else []
    return f" {apps.names(own)} still {'has' if len(own) == 1 else 'have'} a separate copy." if own else ""


def _event(event: dict) -> str:
    if event.get("event") == "uninstall" and event.get("failed"):
        return f"Could not completely uninstall {event.get('name')}"
    event = {"name": _short(event.get("path") or ""), **event}
    try:
        return EVENTS.get(event.get("event"), str(event.get("event"))).format(**event)
    except (KeyError, IndexError):
        return str(event.get("event"))


def _missing(name: str) -> str:
    """Why a name cannot be used here."""
    plugin = origin.plugin(name)
    if not plugin:
        return f"There is nothing called '{name}' here. Look up the name under Installed."
    return (f"'{name}' is a plugin. " if plugin["kind"] == "plugin" and plugin["name"].lower() == name.lower() else f"'{name}' belongs to '{plugin['name']}'. ") + _managed(plugin)


def _managed(plugin: dict) -> str:
    """Who can switch off or remove what Claude itself manages."""
    return ("To switch it on or off, or to remove it, type /plugin in Claude Code." if plugin["kept"] == "Claude Code"
            else "To switch it on or off, or to remove it, use the settings of the Claude app.")


def item_manifest(name: str) -> dict:
    return registry.load()["items"].get(name, {}).get("manifest") or {}


# --------------------------------------------------------------------------- entry point

def _plugins(data: dict) -> list:
    """What Claude itself manages, without what Skill Manager installed and lists under its own record."""
    own = {row["name"].lower() for row in data["tracked"] if row["kind"] != "skill"}
    return [p for p in origin.plugins() if p["name"].lower() not in own]


def _makers(data: dict) -> dict:
    """Everything installed, by who made it, for the chat."""
    items, result = registry.load()["items"], {title: [] for _, title in origin.GROUPS}
    titles = dict(origin.GROUPS)
    every = [(p["name"], p) for p in _plugins(data)] + [(r["name"], origin.skill(registry._present(items[r["name"]]) if r["kind"] == "skill" else Path("-"), items[r["name"]].get("source"))) for r in data["tracked"]] + [
             (s["name"], origin.skill(Path(s["location"]))) for s in data["not_tracked"]]
    for name, maker in every:
        result[titles[maker["group"]]].append(name + (f" ({maker.get('alert') or maker.get('line')})" if maker.get("alert") or maker.get("line") else ""))
    return {title: names for title, names in result.items() if names}


def _chat(command: str, name: str | None, purge: bool = False) -> dict:
    """The same information for the chat, when there is no window."""
    if command == "list":
        data = registry.listing(Flow()._project())
        return {"ok": True, "note": None if data["tracked"] or data["not_tracked"] else "Nothing is installed.", "tracked": [{k: v for k, v in row.items() if k in ("name", "kind", "state", "installed", "verdict", "problem", "scope") and v} for row in data["tracked"]],
                "not_tracked": [s["name"] for s in data["not_tracked"]], "apps_on_this_computer": apps.available(),
                "available_in": {s["name"]: [app for app, state in apps.states(s["name"], s["folder"]).items() if state != "off"] if s["on"] else [] for s in Flow()._skills()}, "made_by": _makers(data), "downloads": [r["folder"] for r in fetch.downloads()],
                "restorable": list(registry.load().get("removed") or {})}
    if command == "downloads":
        return {"ok": True, "downloads": [{k: r.get(k) for k in ("folder", "url", "downloaded_at", "files")} for r in fetch.downloads()]}
    if command == "history":
        return {"ok": True, "events": [f"{moment(e.get('at'))}: {_event(e)}" for e in registry.tail_history(20)["events"]]}
    if command == "rules":
        state = rules.status()
        return {k: v for k, v in state.items() if k != "added_by_skill_manager"} | {"added_by_skill_manager": len(state["added_by_skill_manager"])}
    if command == "scan":
        return {"ok": True, "warning_signs": {s["name"]: [f"{sign['level']}: {sign['text']}" + (f" ({sign['places'][0]['file']}" + (f", line {sign['places'][0]['line']})" if sign["places"][0]["line"] else ")")) for sign in found["signs"]]
                                              for s, found in ((s, scan.quick(str(s["folder"]))) for s in Flow()._skills() if s["folder"].resolve() != HERE) if found["signs"]},
                "note": "Automatic check only: patterns, not verdicts. Many are false alarms; minor means that only the guide text mentions it. Skills without signs are left out. To judge one, run: go check NAME."}
    if command == "context":
        return {"ok": True, "tokens_estimated": {s["name"]: scan.context(str(s["folder"]), s["name"]) for s in Flow()._skills() if not s["on"] or s["claude"]}, "note": "always: in every session; used: added when the skill is used; extra: further files, if opened."}
    if command == "help":
        return {"ok": True, "commands": dict(HELP)}
    if not registry.look(name, Flow()._project())["ok"]:
        raise Problem(_missing(name))
    return {**registry.plan_removal(name, purge, Flow()._project()), "window": False}  # uninstall: only the plan; removing needs --yes


COMMANDS = ["install", "scan", "test", "update", "check", "list", "info", "enable", "disable", "uninstall", "restore", "adopt", "context", "downloads", "rules",
            "history", "help", "report", "say", "cancel"]


def go(command: str | None, name: str | None, no_ui: bool = False, file: str | None = None, session: str | None = None, purge: bool = False, **more) -> dict:
    command = command or "list"
    named = {"install", "scan", "test", "update", "check", "info", "enable", "disable", "uninstall", "restore", "adopt"}
    if command in named and not name:
        if command not in ("update", "check", "scan"):
            return {"ok": False, "error": f"'{command}' needs a {'link' if command in ('install', 'scan', 'test') else 'name'}."}
        command = "scan" if command == "scan" else "list"     # the list shows changed files and leads to both
    given = read_json(Path(file), None) if file else None
    if command in ("report", "say") and not isinstance(given, dict):
        return {"ok": False, "error": "--file must point at a JSON file with the content described in SKILL.md."}
    if command == "cancel":
        known = _load(session)
        if not known:
            return {"ok": False, "error": f"There is no open command with the number '{session}'."}
        files = _clean_up(known)
        win = wizard.Window()                                 # the window may still be showing this command
        if (win.current() or {}).get("session") == session:
            win.show(_cancelled(files))
        return {"ok": True, "cancelled": True, "files_deleted": files}
    known = None
    if command == "report":
        known = _load(session)
        if not known:
            return {"ok": False, "error": f"There is no open command with the number '{session}'."}
        bad = [p.get("verdict") for p in [given] + (given.get("parts") or []) if p.get("verdict") not in VERDICT]
        if bad:
            return {"ok": False, "error": f"verdict must be one of {', '.join(VERDICT)}; got {bad[0]!r}."}
        if known.get("state") in ("aborted", "closed"):
            return Flow().report(given, known)
    win = None
    if not no_ui:
        win = wizard.Window()
        if not win.open(launch=not os.environ.get("SKILL_MANAGER_NO_BROWSER")):
            win.stop()
            win = None
    flow = Flow(win)
    try:
        if command in ("install", "scan", "test", "update", "check") and name:
            if command == "scan" and registry.look(name, flow._project())["ok"]:
                command = "check"
            return flow.begin(command, name, **more)
        if win is None:
            if command == "report":
                return {"ok": False, "window": False, "error": "The window is not available. Give the report in the chat, and install with: place --session " + str(session)}
            if command in ("enable", "disable", "restore", "adopt"):
                return {"ok": True, **flow.small(command, name)}
            if command == "info":
                return registry.look(name, flow._project())
            return _chat(command, name, purge)
        if command == "report":
            return flow.report(given, known)
        if command == "say":
            if given.get("status", "ask") == "ask" and given.get("buttons"):
                answer = flow.ask({"status": "ask", **given})
                return {"ok": True, "button": answer["button"], "options": answer["options"]}
            win.show({"status": "done", "buttons": [CLOSE], **given})
            return {"ok": True}
        if command == "uninstall":
            return {"ok": True, **flow.uninstall(name, purge)}
        if command in ("enable", "disable", "restore", "adopt"):
            return {"ok": True, **flow.small(command, name)}
        if command == "info":
            here = registry.look(name, flow._project())["ok"]
            if not here and not origin.plugin(name):
                raise Problem(_missing(name))
            flow.win.show({"heading": "Skill Manager", "steps": [], "nav": NAV, "title": name, "status": "working"})
            outcome = flow._details(name) if here else flow._show_plugin(name)
            return outcome if isinstance(outcome, dict) else {"ok": True, **flow.home()}
        return {"ok": True, **flow.home("installed" if command == "list" else command)}
    except Ended as end:
        return {"ok": True, **{k: v for k, v in end.result.items() if v not in (None, [], False)}}
    except Problem as problem:
        kept = bool(flow.session.get("download"))
        flow.tell("That did not work", [{"type": "text", "text": str(problem)}] + ([{"type": "note", "text": "The download is stored under Downloads."}] if kept else []), "error")
        return {"ok": False, "error": str(problem), "download_kept": kept or None}
    except Exception as error:  # noqa: BLE001 - a fault in Skill Manager itself: say so in the window as well
        flow.inside = False
        flow.tell("Skill Manager had a fault", [{"type": "text", "text": "The command was ended. What had been finished before stays as it is; History shows it."},
                                               {"type": "code", "text": f"{error.__class__.__name__}: {error}"}], "error")
        place_ = traceback.extract_tb(error.__traceback__)[-1]
        return {"ok": False, "error": f"Fault in Skill Manager: {error.__class__.__name__}: {error}", "where": f"{Path(place_.filename).name}:{place_.lineno}"}
