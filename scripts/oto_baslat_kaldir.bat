@echo off
chcp 65001 >nul
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
if exist "%STARTUP%\JALE_Asistan.lnk" (
    del /f /q "%STARTUP%\JALE_Asistan.lnk"
    echo JALE otomatik baslatmadan kaldirildi.
) else (
    echo Otomatik baslatma kisayolu zaten yok.
)
pause
