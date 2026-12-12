## GhostMap {{VERSION}}

### Türkçe

**0.1.1'de yenilikler**

- Windows: temiz bilgisayarlarda "postgis-3.dll yüklenemedi" hatası giderildi (eksik DLL'ler pakete eklendi, Visual C++ çalışma zamanı uygulamayla birlikte gelir).
- Mapillary jetonu artık uygulamanın içindeki **Ayarlar** sekmesinden girilebilir; `.env` dosyasını düzenlemek gerekmez.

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

Mapillary taramasını açmak için **Ayarlar** sekmesine ücretsiz Mapillary jetonunuzu yapıştırıp **Kaydet**'e basın; yeniden başlatmak gerekmez. `.env` dosyasındaki `MAPILLARY_TOKEN=` satırı da çalışmaya devam eder. Bilgisayarlı görü kütüphaneleri (opencv, onnxruntime, ultralytics) pakete **dahil değildir**; bunlar olmadan uygulama yedek (stub) CV hattıyla çalışır.

### English

**What's new in 0.1.1**

- Windows: fixed the "could not load library postgis-3.dll" error on clean PCs (missing DLLs are now bundled, and the Visual C++ runtime ships with the app).
- The Mapillary token can now be entered in the app's **Ayarlar** (Settings) tab, with no need to edit `.env`.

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

Run `GhostMap-Setup-{{VERSION}}.exe`. PostgreSQL, PostGIS, pgRouting and Redis are bundled; WebView2 ships with Windows 10/11. The installer is **not code-signed**: if SmartScreen shows "Windows protected your PC", click **More info → Run anyway** (Turkish UI: Daha fazla bilgi → Yine de çalıştır).

**Data and settings**

| | Ubuntu | Windows |
| --- | --- | --- |
| Data (database, models) | `~/.local/share/ghostmap/` | `%LOCALAPPDATA%\GhostMap\` |
| Settings (`.env`) | `~/.config/ghostmap/.env` | `%APPDATA%\GhostMap\.env` |
| Logs | `~/.local/state/ghostmap/logs/` | `%LOCALAPPDATA%\GhostMap\logs\` |

To enable Mapillary scanning, paste your free Mapillary token into the **Ayarlar** tab and press **Kaydet**; no restart is needed. The `MAPILLARY_TOKEN=` line in `.env` still works too. Computer-vision libraries (opencv, onnxruntime, ultralytics) are **not bundled**; without them the app uses its stub CV pipeline.
