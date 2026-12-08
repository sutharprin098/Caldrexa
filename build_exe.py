# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import subprocess


def build():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    launcher = os.path.join(base_dir, "desktop_launcher.py")
    ui_dir = os.path.join(base_dir, "ui")
    assets_dir = os.path.join(base_dir, "assets")
    icon_file = os.path.join(assets_dir, "app_icon.ico")
    splash_file = os.path.join(assets_dir, "splash.png")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name=CaldrexaStudio",
        "--onefile",
        "--noconsole",
        f"--icon={icon_file}",
        f"--splash={splash_file}",
        f"--add-data={ui_dir};ui",
        f"--add-data={assets_dir};assets",
        f"--add-data={os.path.join(base_dir, 'core')};core",
        f"--add-data={os.path.join(base_dir, 'backend')};backend",
        "--exclude-module=PySide6",
        "--exclude-module=shiboken6",
        "--exclude-module=matplotlib",
        "--exclude-module=scipy",
        "--exclude-module=torch",
        "--exclude-module=IPython",
        "--exclude-module=jedi",
        "--hidden-import=webview",
        "--hidden-import=webview.platforms.winforms",
        "--hidden-import=clr",
        "--hidden-import=pythonnet",
        "--hidden-import=uvicorn.logging",
        "--hidden-import=uvicorn.loops",
        "--hidden-import=uvicorn.loops.auto",
        "--hidden-import=uvicorn.protocols",
        "--hidden-import=uvicorn.protocols.http",
        "--hidden-import=uvicorn.protocols.http.auto",
        "--hidden-import=uvicorn.protocols.websockets",
        "--hidden-import=uvicorn.protocols.websockets.auto",
        "--hidden-import=uvicorn.lifespan",
        "--hidden-import=uvicorn.lifespan.on",
        launcher,
    ]

    print("[System] Compiling Caldrexa Studio Standalone Native Executable (Windowed + Splash)...")
    res = subprocess.run(cmd, cwd=base_dir)
    if res.returncode == 0:
        print("[Success] Executable created at: D:\\Caldrexa\\dist\\CaldrexaStudio.exe")
    else:
        print("[Error] Build exited with code:", res.returncode)


if __name__ == "__main__":
    build()
