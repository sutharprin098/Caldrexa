# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['D:/Caldrexa/desktop_launcher.py'],
    pathex=[],
    binaries=[],
    datas=[('D:/Caldrexa/ui', 'ui'), ('D:/Caldrexa/assets', 'assets'), ('D:/Caldrexa/core', 'core'), ('D:/Caldrexa/backend', 'backend')],
    hiddenimports=['webview', 'webview.platforms.winforms', 'clr', 'pythonnet', 'uvicorn.logging', 'uvicorn.loops', 'uvicorn.loops.auto', 'uvicorn.protocols', 'uvicorn.protocols.http', 'uvicorn.protocols.http.auto', 'uvicorn.protocols.websockets', 'uvicorn.protocols.websockets.auto', 'uvicorn.lifespan', 'uvicorn.lifespan.on'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PySide6', 'shiboken6', 'matplotlib', 'scipy', 'torch', 'IPython', 'jedi'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='CaldrexaStudio',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['D:/Caldrexa/assets/app_icon.ico'],
)
