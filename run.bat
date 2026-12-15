@echo off
title LMS Quiz Extractor
cd /d "%~dp0"
echo ====================================================
echo Starting LMS Quiz Question and Answer Extractor...
echo ====================================================
python -u lms_extractor.py
pause
