"""Standalone entry point: runs the budget system with no Python install and no internet.

Built into BudgetControl.exe by build.ps1 (PyInstaller). Also runs from source: python launcher.py

  BudgetControl.exe                     this computer only (http://127.0.0.1:8000), opens the browser
  BudgetControl.exe --lan               other computers on the internal network can connect too
  BudgetControl.exe --port 8080 --no-browser

Data (database and log) is kept in a "data" folder next to the exe, or where BUDGET_DB points.
Closing the window stops the system.
"""
import argparse
import logging
import os
import socket
import sys
import threading
import webbrowser


def base_dir() -> str:
    """Folder of the exe when built, or of this file when run from source."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def lan_addresses() -> list[str]:
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
                       if not a[4][0].startswith("127.")})
    except OSError:
        return []


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # never crash on a character the console cannot show
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="Budget control system - standalone")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    ap.add_argument("--lan", action="store_true", help="allow other computers on the internal network to connect")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    host = "0.0.0.0" if args.lan else "127.0.0.1"

    data_dir = os.path.join(base_dir(), "data")
    os.makedirs(data_dir, exist_ok=True)
    # Must be set before the app is imported: app.db reads it at import time.
    os.environ.setdefault("BUDGET_DB", os.path.join(data_dir, "budget.db"))

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(os.path.join(data_dir, "server.log"), encoding="utf-8"),
                  logging.StreamHandler(sys.stdout)],
    )

    # Console messages are in English: the Windows console does not show Hebrew right-to-left.
    if not port_free(host, args.port):
        print(f"\nPort {args.port} is in use. Is the system already open in another window?"
              f"\nTo use another port: BudgetControl.exe --port 8080\n")
        if getattr(sys, "frozen", False):  # keep the window open so the message can be read
            try:
                input("Press Enter to close...")
            except EOFError:
                pass
        return 1

    import uvicorn

    from app.main import app

    url = f"http://127.0.0.1:{args.port}"
    print("\n  Budget control system is running")
    print(f"  On this computer:  {url}")
    if args.lan:
        for ip in lan_addresses():
            print(f"  On the internal network: http://{ip}:{args.port}")
        print("  Note: without HTTPS, passwords cross the network unencrypted. For network use, put an HTTPS"
              " reverse proxy in front.")
    print(f"  Data: {os.environ['BUDGET_DB']}")
    print("  To stop the system: close this window, or press Ctrl+C\n")

    if not args.no_browser:
        threading.Timer(1.5, webbrowser.open, (url,)).start()
    # One process on purpose: the failed-login lockout is kept in memory.
    uvicorn.run(app, host=host, port=args.port, workers=1, log_config=None, access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
