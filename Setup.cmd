@echo off
cd /d "%~dp0"
python -m venv .venv
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :failed
echo Miku Desktop is ready. Open Start-Miku.vbs to launch.
pause
exit /b 0
:failed
echo Setup failed. Install Python 3.13 and try again.
pause
exit /b 1
