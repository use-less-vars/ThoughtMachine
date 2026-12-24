@echo off
REM==============================================================================
REM kill_thoughtmachine.bat
REM
REM  ! SYNCED with kill_thoughtmachine.sh - keep in agreement.
REM  ! If you edit this file, mirror the same change in the shell script.
REM==============================================================================
REM  Forcefully stop all ThoughtMachine processes.
REM
REM  Kills by OWNER PID of the listening socket, so it does not matter who
REM  started the process - its own window, another console, or the Python
REM  supervisor:
REM    - the Python web backend (port 8000)
REM    - the Vite dev server (ports 5173-5177)
REM  Every owner PID is taken down WITH its children (taskkill /T /F /PID), so
REM  the node.exe behind vite.cmd and any uvicorn workers die with it.
REM
REM  Idempotent, quiet and fast: ONE enumeration pass (no per-port PowerShell
REM  spawn), bounded loops, and no output when nothing is listening.
REM  Safe to run even when nothing is running (errors suppressed).
REM==============================================================================

setlocal enabledelayedexpansion
echo Killing ThoughtMachine processes...

REM -- Crash receipt: name the listeners BEFORE killing anything -----------------
REM Writes one kill_switch record (ISO-8601 timestamp, pids, command lines) to
REM logs\backend_death.log, resolved from THIS script's own directory.
set "TM_DEATH_LOG_DIR=%~dp0logs"
if not exist "%TM_DEATH_LOG_DIR%" mkdir "%TM_DEATH_LOG_DIR%" >nul 2>&1
set "TM_KILL_PIDS="
for /f "usebackq delims=" %%r in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "$ports=5173,5174,5175,5176,5177,8000;$rows=@();foreach($p in $ports){$c=Get-NetTCPConnection -LocalPort $p -ErrorAction SilentlyContinue|Where-Object{$_.State -eq 'Listen'}|Select-Object -First 1;if($c){$cl='(gone)';$pr=Get-CimInstance Win32_Process -Filter ('ProcessId=' + $c.OwningProcess) -ErrorAction SilentlyContinue;if($pr){$cl=$pr.CommandLine};$rows+=,(@([string]$c.OwningProcess,$cl))}};$pids=($rows|ForEach-Object{$_[0]}) -join ',';$cmds=($rows|ForEach-Object{$_[1]}) -join ';';if($pids -eq ''){$pids='NONE'};$ts=(Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz');Add-Content -LiteralPath '%TM_DEATH_LOG_DIR%\backend_death.log' -Value ('kill_switch|' + $ts + '|pids=' + $pids + '|cmds=' + $cmds) -Encoding ASCII;Write-Output $pids"`) do (
    set "TM_KILL_PIDS=%%r"
)
if not defined TM_KILL_PIDS set "TM_KILL_PIDS=UNKNOWN"

REM -- Kill each OWNER pid together with its whole process tree ------------------
REM taskkill /T is the tree kill: it is what takes the Vite node.exe child down
REM with the cmd.exe that started it. One pass over the enumerated pid list, so
REM the cost does not depend on how many ports were scanned.
if /i not "!TM_KILL_PIDS!"=="NONE" if /i not "!TM_KILL_PIDS!"=="UNKNOWN" (
    for %%q in (!TM_KILL_PIDS:,= !) do (
        taskkill /T /F /PID %%q >nul 2>&1
    )
)

REM -- Fallback: kill by window title -------------------------------------------
REM Catches a server started in its own window (`start "Vite Dev Server" ...`)
REM that has no listening socket yet, or whose port was already released.
taskkill /f /t /fi "WINDOWTITLE eq Vite Dev Server*" >nul 2>&1
taskkill /f /t /fi "WINDOWTITLE eq Administrator:  Vite Dev Server*" >nul 2>&1
taskkill /f /t /fi "WINDOWTITLE eq ThoughtMachine Backend*" >nul 2>&1
taskkill /f /t /fi "WINDOWTITLE eq Administrator:  ThoughtMachine Backend*" >nul 2>&1

if /i "%TM_KILL_PIDS%"=="NONE" (
    echo No ThoughtMachine process was listening on ports 5173-5177 / 8000 - nothing to stop.
) else if /i "%TM_KILL_PIDS%"=="UNKNOWN" (
    echo Could not enumerate the listeners before killing - the kill still ran.
) else (
    echo All ThoughtMachine processes stopped.
    echo   Receipt: %TM_DEATH_LOG_DIR%\backend_death.log  pids=%TM_KILL_PIDS%
)
