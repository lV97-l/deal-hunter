@echo off
cd /d "%~dp0"
echo Deal Hunter Canli Site - iPhone (WebKit) + Android (Chromium) onizleme aciliyor...
".venv\Scripts\python.exe" "scripts\mobile_preview.py" %*
if errorlevel 1 pause
