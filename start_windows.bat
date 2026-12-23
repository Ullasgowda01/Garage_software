@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo The app has not been installed. Run setup_windows.bat first.
  pause
  exit /b 1
)
start "Garage Browser" cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:5000"
.venv\Scripts\python.exe app.py
pause
