# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import subprocess
import importlib.util
from pathlib import Path


def build():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # The launcher lives with the build scripts; the old root-level path made
    # the release build fail before PyInstaller could package anything.
    launcher = os.path.join(base_dir, "scripts", "desktop_launcher.py")
    ui_dir = os.path.join(base_dir, "ui")
    assets_dir = os.path.join(base_dir, "assets")
    skills_dir = os.path.join(base_dir, "skills")
    dist_dir = os.environ.get("CALDREXA_DIST_DIR", os.path.join(base_dir, "dist"))
    build_dir = os.environ.get("CALDREXA_BUILD_DIR", os.path.join(base_dir, "build"))
    icon_file = os.path.join(assets_dir, "app_icon.ico")
    splash_file = os.path.join(assets_dir, "splash.png")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--name=CaldrexaStudio",
        "--onefile",
        "--noconsole",
        f"--distpath={dist_dir}",
        f"--workpath={os.path.join(build_dir, 'work')}",
        f"--specpath={os.path.join(build_dir, 'spec')}",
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
    ]

    # The desktop webview is optional because the launcher has a browser
    # fallback. Only tell PyInstaller to collect these modules when the build
    # environment actually provides them.
    for optional_module in ("webview", "webview.platforms.winforms", "clr", "pythonnet"):
        try:
            if importlib.util.find_spec(optional_module):
                cmd.append(f"--hidden-import={optional_module}")
        except (ImportError, ModuleNotFoundError, ValueError):
            continue

    try:
        import geopandas
        import pyogrio
        import rasterio
        import pyproj
        import shapely
    except (ImportError, OSError) as exc:
        raise SystemExit(
            "GIS build dependencies are missing or cannot load. Run "
            "`python -m pip install -r requirements.txt` and retry."
        ) from exc

    for package in ("geopandas", "pyogrio", "rasterio", "pyproj", "shapely"):
        cmd.append(f"--collect-all={package}")

    for package in ("pyogrio", "rasterio", "pyproj", "shapely"):
        spec = importlib.util.find_spec(package)
        if not spec or not spec.origin:
            raise SystemExit(f"Cannot locate the installed {package} package.")
        libs_dir = Path(spec.origin).parent.parent / f"{package}.libs"
        if package == "pyogrio" and not libs_dir.is_dir():
            raise SystemExit(
                "The Pyogrio wheel libraries are missing. Reinstall dependencies with "
                "`python -m pip install -r requirements.txt` before building."
            )
        if libs_dir.is_dir():
            cmd.append(f"--add-binary={libs_dir};{libs_dir.name}")

    cmd.append(launcher)
    print("[System] Compiling Caldrexa Studio Standalone Native Executable (Windowed + Splash)...")
    res = subprocess.run(cmd, cwd=base_dir)
    if res.returncode == 0:
        print(f"[Success] Executable created at: {os.path.join(dist_dir, 'CaldrexaStudio.exe')}")
    else:
        print("[Error] Build exited with code:", res.returncode)
        raise SystemExit(res.returncode)


if __name__ == "__main__":
    build()
