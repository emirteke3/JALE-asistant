@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0.."
title JALE - Tek Dosya EXE Olusturucu
set "JALE_STAGE=Baslangic kontrolleri"

echo ============================================================
echo       JALE PREMIUM - TEK DOSYA WINDOWS EXE DERLEYICI
echo ============================================================
echo.
where python >nul 2>nul
if errorlevel 1 (
  echo [HATA] Python bulunamadi. Python 3.10.1+ 64-bit CPython kurun.
  goto :fail
)
python -c "import struct,sys; sys.exit(0 if sys.implementation.name == 'cpython' and sys.version_info >= (3,10,1) and sys.version_info < (3,16) and struct.calcsize('P') == 8 else 1)"
if errorlevel 1 (
  echo [HATA] 64-bit CPython 3.10.1 - 3.15 gerekli.
  echo [BILGI] Python 3.14 kullaniyorsaniz sorun degil; JALE pygame-ce kullanir.
  goto :fail
)
if not exist ".venv\Scripts\python.exe" (
  echo [HAZIRLIK] JALE icin izole Python ortami olusturuluyor...
  python -m venv .venv
  if errorlevel 1 goto :fail
)
set "JALE_PY=%CD%\.venv\Scripts\python.exe"

set "JALE_STAGE=Python paket araclarinin guncellenmesi"
echo [1/5] pip, setuptools ve wheel guncelleniyor...
"%JALE_PY%" -m pip install --upgrade pip setuptools wheel
if errorlevel 1 goto :fail

set "JALE_STAGE=pygame-ce hazir Windows wheel kurulumu"
echo.
echo [2/5] Python surumunuz icin hazir pygame-ce wheel'i kuruluyor...
"%JALE_PY%" -m pip uninstall -y pygame >nul 2>nul
"%JALE_PY%" -m pip install --only-binary=:all: "pygame-ce==2.5.8"
if errorlevel 1 (
  echo [HATA] pygame-ce icin bu Python/Windows mimarisine uygun hazir wheel bulunamadi.
  echo [COZUM] 64-bit CPython 3.15/3.14/3.13/3.12/3.11/3.10 kullanin ve internet baglantisini kontrol edin.
  echo [NOT] Kaynak koddan derleme denenmeyecek; Visual Studio derleyicisi gerekmiyor.
  goto :fail
)
"%JALE_PY%" -c "import pygame; print('pygame-ce hazir:', pygame.version.ver)"
if errorlevel 1 goto :fail

set "JALE_STAGE=JALE ve PyInstaller bagimliliklarinin kurulmasi"
echo.
echo [3/5] JALE ve EXE derleme kutuphaneleri kuruluyor...
"%JALE_PY%" -m pip install -r requirements-build.txt
if errorlevel 1 goto :fail
"%JALE_PY%" -m pip check
if errorlevel 1 goto :fail

set "JALE_STAGE=Turkce cevrimdisi ses modelinin hazirlanmasi"
echo.
echo [4/5] Turkce cevrimdisi ses modeli kontrol ediliyor...
if not exist "model\am" (
  echo Model indiriliyor. Internet baglantisina gore surebilir...
  curl.exe -fL --retry 2 -o "%TEMP%\jale_vosk_tr.zip" "https://alphacephei.com/vosk/models/vosk-model-small-tr-0.3.zip"
  if not errorlevel 1 (
    "%JALE_PY%" -c "import zipfile,os; z=zipfile.ZipFile(os.path.join(os.environ['TEMP'],'jale_vosk_tr.zip')); z.extractall('.'); z.close()"
    if exist "vosk-model-small-tr-0.3\am" (
      if exist "model" rmdir /s /q "model"
      ren "vosk-model-small-tr-0.3" "model"
    )
    del /f /q "%TEMP%\jale_vosk_tr.zip" >nul 2>nul
  ) else (
    echo [UYARI] Ses modeli indirilmedi. JALE cevrimici/metin modunda da acilabilir.
  )
)

set "JALE_STAGE=PyInstaller tek dosya EXE derlemesi"
echo.
echo [5/5] JALE tek dosya EXE derleniyor...
"%JALE_PY%" -m PyInstaller --noconfirm --clean JALE.spec
if errorlevel 1 goto :fail
if not exist "dist\JALE.exe" (
  echo [HATA] PyInstaller tamamlandi ancak dist\JALE.exe bulunamadi.
  goto :fail
)

set "JALE_STAGE=JALE.exe kopyalama"
echo.
echo Derlenen EXE proje klasorune kopyalaniyor...
copy /y "dist\JALE.exe" "JALE.exe" >nul
if errorlevel 1 goto :fail

echo.
echo ============================================================
echo   BASARILI: %CD%\JALE.exe
echo   Artik yalnizca JALE.exe dosyasina cift tiklayin.
echo ============================================================
echo.
start "" "%CD%\JALE.exe"
exit /b 0

:fail
echo.
echo ============================================================
echo [HATA] Islem basarisiz: %JALE_STAGE%
echo Yukaridaki asil hata mesajini kontrol edin.
echo Gunluk icin bu pencerenin ekran goruntusunu alin.
echo ============================================================
pause
exit /b 1
