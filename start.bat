@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
title C Education - One Click Start

REM Both entry points use the same safe launcher. Override Python if needed.
if defined C_EDU_PYTHON goto custom_python
where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python was not found. Set C_EDU_PYTHON to your Python executable.
    pause
    exit /b 1
)
python "%~dp0start.py" %*
goto finished

:custom_python
"%C_EDU_PYTHON%" "%~dp0start.py" %*

:finished
set "LAUNCH_EXIT=%errorlevel%"
if "%LAUNCH_EXIT%"==2 echo [WARNING] Startup returned a warning. Read the details above.
if "%LAUNCH_EXIT%"==1 echo [ERROR] Backend is not ready. Check the message above.
if "%LAUNCH_EXIT%"==9009 echo [ERROR] The configured Python executable could not be found.
echo.
pause
exit /b %LAUNCH_EXIT%
