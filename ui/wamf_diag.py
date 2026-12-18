"""Diagnostics / setup assistant routes (/diagnose).

Python 3.8 compatible. Provides:
- configuration summary (without secrets) + static warnings
- systems check: Frigate API/version/cameras, MQTT TCP, archive, database
- live MQTT sniff of <main_topic>/events (classifies which events would be processed)
- recent Frigate events (/api/events) for quick verification
- worker status (last run summary), notification log, storage/system info
"""

import json
import os
import shutil
import socket
import sqlite3
import sys
import time
import uuid
from datetime import datetime
from urllib.parse import urlparse

from flask import Blueprint, render_template, request

from wamf_archive import archive_stats
from wamf_core import (
    EXTENSIONS_VERSION,
    archive_config,
    archive_dir,
    as_bool,
    bird_db_path,
    config_path,
    connect_extras,
    data_db_path,
    extras_db_path,
    german_names,
    homeassistant_config,
    load_config,
    notifications_config,
    ui_config,
)
from wamf_notify import configured_channels

try:
    import requests
except Exception:  # pragma: no cover - requests is an upstream dependency
    requests = None

try:
    import paho.mqtt.client as mqtt
except Exception:  # pragma: no cover - paho-mqtt is an upstream dependency
    mqtt = None

diag_bp = Blueprint("diag", __name__)


def _cameras(cfg):
    frigate = cfg.get("frigate") or {}
    cams = frigate.get("camera") or []
    if isinstance(cams, str):
        cams = cams.split(",")
    out = []
    for cam in cams:
        cam = str(cam).strip()
        if cam and cam not in out:
            out.append(cam)
    return out


def _valid_http_url(value):
    parsed = urlparse(str(value or "").strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _extract_camera_names(data):
    cams = data.get("cameras") if isinstance(data, dict) else None
    if isinstance(cams, dict):
        return sorted(str(k) for k in cams.keys())
    if isinstance(cams, list):
        names = []
        for item in cams:
            if isinstance(item, str) and item.strip():
                names.append(item.strip())
            elif isinstance(item, dict) and item.get("name"):
                names.append(str(item["name"]).strip())
        return sorted(set(names))
    return []


def _format_epoch(value):
    try:
        return datetime.fromtimestamp(float(value)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(value or "")


def _fmt_bytes(value):
    try:
        size = float(value or 0)
    except Exception:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            if unit == "B":
                return "%d B" % int(size)
            return "%.1f %s" % (size, unit)
        size /= 1024.0
    return "%.1f GB" % size


def _config_summary(cfg):
    frigate = cfg.get("frigate") or {}
    classification = cfg.get("classification") or {}
    webui = cfg.get("webui") or {}
    acfg = archive_config(cfg)
    ucfg = ui_config(cfg)
    ha = homeassistant_config(cfg)
    notif = notifications_config(cfg)
    channels = configured_channels(notif)
    from wamf_notify import CHANNEL_LABELS

    digest_label = notif["digest"]
    if digest_label in ("daily", "weekly"):
        digest_text = "%s um %s" % (
            "täglich" if digest_label == "daily" else "wöchentlich",
            notif["digest_time"],
        )
        if digest_label == "weekly":
            weekdays = [
                "Montag",
                "Dienstag",
                "Mittwoch",
                "Donnerstag",
                "Freitag",
                "Samstag",
                "Sonntag",
            ]
            digest_text += " (%s)" % weekdays[notif["digest_weekday"]]
    else:
        digest_text = "aus"
    return [
        ("Frigate-URL", str(frigate.get("frigate_url", ""))),
        (
            "MQTT-Broker",
            "%s (Auth: %s%s)"
            % (
                frigate.get("mqtt_server", ""),
                "an" if as_bool(frigate.get("mqtt_auth")) else "aus",
                ", User: %s" % frigate.get("mqtt_username", "")
                if as_bool(frigate.get("mqtt_auth"))
                else "",
            ),
        ),
        ("Kameras (nur diese)", ", ".join(_cameras(cfg)) or "(keine)"),
        ("Objekt / Threshold", "%s / %s" % (frigate.get("object", "bird"), classification.get("threshold", 0.7))),
        ("Web-Port", str(webui.get("port", 7766))),
        ("Lokales Archiv", "%s (max. %d MB)" % ("an" if acfg["enabled"] else "aus", acfg["max_mb"])),
        ("Deutsche Vogelnamen", "an" if ucfg["german_names"] else "aus"),
        ("Home Assistant Discovery", "%s (Prefix: %s)" % ("an" if ha["enabled"] else "aus", ha["discovery_prefix"])),
        ("Benachrichtigungskanäle", ", ".join(CHANNEL_LABELS.get(c, c) for c in channels) or "(keine)"),
        ("Zusammenfassung", digest_text),
        ("Neue-Art-Meldung", "an" if notif["notify_new_species"] else "aus"),
    ]


def _config_warnings(cfg):
    warnings = []
    frigate = cfg.get("frigate") or {}
    url = str(frigate.get("frigate_url") or "")
    mqtt_server = str(frigate.get("mqtt_server") or "")
    if "192.168.1.75" in url:
        warnings.append(("warn", "Frigate-URL steht noch auf dem Upstream-Beispielwert (192.168.1.75:5000)."))
    if mqtt_server == "192.168.1.75":
        warnings.append(("warn", "MQTT-Broker steht noch auf dem Upstream-Beispielwert (192.168.1.75)."))
    if not _cameras(cfg):
        warnings.append(("warn", "Keine Kamera in frigate.camera konfiguriert – es werden keine Events verarbeitet."))
    if str(frigate.get("object") or "bird") != "bird":
        warnings.append(
            (
                "warn",
                "Upstream prüft das Objekt fest auf 'bird' – die Einstellung 'Objekt' wird im gepinnten Code nicht ausgewertet.",
            )
        )
    notif = notifications_config(cfg)
    if notif["digest"] in ("daily", "weekly") and not configured_channels(notif):
        warnings.append(
            ("warn", "Zusammenfassung ist aktiv, aber kein Benachrichtigungskanal konfiguriert.")
        )
    if notif["notify_new_species"] and not configured_channels(notif):
        warnings.append(
            ("info", "Neue-Art-Meldungen sind an, aber noch kein Kanal (ntfy/Telegram/Discord/E-Mail) konfiguriert.")
        )
    if not german_names():
        warnings.append(("warn", "Deutsche Namensliste (birdnames_de.json) nicht gefunden oder leer."))
    if not data_db_path().exists():
        warnings.append(("info", "Noch keine Datenbank vorhanden – es wurden noch keine Erkennungen gespeichert."))
    if not config_path().exists():
        warnings.append(("warn", "Config-Datei config.yml nicht gefunden."))
    return warnings


def _worker_status():
    try:
        conn = connect_extras()
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'worker_status'").fetchone()
            if row is None:
                return None
            data = json.loads(row["value"])
            return data if isinstance(data, dict) else None
        finally:
            conn.close()
    except Exception:
        return None


def _notify_log(limit=5):
    try:
        conn = connect_extras()
        try:
            rows = conn.execute(
                "SELECT kind, subject, channel, success, error, created_at "
                "FROM notify_log ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
    except Exception:
        return []


def _system_info(cfg=None):
    info = {
        "extensions_version": EXTENSIONS_VERSION,
        "python_version": sys.version.split()[0],
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "tz": os.environ.get("TZ", ""),
        "config_path": str(config_path()),
        "data_dir": str(data_db_path().parent),
        "db_size": _fmt_bytes(0),
        "extras_size": _fmt_bytes(0),
        "detections_total": 0,
        "species_total": 0,
        "archive": archive_stats(),
        "archive_size": "0 B",
        "disk_free": "",
        "disk_total": "",
        "bird_db_exists": bird_db_path().exists(),
        "extras_path": str(extras_db_path()),
    }
    try:
        DB = data_db_path()
        if DB.exists():
            info["db_size"] = _fmt_bytes(DB.stat().st_size)
            conn = sqlite3.connect(str(DB))
            try:
                info["detections_total"] = int(
                    conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0] or 0
                )
                info["species_total"] = int(
                    conn.execute("SELECT COUNT(DISTINCT display_name) FROM detections").fetchone()[0]
                    or 0
                )
            finally:
                conn.close()
    except Exception:
        pass
    try:
        ex = extras_db_path()
        if ex.exists():
            info["extras_size"] = _fmt_bytes(ex.stat().st_size)
    except Exception:
        pass
    try:
        info["archive_size"] = _fmt_bytes(info["archive"].get("bytes", 0))
    except Exception:
        pass
    try:
        data_dir = data_db_path().parent
        target = str(data_dir if data_dir.exists() else data_dir.parent)
        usage = shutil.disk_usage(target)
        info["disk_free"] = _fmt_bytes(usage.free)
        info["disk_total"] = _fmt_bytes(usage.total)
    except Exception:
        pass
    return info


def run_checks(cfg=None):
    """Run connectivity/system checks; returns list of (level, message)."""
    cfg = cfg if cfg is not None else load_config()
    results = []
    frigate = cfg.get("frigate") or {}
    base = str(frigate.get("frigate_url") or "").strip().rstrip("/")
    if not _valid_http_url(base):
        results.append(("err", "Frigate-URL ist ungültig: %r" % base))
    elif requests is None:
        results.append(("err", "Python-Paket 'requests' ist nicht verfügbar."))
    else:
        try:
            resp = requests.get(base + "/api/version", timeout=3)
            if resp.status_code == 200:
                version = ""
                try:
                    payload = resp.json()
                    if isinstance(payload, dict) and payload.get("version"):
                        version = " (Version %s)" % payload.get("version")
                except Exception:
                    pass
                results.append(("ok", "Frigate erreichbar: %s/api/version HTTP 200%s" % (base, version)))
            elif resp.status_code in (401, 403):
                results.append(
                    ("warn", "Frigate erreichbar, aber HTTP %s (Authentifizierung aktiv?)" % resp.status_code)
                )
            else:
                results.append(("err", "Frigate antwortet mit HTTP %s (%s/api/version)" % (resp.status_code, base)))
        except Exception as exc:
            results.append(("err", "Frigate nicht erreichbar (%s): %s" % (base, type(exc).__name__)))
        try:
            resp = requests.get(base + "/api/config", timeout=3)
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except Exception:
                    data = {}
                cams = _extract_camera_names(data)
                configured = _cameras(cfg)
                if cams:
                    missing = [c for c in configured if c not in cams]
                    if missing:
                        results.append(
                            (
                                "warn",
                                "Frigate-Kameras: %s – konfigurierte Kamera(s) fehlen: %s"
                                % (", ".join(cams), ", ".join(missing)),
                            )
                        )
                    else:
                        results.append(
                            (
                                "ok",
                                "Frigate-Kameras (%d): %s – konfiguriert: %s"
                                % (len(cams), ", ".join(cams), ", ".join(configured) or "(keine)"),
                            )
                        )
                else:
                    results.append(("warn", "Frigate /api/config liefert keine Kameranamen."))
            elif resp.status_code not in (200,):
                results.append(("warn", "Frigate /api/config antwortet HTTP %s." % resp.status_code))
        except Exception as exc:
            results.append(("warn", "Frigate /api/config nicht abrufbar (%s)." % type(exc).__name__))

    mqtt_server = str(frigate.get("mqtt_server") or "").strip()
    if not mqtt_server:
        results.append(("err", "MQTT-Server ist nicht konfiguriert."))
    else:
        try:
            with socket.create_connection((mqtt_server, 1883), timeout=3):
                results.append(("ok", "MQTT-Broker %s:1883 erreichbar (TCP)" % mqtt_server))
        except Exception as exc:
            results.append(("err", "MQTT-Broker %s:1883 nicht erreichbar (%s)" % (mqtt_server, type(exc).__name__)))

    try:
        stats = archive_stats()
        if stats.get("enabled"):
            results.append(
                (
                    "ok",
                    "Lokales Archiv aktiv: %d Bild(er), %.1f MB von max. %d MB"
                    % (stats["count"], stats["mb"], stats["max_mb"]),
                )
            )
        else:
            results.append(("warn", "Lokales Archiv ist deaktiviert."))
    except Exception as exc:
        results.append(("err", "Archiv-Status nicht lesbar: %s" % exc))

    try:
        DB = data_db_path()
        if DB.exists():
            conn = sqlite3.connect(str(DB))
            try:
                count = int(conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0] or 0)
                species = int(
                    conn.execute("SELECT COUNT(DISTINCT display_name) FROM detections").fetchone()[0]
                    or 0
                )
            finally:
                conn.close()
            results.append(("ok", "Datenbank lesbar: %d Erkennung(en), %d Art(en)" % (count, species)))
        else:
            results.append(("warn", "Datenbank %s existiert noch nicht." % DB))
    except Exception as exc:
        results.append(("err", "Datenbank nicht lesbar: %s" % exc))
    return results


def recent_frigate_events(cfg=None, limit=5, timeout=4, requests_module=None):
    """Fetch recent events from Frigate /api/events. Returns (events, error)."""
    cfg = cfg if cfg is not None else load_config()
    req = requests_module or requests
    if req is None:
        return [], "Python-Paket 'requests' ist nicht verfügbar."
    frigate = cfg.get("frigate") or {}
    base = str(frigate.get("frigate_url") or "").strip().rstrip("/")
    if not _valid_http_url(base):
        return [], "Frigate-URL ungültig – bitte unter ⚙️ Einstellungen setzen."
    try:
        resp = req.get(base + "/api/events", params={"limit": int(limit)}, timeout=timeout)
    except Exception as exc:
        return [], "Frigate nicht erreichbar (%s): %s" % (base, type(exc).__name__)
    if resp.status_code != 200:
        return [], "Frigate-API antwortet HTTP %s (/api/events)." % resp.status_code
    try:
        data = resp.json()
    except Exception:
        data = None
    if not isinstance(data, list):
        return [], "Frigate liefert keine Event-Liste (/api/events)."
    cameras = _cameras(cfg)
    events = []
    for item in data[: int(limit)]:
        if not isinstance(item, dict):
            continue
        camera = str(item.get("camera") or "")
        label = str(item.get("label") or "")
        score = item.get("top_score")
        if score is None:
            score = item.get("score")
        try:
            score = float(score or 0.0)
        except Exception:
            score = 0.0
        events.append(
            {
                "id": str(item.get("id") or ""),
                "camera": camera,
                "label": label,
                "score": score,
                "start_time": _format_epoch(item.get("start_time")),
                "type": str(item.get("type") or "end"),
                "accepted": camera in cameras and label == "bird",
                "has_snapshot": bool(item.get("has_snapshot", True)),
                "has_clip": bool(item.get("has_clip", False)),
            }
        )
    return events, None


def sniff_mqtt(cfg=None, duration=None, mqtt_module=None):
    """Listen for <main_topic>/events for a few seconds and classify events."""
    cfg = cfg if cfg is not None else load_config()
    if mqtt_module is None:
        mqtt_module = mqtt
    if duration is None:
        try:
            duration = float(os.environ.get("WAMF_DIAG_SNIFF_SECONDS", "5"))
        except Exception:
            duration = 5.0
    try:
        duration = max(0.0, min(15.0, float(duration)))
    except Exception:
        duration = 5.0
    frigate = cfg.get("frigate") or {}
    host = str(frigate.get("mqtt_server") or "").strip()
    main_topic = str(frigate.get("main_topic") or "frigate").strip("/") or "frigate"
    topic = main_topic + "/events"
    cameras = _cameras(cfg)
    result = {
        "ok": False,
        "error": None,
        "topic": topic,
        "host": host,
        "duration": duration,
        "messages": [],
        "count": 0,
        "accepted": 0,
    }
    if not host:
        result["error"] = "MQTT-Server ist nicht konfiguriert."
        return result
    if mqtt_module is None:
        result["error"] = "Python-Paket 'paho-mqtt' ist nicht verfügbar."
        return result
    try:
        with socket.create_connection((host, 1883), timeout=2):
            pass
    except Exception as exc:
        result["error"] = "MQTT-Broker %s:1883 nicht erreichbar (%s)" % (host, type(exc).__name__)
        return result

    def on_message(client_, userdata_, message):
        payload = message.payload
        if isinstance(payload, bytes):
            text = payload.decode("utf-8", "replace")
        else:
            text = str(payload)
        result["count"] += 1
        if len(result["messages"]) >= 50:
            return
        try:
            data = json.loads(text)
        except Exception:
            result["messages"].append(
                {
                    "type": "?",
                    "camera": "",
                    "label": "",
                    "frigate_event": "",
                    "score": 0.0,
                    "start_time": "",
                    "camera_ok": False,
                    "label_ok": False,
                    "accepted": False,
                    "reason": "kein gültiges JSON",
                }
            )
            return
        after = data.get("after") if isinstance(data, dict) else None
        if not isinstance(after, dict):
            after = {}
        camera = str(after.get("camera") or "")
        label = str(after.get("label") or "")
        score = after.get("score")
        if score is None:
            score = after.get("top_score")
        try:
            score = float(score or 0.0)
        except Exception:
            score = 0.0
        camera_ok = camera in cameras
        label_ok = label == "bird"
        accepted = camera_ok and label_ok
        if accepted:
            result["accepted"] += 1
            reason = "Kamera und Objekt passen – Event wird verarbeitet"
        elif not camera_ok and not label_ok:
            reason = "Kamera nicht konfiguriert und Objekt ist nicht 'bird'"
        elif not camera_ok:
            reason = "Kamera '%s' ist nicht in frigate.camera" % camera
        else:
            reason = "Objekt '%s' ist nicht 'bird' (Upstream prüft fest auf bird)" % label
        result["messages"].append(
            {
                "type": str(data.get("type") or "") if isinstance(data, dict) else "",
                "camera": camera,
                "label": label,
                "frigate_event": str(after.get("id") or ""),
                "score": score,
                "start_time": _format_epoch(after.get("start_time")),
                "camera_ok": camera_ok,
                "label_ok": label_ok,
                "accepted": accepted,
                "reason": reason,
            }
        )

    client = None
    try:
        client = mqtt_module.Client("wamf-diag-" + uuid.uuid4().hex[:8])
        if as_bool(frigate.get("mqtt_auth")):
            client.username_pw_set(
                str(frigate.get("mqtt_username") or ""),
                str(frigate.get("mqtt_password") or ""),
            )
        client.on_message = on_message
        client.connect(host, 1883, 30)
        client.loop_start()
        client.subscribe(topic)
        deadline = time.time() + duration
        while time.time() < deadline:
            time.sleep(min(0.05, max(0.0, deadline - time.time())))
        result["ok"] = True
    except Exception as exc:
        result["error"] = "MQTT-Mitschnitt fehlgeschlagen (%s)" % type(exc).__name__
    finally:
        if client is not None:
            for action in ("loop_stop", "disconnect"):
                try:
                    getattr(client, action)()
                except Exception:
                    pass
    return result


@diag_bp.route("/diagnose", methods=["GET", "POST"])
def diagnose():
    cfg = load_config()
    action = request.form.get("action") if request.method == "POST" else None
    results = []
    sniff = None
    frigate_events = None
    frigate_error = None
    if action == "check":
        results = run_checks(cfg)
    elif action == "sniff":
        sniff = sniff_mqtt(cfg)
    elif action == "frigate_events":
        frigate_events, frigate_error = recent_frigate_events(cfg)
    return render_template(
        "diagnose.html",
        summary=_config_summary(cfg),
        warnings=_config_warnings(cfg),
        results=results,
        sniff=sniff,
        frigate_events=frigate_events,
        frigate_error=frigate_error,
        worker_status=_worker_status(),
        notify_log=_notify_log(),
        system_info=_system_info(cfg),
        active_action=action,
    )
