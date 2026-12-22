@echo off
cd /d "%~dp0"
echo Starting Internship Attendance Launcher with Live HTTPS URL...
python cli.py --serve --live
if errorlevel 1 pause
