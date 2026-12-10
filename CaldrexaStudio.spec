# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['D:/Caldrexa/desktop_launcher.py'],
    pathex=[],
    binaries=[],
    datas=[('D:/Caldrexa/ui', 'ui'), ('D:/Caldrexa/assets', 'assets'), ('D:/Caldrexa/skills', 'skills'), ('D:/Caldrexa/core', 'core'), ('D:/Caldrexa/backend', 'backend')],
    hiddenimports=['webview', 'webview.platforms.winforms', 'clr', 'pythonnet', 'uvicorn.logging', 'uvicorn.loops', 'uvicorn.loops.auto', 'uvicorn.protocols', 'uvicorn.protocols.http', 'uvicorn.protocols.http.auto', 'uvicorn.protocols.websockets', 'uvicorn.protocols.websockets.auto', 'uvicorn.lifespan', 'uvicorn.lifespan.on', 'PIL', 'PIL.Image', 'rasterio', 'rasterio.vrt', 'rasterio.warp', 'rasterio.enums', 'rasterio.transform', 'core.raster_renderer'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PySide6', 'shiboken6', 'matplotlib', 'scipy', 'torch', 'IPython', 'jedi'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
splash = Splash(
    'D:/Caldrexa/assets/splash.png',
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
    icon=['D:/Caldrexa/assets/app_icon.ico'],
)
