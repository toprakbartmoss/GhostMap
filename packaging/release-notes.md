## GhostMap {{VERSION}}

### English

**What's new in 0.2.0**

- **OSM and Mapillary together:** with a token, cameras and street lights detected by Mapillary are added on top of OpenStreetMap data. In earlier versions a token added no real data and could skew the scores; that is fixed.
- **24-hour database cache:** scanned areas are saved and overlapping parts are not downloaded again. Anything older than 24 hours is scanned afresh and replaced.
- **English and Turkish interface:** English is the default; switch with the **EN / TR** button at the top left. The choice is remembered.
- Refreshed design and an animated start-up screen.
- Route points can now be placed by clicking directly on a street.
- Overlapping scans no longer damage each other's streets; pedestrian, living-street and unclassified roads are scanned too.

**Downloads**

| File | System |
| --- | --- |
| `ghostmap_{{VERSION}}_amd64.deb` | Ubuntu 26.04 (amd64) |
| `GhostMap-Setup-{{VERSION}}.exe` | Windows 10/11 (x64) |
| `SHA256SUMS.txt` | Checksums |

**Ubuntu 26.04**

```bash
sudo apt install ./ghostmap_{{VERSION}}_amd64.deb
```

Do not use `dpkg -i`: only `apt` pulls in the dependencies (PostgreSQL 18, PostGIS, pgRouting, Redis). Stop anything already listening on ports 5432 (PostgreSQL) or 6379 (Redis) before installing. GhostMap runs its own PostgreSQL/Redis on ports 55432/56379, bound to `127.0.0.1` only.

**Windows 10/11**

Run `GhostMap-Setup-{{VERSION}}.exe`. PostgreSQL, PostGIS, pgRouting and Redis are bundled; WebView2 ships with Windows 10/11. The installer is **not code-signed**: if SmartScreen shows "Windows protected your PC", click **More info → Run anyway**.

**Data and settings**

| | Ubuntu | Windows |
| --- | --- | --- |
| Data (database, models) | `~/.local/share/ghostmap/` | `%LOCALAPPDATA%\GhostMap\` |
| Settings (`.env`) | `~/.config/ghostmap/.env` | `%APPDATA%\GhostMap\.env` |
| Logs | `~/.local/state/ghostmap/logs/` | `%LOCALAPPDATA%\GhostMap\logs\` |

To add Mapillary data, paste your free Mapillary token into the **Settings** tab and press **Save**; no restart is needed. The `MAPILLARY_TOKEN=` line in `.env` still works too. Computer-vision libraries (opencv, onnxruntime, ultralytics) are **not bundled**; without them the app uses its stub CV pipeline.

### Türkçe

**0.2.0'da yenilikler**

- **OSM + Mapillary birlikte:** jeton girildiğinde OpenStreetMap verisine ek olarak Mapillary'nin tespit ettiği kameralar ve sokak lambaları da kullanılır. Önceki sürümlerde jeton gerçek veri eklemiyor, skorları da bozabiliyordu; bu düzeltildi.
- **24 saatlik veritabanı kaydı:** taranan alanlar saklanır, kesişen bölümler yeniden indirilmez. 24 saati geçen kayıtlar baştan taranır ve yenisiyle değiştirilir.
- **İngilizce ve Türkçe arayüz:** varsayılan dil İngilizcedir; sol üstteki **EN / TR** düğmesiyle değiştirilir ve hatırlanır.
- Yenilenen tasarım ve animasyonlu açılış ekranı.
- Rota noktaları artık doğrudan sokakların üstüne tıklanarak seçilebilir.
- Kesişen taramalar birbirinin sokak kayıtlarını bozmaz; yaya, yaşam ve sınıflandırılmamış yollar da taranır.

**İndirmeler**

| Dosya | Sistem |
| --- | --- |
| `ghostmap_{{VERSION}}_amd64.deb` | Ubuntu 26.04 (amd64) |
| `GhostMap-Setup-{{VERSION}}.exe` | Windows 10/11 (x64) |
| `SHA256SUMS.txt` | Dosya özetleri |

**Ubuntu 26.04**

```bash
sudo apt install ./ghostmap_{{VERSION}}_amd64.deb
```

`dpkg -i` kullanmayın; bağımlılıkları (PostgreSQL 18, PostGIS, pgRouting, Redis) yalnızca `apt` kurar. Kurulum sırasında 5432 (PostgreSQL) ve 6379 (Redis) portlarını kullanan başka bir hizmet varsa önce onu durdurun. GhostMap kendi PostgreSQL/Redis örneklerini 55432/56379 portlarında, yalnızca `127.0.0.1` üzerinde çalıştırır.

**Windows 10/11**

`GhostMap-Setup-{{VERSION}}.exe` dosyasını çalıştırın. PostgreSQL, PostGIS, pgRouting ve Redis pakete dahildir; WebView2 Windows 10/11'de hazır gelir. Kurucu imzalı değildir: SmartScreen "Windows bilgisayarınızı korudu" uyarısı çıkarsa **Daha fazla bilgi → Yine de çalıştır** seçeneğini kullanın.

**Veri ve ayarlar**

| | Ubuntu | Windows |
| --- | --- | --- |
| Veri (veritabanı, modeller) | `~/.local/share/ghostmap/` | `%LOCALAPPDATA%\GhostMap\` |
| Ayarlar (`.env`) | `~/.config/ghostmap/.env` | `%APPDATA%\GhostMap\.env` |
| Günlükler | `~/.local/state/ghostmap/logs/` | `%LOCALAPPDATA%\GhostMap\logs\` |

Mapillary verisini eklemek için **Settings / Ayarlar** sekmesine ücretsiz Mapillary jetonunuzu yapıştırıp **Save / Kaydet** düğmesine basın; yeniden başlatmak gerekmez. `.env` dosyasındaki `MAPILLARY_TOKEN=` satırı da çalışmaya devam eder. Bilgisayarlı görü kütüphaneleri (opencv, onnxruntime, ultralytics) pakete **dahil değildir**; bunlar olmadan uygulama yedek (stub) CV hattıyla çalışır.
