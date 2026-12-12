@echo off
chcp 65001 >nul
cd /d "%~dp0.."
set "JALE_PY=python"
if exist ".venv\Scripts\python.exe" set "JALE_PY=%CD%\.venv\Scripts\python.exe"
"%JALE_PY%" scripts\mikrofon_testi.py %1
pause
