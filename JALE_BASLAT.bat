@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 1) Hazir EXE varsa dogrudan onu ac.
if exist "JALE.exe" (
  start "" "%~dp0JALE.exe"
  exit /b 0
)
rem 2) Kurulum yapilmissa Python surumunu pencere acmadan baslat.
if exist ".venv\Scripts\pythonw.exe" (
  start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0jale_main.py"
  exit /b 0
)
rem 3) Ilk kullanim: bagimliliklari kur, sonra baslat.
echo JALE ilk kez calistiriliyor. Gerekli paketler kuruluyor (internet gerekir)...
call "%~dp0scripts\kurulum.bat" /sessiz
if exist ".venv\Scripts\pythonw.exe" (
  start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0jale_main.py"
  exit /b 0
)
echo.
echo [HATA] Kurulum tamamlanamadi. Yukaridaki hata mesajlarini kontrol edin.
echo        Ayrinti icin KURULUM_VE_KULLANIM.txt dosyasina bakin.
pause
