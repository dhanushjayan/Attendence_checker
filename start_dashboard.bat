@echo off
cd /d "%~dp0"
echo Starting Internship Attendance Launcher dashboard...
python cli.py --serve
if errorlevel 1 pause
