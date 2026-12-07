# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import time
import socket
import threading
import urllib.request
import webbrowser

def get_base_dir():
    if os.path.exists(r"D:\Caldrexa\ui\index.html"):
        return r"D:\Caldrexa"
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))

def is_engine_running(port=8765):
    try:
        url = f"http://127.0.0.1:{port}/api/health"
        req = urllib.request.Request(url, headers={"User-Agent": "CaldrexaLauncher"})
        with urllib.request.urlopen(req, timeout=0.8) as response:
            return response.status == 200
    except Exception:
        return False

def find_available_port(start_port=8765):
    for port in range(start_port, start_port + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('127.0.0.1', port)) != 0:
                return port
    return start_port

def start_backend_server(port):
    import uvicorn
    base_dir = get_base_dir()
    if base_dir not in sys.path:
        sys.path.append(base_dir)
    
    from backend.server import app
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")

def main():
    print("=" * 60)
    print("  CALDREXA STUDIO - Autonomous Geospatial AI Operating System")
    print("  Version: 2.0.0 (Native Desktop Edition)")
    print("  Copyright (c) 2026 Caldrexa Inc. All rights reserved.")
    print("=" * 60)
    
    target_port = 8765
    if is_engine_running(target_port):
        print(f"[System] Caldrexa Engine already active on port {target_port}. Reusing session.")
    else:
        target_port = find_available_port(8765)
        server_thread = threading.Thread(target=start_backend_server, args=(target_port,), daemon=True)
        server_thread.start()
        
        # Wait until port is responsive
        for _ in range(25):
            time.sleep(0.2)
            if is_engine_running(target_port):
                break

    base_dir = get_base_dir()
    app_url = f"http://127.0.0.1:{target_port}/001"
    icon_path = os.path.join(base_dir, "assets", "app_icon.ico")
    
    # Check for native Chromium/Edge App Mode to run as dedicated desktop window
    app_launched = False
    browser_candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
    ]
    for b_path in browser_candidates:
        if os.path.exists(b_path):
            try:
                import subprocess
                cmd = [
                    b_path,
                    f"--app={app_url}",
                    "--window-size=1440,920",
                    "--window-position=50,50",
                    f"--app-id=CaldrexaStudio_{target_port}"
                ]
                print(f"[System] Launching Caldrexa in Dedicated Desktop App Window ({b_path})...")
                proc = subprocess.Popen(cmd)
                app_launched = True
                print(f"[System] Caldrexa Studio Desktop App active on http://127.0.0.1:{target_port}")
                print("[System] Running in background. Press Ctrl+C to terminate.")
                try:
                    proc.wait()
                except KeyboardInterrupt:
                    print("\nShutting down Caldrexa Studio.")
                break
            except Exception as e:
                print(f"[System] App mode launch fallback: {e}")
                
    if not app_launched:
        try:
            import webview
            print(f"[System] Launching Caldrexa in Dedicated Desktop Application Window ({app_url})...")
            window = webview.create_window(
                title="Caldrexa Studio - Autonomous Geospatial AI OS",
                url=app_url,
                width=1440,
                height=920,
                resizable=True,
                min_size=(1024, 700),
                text_select=True
            )
            webview.start(debug=False)
        except Exception as e:
            print(f"[System] Opening Caldrexa in Default Browser Window (Port {target_port})...")
            webbrowser.open(app_url)
            print(f"[System] Caldrexa Local Engine running at http://127.0.0.1:{target_port}")
            print("[System] Press Ctrl+C to terminate.")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                print("\nShutting down Caldrexa Studio.")

if __name__ == "__main__":
    main()
