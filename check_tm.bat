@echo off
REM==============================================================================
REM check_tm.bat
REM
REM  Convenience alias for the doctor: kept only so this filename still works.
REM  Runs the same scripts\doctor_checks.py checks the launchers use.
REM  Start the app with: start_thoughtmachine.bat
REM==============================================================================

setlocal enabledelayedexpansion
cd /d "%~dp0"

set "SCRIPT_DIR=%~dp0"
set "DOCTOR=%SCRIPT_DIR%scripts\doctor_checks.py"
set "TM_PYTHON=%SCRIPT_DIR%.venv\Scripts\python.exe"
if not exist "%TM_PYTHON%" set "TM_PYTHON=python"

echo ================================================
echo ThoughtMachine doctor
echo Date: %date% %time%
echo ================================================
echo(

"%TM_PYTHON%" "%DOCTOR%" --check-node
"%TM_PYTHON%" "%DOCTOR%" --check-docker
"%TM_PYTHON%" "%DOCTOR%" --check-dotthoughtmachine

echo(
echo   Doctor done. Start the app with: start_thoughtmachine.bat
echo(
pause
