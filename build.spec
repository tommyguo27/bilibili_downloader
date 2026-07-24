# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Bilibili Downloader Web UI
# Bundles: bilibili_web.py + bilibili_downloader.py + web/ static + ffmpeg.exe + ffprobe.exe

import os

block_cipher = None

PROJ_ROOT = os.path.abspath(os.path.dirname(SPEC))

a = Analysis(
    ['scripts/bilibili_web.py'],
    pathex=[PROJ_ROOT],
    binaries=[
        (os.path.join(PROJ_ROOT, 'runtime', 'ffmpeg', 'ffmpeg.exe'), 'ffmpeg'),
        (os.path.join(PROJ_ROOT, 'runtime', 'ffmpeg', 'ffprobe.exe'), 'ffmpeg'),
    ],
    datas=[
        (os.path.join(PROJ_ROOT, 'web', 'index.html'), 'web'),
        (os.path.join(PROJ_ROOT, 'web', 'app.js'), 'web'),
        (os.path.join(PROJ_ROOT, 'web', 'style.css'), 'web'),
        (os.path.join(PROJ_ROOT, 'web', 'qrcode.min.js'), 'web'),
        (os.path.join(PROJ_ROOT, 'web', '打赏码.png'), 'web'),
        (os.path.join(PROJ_ROOT, 'scripts', 'bilibili_downloader.py'), 'scripts'),
    ],
    hiddenimports=[
        'yt_dlp',
        'yt_dlp.extractor',
        'yt_dlp.extractor.bilibili',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'unittest', 'test', 'pydoc', 'PIL', 'numpy', 'cv2'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='BilibiliDownloader',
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
    icon=None,
)
