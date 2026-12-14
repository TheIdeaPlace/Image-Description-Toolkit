# -*- mode: python ; coding: utf-8 -*-
"""
IDT CLI v4.5 - PyInstaller Spec File

Builds the new unified CLI (cli/main.py) with all 13 commands powered by idt_core.

Directory structure (relative to idt/ where this spec lives):
  ../cli/         - New CLI entry point and guide wizard
  ../idt_core/    - Core engine (pipeline, providers, metadata, embed, etc.)
  ../scripts/     - JSON config files only (image_describer_config.json, etc.)

PyInstaller is run from the idt/ directory by build_idt.bat.
"""

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules
import sys as _sys

# app-kit's package data: apps.json (soundschemes) and ai/prices.json (ai.prices).
appkit_datas = collect_data_files('theideaplace_appkit')

# BeautifulSoup4 — used by idt_core.downloader
bs4_datas, bs4_binaries, bs4_hiddenimports = collect_all('bs4')

# OpenCV — used by idt_core.video for frame extraction
try:
    cv2_datas, cv2_binaries, cv2_hiddenimports = collect_all('cv2')
except Exception:
    cv2_datas, cv2_binaries, cv2_hiddenimports = [], [], []

# macOS Apple Silicon only — no-op on Windows
if _sys.platform == 'darwin':
    try:
        mlx_vlm_datas, mlx_vlm_binaries, mlx_vlm_hiddenimports = collect_all('mlx_vlm')
    except Exception:
        mlx_vlm_datas, mlx_vlm_binaries, mlx_vlm_hiddenimports = [], [], []
    try:
        mlx_datas, mlx_binaries, mlx_hiddenimports = collect_all('mlx')
    except Exception:
        mlx_datas, mlx_binaries, mlx_hiddenimports = [], [], []
else:
    mlx_vlm_datas, mlx_vlm_binaries, mlx_vlm_hiddenimports = [], [], []
    mlx_datas, mlx_binaries, mlx_hiddenimports = [], [], []

a = Analysis(
    ['../cli/main.py'],
    pathex=['..'],          # project root — makes idt_core, cli all importable
    binaries=bs4_binaries + cv2_binaries + mlx_vlm_binaries + mlx_binaries,
    datas=[
        # Config JSON files (resolution chain requires scripts/ subdir in frozen exe)
        ('../scripts/image_describer_config.json', 'scripts'),
        ('../scripts/workflow_config.json', 'scripts'),
        # Version
        ('../VERSION', '.'),
    ] + bs4_datas + cv2_datas + mlx_vlm_datas + mlx_datas + appkit_datas,
    hiddenimports=[
        # ---- New CLI ----
        'cli',
        'cli.main',
        'cli.guide',
        'cli.prompt_use',

        # ---- idt_core engine ----
        'idt_core',
        'idt_core.project',
        'idt_core.pipeline',
        'idt_core.image_item',
        'idt_core.scanner',
        'idt_core.metadata',
        'idt_core.embedder',
        'idt_core.exporter',
        'idt_core.config',
        'idt_core.converter',
        'idt_core.progress',
        'idt_core.downloader',
        'idt_core.video',
        'idt_core.workspace',
        'idt_core.logger',
        'idt_core.providers',
        'idt_core.providers.base',
        'idt_core.providers.apple',
        'idt_core.providers.claude',
        'idt_core.providers.claude_code',
        'idt_core.providers.codex',
        'idt_core.providers.windows_ai',
        'idt_core.providers.ollama',
        'idt_core.providers.openai_provider',
        # Capability registry — imported eagerly by idt_core/providers/__init__.py
        'idt_core.providers.registry',
        # Model catalog + its disk cache. Reached only through function-level
        # imports (registry.model_limits, the pickers), which is exactly the
        # shape hiddenimports exists for.
        'idt_core.providers.catalog',
        # Price table for idt stats.
        'idt_core.pricing',
        'idt_core.providers.model_cache',

        # ---- idt_core new modules ----
        'idt_core.config_loader',
        'idt_core.updater',
        'idt_core.gallery_exporter',
        # Takes ImageDescriber's usage line off text leaving the app.
        'idt_core.description_text',
        'idt_core.keys',
        'idt_core.generation',

        # ---- chat engine (powers `idt chat`) ----
        # Enumerated one by one to match this file's convention. A missing
        # entry here imports fine in dev mode and fails only in the frozen
        # build, which is the hardest place to notice it.
        'idt_core.chat',
        'idt_core.chat.attachments',
        'idt_core.chat.apple',
        'idt_core.chat.claude_code',
        'idt_core.chat.encoding',
        'idt_core.chat.mlx',
        'idt_core.chat.engine',
        'idt_core.chat.errors',
        'idt_core.chat.events',
        'idt_core.chat.messages',
        'idt_core.chat.providers',
        'idt_core.chat.store',
        'idt_core.chat.tokens',
        'idt_core.chat.tools',

        # ---- jaraco (required by pkg_resources / setuptools >= 75) ----
        'jaraco', 'jaraco.text', 'jaraco.functools',
        'jaraco.context', 'jaraco.collections',

        # ---- image / EXIF ----
        'PIL', 'PIL.Image', 'PIL.ImageOps', 'PIL.PngImagePlugin',
        'pillow_heif',
        'piexif', 'piexif.helper',

        # ---- AI providers ----
        'anthropic',
        'anthropic._client',
        'anthropic._base_client',
        'anthropic._models',
        'anthropic._types',
        'anthropic._utils',
        'anthropic._constants',
        'anthropic._exceptions',
        'anthropic.types',
        'anthropic.resources',
        'openai',
        'openai._client',
        'openai._base_client',
        'openai._models',
        'openai._types',
        'openai._utils',
        'openai._constants',
        'openai._exceptions',
        'openai.types',
        'openai.resources',
        'ollama',

        # ---- app-kit (TheIdeaPlace/app-kit): the Claude Code provider's claude
        #      lookup, child environment, sign-in check and process tree; the Codex
        #      provider's codex lookup and model list (codex app-server) ----
        'theideaplace_appkit',
        'theideaplace_appkit.cli_agents',
        'theideaplace_appkit.codex_app_server',
        # idt_core.keys and idt_core.pricing (app-kit#51): keys, the system's
        # credential store, and the shared price table (prices.json, in appkit_datas).
        'theideaplace_appkit.ai',
        'theideaplace_appkit.ai.keys',
        'theideaplace_appkit.ai.secrets',
        'theideaplace_appkit.ai.prices',

        # ---- HTTP / network ----
        'requests', 'requests.adapters', 'requests.packages',
        'urllib3', 'charset_normalizer', 'certifi', 'idna',

        # ---- web scraping (downloader) ----
        'bs4', 'bs4.builder', 'bs4.builder._htmlparser',
        'bs4.builder._lxml', 'soupsieve',

        # ---- video (OpenCV) ----
        'cv2',

        # ---- macOS MLX (no-op on Windows) ----
        'mlx_vlm', 'mlx', 'mlx.core', 'mlx.nn', 'mlx.nn.layers',
    ] + bs4_hiddenimports + cv2_hiddenimports + mlx_vlm_hiddenimports + mlx_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['hooks/rthooks/pyi_rth_pkgres.py'],
    excludes=['setuptools', 'pip'],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

_exe_options = dict(
    name='idt',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

if _sys.platform == 'win32':
    # Folder build on Windows: dist/idt/idt.exe plus dist/idt/idt-lib/.
    # A one-file exe unpacks itself into %TEMP%\_MEIxxxxxx on every start and
    # deletes that folder on exit; if any file in it is still held open, the
    # bootloader shows "Failed to remove temporary directory" and leaves the
    # folder behind. ImageDescriber and IDT Chat hit that on every close.
    # Each app gets its own contents folder so all three share {app} safely.
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True,
              contents_directory='idt-lib', **_exe_options)
    coll = COLLECT(exe, a.binaries, a.datas,
                   strip=False, upx=False, upx_exclude=[], name='idt')
else:
    # macOS stays a single file (the tarball and signing expect one binary).
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], **_exe_options)
