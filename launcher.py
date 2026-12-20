"""Standalone entry point: runs the budget system as a desktop app, with no Python install and no internet.

Built into BudgetControl.exe by build.ps1 (PyInstaller). Also runs from source: python launcher.py

  BudgetControl.exe             the system in its own app window (Edge WebView2), this computer only
  BudgetControl.exe --lan       the same window, and other computers on the internal network can connect
                                (port 8000 unless --port is given; the address is shown in the window title)
  BudgetControl.exe --server    no window: only serve the internal network (for a server; stop it from
                                Task Manager or the service manager)

The server runs inside this process and stops when the window is closed.
Data (database and log) is kept in a "data" folder next to the exe, or where BUDGET_DB points.
"""
import argparse
import ctypes
import logging
import os
import socket
import sys
import threading
import time
import webbrowser

TITLE = "בקרה תקציבית לפרויקטים"
log = logging.getLogger("budget.launcher")


def base_dir() -> str:
    """Folder of the exe when built, or of this file when run from source."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def message(text: str, error: bool = False) -> None:
    """A Windows message box (the exe has no console). Right-to-left so Hebrew reads correctly."""
    MB_ICONERROR, MB_ICONINFO, MB_RIGHT, MB_RTLREADING = 0x10, 0x40, 0x80000, 0x100000
    flags = (MB_ICONERROR if error else MB_ICONINFO) | MB_RIGHT | MB_RTLREADING
    try:
        ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags)
    except (AttributeError, OSError):  # not Windows
        print(text)


def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def any_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def lan_addresses() -> list[str]:
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
                       if not a[4][0].startswith("127.")})
    except OSError:
        return []


def start_server(host: str, port: int):
    """Run uvicorn in a background thread; return the server once it accepts connections."""
    import uvicorn

    from app.main import app

    # One process on purpose: the failed-login lockout is kept in memory.
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, workers=1, log_config=None, access_log=False))
    thread = threading.Thread(target=server.run, name="server", daemon=True)
    thread.start()
    deadline = time.time() + 30
    while not server.started:
        if not thread.is_alive() or time.time() > deadline:
            raise RuntimeError("השרת לא עלה. הפרטים נמצאים ב-data\\server.log")
        time.sleep(0.05)
    return server, thread


def stop_server(server, thread) -> None:
    server.should_exit = True
    thread.join(timeout=10)


def open_window(url: str, title: str) -> bool:
    """Show the app window until the user closes it. False if WebView2 is not available."""
    try:
        import webview
    except ImportError:
        log.exception("pywebview is not available")
        return False
    webview.settings["ALLOW_DOWNLOADS"] = True                # CSV export
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    webview.create_window(title, url, width=1400, height=900, min_size=(1000, 650), text_select=True)
    try:
        # private_mode: nothing (cookies, cache) is kept on disk between runs, so each run starts signed out.
        webview.start(gui="edgechromium", private_mode=True)
    except Exception:  # noqa: BLE001 - most often the WebView2 runtime is missing
        log.exception("Could not open the app window")
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="Budget control system - standalone")
    ap.add_argument("--lan", action="store_true", help="also allow other computers on the internal network")
    ap.add_argument("--server", action="store_true", help="no window, serve the internal network only")
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()
    network = args.lan or args.server
    host = "0.0.0.0" if network else "127.0.0.1"
    # Local only: any free port, so a busy port never blocks the app. Network: a fixed, known port.
    port = args.port or (8000 if network else any_free_port())

    data_dir = os.path.join(base_dir(), "data")
    os.makedirs(data_dir, exist_ok=True)
    # Must be set before the app is imported: app.db reads it at import time.
    os.environ.setdefault("BUDGET_DB", os.path.join(data_dir, "budget.db"))
    handlers = [logging.FileHandler(os.path.join(data_dir, "server.log"), encoding="utf-8")]
    if sys.stdout:  # the windowed exe has no console
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)

    if not port_free(host, port):
        message(f"הפורט {port} תפוס. ייתכן שהמערכת כבר פועלת במצב רשת בחלון אחר.\n"
                f"אפשר לבחור פורט אחר: BudgetControl.exe --lan --port 8080", error=True)
        return 1

    try:
        server, thread = start_server(host, port)
    except Exception as e:  # noqa: BLE001
        log.exception("Server failed to start")
        message(str(e), error=True)
        return 1

    url = f"http://127.0.0.1:{port}"
    lan = [f"http://{ip}:{port}" for ip in lan_addresses()] if network else []
    log.info("Running at %s%s; data in %s", url, f" and {', '.join(lan)}" if lan else "", os.environ["BUDGET_DB"])

    if args.server:
        thread.join()  # until the process is stopped
        return 0

    title = TITLE + (f"   ·   ברשת: {lan[0]}" if lan else "")
    if not open_window(url, title):
        # Fallback: the default browser, with a message box as the "running" indicator.
        webbrowser.open(url)
        message("לא ניתן לפתוח את חלון המערכת (חסר רכיב Microsoft Edge WebView2), ולכן היא נפתחה בדפדפן.\n\n"
                "המערכת פועלת כל עוד ההודעה הזו פתוחה. לחיצה על אישור תסגור אותה.")
    stop_server(server, thread)
    return 0


if __name__ == "__main__":
    sys.exit(main())
