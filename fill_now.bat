@echo off
cd /d "%~dp0"
echo Opening and filling both attendance forms (no auto-submit)...
python cli.py
echo.
if errorlevel 1 (
  echo Something needs attention above.
  pause
) else (
  timeout /t 4 >nul
)
