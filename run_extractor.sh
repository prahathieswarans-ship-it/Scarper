#!/usr/bin/env bash

# Set the terminal window title (like 'title LMS Quiz Extractor')
echo -ne "\033]0;LMS Quiz Extractor\007"

# Move to the directory where this script is saved (like 'cd /d "%~dp0"')
cd "$(dirname "$(readlink -f "$0")")" || exit

echo "===================================================="
echo "Starting LMS Quiz Question and Answer Extractor..."
echo "===================================================="

# Run the unbuffered Python script
python -u lms_extractor.py

# Wait for user input before closing (like 'pause')
echo ""
read -n 1 -s -r -p "Press any key to exit..."
echo ""

