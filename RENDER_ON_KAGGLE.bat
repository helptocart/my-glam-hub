@echo off
title My.Glam.Hub - Render Videos on Free Kaggle GPU
cd /d "%~dp0"

echo ========================================================
echo   My.Glam.Hub - Free Kaggle GPU Render (helptocart)
echo ========================================================
echo.

where kaggle >nul 2>nul
if %errorlevel% neq 0 (
    echo Installing free Kaggle CLI...
    python -m pip install kaggle
)

echo Checking Kaggle setup and daily GPU quota...
python -m src.kaggle_renderer --check
echo.

echo Sending all PENDING videos to Kaggle Free GPU...
echo (Finished 1080x1920 MP4s save straight into data\videos\)
echo.
python -m src.kaggle_renderer --render-pending
echo.
echo Done! Open your Dashboard to preview and approve the videos.
pause
