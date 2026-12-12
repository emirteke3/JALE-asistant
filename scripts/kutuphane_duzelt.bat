@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo ====================================================
echo   JALE KUTUPHANE ONARIMI (her paket ayri kurulur)
echo ====================================================
set "JALE_PY=python"
if exist ".venv\Scripts\python.exe" set "JALE_PY=%CD%\.venv\Scripts\python.exe"
"%JALE_PY%" --version
"%JALE_PY%" -c "import sys;print(sys.executable)"
"%JALE_PY%" -m pip install --upgrade pip
for %%P in (sounddevice SpeechRecognition vosk edge-tts pyttsx3 psutil Pillow pystray pywebview python-docx openpyxl fpdf2 ddgs send2trash) do (
    echo --- %%P
    "%JALE_PY%" -m pip install %%P
)
"%JALE_PY%" -m pip uninstall -y pygame
"%JALE_PY%" -m pip install --only-binary=:all: pygame-ce==2.5.8
echo.
echo ===== KONTROL =====
"%JALE_PY%" -c "import sounddevice as sd; print('sounddevice OK:', sd.query_devices(kind='input')['name'])"
"%JALE_PY%" -c "import speech_recognition; print('SpeechRecognition OK')"
"%JALE_PY%" -c "import vosk; print('vosk OK')"
"%JALE_PY%" -c "import pygame; print('pygame-ce OK:', pygame.version.ver)"
"%JALE_PY%" -c "import webview; print('pywebview OK')"
echo.
echo Kirmizi hata gormediyseniz scripts\baslat_debug.bat ile baslatin.
pause
