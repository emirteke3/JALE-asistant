@echo off
chcp 65001 >nul
cd /d "%~dp0.."
set "JALE_PY=python"
if exist ".venv\Scripts\python.exe" set "JALE_PY=%CD%\.venv\Scripts\python.exe"
echo ====================================================
echo   JALE SESLI ASISTAN TANILAMA TESTI
echo ====================================================
"%JALE_PY%" -c "import sounddevice as sd; print('Aktif Mikrofon:', sd.query_devices(kind='input')['name'])"
"%JALE_PY%" -c "import speech_recognition; print('SpeechRecognition: HAZIR')"
"%JALE_PY%" -c "import vosk; print('Vosk: HAZIR')"
"%JALE_PY%" -c "import edge_tts, pygame; print('Kadin Sesi (Edge-TTS + pygame-ce): HAZIR')"
pause
