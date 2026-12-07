@echo off
title AI Clipper
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo AI Clipper is not installed yet.
  echo Double-click "Install AI Clipper.bat" first, then start it again.
  echo.
  pause
  exit /b 1
)
set "PATH=%~dp0bin;%PATH%"
set HF_HUB_DISABLE_SYMLINKS_WARNING=1
set PYTHONIOENCODING=utf-8
echo Starting AI Clipper at http://localhost:8765
echo Keep this window open while you use the app. Close it to stop AI Clipper.
".venv\Scripts\python.exe" app.py %*
pause
