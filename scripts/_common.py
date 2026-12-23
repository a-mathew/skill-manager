"""Shared helpers for skill-manager. Standard library only; Windows, Linux and macOS."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

IS_WINDOWS = os.name == "nt"

# Set when the user presses Stop or Abort in the window. Running commands notice it within half a second.
CANCEL = threading.Event()

# Environment variable names that usually hold secrets. Anything matching is
# removed before a downloaded project's commands are run, so a hostile install
# script has nothing to read from the environment.
SECRET_ENV = re.compile(
    r"(KEY|TOKEN|SECRET|PASSW|PASSWORD|CREDENTIAL|AUTH|COOKIE|SESSION|PRIVATE|"
    r"^AWS_|^AZURE_|^GOOGLE_|^GCP_|^GH_|^GITHUB_|^OPENAI|^ANTHROPIC|^GEMINI|^GROQ|"
    r"^HF_|^NPM_CONFIG_|^PIP_INDEX|^DOCKER_|^KUBE|^SSH_|^GPG_|^TELEGRAM|^SLACK|^STRIPE)",
    re.I,
)
SAFE_ENV_ALWAYS = {"SSH_TTY", "SESSIONNAME", "XDG_SESSION_TYPE", "XDG_SESSION_CLASS"}


def utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))


def data_home() -> Path:
    """Where skill-manager keeps its own records, downloads and reports."""
    return Path(os.environ.get("SKILL_MANAGER_HOME") or (claude_dir() / "skill-manager"))


def skills_dir(scope: str = "global", project: str | None = None) -> Path:
    if scope == "project":
        return Path(project or os.getcwd()) / ".claude" / "skills"
    return claude_dir() / "skills"


def ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _local(text):
    try:
        when = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return when.astimezone() if when.tzinfo else when


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def day(text) -> str:
    """A stored time as a date for the user: 22 Dec 2026, in the time zone of this computer."""
    when = _local(text) or _local(str(text or "")[:10])
    return f"{when.day} {MONTHS[when.month - 1]} {when.year}" if when else ""


def moment(text) -> str:
    """The same with the time of day: Today, 07:48."""
    when = _local(text)
    if not when:
        return day(text)
    gone = (datetime.now().date() - when.date()).days
    return f"{ {0: 'Today', 1: 'Yesterday'}.get(gone) or day(text)}, {when:%H:%M}".strip()


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime())


def slug(text: str) -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip()).strip("-.")
    return text[:80] or "item"


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        return default


def read_json_strict(path: Path, default):
    """Like read_json, but a file that exists and cannot be understood is an error, not 'empty'.
    Used for files that will be written back, so that damage is never made permanent."""
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        fail(f"{path} exists but could not be read ({error.__class__.__name__}). Nothing was changed. "
             "Repair or move that file first.")


def write_json(path: Path, data) -> None:
    ensure(path.parent)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def out(data) -> None:
    utf8_stdio()
    # One line per top-level field, no padding: this is read by an assistant, and spaces cost money.
    if isinstance(data, dict):
        body = ",\n".join(json.dumps(k) + ":" + json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                          for k, v in data.items() if v is not None and v != [] and v != {})
        print("{" + body + "}")
    else:
        print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


class Problem(Exception):
    """Something the user should be told in plain words. Shown in the window or printed, then the command ends."""


def fail(message: str) -> None:
    raise Problem(message)


def history(event: str, **fields) -> None:
    """Append one line to the history file; never fatal."""
    try:
        ensure(data_home())
        with (data_home() / "history.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": now(), "event": event, **fields}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".next", "dist-electron"}


def is_link(path) -> bool:
    """A link to another place: a symbolic link, or a junction on Windows (which Python does not count as a link)."""
    if os.path.islink(path):
        return True
    if not IS_WINDOWS:
        return False
    try:
        return getattr(os.lstat(path), "st_reparse_tag", 0) == 0xA0000003      # junction; os.path.isjunction needs Python 3.12
    except OSError:
        return False


def unlink(path: Path) -> None:
    """Remove a link and never what it leads to. On Windows a link to a folder is removed like an empty folder."""
    if not is_link(path):
        raise OSError(f"{path} is not a link")
    try:
        os.unlink(path)
    except OSError:
        os.rmdir(path)


def walk_files(root: Path, skip_dirs=SKIP_DIRS):
    """Yield (relative posix path, absolute Path) for regular files. Never follows links."""
    root = Path(root)
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not is_link(os.path.join(current, d)))
        for name in sorted(files):
            full = Path(current) / name
            if full.is_symlink() or not full.is_file():
                continue
            yield full.relative_to(root).as_posix(), full


def manifest(root: Path) -> dict:
    """File list with content hashes; the basis for clean uninstall and tamper checks."""
    return {rel: sha256_file(full) for rel, full in walk_files(root, skip_dirs={".git", "__pycache__"})}


def scrubbed_env(keep: tuple = ()) -> dict:
    env = {}
    for key, value in os.environ.items():
        if key in keep or key in SAFE_ENV_ALWAYS or not SECRET_ENV.search(key):
            env[key] = value
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONUTF8"] = "1"
    return env


def removed_env_names() -> list:
    return sorted(k for k in os.environ if SECRET_ENV.search(k) and k not in SAFE_ENV_ALWAYS)


def kill_tree(proc: subprocess.Popen) -> None:
    """Stop a process and everything it started (launchers on Windows spawn children)."""
    try:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run(cmd, timeout=120, env=None, cwd=None, input_text=None):
    """Run a command without a shell. Returns (exit code or None on timeout or stop, stdout, stderr)."""
    if CANCEL.is_set():
        return None, "", "stopped"

    kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env,
                  stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL)
    if IS_WINDOWS:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except (OSError, ValueError) as error:
        return 127, "", str(error)
    deadline = time.time() + timeout
    pending = input_text.encode() if input_text is not None else None
    while True:
        try:
            stdout, stderr = proc.communicate(pending, timeout=max(0.05, min(0.4, deadline - time.time())))
            code = proc.returncode
            break
        except subprocess.TimeoutExpired:
            pending = None                                # already handed over; must not be sent twice
            if time.time() < deadline and not CANCEL.is_set():
                continue
            kill_tree(proc)
            try:
                stdout, stderr = proc.communicate(timeout=15)
            except Exception:
                stdout, stderr = b"", b""
            code = None
            break
    return code, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace")


# Shared folders in the home folder that belong to other tools or hold logins. Never deleted from here.
_SHARED_HOME_NAMES = {
    ".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker", ".config", ".local", ".cache", ".claude", ".codex", ".gemini", ".agents",
    ".cursor", ".vscode", ".vscode-server", ".npm", ".nvm", ".cargo", ".rustup", ".conda", ".pyenv", ".ollama", ".git",
    ".gitconfig", ".bashrc", ".zshrc", ".profile", ".bash_profile", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
    ".password-store", ".mozilla", ".thunderbird", ".wslconfig", ".android", ".gradle", ".m2", ".dotnet", ".nuget",
    ".oh-my-zsh", ".jupyter", ".ipython", ".huggingface", ".bun", ".deno", ".yarn", ".rbenv", ".gem", ".sdkman",
}
# Containers inside the home folder: their contents may be removable, the containers themselves never are.
_HOME_CONTAINERS = (
    "AppData", "AppData/Roaming", "AppData/Local", "AppData/LocalLow", "AppData/Local/Programs", "AppData/Local/Temp",
    ".config", ".local", ".local/share", ".local/bin", ".local/state", ".cache",
    "Library", "Library/Application Support", "Library/Caches", "Library/Preferences",
)


def _system_roots() -> list:
    if IS_WINDOWS:
        names = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData")
        return [Path(os.environ[n]).resolve() for n in names if os.environ.get(n)]
    return [Path(p) for p in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/var", "/boot", "/dev", "/proc", "/sys",
                              "/run", "/root", "/snap", "/System", "/Library", "/Applications")]


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


# Well-known folders of other software inside those containers. Never deleted from here, whatever they are called.
_SHARED_VENDOR_NAMES = {
    "microsoft", "google", "mozilla", "packages", "apple", "claude", "claude-data", "anthropicclaude", "anthropic", "code",
    "npm", "npm-cache", "pip", "python", "programs", "temp", "docker", "nvidia", "nvidia corporation", "intel", "amd", "git",
    "github", "githubdesktop", "gh", "ollama", "wsl", "jetbrains", "discord", "slack", "zoom", "spotify", "steam",
    "1password", "bitwarden", "keepass", "dropbox", "onedrive", "systemd", "autostart", "fontconfig", "gtk-3.0", "pulse",
}


SKILL_FOLDERS = ((".claude", "skills"), (".agents", "skills"), (".gemini", "config", "skills"))


def safe_delete_target(path: Path) -> bool:
    """Decide whether skill-manager may delete this path. Deliberately narrow. Allowed:
      - one installed skill (a folder inside the skills folder of Claude, Codex or Antigravity), or something inside it
      - items inside skill-manager's own records folder (downloaded copies, reports, trash, backups)
      - a tool's own data folder in the usual places (AppData, ~/.config, ~/.local/share, ~/.cache, a hidden
        folder of its own directly in the home folder)
      - scratch files well inside the temporary folder
    Everything else is refused: drives, the home folder, Desktop/Documents and anything in them, system
    folders, the Claude folder, shared folders of other software, the folder being worked in, and any
    folder that contains one of those. The user can still delete such a folder by hand."""
    try:
        resolved = path.resolve()
        home = Path.home().resolve()
        records = data_home().resolve()
        keep = [home, claude_dir().resolve(), skills_dir().resolve(), records, Path.cwd().resolve(),
                Path(__file__).resolve().parent.parent]
        temp = Path(tempfile.gettempdir()).resolve()
    except OSError:
        return False
    if len(resolved.parts) < 4:
        return False
    if any(resolved == folder or _inside(folder, resolved) for folder in keep):
        return False                                      # the folder itself, or something that contains it
    if _inside(resolved, keep[-1]):
        return False                                      # skill-manager never deletes parts of itself
    if any(resolved == root or _inside(resolved, root) for root in _system_roots()):
        return False
    if resolved.name == ".claude" or (resolved.name == "skills" and resolved.parent.name == ".claude"):
        return False
    if _inside(resolved, records):
        return len(resolved.relative_to(records).parts) >= 2
    for folder in SKILL_FOLDERS:
        size = len(folder)
        if resolved.parts[-size:] == folder:
            return False                                  # the skills folder of an app
        if any(resolved.parts[i:i + size] == folder for i in range(len(resolved.parts) - size)):
            return True                                   # one skill, or something inside it
    if _inside(resolved, temp):
        return len(resolved.relative_to(temp).parts) >= 2
    if not _inside(resolved, home):
        return False
    relative = resolved.relative_to(home)
    containers = sorted((Path(c) for c in _HOME_CONTAINERS), key=lambda c: -len(c.parts))
    if any(relative == container for container in containers):
        return False
    for container in containers:
        if _inside(relative, container):
            return relative.parts[len(container.parts)].lower() not in _SHARED_VENDOR_NAMES
    top = relative.parts[0]
    return top.startswith(".") and top.lower() not in _SHARED_HOME_NAMES


def remove_path(path: Path) -> None:
    def on_error(func, target, _exc):
        try:
            os.chmod(target, 0o700)
            func(target)
        except OSError:
            pass
    if is_link(path):
        unlink(path)
    elif path.is_dir():
        shutil.rmtree(path, onerror=on_error)
    elif path.exists():
        path.unlink()


def within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False
