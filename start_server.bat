@echo off
cd /d "%~dp0"
echo Starting Bill-wise Profit Tracker...
echo Open http://127.0.0.1:8000 in your browser.
echo Keep this window open while using the app. Press Ctrl+C to stop.
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
pause

