## GhostMap {{VERSION}}

### Türkçe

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

Mapillary taramasını açmak için `.env` dosyasındaki `MAPILLARY_TOKEN=` satırına jetonunuzu yazın ve GhostMap'i yeniden başlatın. Bilgisayarlı görü kütüphaneleri (opencv, onnxruntime, ultralytics) pakete **dahil değildir**; bunlar olmadan uygulama yedek (stub) CV hattıyla çalışır.

### English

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

The paths are listed in the table above. To enable Mapillary scanning, put your token after `MAPILLARY_TOKEN=` in the `.env` file and restart GhostMap. Computer-vision libraries (opencv, onnxruntime, ultralytics) are **not bundled**; without them the app uses its stub CV pipeline.
