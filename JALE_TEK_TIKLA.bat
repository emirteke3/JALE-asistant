@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "JALE.exe" (
  start "" "%~dp0JALE.exe"
  exit /b 0
)
echo JALE.exe henuz olusturulmamis. Ilk kullanimda Windows EXE hazirlaniyor...
call "%~dp0scripts\exe_olustur.bat"
