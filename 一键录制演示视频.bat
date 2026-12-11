@echo off
chcp 65001 >nul
set "ROOT=%~dp0"
cd /d "%ROOT%"
set PYTHONIOENCODING=utf-8
if exist "%ROOT%.venv\Scripts\python.exe" (
    "%ROOT%.venv\Scripts\python.exe" "%ROOT%tools\record_demo_video.py" %*
) else (
    python "%ROOT%tools\record_demo_video.py" %*
)
if %ERRORLEVEL% NEQ 0 echo [ERROR] ExitCode=%ERRORLEVEL%
pause
