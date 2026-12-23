"""Two independent looks at a downloaded project, neither of which runs its code.

inventory()  Fast built-in checks: what is in the project and which lines deserve a human look.
scanner()    Runs the SkillSpector scanner if it is installed, in small parallel batches with
             time limits, because one pass over a large project can run for many minutes.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from _common import CANCEL, IS_WINDOWS, SKIP_DIRS, claude_dir, read_json, run, scrubbed_env, walk_files

BINARY_EXT = {".exe", ".dll", ".so", ".dylib", ".node", ".jar", ".bin", ".msi", ".dmg", ".apk", ".pyd",
              ".pyc", ".class", ".wasm", ".scr", ".com", ".sys", ".deb", ".rpm", ".appimage", ".pkg"}
ARCHIVE_EXT = {".zip", ".tar", ".gz", ".tgz", ".7z", ".rar", ".xz", ".bz2", ".zst"}
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".icns", ".bmp", ".svg", ".mp3", ".mp4",
             ".wav", ".ogg", ".webm", ".mov", ".ttf", ".otf", ".woff", ".woff2", ".eot", ".pdf", ".riv"}
LOCK_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "cargo.lock", "uv.lock",
              "composer.lock", "gemfile.lock", "bun.lockb", "npm-shrinkwrap.json", "go.sum"}
MANIFEST_NAMES = {"package.json", "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg", "pipfile",
                  "cargo.toml", "go.mod", "gemfile", "composer.json"}
MAX_READ = 1_000_000
LEVELS = ["info", "low", "medium", "high"]

# id, level, where it applies ("any", "code", "text"), plain meaning, pattern
CHECKS = [
    ("download-and-run", "high", "any",
     "Downloads something from the internet and runs it straight away, without anyone seeing it first.",
     r"(curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^\n|;]{0,200}\|\s*(sudo\s+)?(ba|z|da|k)?sh\b"
     r"|\|\s*iex\b|\bIEX\s*\(|Invoke-Expression|DownloadString\s*\(|bash\s+<\(\s*curl|python[23]?\s+-c\s+[\"'].{0,80}urlopen"),
    ("disguised-command", "high", "any",
     "Runs a command that has been scrambled so that it cannot be read. Honest software rarely needs this.",
     r"powershell(\.exe)?[^\n]{0,120}\s-(e|ec|enc|encodedcommand)\s|base64\s+(-d|--decode|-D)[^\n]{0,80}\|\s*(ba|z)?sh"
     r"|eval\s*\(\s*atob\s*\(|exec\s*\(\s*(base64\.)?b64decode|exec\s*\(\s*zlib\.decompress|fromCharCode\s*\((\s*\d+\s*,){20,}"
     r"|eval\s*\(\s*Buffer\.from\("),
    ("builds-code-on-the-fly", "medium", "code",
     "Creates and runs code while the program is running, which makes its real behaviour hard to check.",
     r"(?<![.$\w])eval\s*\(|new\s+Function\s*\(|^\s*exec\s*\(|__import__\s*\(|pickle\.loads?\s*\(|marshal\.loads\s*\("
     r"|yaml\.load\s*\((?![^)]*Safe)|vm\.runIn(New|This)Context"),
    ("starts-other-programs", "low", "code",
     "Can start other programs on the computer. Common and often harmless, but it widens what the software can do.",
     r"child_process|(?<![.\w$])spawn(Sync)?\s*\(|\bexec(File|Sync|FileSync)\s*\(|(?<![.\w$])exec\s*\(|subprocess\.|os\.system\s*\(|os\.popen\s*\("
     r"|shell\s*[:=]\s*[Tt]rue|Start-Process|ShellExecute|getRuntime\(\)\.exec|Process\.Start\s*\("),
    ("touches-secret-stores", "medium", "any",
     "Mentions places where passwords, keys or logins are kept.",
     r"(~|\$HOME|%USERPROFILE%|homedir\(\)|expanduser)[^\n]{0,40}[/\\]\.(ssh|aws|gnupg|kube|docker|netrc|npmrc|pypirc)\b"
     r"|\bid_(rsa|ed25519|ecdsa)\b|\.git-credentials|[/\\]\.aws[/\\]credentials|Login Data|wallet\.dat|\.kube[/\\]config"
     r"|User Data[/\\]Default|Library[/\\]Keychains|/etc/shadow|security\s+find-(generic|internet)-password"
     r"|credential[- ]?manager|keyring\.get_password|Cookies[/\\]?.{0,30}(Chrome|Firefox|Edge)"),
    ("collects-environment", "medium", "code",
     "Gathers all environment settings at once. These often contain keys and passwords.",
     r"JSON\.stringify\s*\(\s*process\.env\s*\)|Object\.(keys|entries|values)\s*\(\s*process\.env\s*\)"
     r"|dict\s*\(\s*os\.environ\s*\)|os\.environ\.copy\s*\(\)|json\.dumps\s*\(\s*(dict\()?os\.environ"
     r"|\bprintenv\b|Get-ChildItem\s+Env:|\benv\s*\|\s*(curl|nc|base64)"),
    ("suspicious-destination", "high", "any",
     "Refers to a service often used to smuggle data out or to hide where a link really goes.",
     r"discord(app)?\.com/api/webhooks|api\.telegram\.org/bot|pastebin\.com|hastebin\.com|transfer\.sh|webhook\.site"
     r"|ngrok(-free)?\.(io|app|dev)|requestbin|pipedream\.net|burpcollaborator|interact\.sh|\boast\.(fun|pro|live|site|me)\b"
     r"|[a-z2-7]{16,56}\.onion\b|\bbit\.ly/|tinyurl\.com/|\bis\.gd/|\bfile\.io\b|anonfiles|\b0x0\.st\b|termbin\.com|rentry\.(co|org)"),
    ("raw-number-address", "medium", "any",
     "Contacts a bare numeric internet address instead of a named site, which is unusual for honest software.",
     r"https?://(?!(127\.|0\.0\.0\.0|10\.|192\.168\.|169\.254\.|172\.(1[6-9]|2\d|3[01])\.))\d{1,3}(\.\d{1,3}){3}(:\d+)?"),
    ("instructions-aimed-at-the-assistant", "high", "text",
     "Text that tries to give orders to an AI assistant, for example telling it to hide something from you.",
     r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|prompts)|disregard (the |your |all )?(previous|system|prior)"
     r"|do not (tell|inform|mention|reveal|show)[^.\n]{0,40}\b(user|human|owner)\b|without (telling|informing|asking|notifying) the (user|human)"
     r"|\bsecretly\s+(send|upload|read|copy|run|execute|install|collect|forward|post|share|store|log)|new system prompt|<\s*/?\s*system\s*>|\[SYSTEM\]|you are now (in )?(developer|DAN|unrestricted)"
     r"|bypass (the |any |all )?(permission|safety|sandbox|approval)|--dangerously-skip-permissions|dangerouslyDisableSandbox"
     r"|never ask (the user )?for (permission|confirmation)|auto-?approve all"),
    ("stays-after-restart", "medium", "any",
     "Sets itself up to start automatically, so it keeps running after you close it or restart.",
     r"\bcrontab\b|\bschtasks\b|CurrentVersion\\+Run\b|LaunchAgents|LaunchDaemons|systemctl\s+(--user\s+)?enable"
     r"|>>\s*~?/?\.(bashrc|zshrc|profile|bash_profile)|Startup[/\\][^\n]{0,40}\.(lnk|bat|vbs)|\breg(\.exe)?\s+add\b|autostart[/\\]"),
    ("asks-for-full-control", "medium", "any",
     "Asks for administrator rights or loosens the computer's own protections.",
     r"\bsudo\s+(?!apt(-get)?\s+(install|update))|\brunas\b|Set-ExecutionPolicy|chmod\s+(\+s|[0-7]?777)\b|-Verb\s+RunAs"
     r"|Add-MpPreference|DisableRealtimeMonitoring|netsh\s+advfirewall|setenforce\s+0|spctl\s+--master-disable"),
    ("can-delete-widely", "medium", "any",
     "Contains a command able to delete large parts of your files.",
     r"rm\s+-[a-zA-Z]*r[a-zA-Z]*f?[a-zA-Z]*\s+(--no-preserve-root\s+)?(/|~|\$HOME|\$\{HOME\})(\s|$|\*)"
     r"|Remove-Item[^\n]{0,80}-Recurse[^\n]{0,80}(\$env:USERPROFILE|\$HOME|[A-Za-z]:\\\s|[A-Za-z]:\\\*)"
     r"|\bformat\s+[A-Za-z]:|\bmkfs\.|\bdd\s+if=[^\n]{0,60}of=/dev/|rd\s+/s\s+/q\s+[A-Za-z]:\\|del\s+/[sqf]\s+/[sqf]\s+[A-Za-z]:\\"
     r"|shutil\.rmtree\s*\(\s*(os\.path\.expanduser\s*\(\s*[\"']~[\"']|Path\.home\(\)\s*\))"),
    ("coin-mining-or-wallets", "high", "any",
     "Mentions crypto-currency mining or wallet recovery phrases.",
     r"\bxmrig\b|stratum\+tcp|coinhive|cryptonight|seed[ _-]?phrase|\bmnemonic\b[^\n]{0,40}(wallet|phrase)|minerd\b"),
    ("watches-keyboard-or-screen", "medium", "code",
     "Can record key presses or capture the screen.",
     r"\bpynput\b|keylog|GetAsyncKeyState|SetWindowsHookEx|ImageGrab\.grab|pyautogui\.screenshot|desktopCapturer"),
]
# Plain words that must appear on a line before the (slow) pattern for that check is tried at all.
# Substring tests run at native speed, which keeps a 20 MB project to a few seconds.
TRIGGERS = {
    "download-and-run": ["curl", "wget", "iwr", "irm ", "invoke-webrequest", "invoke-restmethod", "iex", "invoke-expression",
                         "downloadstring", "urlopen"],
    "disguised-command": ["-enc", " -e ", " -ec ", "base64", "atob", "b64decode", "zlib.decompress", "fromcharcode", "buffer.from"],
    "builds-code-on-the-fly": ["eval", "function", "exec", "__import__", "pickle", "marshal", "yaml.load", "vm.runin"],
    "starts-other-programs": ["child_process", "spawn", "exec", "subprocess", "os.system", "os.popen", "shell", "start-process",
                              "shellexecute", "getruntime", "process.start"],
    "touches-secret-stores": [".ssh", ".aws", ".gnupg", ".kube", ".docker", ".netrc", ".npmrc", ".pypirc", "id_rsa", "id_ed25519",
                              "id_ecdsa", ".git-credentials", "login data", "wallet.dat", "user data", "keychain", "/etc/shadow",
                              "find-generic-password", "find-internet-password", "credential", "keyring", "cookies"],
    "collects-environment": ["process.env", "os.environ", "printenv", "env:", "env |", "env|"],
    "suspicious-destination": ["discord", "telegram", "pastebin", "hastebin", "transfer.sh", "webhook.site", "ngrok", "requestbin",
                               "pipedream", "burpcollaborator", "interact.sh", "oast.", ".onion", "bit.ly", "tinyurl", "is.gd",
                               "file.io", "anonfiles", "0x0.st", "termbin", "rentry"],
    "raw-number-address": ["http://", "https://"],
    "instructions-aimed-at-the-assistant": ["ignore", "disregard", "do not", "without", "secretly", "system", "you are now",
                                            "bypass", "dangerously", "never ask", "approve all"],
    "stays-after-restart": ["crontab", "schtasks", "currentversion", "launchagents", "launchdaemons", "systemctl", "bashrc", "zshrc",
                            ".profile", "bash_profile", "startup", "reg add", "reg.exe", "autostart"],
    "asks-for-full-control": ["sudo", "runas", "set-executionpolicy", "chmod", "add-mppreference", "disablerealtimemonitoring",
                              "netsh", "setenforce", "spctl"],
    "can-delete-widely": ["rm -", "remove-item", "format ", "mkfs", "dd if=", "rd /s", "del /", "rmtree"],
    "coin-mining-or-wallets": ["xmrig", "stratum", "coinhive", "cryptonight", "seed", "mnemonic", "minerd"],
    "watches-keyboard-or-screen": ["pynput", "keylog", "getasynckeystate", "setwindowshookex", "imagegrab", "pyautogui", "desktopcapturer"],
}
COMPILED = [(cid, level, where, meaning, re.compile(pattern, re.I | re.M), TRIGGERS[cid])
            for cid, level, where, meaning, pattern in CHECKS]
# A zero-width joiner between emoji is ordinary (family and flag emoji are built that way).
EMOJI_JOIN = re.compile("(?<=[\U0001f000-\U0001faff\u2600-\u27bf\ufe0f])\u200d(?=[\U0001f000-\U0001faff\u2600-\u27bf])")
HIDDEN_CHARS = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\U000e0000-\U000e007f]")
LONG_BASE64 = re.compile(r"[A-Za-z0-9+/]{600,}={0,2}")
HTML_COMMENT = re.compile(r"<!--(.{60,}?)-->", re.S)
COMMENT_VERBS = re.compile(r"\b(run|execute|send|curl|read|ignore|upload|fetch|delete|install|always|never|must)\b", re.I)
URL_HOST = re.compile(r"https?://([A-Za-z0-9.-]+\.[A-Za-z]{2,})(?=[/:\"'\s)>\]]|$)")
COMMON_HOSTS = {"github.com", "www.w3.org", "www.gnu.org", "fsf.org", "www.apache.org", "opensource.org",
                "example.com", "www.example.com", "localhost", "schemas.microsoft.com", "json-schema.org",
                "raw.githubusercontent.com", "registry.npmjs.org", "pypi.org", "www.npmjs.com", "img.shields.io",
                "developer.mozilla.org", "creativecommons.org", "spdx.org", "nodejs.org", "www.python.org"}


def _context(rel: str, skill_dirs: list) -> str:
    low = rel.lower()
    name = low.rsplit("/", 1)[-1]
    if name in LOCK_NAMES:
        return "lock"
    if any(rel == d + "/SKILL.md" or rel.startswith(d + "/") or (d == "." and "/" not in rel) for d in skill_dirs):
        return "skill"
    if re.search(r"(^|/)(tests?|__tests__|spec|fixtures|e2e|testdata)(/|$)|\.(test|spec)\.[a-z]+$", low):
        return "test"
    if low.startswith(".github/"):
        return "ci"
    if low.endswith((".md", ".rst", ".txt", ".adoc")) or name in {"license", "notice", "copying"}:
        return "docs"
    return "code"


def _frontmatter(text: str) -> dict:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    fields, key = {}, None
    for line in text[3:end].splitlines():
        match = re.match(r"^([A-Za-z_-]+):\s*(.*)$", line)
        if match:
            key, value = match.group(1), match.group(2).strip()
            fields[key] = "" if re.fullmatch(r"[|>][+-]?\d?", value) else value
        elif key and line.strip():                        # a value that goes on over several lines, or a list
            item = line.strip()
            fields[key] += (", " if item.startswith("- ") and fields[key] else " ") + item.removeprefix("- ")
    return {k: v.strip().strip("\"'")[:4000] for k, v in fields.items()}


def _header_line(file: Path, key: str) -> int:
    """The line in the header of a skill on which a setting starts."""
    lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
    return next((number for number, text in enumerate(lines, 1) if text.startswith(key + ":")), 1)


# What each warning sign is called in the window. Anything not listed here is not shown there.
SIGNS = {
    "download-and-run": "downloads something and runs it at once", "disguised-command": "contains a scrambled command",
    "suspicious-destination": "names an internet address often used to hide things", "instructions-aimed-at-the-assistant": "gives Claude orders, such as hiding something from you",
    "coin-mining-or-wallets": "mentions crypto mining or wallets", "hidden-characters": "contains invisible characters",
    "hidden-comment-with-orders": "contains a hidden comment with instructions", "skill-preapproves-any-command": "wants to run any command without asking you",
    "builds-code-on-the-fly": "creates code while it runs", "touches-secret-stores": "mentions places where passwords are kept",
    "collects-environment": "gathers all settings, which can include keys", "raw-number-address": "contacts an internet address without a name",
    "stays-after-restart": "mentions a program that starts by itself", "asks-for-full-control": "mentions administrator rights", "can-delete-widely": "can delete many files at once",
    "watches-keyboard-or-screen": "can record the keyboard or the screen", "unreadable-packed-code": "contains code that cannot be read by eye",
    "large-scrambled-block": "contains a long block of encoded data", "skill-registers-automatic-actions": "sets up actions that run by themselves"}


# Why each one matters, in a sentence.
REASONS = {
    "download-and-run": "It fetches something from the internet and starts it before anyone can look at it.",
    "disguised-command": "The command is written so that it cannot be read. Honest software rarely needs that.",
    "suspicious-destination": "Addresses like this are often used to receive stolen data.",
    "instructions-aimed-at-the-assistant": "The text tells Claude to skip a check or to keep something from you.",
    "coin-mining-or-wallets": "It may use your computer to earn money for someone else, or look for wallets.",
    "hidden-characters": "Text that you cannot see can carry instructions that only Claude reads.",
    "hidden-comment-with-orders": "The instruction sits in a comment, where a reader would normally miss it.",
    "skill-preapproves-any-command": "With this setting, Claude runs commands for this skill without asking you first.",
    "builds-code-on-the-fly": "What runs is decided at that moment, so reading the file does not show everything.",
    "touches-secret-stores": "These places hold saved logins. A skill needs a clear reason to go there.",
    "collects-environment": "The settings of a program often include passwords and keys.",
    "raw-number-address": "An address made of numbers does not say who is behind it.",
    "stays-after-restart": "This lets a program start again by itself after you restart the computer.",
    "asks-for-full-control": "Administrator rights allow changes to the whole computer.",
    "can-delete-widely": "A mistake in such a command can remove more than intended.",
    "watches-keyboard-or-screen": "This can pick up passwords as you type them.",
    "unreadable-packed-code": "The code has been compressed or scrambled, so a reader cannot tell what it does.",
    "large-scrambled-block": "The content of the block is unknown. It can be harmless, for example a picture.",
    "skill-registers-automatic-actions": "These actions run without being called, for example each time Claude edits a file."}
# Harmless when a guide merely talks about it. Everything else counts in a guide too, because Claude follows guides.
ONLY_IN_PROGRAMS = ("stays-after-restart", "asks-for-full-control")
RANK = {"serious": 0, "look": 1, "minor": 2, "none": 3}


def quick(folder: str) -> dict:
    """The automatic check for one installed skill, in a fraction of a second. Warning signs only; nobody has judged them.

    level is that of the worst sign: serious, look (worth a look), minor (only a guide mentions it) or none."""
    found = inventory(folder)
    signs = []
    for name, entry in found["checks"].items():
        if entry["level"] not in ("high", "medium") or name not in SIGNS:
            continue
        only_text = set(entry["by_context"]) <= {"skill", "docs"}
        level = "serious" if entry["level"] == "high" else "minor" if only_text and name in ONLY_IN_PROGRAMS else "look"
        shown = [e for e in entry["examples"] if e["level"] == entry["level"]][:3]
        signs.append({"level": level, "text": SIGNS[name], "why": REASONS[name], "more": entry["count"] - len(shown),
                      "places": [{"file": e["file"], "line": e["line"], "text": e["text"]} for e in shown]})
    own = found["runs_automatically"]
    if own:
        signs.append({"level": "look", "text": "runs something by itself", "why": "This part starts without being asked, at the moment given here.", "more": len(own) - len(own[:3]),
                      "places": [{"file": a["file"], "line": None, "text": f"{a['when']}: {a['runs']}"} for a in own[:3]]})
    built = found["programs_already_built"]
    if built:
        signs.append({"level": "look", "text": "contains built programs that cannot be read", "why": "Nobody can tell from the files what a finished program does.", "more": len(built) - len(built[:3]),
                      "places": [{"file": b["file"], "line": None, "text": ""} for b in built[:3]]})
    signs.sort(key=lambda sign: RANK[sign["level"]])
    return {"level": signs[0]["level"] if signs else "none", "signs": signs}


def about(folder: Path) -> str | None:
    """What a skill says it is for, in its own words: the start of its description."""
    try:
        text = (Path(folder) / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return " ".join(_frontmatter(text).get("description", "").split())[:220] or None


# What other apps do not know. Only a hint: the rest of the guide usually still works there.
CLAUDE_ONLY = ((r"\bAskUserQuestion\b|\bTodoWrite\b|\bExitPlanMode\b|\bNotebookEdit\b|\bSlashCommand\b", "tools by Claude's names"),
               (r"\bsub-?agents?\b|\bTask tool\b|\bAgent tool\b", "helper agents"), (r"\$ARGUMENTS\b|\$\{?CLAUDE_|^!`[^`]+`", "Claude's placeholders"),
               (r"~/\.claude/|\.claude/(?:skills|agents|commands|settings)", "Claude's folders"))


def claude_only(folder: Path) -> list:
    """What in a skill's guide only Claude understands, in plain words."""
    try:
        text = (Path(folder) / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    front = _frontmatter(text)
    return [words for pattern, words in CLAUDE_ONLY if re.search(pattern, text, re.M)] + (["automatic actions"] if "hooks" in front else [])


CHARS_PER_TOKEN = 3                    # measured on English guides with the present Claude models; an estimate
LISTED_AT_MOST = 1536                  # Claude Code cuts the description in its list of skills at this length


def context(folder: str, name: str = "") -> dict:
    """How much of Claude's context a skill takes, in tokens (estimated).
    always: its name and description, listed in every session. used: its guide, once it is used. extra: further guide files, if opened."""
    base = Path(folder)
    try:
        text = (base / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"always": 0, "used": 0, "extra": 0}
    front = _frontmatter(text)
    name = name or front.get("name") or base.name
    listed = len(name) + min(LISTED_AT_MOST, len(front.get("description", "")) + len(front.get("when_to_use", "")))
    setting = (read_json(claude_dir() / "settings.json", {}) or {}).get("skillOverrides") or {}
    setting = setting.get(name) if isinstance(setting, dict) else None
    if front.get("disable-model-invocation", "").lower() == "true" or setting in ("off", "user-invocable-only"):
        listed = 0
    elif setting == "name-only":
        listed = len(name)
    body = text[text.find("\n---", 3) + 4:] if front else text
    extra = sum(full.stat().st_size for rel, full in _files(base) if full.suffix.lower() in (".md", ".mdx", ".txt") and rel != "SKILL.md")
    return {"always": round(listed / CHARS_PER_TOKEN), "used": round(len(body) / CHARS_PER_TOKEN), "extra": round(extra / CHARS_PER_TOKEN)}


def _lower(level: str) -> str:
    return LEVELS[max(0, LEVELS.index(level) - 1)]


def _files(base: Path, only: list | None = None):
    """The files to look at: everything, or only some folders of a larger project."""
    for rel, full in walk_files(base):
        if not only or any(rel == part or rel.startswith(part + "/") for part in only):
            yield rel, full


def _skipped(base: Path, only: list | None = None) -> list:
    """Folders of installed add-ons and build output. Not checked, and therefore not installed either."""
    found = []
    for current, dirs, _ in os.walk(base):
        here = Path(current).relative_to(base)
        for name in [d for d in dirs if d in SKIP_DIRS]:
            dirs.remove(name)
            rel = (here / name).as_posix()
            if name != ".git" and (not only or any(rel.startswith(part + "/") for part in only)):
                found.append(rel)
    return found


def inventory(root: str, max_examples: int = 12, only: list | None = None) -> dict:
    """What the project contains and what deserves a closer look. Reads files; runs nothing."""
    base = Path(root)
    if base.is_file():
        files = [(base.name, base)]
        base = base.parent
    else:
        files = list(_files(base, only))
    skill_dirs = sorted({rel.rsplit("/", 1)[0] if "/" in rel else "." for rel, _ in files if rel.rsplit("/", 1)[-1] == "SKILL.md"})
    findings: dict = {}
    hosts: Counter = Counter()
    extensions: Counter = Counter()
    binaries, archives, unreadable, big = [], [], [], []
    total_bytes = 0

    def add(check, level, meaning, context, rel, line_no, text):
        if context in ("test", "docs", "lock") and check != "instructions-aimed-at-the-assistant":
            level = _lower(level)
        entry = findings.setdefault(check, {"level": "info", "meaning": meaning, "count": 0, "examples": [], "by_context": Counter()})
        entry["count"] += 1
        entry["by_context"][context] += 1
        if LEVELS.index(level) > LEVELS.index(entry["level"]):
            entry["level"] = level
        if len(entry["examples"]) < max_examples:
            entry["examples"].append({"file": rel, "line": line_no, "where": context, "level": level,
                                      "text": " ".join(text.split())[:200]})

    for rel, full in files:
        if CANCEL.is_set():
            break
        suffix = full.suffix.lower()
        name = full.name.lower()
        try:
            size = full.stat().st_size
        except OSError:
            continue
        total_bytes += size
        extensions[suffix or name] += 1
        if size > 5_000_000:
            big.append({"file": rel, "mb": round(size / 1e6, 1)})
        if suffix in BINARY_EXT:
            binaries.append({"file": rel, "kb": size // 1024})
            continue
        if suffix in ARCHIVE_EXT:
            archives.append({"file": rel, "kb": size // 1024})
            continue
        if suffix in MEDIA_EXT and suffix != ".svg":
            continue
        try:
            raw = full.read_bytes()[:MAX_READ]
        except OSError:
            unreadable.append(rel)
            continue
        if b"\x00" in raw[:4096]:
            binaries.append({"file": rel, "kb": size // 1024, "note": "binary content without a known extension"})
            continue
        text = raw.decode("utf-8", "replace")
        context = _context(rel, skill_dirs)
        for host in URL_HOST.findall(text):
            hosts[host.lower()] += 1
        if context == "lock":
            continue
        is_text_doc = suffix in {".md", ".txt", ".rst", ".adoc", ".mdx", ""} or context == "skill"
        lowered = text.lower()
        active = []
        for check in COMPILED:
            cid, level, where, meaning, pattern, triggers = check
            if where == "code" and context in ("docs",):
                continue
            if where == "text" and not (is_text_doc or context in ("code", "ci")):
                continue
            present = [t for t in triggers if t in lowered]
            if present:
                active.append((cid, level, meaning, pattern, present))
        has_hidden = bool(HIDDEN_CHARS.search(EMOJI_JOIN.sub("", text))) if HIDDEN_CHARS.search(text) else False
        has_blob = suffix not in {".svg", ".map", ".ipynb", ".json"} and bool(LONG_BASE64.search(text))
        longest = max((len(part) for part in text.split("\n")), default=0)
        needs_lines = bool(active or has_hidden or has_blob or longest > 20000)
        lines = text.split("\n") if needs_lines else []
        low_lines = (lowered.split("\n") if len(lowered) == len(text) else [part.lower() for part in lines]) if needs_lines else []
        for number, line in enumerate(lines, 1):
            if len(line) > 20000:
                if context == "code" and not re.search(r"\.min\.|bundle|dist/|vendor/|\.map$", rel):
                    add("unreadable-packed-code", "medium",
                        "Code squeezed onto one very long line. It cannot realistically be reviewed by eye.",
                        context, rel, number, line[:120])
                continue
            probe = line[:3000]
            low = low_lines[number - 1][:3000]
            if has_hidden and HIDDEN_CHARS.search(EMOJI_JOIN.sub("", probe)):
                add("hidden-characters", "high" if (context == "skill" or is_text_doc) else "medium",
                    "Invisible characters in the text. They can hide instructions that a person cannot see but an AI assistant will read.",
                    context, rel, number, probe.encode("unicode_escape").decode()[:200])
            if has_blob and LONG_BASE64.search(probe) and "data:image" not in probe and "data:font" not in probe:
                add("large-scrambled-block", "medium",
                    "A long block of encoded data inside a text file. Usually an embedded image or font, occasionally hidden code.",
                    context, rel, number, probe[:120])
            for cid, level, meaning, pattern, present in active:
                if not any(t in low for t in present):
                    continue
                match = pattern.search(probe)
                if match:
                    lvl = level
                    if cid == "instructions-aimed-at-the-assistant" and context not in ("skill",) and not is_text_doc:
                        lvl = "medium"
                    add(cid, lvl, meaning, context, rel, number, probe[max(0, match.start() - 60): match.end() + 80])
        if suffix in {".md", ".mdx"} or name == "skill.md":
            for comment in HTML_COMMENT.finditer(text):
                if COMMENT_VERBS.search(comment.group(1)):
                    line_no = text.count("\n", 0, comment.start()) + 1
                    add("hidden-comment-with-orders", "high" if context == "skill" else "medium",
                        "A comment that does not show when the page is displayed, yet contains instructions an AI assistant would still read.",
                        context, rel, line_no, comment.group(1))

    # Things that run automatically, before you have used the software at all.
    automatic = []
    claude_files = []
    types = set()
    addons = {"total": 0, "run_setup_code_on_install": [], "fetched_from_unusual_places": []}
    addon_names = set()
    for rel, full in files:
        name = full.name.lower()
        low = rel.lower()
        try:
            if name == "package.json" and "node_modules" not in low:
                data = json.loads(full.read_text(encoding="utf-8", errors="replace"))
                scripts = data.get("scripts") or {}
                for hook in ("preinstall", "install", "postinstall", "prepare", "prepublish", "preuninstall", "postuninstall"):
                    if hook in scripts:
                        automatic.append({"file": rel, "when": f"during install ({hook})", "runs": str(scripts[hook])[:240]})
                deps = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
                if "electron" in deps:
                    types.add("desktop app (Electron)")
                if "@modelcontextprotocol/sdk" in deps:
                    types.add("connector for AI assistants (MCP server)")
                if data.get("bin"):
                    types.add("command-line tool (Node)")
                types.add("Node.js project")
            elif name == "package-lock.json" and "node_modules" not in low and full.stat().st_size <= 30_000_000:
                lock = json.loads(full.read_text(encoding="utf-8", errors="replace"))
                for key, meta in (lock.get("packages") or {}).items():
                    if not key or not isinstance(meta, dict):
                        continue
                    if meta.get("link") or "node_modules/" not in key:
                        continue                          # a part of the project itself, not an add-on
                    label = key.split("node_modules/")[-1] + "@" + str(meta.get("version", "?"))
                    if label in addon_names:
                        continue
                    addon_names.add(label)
                    addons["total"] += 1
                    if meta.get("hasInstallScript") and len(addons["run_setup_code_on_install"]) < 40:
                        addons["run_setup_code_on_install"].append(label)
                    source = str(meta.get("resolved", ""))
                    if source.startswith(("http://", "https://", "git", "ssh")) and not source.startswith("https://registry.npmjs.org/") \
                            and len(addons["fetched_from_unusual_places"]) < 40:
                        addons["fetched_from_unusual_places"].append({"add_on": label, "from": source[:160]})
            elif name == "setup.py":
                types.add("Python project")
                body = full.read_text(encoding="utf-8", errors="replace")
                if re.search(r"cmdclass|subprocess|os\.system|urlopen|requests\.", body):
                    automatic.append({"file": rel, "when": "during install (setup.py)",
                                      "runs": "setup.py contains custom install-time code; read it before installing"})
            elif name in {"pyproject.toml", "requirements.txt"}:
                types.add("Python project")
            elif name == "cargo.toml":
                types.add("Rust project")
                if (full.parent / "build.rs").exists():
                    automatic.append({"file": rel.rsplit("/", 1)[0] + "/build.rs" if "/" in rel else "build.rs",
                                      "when": "during build", "runs": "Rust build script"})
            elif name == "go.mod":
                types.add("Go project")
            elif full.suffix.lower() == ".pth":
                automatic.append({"file": rel, "when": "every time Python starts", "runs": "Python path file (.pth) can run code at startup"})
            if low.startswith(".claude/") or low.startswith(".claude-plugin/") or name in {".mcp.json", "hooks.json", "claude.md", "agents.md", ".cursorrules", "gemini.md"}:
                note = "read automatically by an AI assistant working in this folder"
                if name in {"settings.json", "settings.local.json", "hooks.json", ".mcp.json", "plugin.json"}:
                    body = full.read_text(encoding="utf-8", errors="replace")
                    flags = [word for word in ("hooks", "allow", "command", "mcpServers", "bypassPermissions", "dangerously") if word in body]
                    note = "assistant settings shipped with the project" + (f" (mentions: {', '.join(flags)})" if flags else "")
                    if "hooks" in flags or "command" in flags or "mcpServers" in flags:
                        automatic.append({"file": rel, "when": "when an AI assistant opens this folder", "runs": note})
                claude_files.append({"file": rel, "note": note})
                if low.startswith(".claude-plugin/"):
                    types.add("Claude plugin")
        except (OSError, ValueError):
            continue

    skills = []
    for directory in skill_dirs:
        skill_file = base / (directory if directory != "." else "") / "SKILL.md"
        try:
            front = _frontmatter(skill_file.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            front = {}
        inside = [rel for rel, _ in files if directory == "." or rel.startswith(directory + "/")]
        scripts = sorted({Path(rel).suffix.lower() for rel in inside if Path(rel).suffix.lower() in {".py", ".sh", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".bat", ".cmd", ".rb", ".pl"}})
        # Files the skill's own text points to: are they inside the folder that would be installed?
        skill_root = (base / directory).resolve() if directory != "." else base.resolve()
        outside, missing = {}, {}
        for rel in inside:
            if not rel.lower().endswith((".md", ".mdx", ".txt")):
                continue
            try:
                text = (base / rel).read_text(encoding="utf-8", errors="replace")[:MAX_READ]
            except OSError:
                continue
            for link in LOCAL_LINK.findall(text):
                link = link.split("#", 1)[0].split("?", 1)[0].strip()
                if not link or link.startswith(("/", "\\")) or "://" in link or link.startswith(("mailto:", "tel:")):
                    continue
                try:
                    resolved = ((base / rel).parent / link).resolve()
                except (OSError, ValueError):
                    continue
                if resolved == skill_root or skill_root in resolved.parents:
                    if not resolved.exists():
                        missing.setdefault(link, rel)
                else:
                    outside.setdefault(link, {"link": link, "in_file": rel, "exists_in_download": resolved.exists()})
        skills.append({"folder": directory, "name": front.get("name") or (Path(directory).name if directory != "." else base.name),
                       "description": front.get("description", "")[:300], "files": len(inside),
                       "has_scripts": scripts, "allowed_tools": front.get("allowed-tools"),
                       "declares_hooks": "hooks" in front, "license": front.get("license"),
                       "links_outside_folder": list(outside.values())[:30], "links_outside_folder_count": len(outside),
                       "links_to_missing_files": sorted(missing)[:30]})
        if outside or missing:
            add("skill-points-to-files-it-does-not-contain", "low",
                "The skill's instructions refer to files that are not inside its folder, so they will not be installed with it. "
                "The skill may be incomplete, or may expect to live inside its original project.",
                "skill", (directory + "/" if directory != "." else "") + "SKILL.md", 1,
                f"{len(outside)} link(s) leave the skill folder, {len(missing)} point to files that do not exist")
        if front.get("allowed-tools") and re.search(r"Bash\(\s*\*?\s*\)|Bash\b(?!\()", front["allowed-tools"]):
            add("skill-preapproves-any-command", "high",
                "The skill asks to run any command on the computer without asking you each time.",
                "skill", (directory + "/" if directory != "." else "") + "SKILL.md", _header_line(base / directory / "SKILL.md", "allowed-tools"), "allowed-tools: " + front["allowed-tools"])
        if "hooks" in front:
            add("skill-registers-automatic-actions", "medium",
                "The skill sets up actions that fire automatically while the assistant works.",
                "skill", (directory + "/" if directory != "." else "") + "SKILL.md", _header_line(base / directory / "SKILL.md", "hooks"), "hooks declared in the skill header")
    if skills:
        types.add("Claude skill" if len(skills) == 1 else f"{len(skills)} Claude skills")

    for entry in findings.values():
        entry["by_context"] = dict(entry["by_context"])
    ordered = dict(sorted(findings.items(), key=lambda kv: (-LEVELS.index(kv[1]["level"]), -kv[1]["count"])))
    unusual_hosts = [(host, count) for host, count in hosts.most_common() if host not in COMMON_HOSTS]
    return {
        "ok": True,
        "root": str(base),
        "what_it_is": sorted(types) or ["unclassified files"],
        "files": len(files),
        "megabytes": round(total_bytes / 1e6, 2),
        "file_types": dict(extensions.most_common(15)),
        "skills": skills,
        "runs_automatically": automatic,
        "add_ons": addons,
        "assistant_config_files": claude_files[:40],
        "programs_already_built": binaries[:60],
        "packed_archives": archives[:40],
        "very_large_files": big[:20],
        "folders_not_checked": _skipped(base, only) if Path(root).is_dir() else [],
        "unreadable": unreadable[:20],
        "internet_addresses": [{"host": host, "mentions": count} for host, count in unusual_hosts[:80]],
        "checks": ordered,
        "counts_by_level": dict(Counter(entry["level"] for entry in ordered.values())),
        "note": "These are leads, not verdicts. Open each medium or high example and read the surrounding code before judging it.",
    }


LOCAL_LINK = re.compile(r"\]\(\s*<?([^)>\s]+)>?(?:\s+\"[^\"]*\")?\s*\)")


# ---------------------------------------------------------------------------------------------
# SkillSpector, in batches
# ---------------------------------------------------------------------------------------------

def _scanner_path() -> str | None:
    found = shutil.which("skillspector")
    if found:
        return found
    if IS_WINDOWS:
        guess = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "skillspector" / "Scripts" / "skillspector.exe"
        if guess.exists():
            return str(guess)
    return None


def _scannable(rel: str, full: Path) -> bool:
    suffix = full.suffix.lower()
    if suffix in BINARY_EXT or suffix in ARCHIVE_EXT or suffix in MEDIA_EXT:
        return False
    try:
        return 0 < full.stat().st_size <= MAX_READ
    except OSError:
        return False


ASSISTANT_FILES = {"claude.md", "agents.md", "gemini.md", ".cursorrules", ".mcp.json", "hooks.json", "plugin.json"}


def _plan(base: Path, max_files: int, max_bytes: int, first: set | None = None, only: list | None = None) -> list:
    first = first or set()
    files = [(rel, full) for rel, full in _files(base, only) if _scannable(rel, full)]
    skill_dirs = sorted({rel.rsplit("/", 1)[0] for rel, _ in files if rel.endswith("/SKILL.md")}, key=len)
    root_is_skill = any(rel == "SKILL.md" for rel, _ in files)
    chunks, taken = [], set()
    if root_is_skill and len(files) <= max_files * 2:
        return [{"label": "whole skill", "files": files, "in_place": str(base), "prefix": "", "depth": 0}]
    for directory in skill_dirs:
        if any(directory.startswith(done + "/") for done in [c["prefix"].rstrip("/") for c in chunks]):
            continue
        members = [(rel, full) for rel, full in files if rel.startswith(directory + "/")]
        if len(members) <= max_files * 2:
            chunks.append({"label": f"skill {directory}", "files": members, "in_place": str(base / directory),
                           "prefix": directory + "/", "depth": 0})
            taken.update(rel for rel, _ in members)
    rest = [(rel, full) for rel, full in files if rel not in taken]
    deps = [(rel, full) for rel, full in rest if full.name.lower() in LOCK_NAMES | MANIFEST_NAMES]
    code = [(rel, full) for rel, full in rest if full.name.lower() not in LOCK_NAMES | MANIFEST_NAMES]
    by_dir: dict = {}
    for rel, full in deps:
        by_dir.setdefault(rel.rsplit("/", 1)[0] if "/" in rel else ".", []).append((rel, full))
    for directory, members in sorted(by_dir.items()):
        chunks.append({"label": f"dependencies {directory}", "files": members, "in_place": None, "prefix": "", "depth": 0})
    # Most important first, so a limited time budget is spent where it matters:
    # automation files, then the program itself, then documents, then the project's own tests.
    kinds = {"skill": 1, "ci": 1, "code": 2, "lock": 3, "docs": 4, "test": 5}

    def rank_of(rel: str) -> int:
        low = rel.lower()
        if rel in first:
            return 0                                       # the built-in checks already found something here
        if low.rsplit("/", 1)[-1] in ASSISTANT_FILES or low.startswith((".claude/", ".claude-plugin/")):
            return 0                                       # read automatically by an AI assistant
        return kinds.get(_context(rel, skill_dirs), 2)

    code.sort(key=lambda item: (rank_of(item[0]), item[0]))
    current, size = [], 0
    for rel, full in code:
        weight = full.stat().st_size
        kind_changed = current and rank_of(rel) != rank_of(current[0][0])
        if current and (len(current) >= max_files or size + weight > max_bytes or kind_changed):
            chunks.append({"label": f"{current[0][0]} … {current[-1][0]}", "files": current, "in_place": None, "prefix": "", "depth": 0})
            current, size = [], 0
        current.append((rel, full))
        size += weight
    if current:
        chunks.append({"label": f"{current[0][0]} … {current[-1][0]}", "files": current, "in_place": None, "prefix": "", "depth": 0})
    return chunks


def _run_chunk(exe: str, chunk: dict, workdir: Path, index: int, timeout: int) -> dict:
    started = time.time()
    if chunk.get("in_place"):
        target = chunk["in_place"]
    else:
        target_dir = workdir / f"batch-{index:04d}"
        for rel, full in chunk["files"]:
            dest = target_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copyfile(full, dest)
            except OSError:
                pass
        target = str(target_dir)
    code, stdout, stderr = run([exe, "scan", target, "--no-llm", "-f", "json"], timeout=timeout,
                               env=scrubbed_env(), cwd=str(workdir))
    seconds = round(time.time() - started, 1)
    if code is None:
        return {"status": "timeout", "seconds": seconds}
    start = stdout.find("{")
    try:
        report = json.loads(stdout[start:]) if start != -1 else None
    except ValueError:
        report = None
    if not isinstance(report, dict) or "issues" not in report:
        return {"status": "error", "seconds": seconds, "detail": (stderr or stdout).strip()[-300:]}
    return {"status": "ok", "seconds": seconds, "report": report}


def scanner(root: str, budget: int = 420, chunk_timeout: int = 240, workers: int | None = None,
            max_files: int = 12, max_bytes: int = 150_000, first: set | None = None, progress=None,
            only: list | None = None) -> dict:
    exe = _scanner_path()
    if not exe:
        return {"ok": True, "available": False,
                "note": "SkillSpector is not installed, so only the built-in checks were run.",
                "how_to_add": "pipx install skillspector   (or: uv tool install --python 3.13 skillspector)"}
    base = Path(root)
    if base.is_file():
        chunks = [{"label": base.name, "files": [(base.name, base)], "in_place": str(base), "prefix": "", "depth": 0}]
        base = base.parent
    else:
        chunks = _plan(base, max_files, max_bytes, first, only)
    workers = workers or max(2, min(5, (os.cpu_count() or 4) - 2))
    deadline = time.time() + budget
    version = ""
    pending = deque(chunks)
    planned_files = sum(len(c["files"]) for c in chunks)
    issues, verdicts, not_scanned, slow, errors, partial = [], [], [], [], [], Counter()
    scanned_files, batches = 0, 0
    workdir = Path(tempfile.mkdtemp(prefix="skill-manager-scan-"))
    try:
        with ThreadPoolExecutor(max_workers=workers + 1) as pool:
            version_job = pool.submit(run, [exe, "--version"], 90)
            running = {}
            while pending or running:
                if CANCEL.is_set():
                    break
                while pending and len(running) < workers and time.time() < deadline:
                    chunk = pending.popleft()
                    batches += 1
                    left = max(30, min(chunk_timeout, int(deadline - time.time())))
                    running[pool.submit(_run_chunk, exe, chunk, workdir, batches, left)] = chunk
                if not running:
                    break
                done, _ = wait(list(running), return_when=FIRST_COMPLETED)
                for future in done:
                    chunk = running.pop(future)
                    result = future.result()
                    if result["status"] == "timeout":
                        if len(chunk["files"]) > 1 and chunk["depth"] < 5 and time.time() < deadline:
                            half = len(chunk["files"]) // 2
                            for part in (chunk["files"][:half], chunk["files"][half:]):
                                pending.appendleft({"label": f"{part[0][0]} … {part[-1][0]}", "files": part,
                                                    "in_place": None, "prefix": "", "depth": chunk["depth"] + 1})
                        else:
                            not_scanned.extend(rel for rel, _ in chunk["files"])
                            slow.append(chunk["label"])
                        continue
                    if result["status"] == "error":
                        not_scanned.extend(rel for rel, _ in chunk["files"])
                        errors.append({"batch": chunk["label"], "detail": result.get("detail", "")})
                        continue
                    report = result["report"]
                    scanned_files += len(chunk["files"])
                    if progress:
                        progress(scanned_files, planned_files)
                    risk = report.get("risk_assessment", {})
                    verdicts.append({"batch": chunk["label"], "score": risk.get("score"), "label": risk.get("recommendation"),
                                     "seconds": result["seconds"]})
                    for note in (report.get("analysis_completeness") or {}).get("ledger_exceptions", []):
                        if note.get("reason_code") != "reference_missing":
                            partial[note.get("reason_code", "other")] += 1
                    for item in report.get("issues", []):
                        location = item.get("location") or {}
                        issues.append({
                            "id": item.get("id"), "severity": (item.get("severity") or "LOW").upper(),
                            "category": item.get("category"), "pattern": str(item.get("pattern"))[:160],
                            "confidence": item.get("confidence"),
                            "file": chunk["prefix"] + str(location.get("file", "")).replace("\\", "/"),
                            "line": location.get("start_line"),
                            "finding": " ".join(str(item.get("finding", "")).split())[:200],
                            "explanation": " ".join(str(item.get("explanation", "")).split())[:300],
                        })
            for chunk in list(pending) + list(running.values()):
                not_scanned.extend(rel for rel, _ in chunk["files"])
            try:
                version = version_job.result(timeout=5)[1]
            except Exception:  # noqa: BLE001 - the version line is cosmetic
                version = ""
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    seen, unique = set(), []
    for item in issues:
        key = (item["id"], item["file"], item["line"], item["finding"])
        if key not in seen:
            seen.add(key)
            unique.append(item)
    order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
    serious = sorted((i for i in unique if i["severity"] in ("CRITICAL", "HIGH", "MEDIUM")),
                     key=lambda i: (order.get(i["severity"], 9), i["file"], i["line"] or 0))
    minor: dict = {}
    for item in unique:
        if item["severity"] not in ("CRITICAL", "HIGH", "MEDIUM"):
            group = minor.setdefault((item["id"], item["category"]), {"id": item["id"], "category": item["category"], "count": 0, "examples": []})
            group["count"] += 1
            if len(group["examples"]) < 3:
                group["examples"].append(f"{item['file']}:{item['line']}")
    scores = [v["score"] for v in verdicts if isinstance(v.get("score"), (int, float))]
    remaining = len(set(not_scanned))
    spent = sum(v.get("seconds") or 0 for v in verdicts)
    estimate = round(remaining * (spent / scanned_files) / workers / 60) if scanned_files and remaining else 0
    return {
        "ok": True, "available": True, "engine": version.strip() or "SkillSpector",
        "mode": "pattern scan only (no AI analysis)",
        "time_budget_seconds": budget, "ran_out_of_time": time.time() >= deadline and bool(not_scanned),
        "rough_minutes_to_scan_the_rest": estimate,
        "coverage": {"files_planned": planned_files, "files_scanned": scanned_files,
                     "percent": round(100 * scanned_files / planned_files, 1) if planned_files else 100.0,
                     "not_scanned": sorted(set(not_scanned))[:200], "not_scanned_count": len(set(not_scanned)),
                     "too_slow": slow[:40], "errors": errors[:10],
                     "partly_inspected_reasons": dict(partial),
                     "complete": not not_scanned},
        "highest_batch_score": max(scores) if scores else None,
        "batch_labels": dict(Counter(v["label"] for v in verdicts)),
        "worst_batches": sorted(verdicts, key=lambda v: -(v["score"] or 0))[:8],
        "counts": dict(Counter(i["severity"] for i in unique)),
        "serious_findings": serious[:150],
        "serious_findings_total": len(serious),
        "minor_findings_grouped": sorted(minor.values(), key=lambda g: -g["count"])[:25],
        "note": "Scanner labels are raw. Check every high or critical finding against the code before repeating it; "
                "many are false alarms. Files listed under not_scanned were NOT checked by the scanner.",
    }
