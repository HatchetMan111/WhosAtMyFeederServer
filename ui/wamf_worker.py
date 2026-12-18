"""Background worker for archive, notifications, digest and HA discovery.

Started once by speciesid.py (main process) via `start_worker()`. All work is
idempotent and stored in extras.db, so restarts/upgrades do not duplicate
alerts or snapshots.
"""

import json
import os
import sqlite3
import threading
import time
from datetime import datetime, time as dtime, timedelta

from wamf_archive import (
    enforce_quota,
    save_archive_snapshot,
)
from wamf_core import (
    archive_config,
    connect_extras,
    data_db_path,
    display_name,
    english_common_name,
    extras_db_path,
    homeassistant_config,
    load_config,
    notifications_config,
)
from wamf_ha import build_ha_payloads, publish_ha
from wamf_notify import (
    configured_channels,
    format_digest,
    format_new_species,
    send_notifications,
)

try:
    import requests
except Exception:  # pragma: no cover - requests is an upstream dependency
    requests = None

MAX_ARCHIVE_ATTEMPTS = 5
_worker_lock = threading.Lock()
_worker_thread = None
_HA_CACHE = {"signature": None, "published": False}
_HA_LAST_ERROR_LOG = [0.0]


def _now(now=None):
    return now if now is not None else datetime.now()


def _now_text(now=None):
    return _now(now).strftime("%Y-%m-%d %H:%M:%S")


def _http_timeout():
    try:
        return float(os.environ.get("WAMF_HTTP_TIMEOUT", "8"))
    except Exception:
        return 8.0


def fetch_frigate_snapshot(frigate_url, event):
    """Return (content_bytes, error, permanent)."""
    if requests is None:
        return None, "Python-Paket 'requests' ist nicht verfügbar.", False
    base = str(frigate_url or "").strip().rstrip("/")
    url = "%s/api/events/%s/snapshot.jpg" % (base, event)
    try:
        resp = requests.get(
            url,
            params={"crop": 1, "quality": 95},
            timeout=_http_timeout(),
        )
    except Exception as exc:
        return None, "Frigate nicht erreichbar (%s)" % type(exc).__name__, False
    if resp.status_code == 200:
        content = resp.content
        if content:
            return content, None, False
        return None, "Frigate lieferte ein leeres Bild.", False
    if resp.status_code in (404, 410):
        return None, "HTTP %s (Event bei Frigate nicht mehr vorhanden)" % resp.status_code, True
    return None, "HTTP %s" % resp.status_code, False


def _record_archive_failure(event, error, permanent=False, now=None):
    conn = connect_extras()
    try:
        row = conn.execute(
            "SELECT attempts FROM archive_attempts WHERE frigate_event = ?",
            (str(event),),
        ).fetchone()
        attempts = int(row["attempts"]) if row is not None else 0
        attempts = 999 if permanent else attempts + 1
        conn.execute(
            "INSERT OR REPLACE INTO archive_attempts "
            "(frigate_event, attempts, last_error, last_attempt) VALUES (?, ?, ?, ?)",
            (str(event), attempts, str(error or "")[:240], _now_text(now)),
        )
        conn.commit()
    finally:
        conn.close()


def archive_pending(cfg=None, limit=3, fetch=None, now=None):
    """Archive missing/outdated snapshots from Frigate; returns counters."""
    cfg = cfg if cfg is not None else load_config()
    acfg = archive_config(cfg)
    stats = {"archived": 0, "updated": 0, "failed": 0, "skipped": 0}
    if not acfg["enabled"]:
        return stats
    DB = data_db_path()
    if not DB.exists():
        return stats
    # Ensure the extras schema exists before ATTACH-ing it.
    connect_extras().close()
    data_conn = sqlite3.connect(str(DB))
    data_conn.row_factory = sqlite3.Row
    try:
        data_conn.execute("ATTACH DATABASE ? AS ex", (str(extras_db_path()),))
        rows = data_conn.execute(
            "SELECT d.frigate_event, d.display_name, d.score, d.detection_time, "
            "d.camera_name, "
            "(SELECT COUNT(*) FROM ex.snapshots s2 WHERE s2.frigate_event = d.frigate_event) "
            "AS has_archive "
            "FROM detections d "
            "LEFT JOIN ex.snapshots s ON s.frigate_event = d.frigate_event "
            "LEFT JOIN ex.archive_attempts a ON a.frigate_event = d.frigate_event "
            "WHERE (s.frigate_event IS NULL OR d.score > s.score + 0.0001) "
            "AND (a.frigate_event IS NULL OR a.attempts < ?) "
            "ORDER BY d.detection_time DESC, d.id DESC LIMIT ?",
            (MAX_ARCHIVE_ATTEMPTS, int(limit)),
        ).fetchall()
        data_conn.commit()
        data_conn.execute("DETACH DATABASE ex")
    except Exception:
        data_conn.close()
        raise
    data_conn.close()

    fetch_fn = fetch or fetch_frigate_snapshot
    frigate_url = ((cfg.get("frigate") or {}).get("frigate_url") or "").strip()
    for row in rows:
        event = str(row["frigate_event"])
        result = fetch_fn(frigate_url, event)
        if len(result) == 2:
            content, error = result
            permanent = False
        else:
            content, error, permanent = result[0], result[1], bool(result[2])
        if content:
            save_archive_snapshot(
                event,
                row["display_name"],
                row["score"],
                row["detection_time"],
                row["camera_name"],
                content,
            )
            if int(row["has_archive"] or 0):
                stats["updated"] += 1
            else:
                stats["archived"] += 1
        else:
            _record_archive_failure(event, error, permanent=permanent, now=now)
            if permanent:
                stats["skipped"] += 1
            else:
                stats["failed"] += 1
    if acfg["enabled"]:
        enforce_quota(acfg["max_mb"])
    return stats


def _get_meta(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row is not None else None


def _set_meta(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, str(value)))


def _log_notification(conn, kind, subject, results, now=None):
    stamp = _now_text(now)
    for item in results or []:
        conn.execute(
            "INSERT INTO notify_log (kind, subject, channel, success, error, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                str(kind),
                str(subject)[:200],
                str(item.get("channel", "")),
                1 if item.get("ok") else 0,
                str(item.get("error", ""))[:240],
                stamp,
            ),
        )


def process_notifications(cfg=None, now=None, sender=None, batch_limit=50):
    """Baseline existing detections once, then notify about new species."""
    cfg = cfg if cfg is not None else load_config()
    notif = notifications_config(cfg)
    stats = {"baseline": 0, "processed": 0, "new_species": 0, "notified": 0}
    DB = data_db_path()
    if not DB.exists():
        return stats
    now = _now(now)
    extras = connect_extras()
    try:
        baseline = _get_meta(extras, "notify_baseline")
        if baseline is None:
            data_conn = sqlite3.connect(str(DB))
            data_conn.row_factory = sqlite3.Row
            try:
                rows = data_conn.execute(
                    "SELECT frigate_event, display_name, detection_time FROM detections"
                ).fetchall()
            finally:
                data_conn.close()
            for row in rows:
                event = str(row["frigate_event"])
                extras.execute(
                    "INSERT OR IGNORE INTO processed_events (frigate_event, processed_at) "
                    "VALUES (?, ?)",
                    (event, _now_text(now)),
                )
                extras.execute(
                    "INSERT OR IGNORE INTO first_seen (scientific_name, first_event, first_seen_at) "
                    "VALUES (?, ?, ?)",
                    (
                        str(row["display_name"]),
                        event,
                        str(row["detection_time"] or _now_text(now)),
                    ),
                )
                stats["baseline"] += 1
            _set_meta(extras, "notify_baseline", _now_text(now))
            extras.commit()
            return stats

        data_conn = sqlite3.connect(str(DB))
        data_conn.row_factory = sqlite3.Row
        try:
            data_conn.execute("ATTACH DATABASE ? AS ex", (str(extras_db_path()),))
            rows = data_conn.execute(
                "SELECT d.frigate_event, d.display_name, d.score, d.detection_time, "
                "d.camera_name FROM detections d "
                "LEFT JOIN ex.processed_events p ON p.frigate_event = d.frigate_event "
                "WHERE p.frigate_event IS NULL "
                "ORDER BY d.detection_time ASC, d.id ASC LIMIT ?",
                (int(batch_limit),),
            ).fetchall()
            data_conn.execute("DETACH DATABASE ex")
        finally:
            data_conn.close()

        channels = configured_channels(notif)
        for row in rows:
            event = str(row["frigate_event"])
            scientific = str(row["display_name"] or "")
            extras.execute(
                "INSERT OR IGNORE INTO processed_events (frigate_event, processed_at) "
                "VALUES (?, ?)",
                (event, _now_text(now)),
            )
            seen = extras.execute(
                "SELECT 1 FROM first_seen WHERE scientific_name = ?",
                (scientific,),
            ).fetchone()
            new_species = seen is None
            if new_species:
                extras.execute(
                    "INSERT OR IGNORE INTO first_seen "
                    "(scientific_name, first_event, first_seen_at) VALUES (?, ?, ?)",
                    (
                        scientific,
                        event,
                        str(row["detection_time"] or _now_text(now)),
                    ),
                )
                stats["new_species"] += 1
            stats["processed"] += 1
            extras.commit()

            if (
                new_species
                and notif["notify_new_species"]
                and channels
            ):
                shown = display_name(scientific, cfg=cfg)
                english = english_common_name(scientific) or ""
                subject, message = format_new_species(
                    shown,
                    scientific,
                    str(row["detection_time"] or ""),
                    camera=str(row["camera_name"] or ""),
                    score=float(row["score"] or 0.0),
                    english=english,
                )
                try:
                    if sender is None:
                        results = send_notifications(cfg, subject, message)
                    else:
                        results = sender(cfg, subject, message)
                except Exception as exc:
                    results = [
                        {
                            "channel": "custom",
                            "ok": False,
                            "error": "%s: %s" % (type(exc).__name__, exc),
                        }
                    ]
                results = results or []
                _log_notification(extras, "new_species", subject, results, now=now)
                extras.commit()
                if any(item.get("ok") for item in results):
                    stats["notified"] += 1
    finally:
        extras.close()
    return stats


def _period_bounds(notif, now):
    kind = notif.get("digest", "off")
    if kind not in ("daily", "weekly"):
        return None
    try:
        hour, minute = [int(x) for x in notif["digest_time"].split(":")]
    except Exception:
        hour, minute = 20, 0
    if now.time() < dtime(hour, minute):
        return None
    today = now.date()
    if kind == "daily":
        return {
            "kind": "daily",
            "state_key": "digest_daily",
            "period_key": today.strftime("%Y-%m-%d"),
            "start": today,
            "end": today,
        }
    if now.weekday() != int(notif.get("digest_weekday", 6)):
        return None
    iso = now.isocalendar()
    return {
        "kind": "weekly",
        "state_key": "digest_weekly",
        "period_key": "%04d-W%02d" % (iso[0], iso[1]),
        "start": today - timedelta(days=6),
        "end": today,
    }


def maybe_send_digest(cfg=None, now=None, sender=None):
    cfg = cfg if cfg is not None else load_config()
    notif = notifications_config(cfg)
    now = _now(now)
    bounds = _period_bounds(notif, now)
    if bounds is None:
        return None
    extras = connect_extras()
    try:
        row = extras.execute(
            "SELECT value FROM digest_state WHERE key = ?", (bounds["state_key"],)
        ).fetchone()
        if row is not None and row["value"] == bounds["period_key"]:
            return None
        DB = data_db_path()
        species_counts = []
        total = 0
        if DB.exists():
            conn = sqlite3.connect(str(DB))
            try:
                rows = conn.execute(
                    "SELECT display_name, COUNT(*) AS c FROM detections "
                    "WHERE DATE(detection_time) >= ? AND DATE(detection_time) <= ? "
                    "GROUP BY display_name ORDER BY c DESC, display_name ASC",
                    (bounds["start"].strftime("%Y-%m-%d"), bounds["end"].strftime("%Y-%m-%d")),
                ).fetchall()
            finally:
                conn.close()
            for scientific, count in rows:
                count = int(count or 0)
                total += count
                species_counts.append((display_name(scientific, cfg=cfg), count))
        if total == 0:
            # Noch keine Erkennungen im Zeitraum: nicht als "erledigt" markieren,
            # damit spätere Erkennungen am selben Tag noch eine Zusammenfassung auslösen.
            return {"sent": False, "reason": "keine Erkennungen im Zeitraum", "total": 0}
        channels = configured_channels(notif)
        if not channels:
            return {"sent": False, "reason": "kein Kanal konfiguriert", "total": total}
        subject, message = format_digest(
            bounds["kind"],
            bounds["start"].strftime("%d.%m.%Y"),
            bounds["end"].strftime("%d.%m.%Y"),
            total,
            species_counts,
        )
        try:
            if sender is None:
                results = send_notifications(cfg, subject, message)
            else:
                results = sender(cfg, subject, message)
        except Exception as exc:
            results = [
                {
                    "channel": "custom",
                    "ok": False,
                    "error": "%s: %s" % (type(exc).__name__, exc),
                }
            ]
        results = results or []
        extras.execute(
            "INSERT OR REPLACE INTO digest_state (key, value) VALUES (?, ?)",
            (bounds["state_key"], bounds["period_key"]),
        )
        _log_notification(extras, "digest_" + bounds["kind"], subject, results, now=now)
        extras.commit()
        return {
            "sent": any(item.get("ok") for item in results),
            "total": total,
            "species": len(species_counts),
            "results": results,
        }
    finally:
        extras.close()


def sync_homeassistant(
    cfg=None, now=None, publisher=None, force_discovery=False, cache=None
):
    cfg = cfg if cfg is not None else load_config()
    if not homeassistant_config(cfg).get("enabled", True):
        return None
    cache = cache if cache is not None else _HA_CACHE
    topics, signature = build_ha_payloads(cfg, now=now)
    if (
        not force_discovery
        and cache.get("published")
        and cache.get("signature") == signature
    ):
        return {"published": False, "signature": signature}
    ok, detail = publish_ha(cfg, topics, publisher=publisher)
    if ok:
        cache["signature"] = signature
        cache["published"] = True
    return {"published": bool(ok), "signature": signature, "detail": detail}


def _save_worker_status(summary, now=None):
    """Store the last run summary in extras.db for the diagnostics page."""
    conn = connect_extras()
    try:
        _set_meta(
            conn,
            "worker_status",
            json.dumps(
                {"last_run": _now_text(now), "summary": summary},
                ensure_ascii=False,
                default=str,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def run_once(cfg=None, now=None, fetch=None, sender=None, publisher=None, ha_cache=None):
    cfg = cfg if cfg is not None else load_config()
    now = _now(now)
    summary = {}
    try:
        summary["archive"] = archive_pending(cfg, fetch=fetch, now=now)
    except Exception as exc:
        summary["archive_error"] = "%s: %s" % (type(exc).__name__, exc)
        print("[wamf-extras] Archiv-Fehler: %s" % summary["archive_error"], flush=True)
    try:
        summary["notifications"] = process_notifications(cfg, now=now, sender=sender)
    except Exception as exc:
        summary["notifications_error"] = "%s: %s" % (type(exc).__name__, exc)
        print(
            "[wamf-extras] Benachrichtigungs-Fehler: %s" % summary["notifications_error"],
            flush=True,
        )
    try:
        summary["digest"] = maybe_send_digest(cfg, now=now, sender=sender)
    except Exception as exc:
        summary["digest_error"] = "%s: %s" % (type(exc).__name__, exc)
        print("[wamf-extras] Digest-Fehler: %s" % summary["digest_error"], flush=True)
    try:
        summary["homeassistant"] = sync_homeassistant(
            cfg, now=now, publisher=publisher, cache=ha_cache
        )
        if summary["homeassistant"] and summary["homeassistant"].get("published") is False:
            detail = str(summary["homeassistant"].get("detail") or "")
            if detail:
                stamp = time.time()
                if stamp - _HA_LAST_ERROR_LOG[0] > 300:
                    _HA_LAST_ERROR_LOG[0] = stamp
                    print("[wamf-extras] Home Assistant: %s" % detail, flush=True)
    except Exception as exc:
        summary["homeassistant_error"] = "%s: %s" % (type(exc).__name__, exc)
        print(
            "[wamf-extras] Home-Assistant-Fehler: %s" % summary["homeassistant_error"],
            flush=True,
        )
    try:
        _save_worker_status(summary, now=now)
    except Exception:
        pass
    return summary


def start_worker():
    """Start the daemon worker thread once per process."""
    global _worker_thread
    if os.environ.get("WAMF_DISABLE_WORKER") == "1":
        return None
    with _worker_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return _worker_thread
        try:
            interval = float(os.environ.get("WAMF_WORKER_INTERVAL", "15"))
        except Exception:
            interval = 15.0
        interval = max(2.0, interval)

        def _loop():
            print(
                "[wamf-extras] Hintergrund-Worker gestartet (Archiv, Benachrichtigungen, Statistik/HA)",
                flush=True,
            )
            time.sleep(2)
            while True:
                try:
                    run_once()
                except Exception as exc:
                    print(
                        "[wamf-extras] Worker-Fehler: %s: %s"
                        % (type(exc).__name__, exc),
                        flush=True,
                    )
                time.sleep(interval)

        thread = threading.Thread(target=_loop, name="wamf-extras-worker", daemon=True)
        thread.start()
        _worker_thread = thread
        return thread
