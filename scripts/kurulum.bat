@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."
echo ====================================================
echo   JALE - GUVENLI KURULUM
echo ====================================================
echo.
python --version
if errorlevel 1 (
  echo [HATA] Python bulunamadi. Python 3.10 veya ustunu kurup PATH'e ekleyin.
  pause
  exit /b 1
)
echo.
echo [1/3] Izole Python ortami hazirlaniyor...
if not exist ".venv\Scripts\python.exe" python -m venv .venv
if errorlevel 1 (
  echo [HATA] Sanal Python ortami olusturulamadi.
  pause
  exit /b 1
)
set "JALE_PY=%CD%\.venv\Scripts\python.exe"
"%JALE_PY%" -m pip install --upgrade pip
if errorlevel 1 (
  echo [HATA] pip guncellenemedi. Internet baglantisini kontrol edin.
  pause
  exit /b 1
)
"%JALE_PY%" -m pip uninstall -y pygame >nul 2>nul
"%JALE_PY%" -m pip install --only-binary=:all: "pygame-ce==2.5.8"
if errorlevel 1 (
  echo [HATA] pygame-ce hazir wheel kurulamadi. Python 3.11-3.14 x64 ve internet kullanin.
  pause
  exit /b 1
)
"%JALE_PY%" -m pip install -r requirements.txt
if errorlevel 1 (
  echo [HATA] Python paketleri kurulamadi. Hata mesajlarini kontrol edin.
  pause
  exit /b 1
)
echo.
echo [2/3] Vosk Turkce cevrimdisi ses modeli kontrol ediliyor...
if exist "model\am" (
  echo Vosk modeli hazir.
  goto :ollama_step
)
echo Turkce Vosk modeli indiriliyor (yaklasik 35 MB)...
curl.exe -fL --retry 2 -o vosk_tr.zip "https://alphacephei.com/vosk/models/vosk-model-small-tr-0.3.zip"
if errorlevel 1 (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://alphacephei.com/vosk/models/vosk-model-small-tr-0.3.zip' -OutFile 'vosk_tr.zip'"
)
if not exist "vosk_tr.zip" goto :vosk_warn
powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -Path 'vosk_tr.zip' -DestinationPath '.' -Force"
if exist "vosk-model-small-tr-0.3\am" (
  if exist "model" rmdir /s /q "model"
  ren "vosk-model-small-tr-0.3" "model"
)
if exist "vosk_tr.zip" del /f /q "vosk_tr.zip"
if exist "model\am" goto :ollama_step
:vosk_warn
echo [UYARI] Vosk modeli indirilemedi. JALE ilk acilista modeli arka planda tekrar indirmeyi dener;
echo         o zamana kadar internet varsa Google ses tanima kullanilir.

:ollama_step
echo.
echo [3/3] Ollama kontrol ediliyor...
where ollama >nul 2>nul
if errorlevel 1 (
  echo [UYARI] Ollama bulunamadi. https://ollama.com adresinden kurun.
) else (
  echo qwen2.5:3b modeli kontrol ediliyor...
  ollama pull qwen2.5:3b
  if errorlevel 1 echo [UYARI] Model indirilemedi; Ollama daha sonra tekrar denenebilir.
)
echo.
echo Kurulum adimlari tamamlandi.
echo Baslatmak icin: JALE_BASLAT.bat dosyasina cift tiklayin.
if /i not "%~1"=="/sessiz" pause
endlocal
