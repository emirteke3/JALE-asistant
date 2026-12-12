JALE v7.3 - WINDOWS MASAUSTU SURUMU

EN KOLAY YOL: JALE_BASLAT.bat dosyasina cift tiklayin.
  - JALE.exe varsa dogrudan onu acar.
  - Yoksa ve kurulum yapilmissa Python surumunu pencere acmadan baslatir.
  - Hicbiri yoksa ilk seferde gerekli paketleri kurar (internet ve 64-bit Python 3.10+
    gerekir), sonra JALE'yi baslatir. Sonraki acilislarda kurulum tekrarlanmaz.

TEK DOSYA EXE (ISTEGE BAGLI): JALE_TEK_TIKLA.bat dosyasi PyInstaller ile JALE.exe uretir.
Windows 10/11 x64, 64-bit CPython 3.10.1-3.15 ve ilk derleme icin internet gerekir.

SORUN OLURSA: scripts\baslat_debug.bat hatalari pencerede gosterir; ayrintili gunluk
%LOCALAPPDATA%\JALE\jale.log dosyasindadir.

NOT: Kaynak ZIP Linux ortaminda hazirlandigi icin hazir Windows EXE ikilisi
bulunmaz; Windows uzerinde ilk tek-tik betigiyle derlenir. Ollama/model ve
WebView2 Runtime ayri Windows bilesenleridir. WebView2 acilamazsa varsayilan
tarayici yedegi denenir. Ayrinti: EXE_DERLEME.txt ve KURULUM_VE_KULLANIM.txt.


SES MOTORU / PYTHON 3.14 NOTU
JALE, pygame yerine pygame-ce 2.5.8 kullanir. Kod tarafinda modul adi yine "pygame" olarak kalir; pip dagitim adi "pygame-ce"dir. Kurulum betigi bu paketi --only-binary secenegiyle hazir Windows wheel olarak kurar ve kaynak koddan C/MSVC derlemesine girmez. Python 3.14 desteklenen bir secenektir. Eski pygame kurulumu varsa betik once onu kaldirir.
