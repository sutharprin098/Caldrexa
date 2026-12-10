# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import subprocess
import sys


def build_setup():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    dist_dir = os.path.join(base_dir, "dist")
    app_build_dir = os.path.join(base_dir, "build", "installer_dist")
    exe_path = os.path.join(app_build_dir, "CaldrexaStudio.exe")
    setup_path = os.path.join(dist_dir, "CaldrexaStudioSetup.exe")
    icon_path = os.path.join(base_dir, "assets", "app_icon.ico")
    source_path = os.path.join(base_dir, "installer", "CaldrexaStudioSetup.cs")
    csc_path = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"

    print("[1/2] Building the standalone Caldrexa Studio app...")
    build_env = os.environ.copy()
    build_env["CALDREXA_DIST_DIR"] = app_build_dir
    subprocess.run(
        [sys.executable, os.path.join(base_dir, "build_exe.py")],
        cwd=base_dir,
        env=build_env,
        check=True,
    )

    if not os.path.isfile(exe_path):
        raise FileNotFoundError(f"Standalone app was not created: {exe_path}")
    if not os.path.isfile(csc_path):
        raise FileNotFoundError(f"Microsoft C# compiler was not found: {csc_path}")

    print("[2/2] Embedding the standalone app in an offline Windows installer...")
    subprocess.run(
        [
            csc_path,
            "/nologo",
            "/target:winexe",
            "/optimize+",
            f"/win32icon:{icon_path}",
            f"/out:{setup_path}",
            f"/resource:{exe_path},CaldrexaStudio.exe",
            "/r:System.Windows.Forms.dll",
            "/r:System.Drawing.dll",
            "/r:System.IO.Compression.dll",
            "/r:System.IO.Compression.FileSystem.dll",
            source_path,
        ],
        cwd=base_dir,
        check=True,
    )

    print(f"Setup EXE: {setup_path} ({os.path.getsize(setup_path):,} bytes)")


if __name__ == "__main__":
    build_setup()
