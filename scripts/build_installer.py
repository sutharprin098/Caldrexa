# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import os
import sys
import zipfile
import subprocess
import importlib.util


def build_onedir_and_setup():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    launcher = os.path.join(base_dir, "scripts", "desktop_launcher.py")
    ui_dir = os.path.join(base_dir, "ui")
    assets_dir = os.path.join(base_dir, "assets")
    skills_dir = os.path.join(base_dir, "skills")
    icon_file = os.path.join(assets_dir, "app_icon.ico")
    splash_file = os.path.join(assets_dir, "splash.png")
    dist_dir = os.path.join(base_dir, "dist")
    onedir_work = os.path.join(base_dir, "build_onedir")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name=CaldrexaStudio",
        "--onedir",
        "--noconfirm",
        "--noconsole",
        f"--workpath={onedir_work}",
        f"--specpath={onedir_work}",
        f"--distpath={dist_dir}",
        f"--icon={icon_file}",
        f"--splash={splash_file}",
        f"--add-data={ui_dir};ui",
        f"--add-data={assets_dir};assets",
        f"--add-data={skills_dir};skills",
        f"--add-data={os.path.join(base_dir, 'core')};core",
        f"--add-data={os.path.join(base_dir, 'backend')};backend",
        f"--add-data={os.path.join(base_dir, 'LICENSE')};.",
        f"--add-data={os.path.join(base_dir, 'THIRD_PARTY_NOTICES.md')};.",
        "--exclude-module=PySide6",
        "--exclude-module=shiboken6",
        "--exclude-module=matplotlib",
        "--exclude-module=scipy",
        "--exclude-module=torch",
        "--exclude-module=IPython",
        "--exclude-module=jedi",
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
        "--hidden-import=PIL",
        "--hidden-import=PIL.Image",
        "--hidden-import=rasterio",
        "--hidden-import=rasterio.vrt",
        "--hidden-import=rasterio.warp",
        "--hidden-import=rasterio.enums",
        "--hidden-import=rasterio.transform",
        "--hidden-import=core.raster_renderer",
        launcher,
    ]

    # The desktop webview is optional because the launcher has a browser
    # fallback. Collect these imports only when they are installed.
    for optional_module in ("webview", "webview.platforms.winforms", "clr", "pythonnet"):
        try:
            if importlib.util.find_spec(optional_module):
                cmd.append(f"--hidden-import={optional_module}")
        except (ImportError, ModuleNotFoundError, ValueError):
            continue

    print("[1/3] Compiling fast --onedir CaldrexaStudio bundle...")
    subprocess.run(cmd, cwd=base_dir, check=True)

    app_dir = os.path.join(dist_dir, "CaldrexaStudio")
    zip_path = os.path.join(dist_dir, "CaldrexaStudio-win64.zip")
    print(f"[2/3] Packaging {app_dir} -> {zip_path}...")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for root, _, files in os.walk(app_dir):
            for fn in files:
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, app_dir)
                zf.write(full, rel)

    csc = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    cs_src = os.path.join(base_dir, "installer", "CaldrexaStudioSetup.cs")
    setup_exe = os.path.join(dist_dir, "CaldrexaSetup.exe")
    print(f"[3/3] Compiling self-contained Windows installer -> {setup_exe}...")
    subprocess.run([
        csc,
        "/target:winexe",
        "/optimize+",
        f"/win32icon:{icon_file}",
        f"/out:{setup_exe}",
        f"/resource:{zip_path},CaldrexaStudioPayload.zip",
        "/r:System.Windows.Forms.dll",
        "/r:System.Drawing.dll",
        "/r:System.IO.Compression.dll",
        "/r:System.IO.Compression.FileSystem.dll",
        cs_src,
    ], check=True)

    print(f"Done! Setup EXE: {setup_exe} ({os.path.getsize(setup_exe)} bytes)")
    print(f"Done! App ZIP:   {zip_path} ({os.path.getsize(zip_path)} bytes)")


if __name__ == "__main__":
    build_onedir_and_setup()
