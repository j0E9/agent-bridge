@echo off
cd /d "%~dp0"
where py >nul 2>nul && (py -3 bridge.py) || (python bridge.py)
pause
