@echo off
chcp 65001 >nul
REM==============================================================================
REM start_thoughtmachine.bat
REM
REM  SYNCED with start_thoughtmachine.sh - keep in agreement.
REM  If you edit this file, mirror the same change in the shell script.
REM  This file is intentionally pure ASCII (every byte <= 0x7F) so it renders
REM  correctly on any Windows code page.
REM==============================================================================
REM Single-window launcher for ThoughtMachine Web UI  (like the Linux script).
REM
REM  Pre-requisite: run install_thoughtmachine.bat first.
REM
REM  Usage:
REM    start_thoughtmachine.bat                        Production (DEFAULT)
REM    start_thoughtmachine.bat --dev                  Development (Vite hot-reload)
REM    start_thoughtmachine.bat --rebuild-frontend     ... rebuild dist/ even if unchanged
REM
REM  --prod / -p are accepted as no-op compatibility aliases.
REM  TM_SKIP_FRONTEND_BUILD=1 never builds (serves an existing dist/ only).
REM==============================================================================

setlocal enabledelayedexpansion

set "SCRIPT_DIR=%~dp0"
set "VENV_DIR=%SCRIPT_DIR%.venv"
set "TM_PYTHON=%VENV_DIR%\Scripts\python.exe"
set "FRONTEND_DIR=%SCRIPT_DIR%web_ui\frontend"

REM -- Parse flags FIRST so --help or a bad argument never kills running servers -
set "DEV_MODE=false"
set "FORCE_FRONTEND_BUILD=false"
:parse_args
if "%~1"=="" goto :args_done
set "TM_ARG_OK="
if /i "%~1"=="--dev" (
    set "DEV_MODE=true"
    set "TM_ARG_OK=true"
)
if /i "%~1"=="-d" (
    set "DEV_MODE=true"
    set "TM_ARG_OK=true"
)
if /i "%~1"=="--prod" (
    set "DEV_MODE=false"
    set "TM_ARG_OK=true"
)
if /i "%~1"=="-p" (
    set "DEV_MODE=false"
    set "TM_ARG_OK=true"
)
if /i "%~1"=="--rebuild-frontend" (
    set "FORCE_FRONTEND_BUILD=true"
    set "TM_ARG_OK=true"
)
if /i "%~1"=="--help" goto :show_help
if /i "%~1"=="-h" goto :show_help
if not defined TM_ARG_OK (
    echo [x] Unknown argument: %~1
    echo(
    echo   Usage: %~nx0 [--dev] [--rebuild-frontend]
    echo   Run "%~nx0 --help" for details.
    echo(
    pause
    exit /b 1
)
shift
goto :parse_args

:args_done
if defined TM_FORCE_FRONTEND_BUILD set "FORCE_FRONTEND_BUILD=true"

REM Kill leftover processes before starting
call "%~dp0kill_thoughtmachine.bat" >nul 2>&1

REM -- Check venv ---------------------------------------------------------------
if not exist "%VENV_DIR%\Scripts\activate.bat" (
    echo [x] Virtual environment not found at %VENV_DIR%
    echo(
    echo   Run the install script first:
    echo     install_thoughtmachine.bat
    pause
    exit /b 1
)

REM Activate venv - also sets VIRTUAL_ENV, PROMPT etc.
call "%VENV_DIR%\Scripts\activate.bat"

echo ============================================
echo   ThoughtMachine - Starting Web UI
echo ============================================
echo(

REM -- Diagnostic: verify Python & fastapi --------------------------------------
echo   Python:    "%TM_PYTHON%"
"%TM_PYTHON%" -c "import fastapi; print('  fastapi OK: v' + fastapi.__version__)" 2>&1
if errorlevel 1 (
    echo   [!!] fastapi NOT found in this venv!
    echo   Run:  "%TM_PYTHON%" -m pip install -r "%SCRIPT_DIR%requirements.txt"
    pause
    exit /b 1
)
echo(

if /i "%DEV_MODE%"=="true" goto :dev_mode

REM ============================================================================
REM  Production mode (DEFAULT) - gated rebuild, then serve from dist/
REM ============================================================================

echo   Mode:    PRODUCTION (serves the built bundle from dist/)
echo   Server:  http://127.0.0.1:8000
echo   Stop:    Ctrl+C
echo(

REM -- TM_SKIP_FRONTEND_BUILD=1: never build, only serve an existing bundle -----
if not "%TM_SKIP_FRONTEND_BUILD%"=="1" goto :prod_build
echo   TM_SKIP_FRONTEND_BUILD=1 - skipping the frontend build.
if exist "%FRONTEND_DIR%\dist\index.html" goto :serve_prod
echo [x] TM_SKIP_FRONTEND_BUILD=1 skips the frontend build, but the bundle is
echo     missing: %FRONTEND_DIR%\dist\index.html
echo(
echo   Fix one of these:
echo     1. Unset TM_SKIP_FRONTEND_BUILD and restart this launcher, or
echo     2. Build the bundle once:  cd /d "%FRONTEND_DIR%" ^&^& npm run build
echo(
pause
exit /b 1

:prod_build
REM -- Find npm (needed for the frontend build) --------------------------------
set "TM_NPM_CMD="
where npm >nul 2>&1
if errorlevel 1 goto :no_npm
for /f "usebackq delims=" %%p in (`where npm.cmd 2^>nul`) do if not defined TM_NPM_CMD set "TM_NPM_CMD=%%p"
if not defined TM_NPM_CMD for /f "usebackq delims=" %%p in (`where npm`) do if not defined TM_NPM_CMD set "TM_NPM_CMD=%%p"
if not defined TM_NPM_CMD goto :no_npm
echo   npm:    %TM_NPM_CMD%

REM -- Verify frontend build prerequisites -------------------------------------
if not exist "%FRONTEND_DIR%\package.json" goto :no_package_json
if exist "%FRONTEND_DIR%\node_modules\" goto :prod_gate

echo   [WARNING] node_modules not found - running npm install...
pushd "%FRONTEND_DIR%"
call "%TM_NPM_CMD%" install
if errorlevel 1 goto :prod_install_failed
popd
echo   [+] npm packages installed
echo(

:prod_gate
REM -- Frontend build gate -----------------------------------------------------
REM Rebuild dist/ only when the frontend inputs changed.  Mirrors the shell
REM launcher: scripts/frontend_build_gate.py decides, `stamp` records the hash
REM only after a successful build.  --rebuild-frontend / TM_FORCE_FRONTEND_BUILD
REM force a rebuild (same as the .sh).  A change of BUILD TOOLING is tracked by
REM bumping SCHEMA in the gate script, not by the hash.
REM The gate output is read back through a TEMP FILE: a backquote `for /f`
REM command line cannot carry the quoted paths the gate needs.
set "GATE=%SCRIPT_DIR%scripts\frontend_build_gate.py"
set "BUILD_CMD=npm run build"
set "FORCE_ARG="
if /i "%FORCE_FRONTEND_BUILD%"=="true" set "FORCE_ARG=--force"
if defined TM_FORCE_FRONTEND_BUILD set "FORCE_ARG=--force"

set "GATEFILE=%TEMP%\tm_frontend_gate_%RANDOM%%RANDOM%.txt"
set "GATE_LINE="
if not exist "%GATE%" goto :prod_gate_decide
"%TM_PYTHON%" "%GATE%" check --frontend-dir "%FRONTEND_DIR%" --build-cmd "%BUILD_CMD%" %FORCE_ARG% > "%GATEFILE%" 2>nul
for /f "usebackq delims=" %%L in ("%GATEFILE%") do set "GATE_LINE=%%L"
del "%GATEFILE%" >nul 2>&1

:prod_gate_decide
set "NEED_BUILD=true"
if not defined GATE_LINE (
    echo   [i] Frontend build gate produced no decision - building to be safe.
) else (
    echo !GATE_LINE! | findstr /c:"TM_FRONTEND_DECISION=skip" >nul 2>&1
    if not errorlevel 1 (
        echo   Frontend up to date, skipping build.
        set "NEED_BUILD=false"
    )
)

if not "!NEED_BUILD!"=="true" goto :serve_prod

echo   Building the production frontend bundle ...
echo(
pushd "%FRONTEND_DIR%"
call "%TM_NPM_CMD%" run build
if errorlevel 1 goto :prod_build_failed
popd
if exist "%GATE%" (
    "%TM_PYTHON%" "%GATE%" stamp --frontend-dir "%FRONTEND_DIR%" --build-cmd "%BUILD_CMD%" >nul
    if errorlevel 1 echo   [WARNING] could not write the frontend build stamp; the next run will rebuild.
)
echo(

:serve_prod
cd /d "%SCRIPT_DIR%"
echo   ^> Starting ThoughtMachine ^(production, port 8000^)...
echo   ^> Press Ctrl+C in this window to stop.
echo(
"%TM_PYTHON%" -m web_ui.backend.server --serve-frontend
set "TM_EXIT=%ERRORLEVEL%"

REM -- Cleanup after backend exits ---------------------------------------------
REM  Same contract as the dev path: the cleanup runs on the normal exit path and
REM  the launcher returns the BACKEND exit code, not the kill script status.
call "%~dp0kill_thoughtmachine.bat" >nul 2>&1
pause
exit /b %TM_EXIT%

REM ============================================================================
REM  Development mode (hot-reload via Vite)
REM ============================================================================
:dev_mode

echo   Mode:    DEVELOPMENT (hot-reload enabled)
echo(
echo   Frontend: http://127.0.0.1:5173  ^<-^< USE THIS URL
echo   Backend:  http://127.0.0.1:8000   ^(API only, not the app^)
echo   Stop:    Ctrl+C
echo(

REM -- Pre-flight checks for Vite ----------------------------------------------
if not exist "%FRONTEND_DIR%\" goto :dev_no_frontend_dir
if not exist "%FRONTEND_DIR%\package.json" goto :dev_no_package_json
if exist "%FRONTEND_DIR%\node_modules\" goto :dev_vite_bin

echo   [WARNING] node_modules not found - frontend dependencies not installed.
echo   Running npm install for you...
echo(
set "TM_NPM_CMD="
for /f "usebackq delims=" %%p in (`where npm.cmd 2^>nul`) do if not defined TM_NPM_CMD set "TM_NPM_CMD=%%p"
if not defined TM_NPM_CMD for /f "usebackq delims=" %%p in (`where npm`) do if not defined TM_NPM_CMD set "TM_NPM_CMD=%%p"
if not defined TM_NPM_CMD goto :no_npm
pushd "%FRONTEND_DIR%"
call "%TM_NPM_CMD%" install
if errorlevel 1 goto :dev_install_failed
popd
echo   [+] npm packages installed
echo(

:dev_vite_bin
REM -- Verify Vite binary exists -----------------------------------------------
if not exist "%FRONTEND_DIR%\node_modules\.bin\vite.cmd" (
    if not exist "%FRONTEND_DIR%\node_modules\vite\bin\vite.js" (
        echo [ERROR] Vite binary not found in node_modules.
        echo   The npm install may have failed or was interrupted.
        echo   Try:  cd /d "%FRONTEND_DIR%" ^&^& npm install
        pause
        exit /b 1
    )
)

REM -- Start Vite as a background child of THIS console -------------------------
REM  It shares this console, so Ctrl+C is delivered to it exactly like it is to
REM  the backend: the node.exe behind vite.cmd dies with the launcher instead of
REM  surviving in a separate window. The old launcher gave Vite a console of
REM  its own, which this Ctrl+C never reached.
REM  Its output is interleaved with the backend output in this window.
echo   ^> Starting Vite dev server ^(port 5173^) in this window...
start "" /b /d "%FRONTEND_DIR%" cmd /c ""%FRONTEND_DIR%\node_modules\.bin\vite.cmd" --host 127.0.0.1"

REM -- Wait for port 5173 (up to 15 s) ----------------------------------------
echo   ^> Waiting for Vite to start...
set VITE_READY=
for /l %%i in (1,1,15) do (
    REM Use PowerShell to check TCP connection state (works on Win8+)
    powershell -Command "Get-NetTCPConnection -LocalPort 5173 -ErrorAction SilentlyContinue | Where-Object { $_.State -eq 'Listen' }" >nul 2>&1
    if not errorlevel 1 (
        set VITE_READY=1
        goto :vite_ready
    )
    REM 1-second delay if not ready yet
    ping -n 2 127.0.0.1 >nul 2>&1
)
:vite_ready
if defined VITE_READY (
    echo   ^> Vite is ready on http://127.0.0.1:5173
) else (
    echo(
    echo  [WARNING] Vite may not have started in time.
    echo   Check the Vite output in this window for errors.
    echo   If it closed, try manually:
    echo     cd /d "%FRONTEND_DIR%"
    echo     node_modules\.bin\vite.cmd
    echo(
)

REM -- Start backend in foreground ---------------------------------------------
REM Ctrl+C goes directly to Python, which handles it gracefully
REM (saves session, runs cleanup handlers), then exits.
REM After Python exits, the batch file continues to clean up Vite.
echo   ^> Starting backend server ^(port 8000^)...
echo   ^> Press Ctrl+C in this window to stop all servers.
echo(
cd /d "%SCRIPT_DIR%"
"%TM_PYTHON%" -m web_ui.backend.server
set "TM_EXIT=%ERRORLEVEL%"

REM -- Cleanup after backend exits ---------------------------------------------
REM  Runs on EVERY exit path the batch still controls (normal exit, backend
REM  crash, Ctrl+C answered with N). Ctrl+C itself reaches Vite directly now
REM  that Vite shares this console, so the cleanup below is the belt-and-braces
REM  sweep that also catches a Vite whose port was still held.
echo(
echo   ^> Backend stopped. Shutting down Vite...
call "%~dp0kill_thoughtmachine.bat" >nul 2>&1
echo(
echo   ^> All servers stopped. You may close this window.
pause
exit /b %TM_EXIT%

REM ============================================================================
REM  Error handlers
REM ============================================================================
:no_npm
echo   [x] npm not found in PATH
echo(
echo   The frontend dependencies and the production build need Node.js.
echo   Make sure Node.js is installed, then restart this launcher.
echo   If you just installed Node.js, start a new terminal.
echo(
pause
exit /b 1

:no_package_json
echo   [x] Frontend source not found at %FRONTEND_DIR%
echo   Run install_thoughtmachine.bat first.
pause
exit /b 1

:prod_install_failed
popd
echo   [FAIL] npm install failed.
pause
exit /b 1

:prod_build_failed
popd
echo   [FAIL] production build failed.
pause
exit /b 1

:dev_install_failed
popd
echo(
echo [FAIL] npm install failed. Try running manually:
echo   cd /d "%FRONTEND_DIR%"
echo   npm install
pause
exit /b 1

:dev_no_frontend_dir
echo [ERROR] Frontend directory not found at:
echo   %FRONTEND_DIR%
echo(
echo   Make sure you ran install_thoughtmachine.bat first.
echo   If the directory exists elsewhere, edit FRONTEND_DIR in this script.
pause
exit /b 1

:dev_no_package_json
echo [ERROR] package.json not found in frontend directory:
echo   %FRONTEND_DIR%
echo(
echo   The installation appears incomplete. Run install_thoughtmachine.bat again.
pause
exit /b 1

REM ============================================================================
REM  Help
REM ============================================================================
:show_help
echo Usage: %~nx0 [--dev] [--rebuild-frontend]
echo(
echo   No flags  Production mode (DEFAULT): builds the bundle only if the
echo             frontend sources changed, then serves it from dist/ at
echo             http://127.0.0.1:8000
echo   --dev, -d Development mode: Vite dev server with hot-reload at
echo             http://127.0.0.1:5173 (backend API on http://127.0.0.1:8000)
echo   --prod, -p Accepted for compatibility - production is the default
echo   --rebuild-frontend
echo             Rebuild the production bundle even if the inputs are unchanged
echo             (same as setting TM_FORCE_FRONTEND_BUILD=1)
echo   --help, -h Show this help
echo(
echo   Environment:
echo     TM_SKIP_FRONTEND_BUILD=1   Never build; serve an existing dist/ only
echo     TM_FORCE_FRONTEND_BUILD=1  Same as --rebuild-frontend
pause
exit /b 0
