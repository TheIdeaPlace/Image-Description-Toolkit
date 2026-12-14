# -*- mode: python ; coding: utf-8 -*-

import re
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files

# Get the project root (parent of imagedescriber/)
project_root = Path(SPECPATH).parent

# app-kit's package data: apps.json (soundschemes) and ai/prices.json (ai.prices).
appkit_datas = collect_data_files('theideaplace_appkit')

# Collect all wxPython files
wx_datas, wx_binaries, wx_hiddenimports = collect_all('wx')

# Collect all OpenCV files (needed for macOS .dylib dependencies)
cv2_datas, cv2_binaries, cv2_hiddenimports = collect_all('cv2')

# Conditionally collect mlx-vlm and mlx (macOS Apple Silicon only)
# mlx-vlm must be installed in the build venv: pip install mlx-vlm
import sys as _sys
if _sys.platform == 'darwin':
    try:
        mlx_vlm_datas, mlx_vlm_binaries, mlx_vlm_hiddenimports = collect_all('mlx_vlm')
    except Exception:
        mlx_vlm_datas, mlx_vlm_binaries, mlx_vlm_hiddenimports = [], [], []
    try:
        # collect_all('mlx') includes libmlx.dylib (Metal framework) and all mlx submodules
        mlx_datas, mlx_binaries, mlx_hiddenimports = collect_all('mlx')
    except Exception:
        mlx_datas, mlx_binaries, mlx_hiddenimports = [], [], []
    try:
        # torch (CPU-only) is required by transformers processor layer for some
        # models (e.g. Phi-3.5-Vision) even though inference runs on Metal via MLX.
        torch_datas, torch_binaries, torch_hiddenimports = collect_all('torch')
    except Exception:
        torch_datas, torch_binaries, torch_hiddenimports = [], [], []
else:
    mlx_vlm_datas, mlx_vlm_binaries, mlx_vlm_hiddenimports = [], [], []
    mlx_datas, mlx_binaries, mlx_hiddenimports = [], [], []
    torch_datas, torch_binaries, torch_hiddenimports = [], [], []

a = Analysis(
    [str(project_root / 'imagedescriber' / 'imagedescriber_wx.py')],
    pathex=[
        str(project_root),
        str(project_root / 'imagedescriber'),
        str(project_root / 'shared'),
    ],
    binaries=wx_binaries + cv2_binaries + mlx_vlm_binaries + mlx_binaries + torch_binaries,
    datas=[
        (str(project_root / 'scripts' / '*.json'), 'scripts'),
        (str(project_root / 'VERSION'), '.'),
    ] + wx_datas + cv2_datas + mlx_vlm_datas + mlx_datas + torch_datas + appkit_datas,
    hiddenimports=[
        # jaraco packages required by pkg_resources (setuptools >= 75)
        'jaraco', 'jaraco.text', 'jaraco.functools', 'jaraco.context',
        'jaraco.collections',
        'wx.adv',
        'wx.lib.newevent',
        'shared.wx_common',
        'shared.number_entry',      # number fields in Configure and the dialogs (#405, #406)
        'shared',
        # Names controls for VoiceOver through NSAccessibility. Without it in
        # the bundle the macOS build starts with every text box, list and
        # picker unlabelled -- and the import is a hard failure at startup, so
        # leaving it out is loud rather than silent.
        'shared.mac_accessibility',
        'mac_accessibility',
        'imagedescriber.ai_providers',
        'imagedescriber.data_models',
        'imagedescriber.dialogs_wx',
        'imagedescriber.workers_wx',
        'imagedescriber.chat_window_wx',  # Chat with Image feature
        'imagedescriber.viewer_components', # Viewer components
        'imagedescriber.prompt_editor_dialog',
        'imagedescriber.configure_dialog',
        'imagedescriber.download_dialog',  # URL download dialog
        'imagedescriber.batch_progress_dialog',  # Phase 3: Batch progress dialog
        'imagedescriber.workspace_stats_dialog',  # Workspace Statistics dialog
        'imagedescriber.workspace_manager',  # .idtw bundle save/load
        'ai_providers',
        'data_models',
        'dialogs_wx',
        'workers_wx',
        'chat_window_wx',  # Chat with Image feature
        'prompt_editor_dialog',  # Integrated PromptEditor
        'configure_dialog',  # Integrated IDTConfigure
        'download_dialog',  # URL download dialog (frozen mode)
        'batch_progress_dialog',  # Phase 3: Batch progress dialog (frozen mode)
        'workspace_stats_dialog',  # Workspace Statistics dialog (frozen mode)
        'workspace_manager',  # .idtw bundle save/load (frozen bare name)
        # idt_core package — EXIF context injection, Save/Import idt Project, XMP embed
        'idt_core',
        'idt_core.project',
        'idt_core.image_item',
        'idt_core.workspace',
        'idt_core.logger',
        'idt_core.gui_bridge',
        'idt_core.pipeline',
        'idt_core.scanner',
        'idt_core.metadata',
        'idt_core.embedder',
        'idt_core.exporter',
        'idt_core.config',
        'idt_core.config_loader',
        'idt_core.app_replaced',   # "quit and reopen" after an install over the running app
        'idt_core.converter',
        'idt_core.updater',
        'idt_core.progress',
        'idt_core.downloader',
        'idt_core.gallery_exporter',
        # Takes ImageDescriber's usage line off text leaving the app.
        'idt_core.description_text',
        'idt_core.video',
        'idt_core.providers',
        'idt_core.providers.base',
        'idt_core.providers.apple',
        'idt_core.providers.claude',
        'idt_core.providers.claude_code',
        'idt_core.providers.codex',
        'idt_core.providers.windows_ai',
        'idt_core.providers.ollama',
        'idt_core.providers.openai_provider',
        # Capability registry — replaces the deleted models/provider_configs.py.
        # chat_window_wx imports it at module scope for the Attach Files button,
        # so a missing entry here breaks chat in frozen builds only.
        'idt_core.providers.registry',
        # Model catalog + its disk cache. Reached through function-level
        # imports (registry.model_limits, ai_providers, the model pickers) and,
        # for model_display_name, module-level ones in the windows; listed so
        # the function-level paths are collected either way.
        'idt_core.providers.catalog',
        # Price table for the batch window's cost meter.
        'idt_core.pricing',
        'idt_core.providers.model_cache',
        # Chat engine — chat_window_wx runs on this now that
        # ChatProcessingWorker is gone. Enumerated one by one to match this
        # file's convention; a missing entry fails only in the frozen build.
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
        'idt_core.keys',
        'idt_core.key_check',   # Configure > API Keys > Test Key
        'idt_core.generation',
        # Shared wx bridge between the engine and the UI thread, used by both
        # this app and the standalone chat client.
        'shared.chat_worker_wx',
        'chat_worker_wx',
        # app-kit (TheIdeaPlace/app-kit): the Claude Code provider's claude lookup,
        # child environment, sign-in check and process tree; the Codex provider's
        # codex lookup, sign-in check and model list (codex app-server).
        'theideaplace_appkit',
        'theideaplace_appkit.cli_agents',
        'theideaplace_appkit.codex_app_server',
        # idt_core.keys and idt_core.pricing (app-kit#51): keys, the system's
        # credential store, and the shared price table (prices.json, in appkit_datas).
        'theideaplace_appkit.ai',
        'theideaplace_appkit.ai.keys',
        'theideaplace_appkit.ai.secrets',
        'theideaplace_appkit.ai.prices',
        'ollama',
        'openai',
        'anthropic',
        'cv2',
        'PIL',
        'pillow_heif',
        'requests',  # Required for geocoding and URL downloads
        'urllib3',  # Dependency of requests
        'charset_normalizer',  # Dependency of requests
        'certifi',  # Dependency of requests
        'idna',  # Dependency of requests
        'bs4',  # BeautifulSoup4 for URL downloads
        'bs4.builder',
        'bs4.builder._htmlparser',
        'bs4.builder._lxml',
        'soupsieve',  # BeautifulSoup dependency
        # MLX / Apple Metal (macOS Apple Silicon only — no-op on Windows)
        'mlx_vlm',
        'mlx',
        'mlx.core',
        'mlx.nn',
        'mlx.nn.layers',
        'transformers',
        'transformers.models.auto',
        # Qwen2-VL modules (for mlx-community/Qwen2-VL-2B model)
        'transformers.models.qwen2_vl',
        'transformers.models.qwen2_vl.configuration_qwen2_vl',
        'transformers.models.qwen2_vl.image_processing_qwen2_vl',
        'transformers.models.qwen2_vl.image_processing_qwen2_vl_fast',
        'transformers.models.qwen2_vl.modeling_qwen2_vl',
        'transformers.models.qwen2_vl.processing_qwen2_vl',
        'transformers.models.qwen2_vl.video_processing_qwen2_vl',
        # Qwen2.5-VL modules (for mlx-community/Qwen2.5-VL-3B and 7B models)
        'transformers.models.qwen2_5_vl',
        'transformers.models.qwen2_5_vl.configuration_qwen2_5_vl',
        'transformers.models.qwen2_5_vl.modeling_qwen2_5_vl',
        'transformers.models.qwen2_5_vl.processing_qwen2_5_vl',
        # LLaVA modules — kept for potential future use, currently broken with
        # transformers 5.x (patch_size NoneType in LLaVA processor)
        'transformers.models.llava',
        'transformers.models.llava.configuration_llava',
        'transformers.models.llava.modeling_llava',
        'transformers.models.llava.processing_llava',
        # Phi-3 modules (for mlx-community/phi-3.5-vision-instruct-4bit)
        'transformers.models.phi3',
        'transformers.models.phi3.configuration_phi3',
        'transformers.models.phi3.modeling_phi3',
        # Gemma3 modules (for mlx-community/gemma-3-4b-it-qat-4bit)
        'transformers.models.gemma3',
        'transformers.models.gemma3.configuration_gemma3',
        'transformers.models.gemma3.modeling_gemma3',
        'transformers.models.gemma3.processing_gemma3',
        'transformers.models.gemma3.image_processing_gemma3',
        'transformers.models.gemma3.image_processing_gemma3_fast',
        # Idefics3 / SmolVLM modules (for mlx-community/SmolVLM-Instruct-4bit)
        'transformers.models.idefics3',
        'transformers.models.idefics3.configuration_idefics3',
        'transformers.models.idefics3.modeling_idefics3',
        'transformers.models.idefics3.processing_idefics3',
        'transformers.models.idefics3.image_processing_idefics3',
        'transformers.models.idefics3.image_processing_idefics3_fast',
        # MLLama modules (for mlx-community/Llama-3.2-11B-Vision-Instruct-4bit)
        'transformers.models.mllama',
        'transformers.models.mllama.configuration_mllama',
        'transformers.models.mllama.modeling_mllama',
        'transformers.models.mllama.processing_mllama',
        'transformers.models.mllama.image_processing_mllama',
        'transformers.models.mllama.image_processing_mllama_fast',
        # PyTorch — CPU-only, required by transformers processor layer for LLaVA/Phi models
        'torch',
        'torchvision',
        'huggingface_hub',
        'safetensors',
        'sentencepiece',
        'tokenizers',
    ] + wx_hiddenimports + cv2_hiddenimports + mlx_vlm_hiddenimports + mlx_hiddenimports + torch_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=['hooks/rthooks/pyi_rth_pkgres.py'],
    excludes=['setuptools', 'pip'],  # Prevent pyi_rth_setuptools bootstrap crash
    noarchive=False,
)

pyz = PYZ(a.pure)

_exe_options = dict(
    name='ImageDescriber',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

if sys.platform == 'win32':
    # Folder build on Windows: dist/ImageDescriber/ImageDescriber.exe plus
    # ImageDescriber/imagedescriber-lib/. As a one-file exe it showed "Failed to
    # remove temporary directory" on every close and left a %TEMP%\_MEIxxxxxx
    # folder behind (see idt.spec).
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True,
              contents_directory='imagedescriber-lib', **_exe_options)
    coll = COLLECT(exe, a.binaries, a.datas,
                   strip=False, upx=False, upx_exclude=[], name='ImageDescriber')
else:
    # onefile mode on macOS (PyInstaller warns it's deprecated with .app
    # bundles, but it works, and the signing scripts expect it)
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], **_exe_options)

# Read version from VERSION file
version_file = project_root / 'VERSION'
version = '4.0.0'  # Fallback
if version_file.exists():
    version_text = version_file.read_text().strip()
    # Extract just the numeric version (e.g. "4.0.0Beta1 bld050" -> "4.0.0").
    # A previous rstrip('Beta1234567890') also ate the trailing digit of a plain
    # version, so "4.5.0" became "4.5." and CFBundleShortVersionString was invalid.
    match = re.match(r'\d+(?:\.\d+)*', version_text)
    version = match.group(0) if match else '4.0.0'

# macOS .app bundle
if sys.platform == 'darwin':
    app = BUNDLE(
        exe,
        name='ImageDescriber.app',
        icon=None,
        bundle_identifier='com.imagedescriber.app',
        version=version,
        info_plist={
            'CFBundleShortVersionString': version,
            'CFBundleVersion': version_text if version_file.exists() else version,
            'NSPrincipalClass': 'NSApplication',
            'NSHighResolutionCapable': 'True',
        },
    )
