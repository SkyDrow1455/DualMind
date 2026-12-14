# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building standalone DualMind.exe (onedir for instant startup)."""

from PyInstaller.utils.hooks import collect_all

datas = [
    ("app/static", "app/static"),
    ("app/assets", "app/assets"),
]
binaries = []
hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "websockets",
    "websockets.legacy",
    "websockets.legacy.server",
    "multipart",
    "python_multipart",
    "PIL._tkinter_finder",
    "mss",
    "mss.windows",
    "app.server",
    "app.splash",
    "app.screen",
    "app.config",
    "app.gemini_client",
    "app.paths",
    "app.version",
    "app.updater",
    "app.providers",
    "app.web_search",
]

# Collect pywebview WebView2 DLLs, pythonnet, clr_loader, and ddgs/primp web search
for pkg in ("webview", "pythonnet", "clr_loader", "ddgs", "primp"):
    pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_bins
    hiddenimports += pkg_hidden

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "_pytest", "pygments"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DualMind",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="app/assets/dualmind.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DualMind",
)
