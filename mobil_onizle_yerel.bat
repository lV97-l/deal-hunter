@echo off
cd /d "%~dp0"
echo Deal Hunter Yerel Site (localhost:8765) - iPhone (WebKit) + Android (Chromium) onizleme aciliyor...
".venv\Scripts\python.exe" "scripts\mobile_preview.py" --local %*
if errorlevel 1 pause
