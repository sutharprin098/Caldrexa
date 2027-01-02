# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import time
import socket
import ctypes
import tempfile
import threading
import subprocess
import urllib.request
import webbrowser


def _hidden_process_kwargs():
    """Hide browser fallback and any Windows console inherited by the EXE."""
    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": startupinfo}


def get_base_dir():
    if getattr(sys, "frozen", False):
        return sys._MEIPASS
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.exists(os.path.join(project_root, "ui", "index.html")):
        return project_root
    return project_root


def _close_splash():
    try:
        import pyi_splash
        if pyi_splash.is_alive():
            pyi_splash.close()
    except Exception:
        pass


def is_engine_running(port=8765):
    try:
        url = f"http://127.0.0.1:{port}/api/health"
        req = urllib.request.Request(url, headers={"User-Agent": "CaldrexaLauncher"})
        with urllib.request.urlopen(req, timeout=0.8) as response:
            return response.status == 200
    except Exception:
        return False


def find_available_port(start_port=8765):
    for port in range(start_port, start_port + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return None


def _show_startup_error(message):
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(None, message, "Caldrexa Studio", 0x10)
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


def _update_splash_text(message):
    try:
        import pyi_splash
        if pyi_splash.is_alive():
            pyi_splash.update_text(message)
    except Exception:
        pass


def _acquire_instance_mutex():
    """Return a retained Windows mutex handle, or None when another app owns it."""
    if os.name != "nt":
        return True
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, "Local\\CaldrexaStudioDesktopInstance")
    if not handle:
        raise OSError("Could not create the Caldrexa Studio instance mutex.")
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None
    return handle


def start_backend_server(port):
    import uvicorn
    base_dir = get_base_dir()
    if base_dir not in sys.path:
        sys.path.insert(0, base_dir)

    from backend.server import app
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main():
    try:
        instance_handle = _acquire_instance_mutex()
    except OSError as exc:
        _close_splash()
        _show_startup_error("Caldrexa Studio could not initialize its single-instance guard.\n\n" + str(exc))
        return
    if instance_handle is None:
        _close_splash()
        _show_startup_error("Caldrexa Studio is already running. Switch to the open Studio window.")
        return

    log_dir = os.path.join(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "Caldrexa")
    os.makedirs(log_dir, exist_ok=True)
    # A one-file PyInstaller app extracts to a temporary _MEIPASS directory.
    # Keep user data outside that directory so uploads, exports, secrets, and
    # project state survive application restarts and upgrades.
    os.environ.setdefault("CALDREXA_DATA_DIR", os.path.join(log_dir, "data"))
    log_path = os.path.join(log_dir, "launcher.log")
    try:
        log_f = open(log_path, "a", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = log_f
        if sys.stderr is None:
            sys.stderr = log_f
    except Exception:
        pass

    target_port = find_available_port(8765)
    if target_port is None:
        _close_splash()
        _show_startup_error("Caldrexa Studio could not find an available local port (8765–8804). Close other local services and try again.")
        return
    _update_splash_text("Starting local services...")
    server_thread = threading.Thread(target=start_backend_server, args=(target_port,), daemon=True)
    server_thread.start()

    healthy = False
    _update_splash_text("Waiting for backend health check...")
    for _ in range(125):
        if is_engine_running(target_port):
            healthy = True
            break
        time.sleep(0.2)

    if not healthy:
        _close_splash()
        _show_startup_error(
            "The Caldrexa backend did not become healthy, so Studio was not opened.\n\n"
            "See the launcher log under %LOCALAPPDATA%\\Caldrexa\\launcher.log for details."
        )
        return

    app_url = f"http://127.0.0.1:{target_port}/001"
    _update_splash_text("Backend ready. Opening Studio...")
    _close_splash()

    # Prefer native pywebview window (keeps process alive cleanly until closed)
    app_launched = False
    try:
        import webview
        webview.create_window(
            title="Caldrexa Studio",
            url=app_url,
            width=1440,
            height=920,
            resizable=True,
            min_size=(1024, 700),
            text_select=True,
        )
        app_launched = True
        webview.start(debug=False)
    except Exception:
        app_launched = False

    # Fallback: dedicated Edge/Chrome --app process with isolated --user-data-dir so proc.wait() never exits early
    if not app_launched:
        profile_dir = os.path.join(log_dir, "browser_profile")
        os.makedirs(profile_dir, exist_ok=True)
        browser_candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
        for b_path in browser_candidates:
            if os.path.exists(b_path):
                try:
                    cmd = [
                        b_path,
                        f"--app={app_url}",
                        f"--user-data-dir={profile_dir}",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--window-size=1440,920",
                    ]
                    proc = subprocess.Popen(cmd, **_hidden_process_kwargs())
                    app_launched = True
                    proc.wait()
                    break
                except Exception:
                    pass

    if not app_launched:
        webbrowser.open(app_url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
