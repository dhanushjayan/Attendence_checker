@echo off
cd /d "%~dp0"
echo Registering Windows Task Scheduler to run daily at 10:30 AM...
python cli.py --install-schedule 10:30
echo.
pause
