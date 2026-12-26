@echo off
title My.Glam.Hub - Check Stock & Prices
cd /d "%~dp0"

echo ==========================================
echo   Checking Stock, Links & Price Drops...
echo ==========================================
echo.
python -m src.intake_and_checker --check-links
echo.
echo Rebuilding job manifests for video creation...
python -m src.video_studio --build-jobs
echo.
echo Done! Your dashboard and link-in-bio page are updated.
pause
