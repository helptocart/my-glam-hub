@echo off
title My.Glam.Hub - One-Click Setup
cd /d "%~dp0"

echo ==================================================
echo    My.Glam.Hub - Automatic One-Click Setup
echo ==================================================
echo.

REM 1. Check Python
where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [1/5] Python not found. Attempting automatic free install...
    where winget >nul 2>nul
    if %errorlevel% equ 0 (
        winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
        echo.
        echo Python installed! Please CLOSE this window and double-click
        echo SETUP_MY_GLAM_HUB.bat again so Windows refreshes PATH.
        pause
        exit /b 0
    ) else (
        echo Please install free Python from https://www.python.org/downloads/
        echo IMPORTANT: Tick "Add python.exe to PATH" during install.
        start "" https://www.python.org/downloads/
        pause
        exit /b 1
    )
)
echo [1/5] Python found!

REM 2. Install lightweight Python packages (optional Excel .xlsx support)
echo [2/5] Installing Excel & helper packages...
python -m pip install --upgrade pip >nul 2>nul
python -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo [NOTE] Optional packages could not install right now. CSV mode still works!
)

REM 3. Check FFmpeg (optional for local video rendering)
echo [3/5] Checking FFmpeg for video overlays...
where ffmpeg >nul 2>nul
if %errorlevel% neq 0 (
    where winget >nul 2>nul
    if %errorlevel% equ 0 (
        echo Installing free FFmpeg...
        winget install -e --id Gyan.FFmpeg --accept-package-agreements --accept-source-agreements
    ) else (
        echo [NOTE] FFmpeg not installed. You can still use Google Colab for free!
    )
) else (
    echo FFmpeg found!
)

REM 4. Create folders & .env file
echo [4/5] Preparing folders and config...
if not exist ".env" copy /y ".env.example" ".env" >nul
if not exist "character_sheets\refs" mkdir "character_sheets\refs"
if not exist "data\videos" mkdir "data\videos"
if not exist "data\product_images" mkdir "data\product_images"
if not exist "data\tryon_frames" mkdir "data\tryon_frames"
if not exist "data\jobs" mkdir "data\jobs"

python -m src.cli --build-bio
python -m src.video_studio --build-jobs

REM 5. Launch Dashboard
echo [5/5] Setup complete! Launching My.Glam.Hub Dashboard...
echo.
call START_MY_GLAM_HUB.bat
