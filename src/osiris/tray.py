"""Osiris system tray - native tray icon shipped with the package.

Self-contained (standard library + pystray/Pillow, imported lazily). It starts,
stops and restarts the local dashboard, shows its state, runs the product's own
maintenance actions and hands out the MCP client configuration.

    pythonw tray.py [--background] [--no-start] [--no-open]
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

WIN = sys.platform.startswith("win")
NOWIN = 0x08000000 if WIN else 0
DEVNULL = subprocess.DEVNULL
HERE = Path(__file__).resolve().parent
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def python_exe() -> str:
    """python.exe of the running environment (pythonw.exe has no console)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.is_file():
            return str(cand)
    return str(exe)


def pythonw_exe() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        cand = exe.with_name("pythonw.exe")
        if cand.is_file():
            return str(cand)
    return str(exe)


def script_or_module(script: str, module_args: list[str]) -> tuple[str, list[str]]:
    """Console script next to the interpreter if installed, else `python -m ...`."""
    exe = Path(sys.executable).with_name(script + (".exe" if WIN else ""))
    if exe.is_file():
        return str(exe), []
    return python_exe(), module_args


# ---------------------------------------------------------------------------
# product specification
# ---------------------------------------------------------------------------
KEY = "osiris"
LABEL = "Osiris"
DIST = "mcp-osiris"
PORT = int(os.environ.get("OSIRIS_DASH_PORT", "8770"))
LOCK_PORT = 47322
BASE_URL = f"http://127.0.0.1:{PORT}"
DASH_PATH = "/"
CLI_MODULE = "osiris"
ROOT = HERE.parent.parent  # dev checkout: <repo>/src/osiris/tray.py
ICONS = [HERE / "static" / "logo.ico", ROOT / "src" / "osiris" / "static" / "logo.ico"]


def _home() -> Path:
    env = os.environ.get("OSIRIS_HOME")
    if env:
        return Path(env)
    dev = ROOT / "data" / "home"  # dev checkout keeps its state next to the code
    if (ROOT / "dashboard" / "server.py").is_file() and dev.is_dir():
        return dev
    return Path.home() / ".osiris"


HOME_DIR = _home()


def server_command() -> list[str]:
    try:
        import importlib.util

        packaged = importlib.util.find_spec("osiris.dashboard") is not None
    except Exception:  # noqa: BLE001
        packaged = False
    base = ["--port", str(PORT), "--home", str(HOME_DIR)]
    if packaged:  # wheel install: osiris/dashboard/server.py
        return [python_exe(), "-m", "osiris.dashboard.server", *base]
    return [python_exe(), str(ROOT / "dashboard" / "server.py"), *base]


def server_cwd() -> Path:
    return ROOT if ROOT.is_dir() else HERE


def server_env() -> dict:
    return {"OSIRIS_HOME": str(HOME_DIR)}


def cli_env() -> dict:
    return {"OSIRIS_HOME": str(HOME_DIR)}


def mcp_servers() -> dict:
    cmd, args = script_or_module("mcp-osiris", ["-m", "osiris"])
    return {"osiris": {"command": cmd, "args": args, "env": {"OSIRIS_HOME": str(HOME_DIR)}}}


def items_for(app, MenuItem, Menu) -> list:
    return [
        MenuItem("Open the dashboard", app.open_dashboard, default=True),
        Menu.SEPARATOR,
        MenuItem("Start the dashboard", app.start, enabled=lambda i: not app.up),
        MenuItem("Stop the dashboard", app.stop, enabled=lambda i: app.up),
        MenuItem("Restart the dashboard", app.restart),
        Menu.SEPARATOR,
        MenuItem("Context engine", Menu(
            MenuItem("Health check", app.cli("Health", "health")),
            MenuItem("List tasks", app.cli("Tasks", "tasks", "--limit", "10")),
            MenuItem("Verify nothing was lost (audit)", app.cli("Audit", "audit")),
            MenuItem("Write the report", app.cli("Report", "report")),
        )),
        MenuItem("Benchmark", Menu(
            MenuItem("Run baseline vs OSIRIS", app.cli("Benchmark", "bench")),
            MenuItem("Show last benchmark", app.open_url("/api/bench")),
        )),
        MenuItem("Open", Menu(
            MenuItem("OSIRIS home folder", app.open_path(HOME_DIR)),
            MenuItem("Diagnostics (JSON)", app.open_url("/api/diagnostics")),
            Menu.SEPARATOR,
            *app.log_items(MenuItem),
        )),
        Menu.SEPARATOR,
        app.mcp_items(MenuItem, Menu),
        app.autostart_menu(MenuItem, Menu),
    ]


def request_headers() -> dict:
    return {}


def pre_start(app) -> None:
    pass


EXTRA_STATUS: list = []


LOGDIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / f"{KEY}-tray"


def log(msg) -> None:
    try:
        LOGDIR.mkdir(parents=True, exist_ok=True)
        with open(LOGDIR / "tray.log", "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg) + "\n")
    except OSError:
        pass


def _version() -> str:
    try:
        from importlib.metadata import version

        return "v" + version(DIST)
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# network / processes
# ---------------------------------------------------------------------------
def port_up(port: int, host: str = "127.0.0.1", timeout: float = 0.4) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def wait_port(port: int, seconds: float) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if port_up(port):
            return True
        time.sleep(0.5)
    return False


def listening_pids(port: int) -> set[int]:
    pids: set[int] = set()
    try:
        if WIN:
            out = subprocess.run(
                ["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True,
                timeout=8, creationflags=NOWIN, stdin=DEVNULL,
            ).stdout
            for line in out.splitlines():
                p = line.split()
                if (len(p) >= 5 and p[0].upper() == "TCP" and p[3].upper() == "LISTENING"
                        and p[1].rsplit(":", 1)[-1] == str(port) and p[4].isdigit()):
                    pids.add(int(p[4]))
        else:
            out = subprocess.run(
                ["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
                capture_output=True, text=True, timeout=5, stdin=DEVNULL,
            ).stdout
            pids = {int(t) for t in out.split() if t.isdigit()}
    except (OSError, subprocess.SubprocessError):
        pass
    pids.discard(os.getpid())
    return pids


def kill_tree(pid: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    try:
        if WIN:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                timeout=15, creationflags=NOWIN, stdin=DEVNULL,
            )
        else:
            import signal

            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            except OSError:
                os.kill(pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        pass


def http_get(path: str, method: str = "GET", timeout: float = 5.0) -> tuple[int, str]:
    url = path if path.startswith("http") else BASE_URL + path
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None,
                                 headers=request_headers())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc)


def summarize(text: str, limit: int = 240) -> str:
    """Short one-line summary of a JSON or text answer (balloon notifications are small)."""
    try:
        data = json.loads(text)
    except ValueError:
        return " ".join(text.split())[:limit]

    def flat(d, prefix=""):
        out = []
        if isinstance(d, dict):
            for k, v in d.items():
                if isinstance(v, dict):
                    out += flat(v, f"{prefix}{k}.")
                elif isinstance(v, list):
                    out.append(f"{prefix}{k}: {len(v)} items")
                else:
                    out.append(f"{prefix}{k}: {v}")
        elif isinstance(d, list):
            out.append(f"{len(d)} items")
        else:
            out.append(str(d))
        return out

    return " | ".join(flat(data))[:limit]


def _win_clipboard(text: str) -> bool:
    """CF_UNICODETEXT through the Win32 API (no BOM, any character)."""
    import ctypes
    from ctypes import wintypes

    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    k32.GlobalAlloc.restype = wintypes.HGLOBAL
    k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    u32.OpenClipboard.argtypes = [wintypes.HWND]
    u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    data = (text + "\0").encode("utf-16-le")
    handle = k32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
    if not handle:
        return False
    ptr = k32.GlobalLock(handle)
    ctypes.memmove(ptr, data, len(data))
    k32.GlobalUnlock(handle)
    for _ in range(20):
        if u32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        return False
    try:
        u32.EmptyClipboard()
        return bool(u32.SetClipboardData(13, handle))  # CF_UNICODETEXT
    finally:
        u32.CloseClipboard()


def clipboard(text: str) -> bool:
    try:
        if WIN:
            return _win_clipboard(text)
        for cmd in (["pbcopy"], ["xclip", "-selection", "clipboard"], ["wl-copy"]):
            try:
                subprocess.run(cmd, input=text.encode(), check=True, stdout=DEVNULL, stderr=DEVNULL)
                return True
            except (OSError, subprocess.SubprocessError):
                continue
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def claude_add_command(servers: dict) -> str:
    """`claude mcp add ...` command line for the first server of an mcpServers dict."""
    name, entry = next(iter(servers.items()))
    parts = ["claude", "mcp", "add"]
    for k, v in (entry.get("env") or {}).items():
        parts += ["-e", f"{k}={v}"]
    parts += [name, "--", entry["command"], *entry.get("args", [])]
    return subprocess.list2cmdline(parts)


# ---------------------------------------------------------------------------
# icon
# ---------------------------------------------------------------------------
def tray_image(dim: bool = False, size: int = 64):
    """The product's real logo (.ico bundled with the package); grey when stopped."""
    from PIL import Image, ImageDraw

    img = None
    for cand in ICONS:
        if Path(cand).is_file():
            try:
                img = Image.open(cand).convert("RGBA")
                break
            except OSError:
                continue
    if img is None:  # last resort only: the logo file is missing
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((2, 2, size - 3, size - 3), radius=size // 6, fill=(60, 60, 70, 255))
        d.text((size // 2 - 4, size // 2 - 6), LABEL[:1], fill=(255, 255, 255, 255))
    img = img.resize((size, size), Image.LANCZOS)
    if dim:
        r, g, b, a = img.split()
        gray = Image.merge("RGB", (r, g, b)).convert("L").convert("RGB")
        img = Image.merge("RGBA", (*gray.split(), a.point(lambda v: int(v * 0.55))))
    return img


# ---------------------------------------------------------------------------
# auto-start (Windows: HKCU Run key)
# ---------------------------------------------------------------------------
def autostart_command() -> str:
    return subprocess.list2cmdline([pythonw_exe(), str(Path(__file__).resolve()), "--background"])


def autostart_enabled() -> bool:
    if not WIN:
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, f"{LABEL} Tray")
            return True
    except OSError:
        return False


def autostart_set(on: bool) -> None:
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, f"{LABEL} Tray", 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(key, f"{LABEL} Tray")
            except FileNotFoundError:
                pass


def spawn() -> subprocess.Popen:
    cmd = server_command()
    LOGDIR.mkdir(parents=True, exist_ok=True)
    out = open(LOGDIR / "server.log", "a", encoding="utf-8", buffering=1)
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.update(server_env())
    log("spawn: " + subprocess.list2cmdline(cmd))
    return subprocess.Popen(cmd, cwd=str(server_cwd()), env=env, stdin=DEVNULL,
                            stdout=out, stderr=out, creationflags=NOWIN)


# ---------------------------------------------------------------------------
# tray application
# ---------------------------------------------------------------------------
class Tray:
    def __init__(self) -> None:
        self.icon = None
        self.proc = None
        self.wanted = True
        self.up = False
        self.pid = 0
        self._seen = False
        self.lock = None

    # -- state
    def running(self) -> bool:
        return port_up(PORT)

    def bg(self, fn, *args) -> None:
        threading.Thread(target=fn, args=args, daemon=True).start()

    def notify(self, msg, title=None) -> None:
        log(msg)
        try:
            if self.icon is not None:
                self.icon.notify(str(msg)[:250], title or LABEL)
        except Exception:  # noqa: BLE001
            pass

    def refresh(self, force: bool = False) -> None:
        up = self.running()
        pid = 0
        if up:
            pids = sorted(listening_pids(PORT))
            pid = pids[0] if pids else 0
        changed = force or not self._seen or up != self.up or pid != self.pid
        self.up, self.pid, self._seen = up, pid, True
        ic = self.icon
        if ic is not None and changed:
            try:
                ic.icon = tray_image(dim=not up)
                ic.title = f"{LABEL} - {'running' if up else 'stopped'} (:{PORT})"
                ic.update_menu()
            except Exception:  # noqa: BLE001
                log(traceback.format_exc())

    # -- service control
    def start_sync(self) -> bool:
        self.wanted = True
        if self.running():
            self.refresh(True)
            return True
        try:
            pre_start(self)
            self.proc = spawn()
        except Exception as exc:  # noqa: BLE001
            self.notify(f"Could not start: {exc}")
            return False
        ok = wait_port(PORT, 45)
        self.refresh(True)
        self.notify(f"{LABEL} started on port {PORT}." if ok
                    else "Start timed out after 45 s - check the server log.")
        return ok

    def stop_sync(self, quiet: bool = False) -> None:
        self.wanted = False
        if self.proc is not None:
            kill_tree(self.proc.pid)  # whole tree: the venv python is only a relay
        self.proc = None
        for pid in listening_pids(PORT):  # server started by something else, or orphaned
            kill_tree(pid)
        time.sleep(1.0)
        self.refresh(True)
        if not quiet:
            self.notify(f"{LABEL} stopped.")

    def start(self, *_) -> None:
        self.bg(self.start_sync)

    def stop(self, *_) -> None:
        self.bg(self.stop_sync)

    def restart(self, *_) -> None:
        def go():
            self.stop_sync(True)
            time.sleep(0.5)
            self.start_sync()

        self.bg(go)

    def quit(self, icon=None, item=None) -> None:
        self.stop_sync(True)  # Quit = stop the service AND remove the icon
        if self.icon is not None:
            self.icon.stop()

    def watchdog(self) -> None:
        restarts = 0
        while True:
            time.sleep(3)
            p = self.proc
            if self.wanted and p is not None and p.poll() is not None \
                    and restarts < 5 and not self.running():
                restarts += 1
                log(f"server exited (code {p.returncode}) -> restart #{restarts}")
                self.proc = None
                self.start_sync()
            self.refresh()

    # -- actions used by the product menus
    def open_dashboard(self, icon=None, item=None) -> None:
        def go():
            if not self.running():
                self.start_sync()
            webbrowser.open(BASE_URL + DASH_PATH)

        self.bg(go)

    def open_url(self, url: str):
        def act(icon=None, item=None):
            webbrowser.open(url if url.startswith("http") else BASE_URL + url)

        return act

    def open_path(self, path):
        def act(icon=None, item=None):
            p = Path(path)
            if not p.exists():
                self.notify(f"Not found: {p}")
                return
            try:
                os.startfile(str(p))  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001
                self.notify(f"Cannot open {p}: {exc}")

        return act

    def api(self, label: str, path: str, method: str = "GET"):
        def act(icon=None, item=None):
            def go():
                status, body = http_get(path, method)
                log(f"{label}: HTTP {status}\n{body[:2000]}")
                self.notify(
                    f"{label}: " + (summarize(body) if status else f"unreachable - {body[:120]}")
                )

            self.bg(go)

        return act

    def cli(self, label: str, *args: str):
        def act(icon=None, item=None):
            def go():
                self.notify(f"{label}...")
                try:
                    env = dict(os.environ)
                    env.update(cli_env())
                    r = subprocess.run(
                        [python_exe(), "-m", CLI_MODULE, *args], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=900, stdin=DEVNULL,
                        creationflags=NOWIN, env=env, cwd=str(Path.home()),
                    )
                    text = (r.stdout or "").strip() or (r.stderr or "").strip()
                    log(f"{label}: exit {r.returncode}\n{text}")
                    self.notify(
                        f"{label}: " + (summarize(text) if text else f"done (exit {r.returncode})")
                    )
                except Exception as exc:  # noqa: BLE001
                    self.notify(f"{label} failed: {exc}")

            self.bg(go)

        return act

    def copy(self, label: str, text_fn):
        def act(icon=None, item=None):
            text = text_fn() if callable(text_fn) else text_fn
            self.notify(
                f"{label} copied to the clipboard." if clipboard(text) else "Clipboard unavailable."
            )

        return act

    def mcp_items(self, MenuItem, Menu):
        """MCP Clients submenu: configuration for any MCP client, ready to paste."""
        return MenuItem("MCP Clients", Menu(
            MenuItem(
                "Copy MCP config (JSON)",
                self.copy(
                    "MCP config", lambda: json.dumps({"mcpServers": mcp_servers()}, indent=2)
                ),
            ),
            MenuItem(
                "Copy 'claude mcp add' command",
                self.copy("Claude Code command", lambda: claude_add_command(mcp_servers())),
            ),
        ))

    def log_items(self, MenuItem):
        return [
            MenuItem("Tray log", self.open_path(LOGDIR / "tray.log")),
            MenuItem("Server log", self.open_path(LOGDIR / "server.log")),
        ]

    def autostart_menu(self, MenuItem, Menu):
        def toggle(icon=None, item=None):
            want = not autostart_enabled()
            try:
                autostart_set(want)
                self.notify(f"Auto-start at login {'enabled' if want else 'disabled'}.")
            except Exception as exc:  # noqa: BLE001
                self.notify(f"Auto-start change failed: {exc}")
            self.refresh(True)

        return MenuItem("Auto-start", Menu(
            MenuItem(
                "Start at Windows login", toggle,
                checked=lambda item: autostart_enabled(), enabled=WIN,
            ),
        ))

    # -- menu
    def status_text(self) -> str:
        if self.up:
            if self.pid:
                return f"Service: running (pid {self.pid}) - port {PORT}"
            return f"Service: running - port {PORT}"
        return f"Service: stopped - port {PORT}"

    def build_menu(self):
        from pystray import Menu, MenuItem

        items = [MenuItem(f"{LABEL} {_version()}".strip(), None, enabled=False), Menu.SEPARATOR]
        items += items_for(self, MenuItem, Menu)
        items += [
            Menu.SEPARATOR,
            MenuItem(lambda item: self.status_text(), None, enabled=False),
            *[MenuItem(lambda item, fn=fn: fn(), None, enabled=False) for fn in EXTRA_STATUS],
            MenuItem(f"Dashboard: {BASE_URL}{DASH_PATH}", None, enabled=False),
            Menu.SEPARATOR,
            MenuItem(f"Quit {LABEL}", self.quit),
        ]
        return Menu(*items)

    def run(self, args) -> None:
        import pystray

        self.icon = pystray.Icon(KEY, tray_image(dim=True), LABEL, self.build_menu())

        def setup(ic):
            ic.visible = True

            def boot():
                ok = True if args.no_start else self.start_sync()
                self.refresh(True)
                if ok and not (args.background or args.no_open):
                    webbrowser.open(BASE_URL + DASH_PATH)

            self.bg(boot)
            self.bg(self.watchdog)

        self.icon.run(setup)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog=f"{KEY}-tray", description=f"{LABEL} system tray")
    ap.add_argument("--background", action="store_true", help="start silently (no browser)")
    ap.add_argument("--no-start", action="store_true", help="do not start the service")
    ap.add_argument("--no-open", action="store_true", help="do not open the dashboard")
    args = ap.parse_args(argv)

    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))  # one tray per product
    except OSError:
        log("tray already running")
        if not (args.background or args.no_open):
            webbrowser.open(BASE_URL + DASH_PATH)
        return 0
    try:
        import pystray  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError:
        msg = f"{LABEL} tray needs pystray and Pillow:  pip install pystray pillow"
        log(msg)
        if sys.stderr:
            print(msg, file=sys.stderr)
        return 2
    app = Tray()
    app.lock = lock
    try:
        app.run(args)
    except Exception:  # noqa: BLE001
        log("CRASH\n" + traceback.format_exc())
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
