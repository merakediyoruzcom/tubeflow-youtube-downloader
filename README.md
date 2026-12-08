# TubeFlow — YouTube Video & Müzik İndirici (v2)

Temiz, modüler mimariyle yeniden yazılmış CustomTkinter masaüstü uygulaması ve dahili yerel ağ mobil QR sunucusu.

## Özellikler
- **MP4 Video & MP3 Ses:** 4K/2K/1080p/720p/480p/360p video ve 320/256/192/128 kbps MP3 indirme.
- **İndirme Kuyruğu:** Birden fazla video veya çalma listesini sıraya alma, anlık ilerleme/hız/kalan süre takibi, görev bazlı iptal ve tek tıkla yeniden deneme.
- **Kalıcı Geçmiş:** Tamamlanan indirmeler `data/history.json` dosyasında saklanır; dosyayı açma, klasöre gitme ve tekrar indirme desteklenir.
- **Dahili Mobil Web & QR Sunucusu:** Aynı Wi-Fi ağındaki telefondan QR kod ile erişim; uygulama kapanınca otomatik durur, eski geçici dosyaları temizler.

## Çalıştırma
- `run.bat` dosyasına çift tıklayın veya:
```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" app.py
```

## Testler
```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m unittest discover -s tests -v
```
