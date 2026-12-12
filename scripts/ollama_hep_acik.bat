@echo off
chcp 65001 >nul
echo ==============================================
echo   OLLAMA - HEP ACIK KALSIN AYARI
echo ==============================================
echo.
echo [1/3] Model bellekte sonsuza kadar kalsin (OLLAMA_KEEP_ALIVE=-1)...
setx OLLAMA_KEEP_ALIVE "-1" >nul
echo [2/3] Ollama Windows acilisinda otomatik baslasin...
set "OLLAMA_EXE=%LOCALAPPDATA%\Programs\Ollama\ollama app.exe"
if exist "%OLLAMA_EXE%" (
  reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v Ollama /t REG_SZ /d "\"%OLLAMA_EXE%\"" /f >nul
  echo     Baslangic kaydi eklendi.
) else (
  echo     [UYARI] Ollama bulunamadi: %OLLAMA_EXE%
  echo     https://ollama.com/download adresinden kurun, sonra bu dosyayi tekrar calistirin.
)
echo [3/3] Ollama'yi simdi yeniden baslatiyorum...
taskkill /f /im "ollama app.exe" >nul 2>nul
taskkill /f /im ollama.exe >nul 2>nul
timeout /t 2 >nul
if exist "%OLLAMA_EXE%" start "" "%OLLAMA_EXE%"
echo.
echo Tamam. Ilk komuttan once modeli on yuklemek icin:  ollama run qwen2.5:3b  (yazip /bye ile cikin)
pause
