"""Local web dashboard. Runs only on this computer: python -m outreach.dashboard

Add --shortcut once on Windows to put an "Outreach" icon on the Desktop.

Sending still needs a person: you tick the drafts and confirm in the browser.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from outreach import app, applications, openings, sheet
from outreach.engine import Engine
from outreach.gmail import Gmail, address_of
from outreach.store import STOPPED, Store

PORT = 8765
TOKEN = secrets.token_urlsafe(24)
PAGE = Path(__file__).with_name("dashboard.html")
ICON = Path(__file__).with_name("outreach.ico")
IDLE_SECONDS = 600  # shut down this long after the window is closed
SEEN = [time.monotonic()]
STARTED = time.monotonic()
SHOWN = [0]  # how often the shortcut was used while this was already running

# Windows cannot replace a file while it is being read, so never do both at once.
_FILE = threading.RLock()
_save, _load = Store.save, Store.__init__


def _locked_save(self: Store) -> None:
    with _FILE:
        _save(self)


def _locked_load(self: Store, path: Path) -> None:
    with _FILE:
        _load(self, path)


Store.save, Store.__init__ = _locked_save, _locked_load

_guard = threading.Lock()
JOB: dict[str, Any] = {"id": 0, "running": False, "text": "", "error": "", "result": None}


def connect() -> Gmail:
    """Sign in to Gmail, asking again if the saved sign-in has expired."""
    try:
        gmail = Gmail(app.home())
    except Exception as exc:
        if type(exc).__name__ != "RefreshError":
            raise
        (app.home() / "token.json").unlink(missing_ok=True)
        gmail = Gmail(app.home())
    (app.home() / "account.txt").write_text(gmail.address, encoding="utf-8")
    return gmail


def start(text: str, work: Any) -> bool:
    """Run one job at a time in the background."""
    with _guard:
        if JOB["running"]:
            return False
        JOB.update(id=JOB["id"] + 1, running=True, text=text, done=0, total=0)
        JOB.update(error="", result=None)

    def run() -> None:
        try:
            JOB["result"] = work()
        except Exception as exc:  # noqa: BLE001 - shown in the page
            JOB["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            JOB["running"] = False

    threading.Thread(target=run, daemon=True).start()
    return True


def snapshot(engine: Engine) -> dict[str, Any]:
    """Everything the page shows."""
    today = date.today()
    info = engine.status(today)
    people, upcoming, listed = [], {}, saved_sheet()
    for c in engine.store.contacts.values():
        extra = listed.get(c.email, {})
        config = engine.tracks.get(c.track, {})
        last = c.last_sent
        if not last and c.follow_up_on:
            days = config.get("followup_days", 7)
            last = (date.fromisoformat(c.follow_up_on) - timedelta(days=days)).isoformat()
        limit = config.get("max_followups", 1)
        due = ""
        if c.status == "sent" and c.thread_id and c.followups_sent < limit and c.follow_up_on:
            due = max(c.follow_up_on, config.get("start_date", ""))
            if due > today.isoformat():
                key = (due, c.track)
                upcoming[key] = upcoming.get(key, 0) + 1
        people.append(
            {
                "email": c.email,
                "name": extra.get("name") or c.name,
                "company": extra.get("company") or c.company,
                "about": c.notes,
                "notes": extra.get("notes", ""),
                "next": extra.get("next", ""),
                "segment": c.segment,
                "track": c.track,
                "status": c.status,
                "subject": c.subject,
                "thread": c.thread_id,
                "last": last,
                "answer": c.answer_since if c.status == "replied" else "",
                "due": due,
                "stopped": c.status in STOPPED,
            }
        )
    account = app.home() / "account.txt"
    return {
        "today": today.isoformat(),
        "tracks": info["tracks"],
        "people": people,
        "upcoming": [{"date": d, "track": t, "count": n} for (d, t), n in sorted(upcoming.items())],
        "account": account.read_text(encoding="utf-8").strip() if account.exists() else "",
    }


READER: list[Gmail] = []
READ_LOCK = threading.Lock()


def history(email: str) -> dict[str, Any]:
    """The email trail with one contact, read from Gmail when asked."""
    if email not in app.engine().store.contacts:
        raise ValueError("Unknown contact")
    with READ_LOCK:
        if not READER:
            READER.append(connect())
        return {"messages": READER[0].history(email)}


def import_labels(engine: Engine, gmail: Gmail) -> int:
    """Pick up newly labelled emails, using the commands in import-commands.txt."""
    commands, added = app.home() / "import-commands.txt", 0
    if not commands.exists():
        return 0
    for line in commands.read_text(encoding="utf-8-sig").splitlines():
        words = shlex.split(line)
        if "import" not in words:
            continue
        words = words[words.index("import") + 1 :]
        segment = words[words.index("--segment") + 1] if "--segment" in words else ""
        JOB["text"] = f"Looking for new emails in {words[1]}"
        added += engine.import_label(gmail, words[0], words[1], segment)
    return added


def saved_sheet() -> dict[str, dict[str, str]]:
    """The sheet as it was at the last check."""
    path = app.home() / "sheet-cache.json"
    with _FILE:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def check_sheet(engine: Engine, gmail: Gmail) -> dict[str, Any]:
    """Read the sheet, if one is set up. A sheet problem never blocks the Gmail work."""
    if not (app.home() / sheet.CONFIG).exists():
        return {}
    JOB["text"] = "Reading your sheet"
    try:
        people = sheet.fetch(app.home(), gmail.creds)
    except Exception as exc:  # noqa: BLE001 - shown in the page
        return {"sheet_error": str(getattr(exc, "reason", "") or exc)}
    with _FILE:
        (app.home() / "sheet-cache.json").write_text(json.dumps(people), encoding="utf-8")
    return {
        "sheet_stopped": sheet.stop_contacts(engine.store, people),
        "sheet_only": [e for e in people if e not in engine.store.contacts],
    }


def saved_rows() -> list[dict[str, str]]:
    """Your applications tab as it was at the last check."""
    path = app.home() / "applications-sheet.json"
    with _FILE:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def check_applications(engine: Engine, gmail: Gmail) -> dict[str, Any]:
    """Read new emails about job applications. A problem here never blocks the outreach work."""
    path, today, out = app.home() / "applications.json", date.today(), {}
    try:
        if (app.home() / sheet.CONFIG).exists():
            JOB["text"] = "Reading your applications tab"
            try:
                rows = sheet.fetch_applications(app.home(), gmail.creds)
                with _FILE:
                    saved = app.home() / "applications-sheet.json"
                    saved.write_text(json.dumps(rows), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001 - emails can still be read
                out["apps_sheet_error"] = str(getattr(exc, "reason", "") or exc)
        JOB["text"] = "Reading application emails"
        threads = {c.thread_id for c in engine.store.contacts.values() if c.thread_id}

        def yours(message: dict[str, Any]) -> bool:
            # Mail with people you reached out to belongs to the outreach tabs.
            known = address_of(message["from"]) in engine.store.contacts
            return known or message["thread"] in threads

        with _FILE:
            data = applications.load(path)
        try:
            out["apps_new"] = applications.collect(
                gmail,
                data,
                [r["company"] for r in saved_rows()],
                yours,
                today,
                progress=lambda done, total: JOB.update(done=done, total=total),
                ask=applications.claude_sorter(),
            )
        finally:  # what was read before a dropped connection is still worth keeping
            with _FILE:
                applications.save(path, data)
    except Exception as exc:  # noqa: BLE001 - shown in the page
        out["apps_error"] = str(getattr(exc, "reason", "") or exc)
    finally:
        JOB.update(done=0, total=0)
    return out


def list_applications() -> dict[str, Any]:
    """Every application found so far, compared with the sheet."""
    with _FILE:
        data = applications.load(app.home() / "applications.json")
    unsure = [e["subject"] for e in data["events"].values() if e["kind"] == "unsure"]
    found = applications.build(data["events"], saved_rows(), date.today())
    return {"applications": found, "unsure": unsure}


def check_openings() -> dict[str, Any]:
    """Look for newly posted internships. A problem here never blocks anything else."""
    path = app.home() / "openings.json"
    JOB["text"] = "Looking for new internships"
    try:
        with _FILE:
            data = openings.load(path)
        openings.update(data, date.today())
        with _FILE:
            data["hidden"] = openings.load(path)["hidden"]
            applications.save(path, data)
    except Exception as exc:  # noqa: BLE001 - shown in the page
        return {"jobs_error": str(getattr(exc, "reason", "") or exc)}
    return {}


def list_openings() -> dict[str, Any]:
    """New internships that are not in your sheet or your application emails."""
    with _FILE:
        data = openings.load(app.home() / "openings.json")
    applied = list_applications()["applications"]
    found = openings.pick(data["jobs"], saved_rows(), applied, set(data["hidden"]))
    return {"openings": found, "areas": openings.AREAS}


def hide_opening(key: str) -> None:
    path = app.home() / "openings.json"
    with _FILE:
        data = openings.load(path)
        data["hidden"].append(key)
        applications.save(path, data)


def correct_application(key: str, change: str) -> None:
    path = app.home() / "applications.json"
    with _FILE:
        data = applications.load(path)
        applications.correct(data, key, change)
        applications.save(path, data)


def do_refresh() -> dict[str, Any]:
    state = app.home() / "state.json"
    if state.exists():  # keep the previous copy, since a refresh rewrites it
        shutil.copyfile(state, app.home() / "state.backup.json")
    engine, gmail = app.engine(), connect()
    added = import_labels(engine, gmail)
    JOB["text"] = "Checking for replies"
    changed = engine.sync(gmail)
    extra = {**check_sheet(engine, gmail), **check_applications(engine, gmail)}
    extra |= check_openings()
    return {"kind": "refresh", "added": added, **changed, **extra}


def do_preview(track: str) -> dict[str, Any]:
    engine = app.engine()
    JOB["text"] = "Checking for replies first"
    gmail = connect()
    engine.sync(gmail)
    extra = check_sheet(engine, gmail)
    JOB["text"] = "Writing drafts"
    result = engine.preview(track, follow_up=True, writer=None)
    return {"kind": "preview", "track": track, **result, **extra}


def do_send(batch_id: str, emails: list[str]) -> dict[str, Any]:
    engine = app.engine()
    batch = engine.batch(batch_id)
    batch["drafts"] = [d for d in batch["drafts"] if d["email"] in set(emails)]
    total = len(batch["drafts"])
    if not total:
        raise ValueError("Nothing selected")
    engine.approve(batch_id)
    gmail, before = connect(), len(engine.store.log)
    real = gmail.send

    def counted(*args: Any, **kwargs: Any) -> Any:
        done = len(engine.store.log) - before
        JOB.update(text="Sending", done=done + 1, total=total)
        return real(*args, **kwargs)

    gmail.send = counted
    extra = check_sheet(engine, gmail)
    JOB["text"] = "Checking for replies before sending"
    return {"kind": "send", **engine.send(batch_id, gmail), **extra}


class Handler(BaseHTTPRequestHandler):
    """Serves the page and a small private API."""

    def log_message(self, *args: Any) -> None:
        pass

    def _local(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _reply(self, code: int, body: Any, kind: str = "application/json") -> None:
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self) -> bool:
        SEEN[0] = time.monotonic()
        return self._local() and secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/" and self._local():
            page = PAGE.read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
            self._reply(200, page, "text/html")
        elif self.path == "/api/state" and self._allowed():
            try:
                self._reply(200, {**snapshot(app.engine()), "job": JOB, "shown": SHOWN[0]})
            except Exception as exc:  # noqa: BLE001
                self._reply(500, {"error": str(exc)})
        elif self.path in ("/api/applications", "/api/openings") and self._allowed():
            try:
                jobs = self.path == "/api/openings"
                self._reply(200, list_openings() if jobs else list_applications())
            except Exception as exc:  # noqa: BLE001
                self._reply(500, {"error": str(exc)})
        else:
            self._reply(404, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._allowed():
            self._reply(403, {"error": "Refused. Reload the page."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(size) or b"{}")
            if self.path == "/api/contact":
                self._reply(200, history(str(data["email"])))
                return
            if self.path == "/api/show":
                SHOWN[0] += 1
                self._reply(200, {"starting": time.monotonic() - STARTED < 10})
                return
            if self.path == "/api/hide":
                hide_opening(str(data["id"]))
                self._reply(200, {"ok": True})
                return
            if self.path == "/api/refresh":
                ok = start("Connecting to Gmail", do_refresh)
            elif self.path == "/api/preview":
                ok = start("Starting", lambda: do_preview(data["track"]))
            elif self.path == "/api/send":
                ok = start("Starting", lambda: do_send(data["batch_id"], data["emails"]))
            elif self.path == "/api/application":
                with _guard:
                    ok = not JOB["running"]  # a refresh rewrites the same file
                    if ok:
                        correct_application(str(data["id"]), str(data["change"]))
            elif self.path == "/api/close":
                with _guard:
                    ok = not JOB["running"]
                    if ok:
                        app.engine().set_status(data["email"], "closed")
            else:
                self._reply(404, {"error": "Not found"})
                return
            self._reply(200 if ok else 409, {"ok": ok} if ok else {"error": "Still working"})
        except Exception as exc:  # noqa: BLE001
            self._reply(400, {"error": str(exc)})


def open_window(url: str) -> None:
    """Open as its own app window in Chrome or Edge, else in a browser tab."""
    roots = [os.getenv(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    paths = [
        Path(root) / tail
        for tail in (
            "Google/Chrome/Application/chrome.exe",
            "Microsoft/Edge/Application/msedge.exe",
        )
        for root in roots
        if root
    ]
    browser = next((str(p) for p in paths if p.exists()), shutil.which("google-chrome"))
    if browser:
        subprocess.Popen([browser, f"--app={url}", "--start-maximized"])
    else:
        webbrowser.open(url)


def focus_window() -> bool:
    """On Windows, bring the open dashboard window to the front. False if there is none."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    for name in ("IsWindowVisible", "IsIconic", "SetForegroundWindow"):
        getattr(user32, name).argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    for name in ("GetWindowTextW", "GetClassNameW"):
        getattr(user32, name).argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    found = []

    def look(window: int, _: int) -> bool:
        title, kind = ctypes.create_unicode_buffer(200), ctypes.create_unicode_buffer(200)
        user32.GetWindowTextW(window, title, 200)
        user32.GetClassNameW(window, kind, 200)
        # Chrome and Edge app windows are titled with the page title alone.
        if title.value == "Outreach" and kind.value.startswith("Chrome_WidgetWin"):
            if user32.IsWindowVisible(window):
                found.append(window)
        return True

    user32.EnumWindows(callback(look), 0)
    if not found:
        return False
    if user32.IsIconic(found[0]):
        user32.ShowWindow(found[0], 9)  # restore from the taskbar
    user32.SetForegroundWindow(found[0])
    return True


def show_running(url: str) -> None:
    """The dashboard is already running: go back to its window and refresh it."""
    starting = False
    try:
        # Never through a proxy: this only ever talks to this computer.
        web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        page = web.open(url, timeout=5).read().decode()
        token = re.search(r'TOKEN="([^"]+)"', page)
        headers = {"X-Token": token[1] if token else ""}
        ask = urllib.request.Request(f"{url}api/show", data=b"{}", headers=headers)
        starting = json.load(web.open(ask, timeout=5))["starting"]
    except (OSError, ValueError, KeyError):
        pass  # an older copy is still running: a window is still worth opening
    # After a double click the first window may still be on its way.
    give_up = time.monotonic() + (8 if starting else 0)
    while not focus_window():
        if time.monotonic() >= give_up or os.name != "nt":
            open_window(url)
            return
        time.sleep(0.5)


def make_shortcut() -> None:
    """Put an Outreach icon on the Windows Desktop that starts without a console."""
    python = Path(sys.executable).with_name("pythonw.exe")
    script = (
        "$d=[Environment]::GetFolderPath('Desktop');"
        '$s=(New-Object -ComObject WScript.Shell).CreateShortcut("$d\\Outreach.lnk");'
        "$s.TargetPath=$env:OR_PY;$s.Arguments=$env:OR_ARGS;"
        "$s.IconLocation=$env:OR_ICON;$s.Save()"
    )
    env = {
        **os.environ,
        "OR_PY": str(python),
        "OR_ARGS": f'-m outreach.dashboard --home "{app.home().resolve()}"',
        "OR_ICON": str(ICON),
    }
    subprocess.run(["powershell", "-NoProfile", "-Command", script], env=env, check=True)
    print("Done. There is now an Outreach icon on your Desktop.")


def stop_when_idle(server: ThreadingHTTPServer) -> None:
    while JOB["running"] or time.monotonic() - SEEN[0] < IDLE_SECONDS:
        time.sleep(15)
    server.shutdown()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="outreach.dashboard")
    parser.add_argument("--home", help="Private folder with state.json and tracks.json")
    parser.add_argument("--shortcut", action="store_true", help="Add a Desktop icon")
    args = parser.parse_args(argv)
    if args.home:
        os.environ["OUTREACH_HOME"] = args.home
    if args.shortcut:
        make_shortcut()
        return
    if sys.stdout is None:  # started from the icon, with no console
        log = open(app.home() / "dashboard.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stderr = log
    url = f"http://127.0.0.1:{PORT}/"

    class Server(ThreadingHTTPServer):
        # On Windows, reuse would let a second copy take the same port.
        allow_reuse_address = os.name != "nt"

    try:
        server = Server(("127.0.0.1", PORT), Handler)
    except OSError:
        show_running(url)
        return
    threading.Thread(target=stop_when_idle, args=(server,), daemon=True).start()
    threading.Timer(0.5, open_window, [url]).start()
    print(f"Dashboard running at {url}")
    server.serve_forever()


if __name__ == "__main__":
    main()
