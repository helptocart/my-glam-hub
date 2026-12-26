@echo off
title My.Glam.Hub Dashboard
cd /d "%~dp0"

echo ==========================================
echo   Starting My.Glam.Hub Control Dashboard
echo ==========================================
echo.

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [ERROR] Python is not installed yet.
    echo Download free Python from https://www.python.org/downloads/
    echo IMPORTANT: Check "Add python.exe to PATH" during install.
    pause
    exit /b 1
)

echo Opening dashboard in your browser...
start "" http://localhost:8000
echo Keep this black window open while using the dashboard.
echo (Close this window when you are done.)
echo.
python dashboard.py --lan
pause
