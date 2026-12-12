@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo JALE hata ayiklama modu - hatalar bu pencerede gorunur.
set "JALE_PY=python"
if exist ".venv\Scripts\python.exe" set "JALE_PY=%CD%\.venv\Scripts\python.exe"
"%JALE_PY%" jale_main.py
echo.
echo Hata gunlugu: %LOCALAPPDATA%\JALE\jale.log
pause
