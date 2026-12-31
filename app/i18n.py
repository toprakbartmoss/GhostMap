"""User-facing API messages in the persisted UI language."""

from typing import Any

from app.config import current_language

MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "scan_cached": "This area is already saved in the database.",
        "scan_in_progress": "This area is already being scanned.",
        "scan_queued": "Scan queued for {count} cells.",
        "scan_failed": "Scan failed: {error}",
        "task_failed": "Scan failed.",
        "unknown_job": "Unknown job_id",
        "route_no_vertices": "No scanned streets were found near these points.",
        "route_start_far": "Start point is {meters} m from the nearest scanned street; scan this area first.",
        "route_end_far": "End point is {meters} m from the nearest scanned street; scan this area first.",
        "route_same_vertex": "Start and end snap to the same intersection.",
        "route_no_path": "No path was found between these points.",
        "geocode_failed": "Place search did not respond: {error}",
        "unknown_tile_style": "Unknown tile style",
        "invalid_tile": "Invalid tile coordinates",
        "tile_unavailable": "Map tile server unavailable",
        "bad_host": "Invalid Host header.",
        "bad_origin": "Invalid Origin header.",
        "token_removed": "Mapillary token removed.",
        "token_invalid": "Invalid Mapillary token.",
        "token_saved": "Mapillary token verified and saved.",
        "token_unverified": "Token saved, but it could not be verified because Mapillary was unreachable.",
        "env_write_failed": "Could not write the settings file.",
    },
    "tr": {
        "scan_cached": "Bu alan zaten veritabanında kayıtlı.",
        "scan_in_progress": "Bu alan şu anda taranıyor.",
        "scan_queued": "{count} hücre için tarama sıraya alındı.",
        "scan_failed": "Tarama başarısız: {error}",
        "task_failed": "Tarama başarısız.",
        "unknown_job": "Bilinmeyen iş kimliği",
        "route_no_vertices": "Bu noktaların yakınında taranmış sokak bulunamadı.",
        "route_start_far": "Başlangıç noktası en yakın taranmış sokağa {meters} m uzakta; önce bu alanı tarayın.",
        "route_end_far": "Bitiş noktası en yakın taranmış sokağa {meters} m uzakta; önce bu alanı tarayın.",
        "route_same_vertex": "Başlangıç ve bitiş aynı kavşağa denk geliyor.",
        "route_no_path": "Bu noktalar arasında yol bulunamadı.",
        "geocode_failed": "Konum arama servisi yanıt vermedi: {error}",
        "unknown_tile_style": "Bilinmeyen harita karosu stili",
        "invalid_tile": "Geçersiz karo koordinatları",
        "tile_unavailable": "Harita karo sunucusuna ulaşılamıyor",
        "bad_host": "Geçersiz Host başlığı.",
        "bad_origin": "Geçersiz Origin başlığı.",
        "token_removed": "Mapillary jetonu kaldırıldı.",
        "token_invalid": "Mapillary jetonu geçersiz.",
        "token_saved": "Mapillary jetonu doğrulandı ve kaydedildi.",
        "token_unverified": "Jeton kaydedildi ancak Mapillary'ye ulaşılamadığı için doğrulanamadı.",
        "env_write_failed": "Ayar dosyası yazılamadı.",
    },
}


def t(key: str, **kw: Any) -> str:
    """Return message `key` in the current language, formatted with `kw`."""
    return MESSAGES[current_language()][key].format(**kw)
