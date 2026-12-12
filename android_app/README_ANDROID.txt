JALE v9.0 - Android Senkronize Uygulama (APK Derleme ve Eşleştirme Rehberi)
===========================================================================

1. GitHub Üzerinden Tek Tıkla Otomatik APK Derleme (Önerilen)
   - JALE klasörünü GitHub deponuza yükleyin.
   - GitHub -> Actions -> "JALE Android APK derle" -> "Run workflow" butonuna basın.
   - İşlem bitince "Artifacts" kısmından `JALE-Android-APK` dosyasını indirip
     Android telefonunuza kurun.

2. Bilgisayarınızda (Windows) Yerel APK Derleme
   - Flutter SDK ve Android SDK kuruluysa `JALE\android_app` klasöründe:
       flutter create --platforms=android --org com.jale.assistant .
       flutter pub get
       flutter build apk --release
   - Çıktı: `build\app\outputs\flutter-apk\app-release.apk`

3. PC ile Eşleştirme (Aynı Wi-Fi Ağı)
   - Bilgisayarınızda JALE v9.0'ı başlatın.
   - Sağ paneldeki "Android Senkronizasyon" kartında görünen:
       * Adres (ör. http://192.168.1.35:8766)
       * Eşleştirme Kodu (ör. JALE-9026)
     bilgilerini Android uygulamasındaki Ayarlar (dişli) simgesinden girip "Kaydet ve Bağlan" deyin.
   - Windows Güvenlik Duvarı uyarı verirse "Özel ağlar" için izin verin.
