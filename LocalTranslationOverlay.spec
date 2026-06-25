# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

project_root = Path.cwd()
config_dir = project_root / 'config'
whisper_dir = project_root / 'whisper.cpp'

block_cipher = None


datas = [
        ('LICENSE', '.'),
        ('THIRD_PARTY_NOTICES.md', '.'),
        (str(config_dir / 'default_settings.json'), 'config'),
        (str(config_dir / 'dependency_manifest.json'), 'config'),
    ]
if whisper_dir.exists():
    for path in whisper_dir.rglob('*'):
        if path.is_file():
            datas.append((str(path), str(path.parent.relative_to(project_root))))

a = Analysis(
    ['main.py'],
    pathex=[str(project_root)],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='LocalTranslationOverlay',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='LocalTranslationOverlay',
)
