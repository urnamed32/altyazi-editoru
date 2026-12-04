ALTYAZI EDİTÖRÜ
================

KULLANIM (programı ilk açan için)
1. "Video aç" ile videoyu seç (ya da videoyu pencereye sürükle).
2. "+ Altyazı ekle" → metni yaz → "Ekle" (Ctrl+Enter).
3. Videoyu oynat; doğru anda "Başlangıcı buraya al (F5)" / "Bitişi buraya al (F6)".
4. "Bu satırı oynat" ile kontrol et. Küçük kaymalar için −0,1 / +0,1 sn.
5. Sağ üstteki "SRT kaydet". Altyazıyı videoya gömmek için "Altyazılı video oluştur".

Hazır bir SRT'yi "SRT aç" ile açabilir ya da pencereye sürükleyebilirsin.
Kısayollar: Boşluk oynat/durdur · ←/→ 2 sn sar · Ctrl+Z geri al · Delete sil · F11 tam ekran

MAC'E KURULUM (M1/M2/M3/M4)
Terminal'i aç (Spotlight: Cmd+Boşluk → "Terminal"), şu satırı yapıştırıp Enter'a bas:
  curl -fsSL https://raw.githubusercontent.com/urnamed32/altyazi-editoru/main/install-mac.sh | sh
Program Uygulamalar klasörüne kurulur ve açılır. Mac sürümünde sesle otomatik eşleştirme yoktur.

OTOMATİK GÜNCELLEME
Program açılışta GitHub'da yeni sürüm olup olmadığına bakar; varsa sorar,
onay verirsen indirip kurar ve yeniden açılır. Elle denetlemek için:
Yardım > Güncellemeleri denetle.

YENİ SÜRÜM YAYINLAMAK (geliştirici için)
1. altyazi.py başındaki APP_VERSION değerini artır (ör. "1.0.0" → "1.0.1").
2. GitHub Desktop'ta değişiklikleri Commit et, sonra "Push origin".
3. GitHub, Windows ve Mac sürümlerini kendisi derleyip "v1.0.1" olarak yayınlar
   (yaklaşık 10-15 dakika; ilerlemesi depo sayfasında "Actions" sekmesinde).
4. Kullanıcılar programı açtığında güncellemeyi görür.

YEREL DERLEME (Windows)
build.bat'a çift tıkla. Program: %LOCALAPPDATA%\AltyaziEditoru\dist\AltyaziEditoru\AltyaziEditoru.exe
Masaüstüne "Altyazi Editoru" kısayolu eklenir.
