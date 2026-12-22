"""The installer-style window.

A small web page served only to this computer (127.0.0.1), opened as a window of its own where the
browser allows it. A helper program running beside it keeps the page alive between steps. All text is
drawn as plain text, never as web code, so wording that came from a downloaded project cannot do
anything in the page.

Two sides use this file:
  serve()   the page's own process. Holds the current screen and the button that was pressed.
  Window    what flow.py uses: show a screen, change it, wait for a button.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True

from _common import IS_WINDOWS, data_home, ensure, read_json, run, write_json  # noqa: E402

PAGE = Path(__file__).resolve().parent.parent / "assets" / "wizard.html"
ENDINGS = ("stop", "abort", "close")          # never lost, even when the screen changes as they are pressed
CHROMIUM = ("chrome", "msedge", "brave", "vivaldi", "chromium", "microsoft-edge")


def _info_file() -> Path:
    return ensure(data_home() / "ui") / "server.json"


# --------------------------------------------------------------------------- the page's own process

class Board:
    """The current screen, and the button pressed on it."""

    def __init__(self):
        self.change = threading.Condition()
        self.screen = {"seq": 1, "key": 1, "title": "Starting", "status": "working", "blocks": []}
        self.choice = None
        self.page_seen = 0.0
        self.page_left = 0.0
        self.driver_seen = 0.0
        self.drivers = 0
        self.nudges = 0

    def offers(self, button: str) -> bool:
        return button == "close" or any(b.get("id") == button for b in self.screen.get("buttons") or [])

    def unconfirmed(self, button: str, row: str | None, sure: bool) -> bool:
        """True when this button asks "are you sure?" first and that question has not been answered."""
        found = [b for b in self.screen.get("buttons") or [] if b.get("id") == button] if row is None else [
            a for block in (self.screen.get("blocks") or []) + (self.screen.get("after") or []) for item in block.get("items") or [] if isinstance(item, dict) and item.get("name") == row
            for a in item.get("actions") or [] if a.get("id") == button]
        return not sure and any(b.get("sure") for b in found)

    def show(self, screen: dict, update: bool = False, key: int | None = None) -> int:
        with self.change:
            old = self.screen
            if update and key != old["key"]:
                return 0                                  # another command has taken over the window
            if update:
                new = {**old, **screen}
            else:
                new = {**{k: old[k] for k in ("heading", "steps", "nav") if k in old}, **screen}
                new["key"] = old["key"] + 1
                pending, self.choice = self.choice, None
            new["seq"] = old["seq"] + 1
            self.screen = new
            if not update and pending and pending["button"] in ENDINGS and self.offers(pending["button"]):
                self.choice = {**pending, "key": new["key"]}
            self.change.notify_all()
            return new["key"]

    def closed(self) -> bool:
        now = time.time()
        if self.page_left and self.page_left >= self.page_seen and now - self.page_left > 5:           # a slow computer needs a moment to report back
            return True
        return bool(self.page_seen) and now - self.page_seen > 90

    def driven(self) -> bool:
        return self.drivers > 0 or time.time() - self.driver_seen < 3


def serve(port: int, token: str) -> None:
    board = Board()
    started = time.time()
    stopping = threading.Event()

    def unattended(button: str) -> None:
        """A button pressed while no command is waiting: Claude is still reading the code."""
        import flow
        flow.idle_button(board.show, board.screen, button)

    class Handler(BaseHTTPRequestHandler):
        server_version = "SkillManager"
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def _allowed(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            given = parse_qs(urlparse(self.path).query).get("t", [""])[0]
            return host in ("127.0.0.1", "localhost") and secrets.compare_digest(given.encode(), token.encode())

        def _send(self, code: int, body, kind: str = "application/json") -> None:
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", kind + "; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy",
                                 "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                 "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'")
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass

        def do_GET(self):
            address = urlparse(self.path)
            query = parse_qs(address.query)
            if not self._allowed():
                return self._send(403, {"error": "not allowed"})
            if address.path == "/":
                board.page_seen, board.page_left = time.time(), 0.0
                return self._send(200, PAGE.read_bytes(), "text/html")
            if address.path == "/free":                    # the command has ended; buttons are handled here from now on
                board.driver_seen = 0.0
                return self._send(200, {"ok": True})
            if address.path == "/state":
                # Held open until something changes, so the page reacts at once and needs no timer.
                have = int(query.get("seq", ["-1"])[0])
                board.page_seen = max(time.time(), board.page_left + 0.001)     # a page that asks again after another one left is still there
                with board.change:
                    nudges = board.nudges
                    board.change.wait_for(lambda: board.screen["seq"] != have or board.nudges != nudges or stopping.is_set(), timeout=20)
                    screen = board.screen
                board.page_seen = time.time()
                return self._send(200, screen)
            if address.path == "/take":
                key, patience = int(query.get("key", ["0"])[0]), float(query.get("wait", ["0"])[0])
                deadline = time.time() + min(patience, 25)
                board.drivers += 1
                try:
                    while True:
                        board.driver_seen = time.time()
                        with board.change:
                            choice = board.choice
                            if choice and choice["key"] == key:
                                board.choice = None
                                return self._send(200, choice)
                            if board.closed():
                                return self._send(200, {"button": "close", "closed": True})
                            if key != board.screen["key"]:
                                return self._send(200, {"button": "replaced"})
                            left = deadline - time.time()
                            if left <= 0:
                                return self._send(200, {})
                            board.change.wait(min(left, 1.0))
                finally:
                    board.drivers -= 1
                    board.driver_seen = time.time()
            if address.path == "/ping":
                return self._send(200, {"ok": True, "loaded": bool(board.page_seen), "closed": board.closed(),
                                        "over": board.screen.get("status") in ("done", "error")})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            route = urlparse(self.path).path
            length = min(int(self.headers.get("Content-Length") or 0), 262_144)
            raw = self.rfile.read(length)
            if not self._allowed():
                return self._send(403, {"error": "not allowed"})
            if route == "/bye":
                # The page may be open twice. Ask every open one to report back; one that still exists does so at once.
                with board.change:
                    board.nudges += 1
                    board.page_left = time.time() + 0.05
                    board.change.notify_all()
                return self._send(200, {"ok": True})
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                return self._send(400, {"error": "bad request"})
            if route == "/choice":
                board.page_seen = time.time()
                button = str(body.get("button", ""))[:60]
                row = str(body["row"])[:200] if body.get("row") else None
                offered = body.get("key") == board.screen["key"] or (button in ENDINGS and board.offers(button))
                if offered and board.unconfirmed(button, row, body.get("sure") is True):
                    return self._send(200, {"ok": False, "error": "not confirmed"})
                if offered and board.driven():
                    options = body.get("options")
                    with board.change:
                        board.choice = {"key": board.screen["key"], "button": button,
                                        "options": options if isinstance(options, dict) else {},
                                        "row": row}
                        board.change.notify_all()
                elif offered:
                    threading.Thread(target=unattended, args=(button,), daemon=True).start()
                return self._send(200, {"ok": offered})
            if route == "/show":
                board.driver_seen = time.time()
                return self._send(200, {"key": board.show(body.get("screen") or {}, bool(body.get("update")),
                                                                  body.get("key"))})
            if route == "/stop":
                stopping.set()
                with board.change:
                    board.change.notify_all()
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True

    def watch():
        while True:
            time.sleep(1)
            if board.choice and not board.driven():        # pressed just as the last command finished
                with board.change:
                    left_over, board.choice = board.choice, None
                unattended(left_over["button"])
            never_opened = not board.page_seen and time.time() - started > 300
            left = board.closed() and not board.driven()
            if left:
                try:
                    unattended("close")
                except BaseException:  # noqa: BLE001 - the page is gone; nothing to show an error on
                    pass
            if stopping.is_set() or never_opened or left or time.time() - started > 4 * 3600:
                known = read_json(_info_file(), {})
                if known.get("port") == port:
                    try:
                        _info_file().unlink()
                    except OSError:
                        pass
                server.shutdown()
                return

    threading.Thread(target=watch, daemon=True).start()
    server.serve_forever()


# --------------------------------------------------------------------------- opening it

def _default_browser() -> str | None:
    """The user's normal browser, if it is one that can open a page as a plain window."""
    if IS_WINDOWS:
        try:
            import winreg
            choice = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, choice) as key:
                program = winreg.QueryValueEx(key, "ProgId")[0]
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, program + r"\shell\open\command") as key:
                line = winreg.QueryValueEx(key, "")[0]
        except OSError:
            return None
        match = re.match(r'"([^"]+\.exe)"|(\S+\.exe)', line, re.I)
        path = (match.group(1) or match.group(2)) if match else None
        return path if path and Path(path).stem.lower() in CHROMIUM and Path(path).exists() else None
    if sys.platform.startswith("linux"):
        code, name, _ = run(["xdg-settings", "get", "default-web-browser"], timeout=5)
        stem = name.strip().removesuffix(".desktop")
        if code == 0 and any(word in stem for word in CHROMIUM):
            return shutil.which(stem) or shutil.which(stem.split("_")[0])
    return None


def _open(url: str) -> bool:
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    browser = _default_browser()
    if browser:
        try:
            subprocess.Popen([browser, f"--app={url}&w=1", "--window-size=1000,740"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
            return True
        except OSError:
            pass
    try:
        return bool(webbrowser.open(url))
    except Exception:  # noqa: BLE001 - no browser is an answer, not a failure
        return False


class Window:
    """Used by the commands. Every method is safe to call when the window has gone."""

    def __init__(self):
        self.info = read_json(_info_file(), None)
        self.key = 0

    def _ask(self, path: str, payload: dict | None = None, timeout: float = 5.0):
        if not self.info:
            return None
        joiner = "&" if "?" in path else "?"
        url = f"http://127.0.0.1:{self.info['port']}{path}{joiner}t={self.info['token']}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError):
            return None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.info['port']}/?t={self.info['token']}" if self.info else ""

    def open(self, launch: bool = True, patience: int = 25) -> bool:
        """Make sure the window is on the user's screen. False means: carry on in the chat."""
        ping = self._ask("/ping")
        if ping and ping.get("over"):                     # an earlier command left its last screen up
            self.show({"status": "leave"})
            self.stop()
            ping = None
        if ping and ping.get("loaded") and not ping.get("closed"):
            return True
        if not ping or ping.get("closed"):
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            token = secrets.token_urlsafe(24)
            kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          close_fds=True, env={**os.environ, "SM_WINDOW_TOKEN": token})
            if IS_WINDOWS:
                kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # detached, no console window
            else:
                kwargs["start_new_session"] = True
            process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "serve", str(port)], **kwargs)
            self.info = {"port": port, "token": token, "pid": process.pid}
            write_json(_info_file(), self.info)
            for _ in range(80):
                if self._ask("/ping", timeout=1):
                    break
                time.sleep(0.1)
            else:
                return False
        if launch and not _open(self.url):
            return False
        deadline = time.time() + patience
        while time.time() < deadline:
            if (self._ask("/ping") or {}).get("loaded"):
                return True
            time.sleep(0.25)
        return False

    def current(self) -> dict | None:
        return self._ask("/state?seq=-1")

    def show(self, screen: dict) -> None:
        self.key = (self._ask("/show", {"screen": screen}) or {}).get("key", 0)

    def update(self, **fields) -> None:
        self._ask("/show", {"screen": fields, "update": True, "key": self.key})

    def take(self, patience: float = 0.5) -> dict | None:
        """The button pressed on the current screen, if any."""
        answer = self._ask(f"/take?key={self.key}&wait={patience}", timeout=patience + 5)
        if answer is None:
            return {"button": "close", "closed": True}
        return answer if answer.get("button") else None

    def ask(self, screen: dict, minutes: float = 30) -> dict:
        """Show a screen and wait for a button. 'close' when the window was closed, 'timeout' when nobody answered."""
        self.show(screen)
        deadline = time.time() + minutes * 60
        while time.time() < deadline:
            answer = self.take(20)
            if answer:
                answer.setdefault("options", {})
                return answer
        return {"button": "timeout", "options": {}}

    def leave(self) -> None:
        """The command ends but its screen stays, for example while the assistant reads."""
        self._ask("/free")

    def stop(self) -> None:
        self._ask("/stop", {})


if __name__ == "__main__" and len(sys.argv) >= 3 and sys.argv[1] == "serve":
    serve(int(sys.argv[2]), os.environ.pop("SM_WINDOW_TOKEN", "") or secrets.token_urlsafe(24))
