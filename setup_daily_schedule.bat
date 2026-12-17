@echo off
cd /d "%~dp0"
echo Registering Windows Task Scheduler to run daily at 11:00 AM...
python cli.py --install-schedule 11:00
echo.
pause
