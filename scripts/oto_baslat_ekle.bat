@echo off
chcp 65001 >nul
cd /d "%~dp0.."
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"

rem Hem EXE hem Python surumu icin gizli_baslat.vbs kullanilir: EXE varsa onu, yoksa .venv Python'unu acar.
set "VBS_PATH=%~dp0gizli_baslat.vbs"
powershell -NoProfile -Command "$s=(New-Object -COM WScript.Shell).CreateShortcut('%STARTUP%\JALE_Asistan.lnk');$s.TargetPath='wscript.exe';$s.Arguments='\"%VBS_PATH%\"';$s.WorkingDirectory='%CD%';$s.Save()"
if errorlevel 1 (
    echo [HATA] Baslangic kisayolu olusturulamadi.
    pause
    exit /b 1
)
if exist "%CD%\JALE.exe" (
    echo [BASARILI] JALE.exe Windows otomatik baslatmaya eklendi!
) else (
    echo [BASARILI] JALE ^(Python^) Windows otomatik baslatmaya eklendi!
)
echo Bilgisayar acildiginda arka planda 'JALE' komutuna hazir bekleyecektir.
pause
