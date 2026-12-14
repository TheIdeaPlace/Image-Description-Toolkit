@echo off
echo ========================================================================
echo Building ImageDescriber (wxPython Version) for Windows
echo ========================================================================
echo.

REM ----------------------------------------------------------------------------
REM Activate THIS app's .winenv. Do not restore the "if not defined VIRTUAL_ENV"
REM guard that used to wrap this block.
REM
REM builditall_wx.bat calls the three sub-builds from a single cmd session, and
REM none of them deactivate. build_idt.bat runs first and leaves idt\.winenv
REM active, so the guard was false by the time control reached here and this
REM app's environment was never activated: ImageDescriber was built against the
REM CLI venv, which has PyInstaller but no wxPython. The "import wx" check below
REM then failed and pip installed wxPython into idt\.winenv -- polluting the CLI
REM environment while imagedescriber\.winenv stayed empty.
REM
REM CI never caught it: a fresh runner has no .winenv at all, so the "exist"
REM branch is false there and everything builds against system Python, which
REM has the full requirements.txt installed. The bug only reproduces on a
REM developer machine. Diagnosed 2026-08-13.
REM
REM Re-activating over an already-active venv is safe: activate.bat does
REM "if defined _OLD_VIRTUAL_PATH set PATH=%_OLD_VIRTUAL_PATH%" before
REM prepending its own Scripts, so activations replace rather than stack.
REM ----------------------------------------------------------------------------
if exist ".winenv\Scripts\activate.bat" (
    echo Activating .winenv...
    call .winenv\Scripts\activate.bat
    set VENV_ACTIVATED=1
) else (
    echo WARNING: .winenv not found. Run winsetup.bat first.
    echo Proceeding with system Python...
)
echo.

REM Clean PyInstaller cache for fresh build
echo Cleaning PyInstaller cache...
python -c "import shutil; from pathlib import Path; cache_dir = Path.home() / 'AppData' / 'Local' / 'pyinstaller'; shutil.rmtree(cache_dir, ignore_errors=True); print(f'Cleaned: {cache_dir}')"
echo.

REM ----------------------------------------------------------------------------
REM The dependency checks below are deliberately flat. cmd discards the exit code
REM of an "exit /b N" issued from a block nested inside another block, so
REM
REM     if errorlevel 1 ( pip install X
REM                       if errorlevel 1 ( exit /b 1 ) )
REM
REM would print "ERROR: Failed to install" and still report success to
REM builditall_wx.bat, which would then try to build against a missing
REM dependency and blame something else. Verified 2026-07-28; see
REM pytest_tests/unit/test_batch_script_syntax.py.
REM ----------------------------------------------------------------------------

REM Check if PyInstaller is installed
python -c "import PyInstaller" 2>nul
if not errorlevel 1 goto :have_pyinstaller
echo PyInstaller not found. Installing...
pip install pyinstaller
if errorlevel 1 (
    echo ERROR: Failed to install PyInstaller.
    exit /b 1
)
echo.
:have_pyinstaller

REM Check if wxPython is installed
python -c "import wx" 2>nul
if not errorlevel 1 goto :have_wxpython
echo wxPython not found. Installing dependencies...
pip install -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install dependencies.
    exit /b 1
)
echo.
:have_wxpython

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

REM Create output directory
if not exist "dist" mkdir dist

REM Get absolute paths to required directories
set SCRIPTS_DIR=%cd%\..\scripts
set SHARED_DIR=%cd%\..\shared

REM Check if required directories exist
if not exist "%SCRIPTS_DIR%" (
    echo ERROR: Scripts directory not found at: %SCRIPTS_DIR%
    echo.
    echo ImageDescriber requires access to scripts directory.
    echo.
    exit /b 1
)

if not exist "%SHARED_DIR%" (
    echo ERROR: Shared directory not found at: %SHARED_DIR%
    echo.
    echo ImageDescriber requires access to shared utilities in shared/
    echo.
    exit /b 1
)

echo Scripts directory found: %SCRIPTS_DIR%
echo Shared directory found: %SHARED_DIR%
echo Building ImageDescriber with wxPython and bundled dependencies...
echo.

REM Build using the spec file
pyinstaller imagedescriber_wx.spec --clean --noconfirm

if errorlevel 1 (
    echo.
    echo ========================================================================
    echo BUILD FAILED
    echo ========================================================================
    exit /b 1
)

echo.
echo ========================================================================
echo BUILD SUCCESSFUL
echo ========================================================================
echo Executable created: dist\ImageDescriber\ImageDescriber.exe ^(with its imagedescriber-lib folder^)
echo.
