"""Download a project for inspection without running any of it, and look up who made it."""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from _common import (CANCEL, data_home, ensure, history, now, read_json, remove_path, run, scrubbed_env, slug, stamp,
                     walk_files, within, write_json)

GITHUB = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?"
    r"(?:/(?:tree|blob)/(?P<ref>[^/]+)(?:/(?P<sub>.+?))?)?/?(?:[?#].*)?$"
)
SHORT = re.compile(r"^(?P<owner>[A-Za-z0-9_-][A-Za-z0-9_.-]*)/(?P<repo>[A-Za-z0-9_.-]+)$")
MAX_REPO_KB = 500_000  # refuse anything above roughly 500 MB unless forced


def parse_target(target: str) -> dict:
    """Work out whether the target is a GitHub project, another https git address, or a local path."""
    target = target.strip().strip('"').strip("'")
    local = Path(target).expanduser()
    if local.exists():
        return {"ok": True, "kind": "local", "path": str(local.resolve()), "name": slug(local.resolve().name)}
    match = GITHUB.match(target) or SHORT.match(target)
    if match:
        info = match.groupdict()
        owner, repo = info["owner"], info["repo"]
        return {"ok": True, "kind": "github", "owner": owner, "repo": repo, "ref": info.get("ref"),
                "subpath": info.get("sub"), "url": f"https://github.com/{owner}/{repo}",
                "name": slug(repo)}
    parsed = urllib.parse.urlparse(target)
    if parsed.scheme == "https" and parsed.netloc and not parsed.username:
        return {"ok": True, "kind": "git", "url": target, "ref": None, "subpath": None,
                "name": slug(Path(parsed.path).stem or parsed.netloc)}
    return {"ok": False, "kind": "unknown", "input": target,
            "error": "Not a GitHub link, an https git address, or an existing local path."}


def _api(path: str, timeout: int = 10):
    """Anonymous GitHub lookup. Sends nothing about the user: no login, no token."""
    if CANCEL.is_set():
        return None, "stopped"
    request = urllib.request.Request(
        "https://api.github.com" + path,
        headers={"User-Agent": "skill-manager", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8")), None
    except urllib.error.HTTPError as error:
        return None, f"GitHub answered {error.code}"
    except (urllib.error.URLError, OSError, ValueError) as error:
        return None, f"GitHub could not be reached ({error.__class__.__name__})"


def _age_days(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        then = time.mktime(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
        return max(0, int((time.time() - then) // 86400))
    except ValueError:
        return None


def trust(target: str) -> dict:
    """Facts about the project and its owner, plus plain-language warning signs."""
    info = parse_target(target)
    if info["kind"] != "github":
        return {"ok": True, "available": False,
                "note": "Background checks are only available for GitHub projects."}
    owner, repo = info["owner"], info["repo"]
    data, error = _api(f"/repos/{owner}/{repo}")
    if not data:
        return {"ok": False, "available": False, "error": error or "Project not found",
                "note": "The project may be private, renamed or deleted."}
    user, _ = _api(f"/users/{owner}")
    releases, _ = _api(f"/repos/{owner}/{repo}/releases?per_page=1")
    contributors, _ = _api(f"/repos/{owner}/{repo}/contributors?per_page=30&anon=1")
    search, _ = _api("/search/repositories?q=" + urllib.parse.quote(f"{repo} in:name") + "&sort=stars&per_page=5")

    facts = {
        "full_name": data.get("full_name"),
        "description": data.get("description"),
        "stars": data.get("stargazers_count"),
        "forks": data.get("forks_count"),
        "open_issues": data.get("open_issues_count"),
        "license": (data.get("license") or {}).get("spdx_id"),
        "created": data.get("created_at"),
        "age_days": _age_days(data.get("created_at")),
        "last_change": data.get("pushed_at"),
        "days_since_change": _age_days(data.get("pushed_at")),
        "archived": data.get("archived"),
        "is_copy_of": (data.get("parent") or {}).get("full_name") if data.get("fork") else None,
        "size_kb": data.get("size"),
        "default_branch": data.get("default_branch"),
        "owner_type": (data.get("owner") or {}).get("type"),
        "owner_account_age_days": _age_days((user or {}).get("created_at")),
        "owner_public_projects": (user or {}).get("public_repos"),
        "owner_followers": (user or {}).get("followers"),
        "contributors_seen": len(contributors) if isinstance(contributors, list) else None,
        "latest_release": (releases[0].get("tag_name") if isinstance(releases, list) and releases else None),
    }
    warnings, reassurances = [], []
    stars = facts["stars"] or 0
    if facts["age_days"] is not None and facts["age_days"] < 30:
        warnings.append(f"The project is only {facts['age_days']} days old.")
    if facts["owner_account_age_days"] is not None and facts["owner_account_age_days"] < 90:
        warnings.append(f"The owner's account is only {facts['owner_account_age_days']} days old.")
    if facts["archived"]:
        warnings.append("The owner has archived it, so it no longer receives fixes.")
    if facts["days_since_change"] is not None and facts["days_since_change"] > 365:
        warnings.append(f"Nothing has changed in {facts['days_since_change'] // 30} months; it may be abandoned.")
    if not facts["license"] or facts["license"] == "NOASSERTION":
        warnings.append("No recognised licence, so the terms of use are unclear.")
    if facts["is_copy_of"]:
        warnings.append(f"It is a copy (fork) of {facts['is_copy_of']}; check that you meant this one.")
    if stars < 10:
        warnings.append("Very few people have starred it, so few others have looked it over.")
    if facts["age_days"] is not None and facts["age_days"] < 120 and stars > 5000:
        warnings.append("Unusually popular for its age. Stars can be bought, so popularity alone is not proof of quality.")
    if facts["contributors_seen"] == 1:
        warnings.append("A single person appears to maintain it.")
    lookalikes = []
    for other in (search or {}).get("items", []) if isinstance(search, dict) else []:
        if other.get("full_name", "").lower() == f"{owner}/{repo}".lower():
            continue
        if other.get("name", "").lower() == repo.lower() and (other.get("stargazers_count") or 0) >= max(50, stars * 10):
            lookalikes.append({"full_name": other["full_name"], "stars": other.get("stargazers_count")})
    if lookalikes:
        best = lookalikes[0]
        warnings.append(f"A far better-known project has the same name: {best['full_name']} "
                        f"({best['stars']} stars). This one may be imitating it.")
    if stars >= 1000 and (facts["age_days"] or 0) > 365:
        reassurances.append("Widely used and more than a year old.")
    if facts["latest_release"]:
        reassurances.append(f"Publishes versioned releases (latest: {facts['latest_release']}).")
    if (facts["contributors_seen"] or 0) >= 5:
        reassurances.append("Several people contribute to it.")
    return {"ok": True, "available": True, "facts": facts, "warnings": warnings,
            "reassurances": reassurances, "lookalikes": lookalikes,
            "note": "These are background signals, not proof. A popular project can still be unsafe."}


def _git(args, cwd=None, timeout=300, use_login=False):
    base = ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.symlinks=false",
            "-c", "core.fsmonitor=false", "-c", "protocol.file.allow=never",
            "-c", "protocol.ext.allow=never", "-c", "submodule.recurse=false",
            "-c", "core.longpaths=true"]
    env = scrubbed_env()
    env["GIT_LFS_SKIP_SMUDGE"] = "1"
    if not use_login:
        # Public projects need no login. Withholding it means a look-alike address
        # can never be handed the user's saved GitHub password or token.
        base += ["-c", "credential.helper="]
        env["GIT_ASKPASS"] = "echo"
        env["GIT_CONFIG_NOSYSTEM"] = "1"
    return run(base + args, cwd=cwd, timeout=timeout, env=env)


def _skill_name(folder: Path) -> str | None:
    """The name a skill gives itself in the header of its SKILL.md."""
    try:
        head = (folder / "SKILL.md").read_text(encoding="utf-8", errors="replace")[:4000]
    except OSError:
        return None
    if not head.startswith("---"):
        return None
    for line in head.split("---", 2)[1].splitlines():
        if line.strip().lower().startswith("name:"):
            return slug(line.split(":", 1)[1].strip().strip("'\"")) or None
    return None


def _describe(root: Path, subpath: str | None, fallback: str) -> dict:
    """Which folder the link points at, which skills the download contains, and a name to install under."""
    target = root
    problem = None
    if subpath:
        candidate = root / subpath
        if candidate.exists() and within(candidate, root):
            target = candidate.parent if candidate.name == "SKILL.md" else candidate
        else:
            problem = f"The link points at '{subpath}', which does not exist in this version of the project."
    skills = []
    if root.is_dir():
        for rel, full in walk_files(root):
            if rel.rsplit("/", 1)[-1] == "SKILL.md":
                folder = full.parent
                skills.append({"folder": rel.rsplit("/", 1)[0] if "/" in rel else ".",
                               "name": _skill_name(folder) or slug(folder.name)})
    target_files = sum(1 for _ in walk_files(target)) if target.is_dir() else 1
    is_skill = target.is_dir() and (target / "SKILL.md").is_file()
    name = (_skill_name(target) if is_skill else None) or (slug(target.name) if subpath and not problem else fallback)
    out = {"target_path": str(target), "target_files": target_files, "target_is_a_skill": is_skill,
           "suggested_name": name, "skills_found": skills[:60]}
    if problem:
        out["problem"] = problem
    return out


def fetch(target: str, ref: str | None = None, force: bool = False, use_login: bool = False) -> dict:
    """Download into the quarantine folder. Nothing from the project is executed:
    no hooks, no linked folders, no sub-projects, no large-file downloads."""
    info = parse_target(target)
    if info["kind"] == "unknown":
        return {"ok": False, **info}
    if info["kind"] == "local":
        root = Path(info["path"])
        files = list(walk_files(root)) if root.is_dir() else [(root.name, root)]
        described = _describe(root, None, info["name"]) if root.is_dir() else {
            "target_path": str(root), "target_files": 1, "target_is_a_skill": False,
            "suggested_name": info["name"], "skills_found": []}
        return {"ok": True, "kind": "local", "path": str(root), "name": info["name"], "commit": None,
                "files": len(files), "bytes": sum(f.stat().st_size for _, f in files), **described,
                "note": "Local path: inspected in place, nothing was copied. It belongs to the user."}
    if shutil.which("git") is None:
        return {"ok": False, "error": "git is not installed, so the project cannot be downloaded."}
    ref = ref or info.get("ref")
    if info["kind"] == "github" and not force:
        meta, _ = _api(f"/repos/{info['owner']}/{info['repo']}")
        if meta and (meta.get("size") or 0) > MAX_REPO_KB:
            return {"ok": False, "error": f"The project is very large ({meta['size'] // 1024} MB). "
                                          "Re-run with --force if you really want to download it."}
    dest = ensure(data_home() / "quarantine") / f"{info['name']}-{stamp()}"
    args = ["clone", "--quiet", "--depth", "1", "--no-tags", "--no-recurse-submodules", "--single-branch"]
    code, _, err = _git(args + (["--branch", ref] if ref else []) + [info["url"], str(dest)], use_login=use_login)
    if code != 0 and ref:
        # The ref may be a commit id, which --branch cannot fetch directly.
        shutil.rmtree(dest, ignore_errors=True)
        ensure(dest)
        _git(["init", "--quiet"], cwd=str(dest))
        _git(["remote", "add", "origin", info["url"]], cwd=str(dest))
        code, _, err = _git(["fetch", "--quiet", "--depth", "1", "origin", ref], cwd=str(dest), use_login=use_login)
        if code == 0:
            code, _, err = _git(["checkout", "--quiet", "FETCH_HEAD"], cwd=str(dest))
    if code != 0:
        remove_path(dest)
        if CANCEL.is_set():
            return {"ok": False, "stopped": True, "error": "Stopped."}
        reason = "timed out" if code is None else (err.strip().splitlines() or ["unknown error"])[-1]
        return {"ok": False, "error": f"Download failed: {reason}",
                "hint": "Private projects need --use-login. Check the address is correct."}
    _, commit, _ = _git(["rev-parse", "HEAD"], cwd=str(dest))
    _, when, _ = _git(["log", "-1", "--format=%cI"], cwd=str(dest))
    _, staged, _ = _git(["ls-files", "-s"], cwd=str(dest))
    links = [line.split("\t", 1)[1] for line in staged.splitlines() if line.startswith("120000")]
    subprojects = [line.split("\t", 1)[1] for line in staged.splitlines() if line.startswith("160000")]
    files = list(walk_files(dest))
    result = {
        "ok": True, "kind": info["kind"], "name": info["name"], "url": info["url"],
        "ref": ref, "subpath": info.get("subpath"), "commit": commit.strip(),
        "commit_date": when.strip(), "path": str(dest), "files": len(files),
        "bytes": sum(f.stat().st_size for _, f in files),
        "links_not_followed": links[:50], "sub_projects_not_downloaded": subprojects[:50],
        "downloaded_at": now(),
        **_describe(dest, info.get("subpath"), info["name"]),
        "note": "Downloaded for inspection only. Nothing from the project has been run. "
                "'path', 'files' and 'bytes' describe the whole download; 'target_path' is the part the link points at.",
    }
    write_json(_note_file(dest), {k: result[k] for k in ("name", "url", "ref", "subpath", "commit", "commit_date", "path",
                                                         "files", "bytes", "downloaded_at", "skills_found",
                                                         "links_not_followed", "sub_projects_not_downloaded")})
    history("fetch", name=info["name"], url=info["url"], commit=result["commit"], path=str(dest))
    return result


# ------------------------------------------------------------------------------- kept downloads

def _note_file(folder: Path) -> Path:
    """A small note next to each download saying what it is. Kept outside the download itself."""
    return folder.with_name(folder.name + ".about.json")


def downloads() -> list:
    """Every download still in the holding folder, newest first."""
    base = data_home() / "quarantine"
    rows = []
    if base.is_dir():
        for folder in base.iterdir():
            if folder.is_dir():
                note = read_json(_note_file(folder), None) or {"name": folder.name}
                rows.append({**note, "path": str(folder), "folder": folder.name})
    return sorted(rows, key=lambda r: r.get("downloaded_at") or "", reverse=True)


def reopen(name: str) -> dict | None:
    """A kept download by its name or folder name, in the same shape fetch() returns."""
    for row in downloads():
        if name.lower() in (row["folder"].lower(), str(row.get("name", "")).lower()):
            root = Path(row["path"])
            return {"ok": True, "kind": "github" if "github.com" in (row.get("url") or "") else "git", **row,
                    **_describe(root, row.get("subpath"), row.get("name") or root.name), "reused": True}
    return None


def discard(path: str) -> dict:
    """Delete one download and its note. Refuses anything outside the holding folder."""
    base = data_home() / "quarantine"
    folder = Path(path)
    if not within(folder, base) or folder.resolve() == base.resolve():
        return {"ok": False, "error": "Not a Skill Manager download; left alone."}
    files = sum(1 for _ in walk_files(folder)) if folder.is_dir() else 0
    remove_path(folder)
    remove_path(_note_file(folder))
    history("discard-download", path=str(folder), files=files)
    return {"ok": not folder.exists(), "files": files}


def latest_commit(url: str, ref: str | None = None) -> str | None:
    """The newest version on offer, without downloading anything."""
    code, stdout, _ = _git(["ls-remote", url, ref or "HEAD"], timeout=45)
    first = stdout.split()
    return first[0] if code == 0 and first and re.fullmatch(r"[0-9a-f]{40}", first[0]) else None
