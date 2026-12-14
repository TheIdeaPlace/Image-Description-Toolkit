@echo off
REM Build IDT CLI for Windows
REM Run this from the idt directory

echo Building IDT CLI...
echo.

REM Activate this app's own .winenv (skipped gracefully when not present, e.g. CI).
REM
REM Deliberately NOT guarded by "if not defined VIRTUAL_ENV". builditall_wx.bat
REM runs all three sub-builds in one cmd session and none of them deactivate, so
REM such a guard makes the FIRST venv activated win for the whole run: every
REM later app is built against the wrong interpreter. Re-activating is safe --
REM venv's activate.bat restores %_OLD_VIRTUAL_PATH% before prepending, so the
REM activations do not stack. See build_imagedescriber_wx.bat for the full note.
if exist ".winenv\Scripts\activate.bat" (
    call .winenv\Scripts\activate.bat
) else (
    echo WARNING: .winenv not found. Proceeding with system Python...
)

REM This app's requirements, app-kit among them (quick when already installed).
pip install -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install dependencies.
    exit /b 1
)
REM app-kit (theideaplace_appkit.cli_agents), pinned in requirements.txt. PyInstaller only
REM logs a missing hidden import, so a build without it "succeeds" and the app loses
REM Claude Code (and, before it moved, the Claude API's image fitting). Check it here.
python -c "import theideaplace_appkit.cli_agents" 2>nul
if not errorlevel 1 goto :have_appkit
echo app-kit not found. Installing dependencies...
pip install -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install dependencies.
    exit /b 1
)
python -c "import theideaplace_appkit.cli_agents" 2>nul
if errorlevel 1 (
    echo ERROR: theideaplace_appkit.cli_agents still can't be imported.
    echo An older app-kit may be installed. Run: pip install --force-reinstall -r requirements.txt
    exit /b 1
)
:have_appkit

REM Clean PyInstaller cache for a fresh build (same as imagedescriber build)
python -c "import shutil; from pathlib import Path; cache_dir = Path.home() / 'AppData' / 'Local' / 'pyinstaller'; shutil.rmtree(cache_dir, ignore_errors=True); print(f'Cleaned: {cache_dir}')"
echo.

REM Run PyInstaller with --clean to force full recompile (no stale bytecode)
pyinstaller --clean --noconfirm idt.spec

if errorlevel 1 (
    echo.
    echo Build FAILED!
    exit /b 1
)

echo.
echo ========================================
echo Build complete!
echo Executable: dist\idt\idt.exe ^(with its idt-lib folder^)
echo ========================================
