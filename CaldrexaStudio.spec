# -*- mode: python ; coding: utf-8 -*-
# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.

import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

source_root = Path(SPECPATH).resolve()

datas = [
    (str(source_root / 'ui'), 'ui'),
    (str(source_root / 'assets'), 'assets'),
    (str(source_root / 'skills'), 'skills'),
    (str(source_root / 'core'), 'core'),
    (str(source_root / 'backend'), 'backend'),
    (str(source_root / 'LICENSE'), '.'),
    (str(source_root / 'THIRD_PARTY_NOTICES.md'), '.'),
]
binaries = []
hiddenimports = [
    'webview', 'webview.platforms.winforms', 'clr', 'pythonnet',
    'uvicorn.logging', 'uvicorn.loops', 'uvicorn.loops.auto',
    'uvicorn.protocols', 'uvicorn.protocols.http', 'uvicorn.protocols.http.auto',
    'uvicorn.protocols.websockets', 'uvicorn.protocols.websockets.auto',
    'uvicorn.lifespan', 'uvicorn.lifespan.on', 'PIL', 'PIL.Image',
    'rasterio', 'rasterio.vrt', 'rasterio.warp', 'rasterio.enums',
    'rasterio.transform', 'core.raster_renderer',
]

for package in ('geopandas', 'pyogrio', 'rasterio', 'pyproj', 'shapely'):
    package_datas, package_binaries, package_hiddenimports = collect_all(
        package,
        filter_submodules=lambda module_name: not any(
            part in {'test', 'tests', 'testing', 'conftest'}
            for part in module_name.split('.')
        ),
    )
    datas.extend(package_datas)
    binaries.extend(package_binaries)
    hiddenimports.extend(package_hiddenimports)

for package in ('pyogrio', 'rasterio', 'pyproj', 'shapely'):
    package_spec = importlib.util.find_spec(package)
    if not package_spec or not package_spec.origin:
        raise RuntimeError(f'Cannot locate the installed {package} package.')
    libs_dir = Path(package_spec.origin).parent.parent / f'{package}.libs'
    if package == 'pyogrio' and not libs_dir.is_dir():
        raise RuntimeError('The Pyogrio wheel libraries are missing; install requirements.txt first.')
    if libs_dir.is_dir():
        binaries.extend((str(library), libs_dir.name) for library in libs_dir.glob('*.dll'))

a = Analysis(
    [str(source_root / 'scripts' / 'desktop_launcher.py')],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'PySide6', 'shiboken6', 'matplotlib', 'scipy', 'torch',
        'tensorflow', 'keras', 'IPython', 'jedi',
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
splash = Splash(
    str(source_root / 'assets' / 'splash.png'),
    binaries=a.binaries,
    datas=a.datas,
    text_pos=None,
    text_size=12,
    minify_script=True,
    always_on_top=True,
)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    splash,
    splash.binaries,
    [],
    name='CaldrexaStudio',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[str(source_root / 'assets' / 'app_icon.ico')],
)
