@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo JALE baslatiliyor...
if exist ".venv\Scripts\python.exe" (
  set "JALE_PY=%CD%\.venv\Scripts\python.exe"
) else (
  set "JALE_PY=python"
)
"%JALE_PY%" --version
if errorlevel 1 (
  echo [HATA] Python bulunamadi. Once scripts\kurulum.bat dosyasini calistirin.
  pause
  exit /b 1
)
"%JALE_PY%" jale_main.py
if errorlevel 1 (
  echo.
  echo [HATA] JALE kapanirken hata verdi. Yukaridaki hata kaydini inceleyin.
  pause
)
