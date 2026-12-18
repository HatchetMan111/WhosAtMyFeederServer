"""In-UI settings, gallery, archive and stats routes for WhosAtMyFeeder.

Added by the Proxmox installer (ui/settings_routes.py + wamf_*.py + templates/*):
- /settings: edit Frigate URL, MQTT broker/auth, cameras, object, threshold,
  local archive, notifications, German names and Home Assistant discovery; test
  connectivity/notifications and save config.yml with an automatic restart.
- /gallery: preview cards per detected bird species (local archive first,
  Frigate proxy fallback), click opens snapshot/clip, empty state guidance.
- /archive/<event>/snapshot.jpg: locally archived best snapshots.
- /stats + /stats/export.csv: German statistics page and CSV export.

Python 3.8 compatible (container image python:3.8).
"""

import os
import re
import signal
import socket
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from flask import Blueprint, abort, render_template, request, send_file, url_for

from wamf_archive import archive_stats, get_archive_for_event, get_species_archive
from wamf_backup import backup_bp  # noqa: F401  (re-exported for webui.py import)
from wamf_core import (
    archive_config,
    as_bool,
    config_path,
    data_db_path,
    display_name,
    english_common_name,
    homeassistant_config,
    load_config,
    notifications_config,
    ui_config,
    yaml_quote,
)
from wamf_diag import diag_bp  # noqa: F401  (re-exported for webui.py import)
from wamf_notify import CHANNEL_LABELS, configured_channels, send_notifications
from wamf_stats import stats_bp  # noqa: F401  (re-exported for webui.py import)

try:
    import requests
except Exception:  # pragma: no cover - requests is an upstream dependency
    requests = None

settings_bp = Blueprint("settings", __name__)
gallery_bp = Blueprint("gallery", __name__)

BASE_DIR = Path(__file__).resolve().parent


def _as_bool(value):
    return as_bool(value)


def _yaml_quote(value):
    return yaml_quote(value)


def _load_config():
    return load_config()


def _cameras_from_config(frigate):
    cams = frigate.get("camera") or []
    if isinstance(cams, str):
        cams = [c.strip() for c in cams.split(",") if c.strip()]
    if not isinstance(cams, (list, tuple)):
        cams = []
    return [str(c).strip() for c in cams if str(c).strip()]


def _split_cameras_text(text):
    return [c.strip() for c in str(text or "").split(",") if c.strip()]


def _parse_cameras_form(form):
    """Collect camera names from checkboxes (multi-value) or manual text input."""
    out = []
    for item in form.getlist("cameras"):
        for part in str(item or "").split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def _get_text(form, name, default=""):
    if name not in form:
        return default
    value = form.get(name)
    if value is None:
        return default
    return str(value).strip()


def _get_checkbox(form, name, default=False):
    if name not in form:
        return default
    if hasattr(form, "getlist"):
        values = form.getlist(name)
    else:
        values = [form.get(name)]
    return any(_as_bool(v) for v in values)


def _valid_http_url(url):
    parsed = urlparse(str(url or "").strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _valid_time(value):
    try:
        parts = str(value).strip().split(":")
        if len(parts) != 2:
            return False
        hour = int(parts[0])
        minute = int(parts[1])
    except Exception:
        return False
    return 0 <= hour <= 23 and 0 <= minute <= 59


def _normalize_time(value):
    hour, minute = [int(x) for x in str(value).strip().split(":")]
    return "%02d:%02d" % (hour, minute)


def _valid_email(value):
    return bool(re.match(r"^[^@\s]+@[^@\s]+$", str(value or "").strip()))


def _display_values(cfg):
    frigate = cfg.get("frigate") or {}
    classification = cfg.get("classification") or {}
    threshold = classification.get("threshold", 0.7)
    acfg = archive_config(cfg)
    ucfg = ui_config(cfg)
    ha = homeassistant_config(cfg)
    notif = notifications_config(cfg)
    return {
        "frigate_url": str(frigate.get("frigate_url", "http://192.168.1.75:5000")),
        "mqtt_server": str(frigate.get("mqtt_server", "192.168.1.75")),
        "mqtt_auth": _as_bool(frigate.get("mqtt_auth", False)),
        "mqtt_username": str(frigate.get("mqtt_username", "")),
        "cameras": ", ".join(_cameras_from_config(frigate)),
        "object": str(frigate.get("object", "bird")),
        "threshold": str(threshold),
        "archive_enabled": acfg["enabled"],
        "archive_max_mb": str(acfg["max_mb"]),
        "german_names": ucfg["german_names"],
        "ha_enabled": ha["enabled"],
        "ha_discovery_prefix": ha["discovery_prefix"],
        "notify_new_species": notif["notify_new_species"],
        "digest": notif["digest"],
        "digest_time": notif["digest_time"],
        "digest_weekday": str(notif["digest_weekday"]),
        "ntfy_url": "",
        "ntfy_token": "",
        "telegram_bot_token": "",
        "telegram_chat_id": notif["telegram_chat_id"],
        "discord_webhook_url": "",
        "smtp_host": notif["smtp_host"],
        "smtp_port": str(notif["smtp_port"]),
        "smtp_username": notif["smtp_username"],
        "smtp_password": "",
        "smtp_from": notif["smtp_from"],
        "smtp_to": notif["smtp_to"],
        "smtp_tls": notif["smtp_tls"],
        "has_ntfy_url": bool(notif["ntfy_url"]),
        "has_ntfy_token": bool(notif["ntfy_token"]),
        "has_telegram_bot_token": bool(notif["telegram_bot_token"]),
        "has_discord_webhook_url": bool(notif["discord_webhook_url"]),
        "has_smtp_password": bool(notif["smtp_password"]),
    }


def _form_values(form, cfg):
    acfg = archive_config(cfg)
    ucfg = ui_config(cfg)
    ha = homeassistant_config(cfg)
    notif = notifications_config(cfg)
    entered_ntfy = _get_text(form, "ntfy_url", "")
    entered_ntfy_token = _get_text(form, "ntfy_token", "")
    entered_tg_token = _get_text(form, "telegram_bot_token", "")
    entered_discord = _get_text(form, "discord_webhook_url", "")
    entered_smtp_pw = _get_text(form, "smtp_password", "")
    return {
        "frigate_url": (form.get("frigate_url") or "").strip(),
        "mqtt_server": (form.get("mqtt_server") or "").strip(),
        "mqtt_auth": _as_bool(form.get("mqtt_auth")),
        "mqtt_username": (form.get("mqtt_username") or "").strip(),
        "cameras": ", ".join(_parse_cameras_form(form)),
        "object": (form.get("object") or "").strip(),
        "threshold": (form.get("threshold") or "").strip(),
        "archive_enabled": _get_checkbox(form, "archive_enabled", acfg["enabled"]),
        "archive_max_mb": _get_text(form, "archive_max_mb", str(acfg["max_mb"])),
        "german_names": _get_checkbox(form, "german_names", ucfg["german_names"]),
        "ha_enabled": _get_checkbox(form, "ha_enabled", ha["enabled"]),
        "ha_discovery_prefix": _get_text(
            form, "ha_discovery_prefix", ha["discovery_prefix"]
        ),
        "notify_new_species": _get_checkbox(
            form, "notify_new_species", notif["notify_new_species"]
        ),
        "digest": _get_text(form, "digest", notif["digest"]),
        "digest_time": _get_text(form, "digest_time", notif["digest_time"]),
        "digest_weekday": _get_text(
            form, "digest_weekday", str(notif["digest_weekday"])
        ),
        "ntfy_url": "",
        "ntfy_token": "",
        "telegram_bot_token": "",
        "telegram_chat_id": _get_text(
            form, "telegram_chat_id", notif["telegram_chat_id"]
        ),
        "discord_webhook_url": "",
        "smtp_host": _get_text(form, "smtp_host", notif["smtp_host"]),
        "smtp_port": _get_text(form, "smtp_port", str(notif["smtp_port"])),
        "smtp_username": _get_text(form, "smtp_username", notif["smtp_username"]),
        "smtp_password": "",
        "smtp_from": _get_text(form, "smtp_from", notif["smtp_from"]),
        "smtp_to": _get_text(form, "smtp_to", notif["smtp_to"]),
        "smtp_tls": _get_checkbox(form, "smtp_tls", notif["smtp_tls"]),
        "has_ntfy_url": bool(entered_ntfy or notif["ntfy_url"]),
        "has_ntfy_token": bool(entered_ntfy_token or notif["ntfy_token"]),
        "has_telegram_bot_token": bool(
            entered_tg_token or notif["telegram_bot_token"]
        ),
        "has_discord_webhook_url": bool(
            entered_discord or notif["discord_webhook_url"]
        ),
        "has_smtp_password": bool(entered_smtp_pw or notif["smtp_password"]),
    }


def _parse_extended(form, cfg):
    """Validate the new (archive/notifications/UI/HA) settings fields."""
    errors = []
    acfg = archive_config(cfg)
    ucfg = ui_config(cfg)
    ha = homeassistant_config(cfg)
    notif = notifications_config(cfg)

    archive_enabled = _get_checkbox(form, "archive_enabled", acfg["enabled"])
    max_raw = _get_text(form, "archive_max_mb", str(acfg["max_mb"]))
    archive_max_mb = acfg["max_mb"]
    try:
        parsed_mb = float(str(max_raw).replace(",", "."))
        if not (10 <= parsed_mb <= 100000) or parsed_mb != int(parsed_mb):
            raise ValueError
        archive_max_mb = int(parsed_mb)
    except Exception:
        errors.append(
            "Archiv-Größe muss eine ganze Zahl zwischen 10 und 100000 MB sein."
        )

    german_names = _get_checkbox(form, "german_names", ucfg["german_names"])

    ha_enabled = _get_checkbox(form, "ha_enabled", ha["enabled"])
    ha_prefix = _get_text(form, "ha_discovery_prefix", ha["discovery_prefix"])
    ha_prefix = ha_prefix.strip().strip("/") or "homeassistant"
    if not re.match(r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*$", ha_prefix):
        errors.append(
            "Home-Assistant-Discovery-Prefix: nur Buchstaben, Zahlen, _ - und / erlaubt (z. B. homeassistant)."
        )
        ha_prefix = ha["discovery_prefix"]

    notify_new_species = _get_checkbox(
        form, "notify_new_species", notif["notify_new_species"]
    )
    digest = _get_text(form, "digest", notif["digest"]).lower()
    if digest not in ("off", "daily", "weekly"):
        errors.append("Zusammenfassung: bitte 'off', 'daily' oder 'weekly' wählen.")
        digest = notif["digest"]
    digest_time = _get_text(form, "digest_time", notif["digest_time"])
    if not _valid_time(digest_time):
        errors.append("Uhrzeit der Zusammenfassung muss im Format HH:MM (z. B. 20:00) angegeben werden.")
        digest_time = notif["digest_time"]
    else:
        digest_time = _normalize_time(digest_time)
    digest_weekday_raw = _get_text(
        form, "digest_weekday", str(notif["digest_weekday"])
    )
    try:
        digest_weekday = int(digest_weekday_raw)
        if not (0 <= digest_weekday <= 6):
            raise ValueError
    except Exception:
        errors.append("Wochentag der Zusammenfassung muss zwischen 0 (Montag) und 6 (Sonntag) liegen.")
        digest_weekday = notif["digest_weekday"]

    def secret(name, current):
        raw = _get_text(form, name, "")
        return raw if raw else current

    ntfy_url = secret("ntfy_url", notif["ntfy_url"])
    ntfy_token = secret("ntfy_token", notif["ntfy_token"])
    if ntfy_url and not _valid_http_url(ntfy_url):
        errors.append("ntfy-URL muss mit http:// oder https:// beginnen und einen Host enthalten.")
    telegram_bot_token = secret("telegram_bot_token", notif["telegram_bot_token"])
    telegram_chat_id = _get_text(
        form, "telegram_chat_id", notif["telegram_chat_id"]
    )
    if telegram_bot_token and not telegram_chat_id:
        errors.append("Telegram: Chat-ID ist erforderlich, wenn ein Bot-Token gesetzt ist.")
    if telegram_chat_id and not telegram_bot_token:
        errors.append("Telegram: Bot-Token ist erforderlich, wenn eine Chat-ID gesetzt ist.")
    discord_webhook_url = secret(
        "discord_webhook_url", notif["discord_webhook_url"]
    )
    if discord_webhook_url and not _valid_http_url(discord_webhook_url):
        errors.append("Discord-Webhook-URL muss mit http:// oder https:// beginnen.")

    smtp_host = _get_text(form, "smtp_host", notif["smtp_host"])
    smtp_port_raw = _get_text(form, "smtp_port", str(notif["smtp_port"]))
    smtp_port = notif["smtp_port"]
    try:
        parsed_port = int(smtp_port_raw)
        if not (1 <= parsed_port <= 65535):
            raise ValueError
        smtp_port = parsed_port
    except Exception:
        errors.append("E-Mail: SMTP-Port muss zwischen 1 und 65535 liegen.")
    smtp_username = _get_text(form, "smtp_username", notif["smtp_username"])
    smtp_password = secret("smtp_password", notif["smtp_password"])
    smtp_from = _get_text(form, "smtp_from", notif["smtp_from"])
    smtp_to = _get_text(form, "smtp_to", notif["smtp_to"])
    smtp_tls = _get_checkbox(form, "smtp_tls", notif["smtp_tls"])
    if smtp_host:
        if not smtp_to:
            errors.append("E-Mail: Empfänger (To) ist erforderlich, wenn ein SMTP-Host gesetzt ist.")
        else:
            recipients = [
                p.strip()
                for p in smtp_to.replace(";", ",").split(",")
                if p.strip()
            ]
            if not recipients or any(not _valid_email(p) for p in recipients):
                errors.append("E-Mail: Empfänger-Adresse(n) ungültig (kommagetrennt).")
        if smtp_from and not _valid_email(smtp_from):
            errors.append("E-Mail: Absender-Adresse (From) ungültig.")
        if not smtp_from and not smtp_username:
            errors.append("E-Mail: Absender (From) oder SMTP-Benutzername erforderlich.")
    elif smtp_to:
        errors.append("E-Mail: SMTP-Host fehlt, obwohl ein Empfänger eingetragen ist.")

    return errors, {
        "archive_enabled": bool(archive_enabled),
        "archive_max_mb": archive_max_mb,
        "german_names": bool(german_names),
        "ha_enabled": bool(ha_enabled),
        "ha_discovery_prefix": ha_prefix,
        "notify_new_species": bool(notify_new_species),
        "digest": digest,
        "digest_time": digest_time,
        "digest_weekday": digest_weekday,
        "ntfy_url": ntfy_url,
        "ntfy_token": ntfy_token,
        "telegram_bot_token": telegram_bot_token,
        "telegram_chat_id": telegram_chat_id,
        "discord_webhook_url": discord_webhook_url,
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        "smtp_username": smtp_username,
        "smtp_password": smtp_password,
        "smtp_from": smtp_from,
        "smtp_to": smtp_to,
        "smtp_tls": bool(smtp_tls),
    }


def _validate(form, cfg):
    errors = []

    url = (form.get("frigate_url") or "").strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        errors.append(
            "Frigate-URL muss mit http:// oder https:// beginnen und einen Host enthalten."
        )

    mqtt_server = (form.get("mqtt_server") or "").strip()
    if not mqtt_server or not re.match(r"^[A-Za-z0-9_.:-]+$", mqtt_server):
        errors.append("MQTT-Server: gültiger Hostname oder IP (z. B. 192.168.1.75) erforderlich.")

    cams = _parse_cameras_form(form)
    if not cams:
        errors.append("Mindestens eine Frigate-Kamera auswählen/angeben.")
    for cam in cams:
        if not re.match(r"^[A-Za-z0-9_.-]+$", cam):
            errors.append(
                "Ungültiger Kameraname: %r (erlaubt: Buchstaben, Zahlen, _ . -)" % cam
            )
            break

    obj = (form.get("object") or "").strip()
    if not obj or not re.match(r"^[A-Za-z0-9_.-]+$", obj):
        errors.append("Objekt: z. B. 'bird' (Buchstaben, Zahlen, _ . -).")

    threshold = None
    raw_threshold = str(form.get("threshold", "")).strip().replace(",", ".")
    try:
        threshold = float(raw_threshold)
    except ValueError:
        errors.append("Threshold muss eine Zahl zwischen 0 und 1 sein.")
    if threshold is not None and not (0 <= threshold <= 1):
        errors.append("Threshold muss zwischen 0 und 1 liegen.")

    mqtt_auth = _as_bool(form.get("mqtt_auth"))
    mqtt_username = (form.get("mqtt_username") or "").strip()
    if mqtt_auth and not mqtt_username:
        errors.append("MQTT-Benutzername ist erforderlich, wenn Authentifizierung aktiv ist.")

    existing_frigate = cfg.get("frigate") or {}
    new_password = form.get("mqtt_password") or ""
    if not new_password:
        new_password = existing_frigate.get("mqtt_password", "password")

    ext_errors, ext_values = _parse_extended(form, cfg)
    errors.extend(ext_errors)

    values = {
        "frigate_url": url,
        "mqtt_server": mqtt_server,
        "mqtt_auth": mqtt_auth,
        "mqtt_username": mqtt_username or "username",
        "mqtt_password": str(new_password),
        "cameras": cams,
        "object": obj,
        "threshold": threshold if threshold is not None else 0.7,
    }
    values.update(ext_values)
    return errors, values


def _write_config(new_values, cfg):
    """Write config.yml in the exact layout the upstream app and installer expect."""
    frigate = cfg.get("frigate") or {}
    classification = cfg.get("classification") or {}
    webui = cfg.get("webui") or {}
    main_topic = frigate.get("main_topic", "frigate")
    model = classification.get("model", "model.tflite")
    port = int(webui.get("port", 7766))
    host = str(webui.get("host", "0.0.0.0"))

    acfg = archive_config(cfg)
    ucfg = ui_config(cfg)
    ha = homeassistant_config(cfg)
    notif = notifications_config(cfg)

    def val(key, default):
        return new_values.get(key, default)

    def yaml_bool(value):
        return "true" if value else "false"

    lines = [
        "frigate:",
        "  frigate_url: " + _yaml_quote(new_values["frigate_url"]),
        "  mqtt_server: " + _yaml_quote(new_values["mqtt_server"]),
        "  mqtt_auth: " + yaml_bool(new_values["mqtt_auth"]),
        "  mqtt_username: " + _yaml_quote(new_values["mqtt_username"]),
        "  mqtt_password: " + _yaml_quote(new_values["mqtt_password"]),
        "  main_topic: " + _yaml_quote(main_topic),
        "  camera:",
    ]
    for cam in new_values["cameras"]:
        lines.append("    - " + _yaml_quote(cam))
    lines += [
        "  object: " + _yaml_quote(new_values["object"]),
        "classification:",
        "  model: " + _yaml_quote(model),
        "  threshold: " + format(new_values["threshold"], ".6g"),
        "webui:",
        "  port: " + str(port),
        "  host: " + _yaml_quote(host),
        "ui:",
        "  german_names: " + yaml_bool(val("german_names", ucfg["german_names"])),
        "archive:",
        "  enabled: " + yaml_bool(val("archive_enabled", acfg["enabled"])),
        "  max_mb: " + str(val("archive_max_mb", acfg["max_mb"])),
        "homeassistant:",
        "  enabled: " + yaml_bool(val("ha_enabled", ha["enabled"])),
        "  discovery_prefix: " + _yaml_quote(
            val("ha_discovery_prefix", ha["discovery_prefix"])
        ),
        "notifications:",
        "  notify_new_species: " + yaml_bool(
            val("notify_new_species", notif["notify_new_species"])
        ),
        "  digest: " + _yaml_quote(val("digest", notif["digest"])),
        "  digest_time: " + _yaml_quote(val("digest_time", notif["digest_time"])),
        "  digest_weekday: " + str(val("digest_weekday", notif["digest_weekday"])),
        "  ntfy_url: " + _yaml_quote(val("ntfy_url", notif["ntfy_url"])),
        "  ntfy_token: " + _yaml_quote(val("ntfy_token", notif["ntfy_token"])),
        "  telegram_bot_token: " + _yaml_quote(
            val("telegram_bot_token", notif["telegram_bot_token"])
        ),
        "  telegram_chat_id: " + _yaml_quote(
            val("telegram_chat_id", notif["telegram_chat_id"])
        ),
        "  discord_webhook_url: " + _yaml_quote(
            val("discord_webhook_url", notif["discord_webhook_url"])
        ),
        "  smtp_host: " + _yaml_quote(val("smtp_host", notif["smtp_host"])),
        "  smtp_port: " + str(val("smtp_port", notif["smtp_port"])),
        "  smtp_username: " + _yaml_quote(val("smtp_username", notif["smtp_username"])),
        "  smtp_password: " + _yaml_quote(val("smtp_password", notif["smtp_password"])),
        "  smtp_from: " + _yaml_quote(val("smtp_from", notif["smtp_from"])),
        "  smtp_to: " + _yaml_quote(val("smtp_to", notif["smtp_to"])),
        "  smtp_tls: " + yaml_bool(val("smtp_tls", notif["smtp_tls"])),
        "",
    ]

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)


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
        return sorted(set(n for n in names if n))
    return []


def _fetch_frigate_cameras(frigate_url, timeout=2.0):
    """Ask Frigate for its camera names. Returns (cams, error_message)."""
    if requests is None:
        return None, "Python-Paket 'requests' ist nicht verfügbar."
    base = (frigate_url or "").strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None, "Bitte zuerst eine gültige Frigate-URL angeben."
    last_err = "Frigate liefert keine Kameraliste."
    for path in ("/api/config", "/api/stats"):
        try:
            resp = requests.get(base + path, timeout=timeout)
        except Exception as exc:
            return None, "Frigate nicht erreichbar (%s): %s" % (base, exc)
        if resp.status_code == 200:
            try:
                data = resp.json()
            except Exception:
                data = {}
            cams = _extract_camera_names(data)
            if cams:
                return cams, None
            last_err = "Frigate antwortet, liefert aber keine Kameraliste."
        elif resp.status_code in (401, 403):
            return (
                None,
                "Frigate-API antwortet HTTP %s (Authentifizierung aktiv?) – Kameras bitte manuell eintragen."
                % resp.status_code,
            )
        else:
            last_err = "Frigate-API antwortet HTTP %s (%s)." % (resp.status_code, path)
    return None, last_err


def _test_connections(values):
    results = []

    frigate_url = values["frigate_url"] + "/api/version"
    if requests is None:
        results.append(("err", "Python-Paket 'requests' ist nicht verfügbar."))
    else:
        try:
            resp = requests.get(frigate_url, timeout=3)
            if resp.status_code == 200:
                results.append(("ok", "Frigate erreichbar: %s (HTTP 200)" % frigate_url))
            elif resp.status_code in (401, 403):
                results.append(
                    (
                        "ok",
                        "Frigate erreichbar: %s (HTTP %s – Auth aktiv?)"
                        % (frigate_url, resp.status_code),
                    )
                )
            else:
                results.append(
                    ("warn", "Frigate antwortet mit HTTP %s (%s)" % (resp.status_code, frigate_url))
                )
        except Exception as exc:
            results.append(("err", "Frigate nicht erreichbar (%s): %s" % (frigate_url, exc)))

    mqtt_host = values["mqtt_server"]
    try:
        with socket.create_connection((mqtt_host, 1883), timeout=3):
            results.append(("ok", "MQTT-Broker %s:1883 erreichbar (TCP)" % mqtt_host))
    except Exception as exc:
        results.append(("err", "MQTT-Broker %s:1883 nicht erreichbar: %s" % (mqtt_host, exc)))

    return results


def _test_notifications(cfg, parsed_values):
    notif = {}
    for key in (
        "notify_new_species",
        "digest",
        "digest_time",
        "digest_weekday",
        "ntfy_url",
        "ntfy_token",
        "telegram_bot_token",
        "telegram_chat_id",
        "discord_webhook_url",
        "smtp_host",
        "smtp_port",
        "smtp_username",
        "smtp_password",
        "smtp_from",
        "smtp_to",
        "smtp_tls",
    ):
        notif[key] = parsed_values.get(key)
    channels = configured_channels(notif)
    if not channels:
        return [
            (
                "warn",
                "Kein Benachrichtigungskanal konfiguriert – bitte ntfy, Telegram, Discord oder E-Mail ausfüllen.",
            )
        ]
    results = send_notifications(
        {"notifications": notif},
        "🐦 WhosAtMyFeeder Testnachricht",
        "Diese Testnachricht wurde aus den WhosAtMyFeeder-Einstellungen gesendet.",
    )
    output = []
    for item in results:
        label = CHANNEL_LABELS.get(item["channel"], item["channel"])
        if item.get("ok"):
            detail = item.get("detail") or ""
            output.append(("ok", "%s: Testnachricht gesendet%s" % (label, (" (" + detail + ")") if detail else "")))
        else:
            output.append(("err", "%s: %s" % (label, item.get("error") or "fehlgeschlagen")))
    return output


def _restart_soon(delay=2.5):
    """Restart the app container after the response has been sent.

    The upstream image uses the shell-form CMD `python ./speciesid.py`, so PID 1
    is /bin/sh and the Flask process's parent is the main speciesid.py process.
    We SIGKILL that parent (verified via /proc/<ppid>/cmdline so local tests never
    touch unrelated processes); the shell exits, Docker's restart policy
    (`restart: unless-stopped`) starts a fresh container with the new config.
    """
    def _do():
        if os.environ.get("WAMF_DISABLE_RESTART") == "1":
            return
        try:
            ppid = os.getppid()
            with open("/proc/%d/cmdline" % ppid, "rb") as fh:
                cmdline = fh.read()
            if b"speciesid.py" in cmdline:
                os.kill(ppid, signal.SIGKILL)
        except Exception:
            pass

    threading.Timer(delay, _do).start()


@settings_bp.route("/settings", methods=["GET", "POST"])
def settings():
    cfg = _load_config()
    errors = []
    results = []
    saved = request.args.get("saved") == "1"
    restarting = False
    available_cameras = None
    camera_fetch_msg = None

    if request.method == "POST":
        action = request.form.get("action", "save")
        values = _form_values(request.form, cfg)
        selected = _parse_cameras_form(request.form)
        if action == "load_cameras":
            url = values["frigate_url"].rstrip("/")
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                errors.append(
                    "Frigate-URL muss mit http:// oder https:// beginnen und einen Host enthalten."
                )
            else:
                cams, fetch_err = _fetch_frigate_cameras(url, timeout=3.0)
                if fetch_err:
                    camera_fetch_msg = fetch_err
                else:
                    available_cameras = list(cams)
                    for cam in selected:
                        if cam not in available_cameras:
                            available_cameras.append(cam)
        else:
            errors, parsed_values = _validate(request.form, cfg)
            if not errors:
                if action == "test":
                    results = _test_connections(parsed_values)
                elif action == "test_notify":
                    results = _test_notifications(cfg, parsed_values)
                else:
                    try:
                        _write_config(parsed_values, cfg)
                    except Exception as exc:
                        errors.append("Config konnte nicht geschrieben werden: %s" % exc)
                    else:
                        _restart_soon()
                        saved = False
                        restarting = True
            # Checkbox-Auswahl beim Re-Render erhalten (hidden camera_options)
            opts_text = request.form.get("camera_options") or ""
            if opts_text.strip() and not restarting:
                opts = _split_cameras_text(opts_text)
                for cam in selected:
                    if cam not in opts:
                        opts.append(cam)
                available_cameras = opts
    else:
        values = _display_values(cfg)
        cams, fetch_err = _fetch_frigate_cameras(values["frigate_url"], timeout=1.5)
        if cams:
            available_cameras = list(cams)
            for cam in _split_cameras_text(values["cameras"]):
                if cam not in available_cameras:
                    available_cameras.append(cam)
        else:
            camera_fetch_msg = fetch_err

    frigate = cfg.get("frigate") or {}
    classification = cfg.get("classification") or {}
    webui = cfg.get("webui") or {}
    return render_template(
        "settings.html",
        values=values,
        selected_cameras=_split_cameras_text(values["cameras"]),
        available_cameras=available_cameras,
        camera_fetch_msg=camera_fetch_msg,
        errors=errors,
        results=results,
        saved=saved,
        restarting=restarting,
        config_path=str(config_path()),
        model=str(classification.get("model", "model.tflite")),
        port=webui.get("port", 7766),
        main_topic=str(frigate.get("main_topic", "frigate")),
    )


def _parse_gallery_filter():
    q = (request.args.get("q") or "").strip()
    camera = (request.args.get("camera") or "").strip()
    days = (request.args.get("days") or "").strip()
    if days not in ("7", "30", "90"):
        days = ""
    return q, camera, days


def _gallery_cameras():
    DB = data_db_path()
    if not DB.exists():
        return []
    try:
        conn = sqlite3.connect(str(DB))
        try:
            rows = conn.execute(
                "SELECT DISTINCT camera_name FROM detections "
                "WHERE camera_name != '' ORDER BY camera_name"
            ).fetchall()
            return [str(r[0]) for r in rows if r and r[0]]
        finally:
            conn.close()
    except Exception:
        return []


def _load_gallery_items(limit=60, q=None, camera=None, days=None):
    """One gallery card per detected species, preferring local archived snapshots."""
    DB = data_db_path()
    if not DB.exists():
        return [], 0, None
    cfg = _load_config()
    where = []
    params = []
    if camera:
        where.append("camera_name = ?")
        params.append(camera)
    if days:
        try:
            start = (datetime.now().date() - timedelta(days=int(days) - 1)).strftime(
                "%Y-%m-%d"
            )
            where.append("DATE(detection_time) >= ?")
            params.append(start)
        except Exception:
            pass
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    q_norm = str(q or "").strip().lower()
    try:
        conn = sqlite3.connect(str(DB))
        conn.row_factory = sqlite3.Row
        try:
            total = int(
                conn.execute(
                    "SELECT COUNT(*) FROM detections" + where_sql, tuple(params)
                ).fetchone()[0]
            )
            species_rows = conn.execute(
                "SELECT display_name, COUNT(*) AS total, MAX(detection_time) AS last_seen "
                "FROM detections"
                + where_sql
                + " GROUP BY display_name ORDER BY last_seen DESC",
                tuple(params),
            ).fetchall()
            items = []
            for row in species_rows:
                scientific_name = str(row["display_name"])
                common_name = display_name(scientific_name, cfg=cfg)
                english_name = english_common_name(scientific_name) or ""
                if q_norm:
                    haystack = " ".join(
                        [scientific_name, common_name, english_name]
                    ).lower()
                    if q_norm not in haystack:
                        continue
                latest = conn.execute(
                    "SELECT frigate_event, detection_time, score, camera_name FROM detections "
                    "WHERE display_name = ?"
                    + where_sql.replace(" WHERE ", " AND ")
                    + " ORDER BY detection_time DESC, score DESC LIMIT 1",
                    (scientific_name,) + tuple(params),
                ).fetchone()
                if latest is None:
                    continue
                last_seen = str(row["last_seen"] or latest["detection_time"] or "")
                latest_event = str(latest["frigate_event"])
                archive_entry = get_species_archive(scientific_name)
                image_event = (
                    archive_entry["frigate_event"] if archive_entry else latest_event
                )
                if archive_entry:
                    image_url = url_for(
                        "gallery.archive_snapshot", frigate_event=image_event
                    )
                    snapshot_url = image_url
                    clip_url = url_for("frigate_clip", frigate_event=image_event)
                    archived = True
                else:
                    image_url = url_for(
                        "frigate_thumbnail", frigate_event=latest_event
                    )
                    snapshot_url = url_for(
                        "frigate_snapshot", frigate_event=latest_event
                    )
                    clip_url = url_for("frigate_clip", frigate_event=latest_event)
                    archived = False
                items.append(
                    {
                        "scientific_name": scientific_name,
                        "common_name": common_name,
                        "english_name": english_name if english_name != common_name else "",
                        "total": int(row["total"]),
                        "last_seen": last_seen,
                        "last_date": last_seen[:10] if len(last_seen) >= 10 else last_seen,
                        "frigate_event": latest_event,
                        "image_event": image_event,
                        "score": float(latest["score"]) if latest["score"] is not None else 0.0,
                        "camera_name": str(latest["camera_name"] or ""),
                        "image_url": image_url,
                        "snapshot_url": snapshot_url,
                        "clip_url": clip_url,
                        "archived": archived,
                    }
                )
                if len(items) >= limit:
                    break
        finally:
            conn.close()
        return items, total, None
    except Exception as exc:
        return [], 0, str(exc)


@gallery_bp.route("/gallery")
def gallery():
    q, camera, days = _parse_gallery_filter()
    items, total, error = _load_gallery_items(q=q, camera=camera, days=days)
    try:
        stats = archive_stats()
    except Exception:
        stats = None
    return render_template(
        "gallery.html",
        items=items,
        total_detections=total,
        db_error=error,
        archive_stats=stats,
        q=q,
        camera=camera,
        days=days,
        cameras=_gallery_cameras(),
        filters_active=bool(q or camera or days),
    )


@gallery_bp.route("/gallery/species")
def species_timeline():
    scientific = (request.args.get("scientific") or "").strip()
    if not scientific:
        abort(404)
    cfg = _load_config()
    DB = data_db_path()
    detections = []
    total = 0
    error = None
    if DB.exists():
        try:
            conn = sqlite3.connect(str(DB))
            conn.row_factory = sqlite3.Row
            try:
                total = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM detections WHERE display_name = ?",
                        (scientific,),
                    ).fetchone()[0]
                    or 0
                )
                rows = conn.execute(
                    "SELECT detection_time, score, camera_name, frigate_event "
                    "FROM detections WHERE display_name = ? "
                    "ORDER BY detection_time DESC, id DESC LIMIT 200",
                    (scientific,),
                ).fetchall()
                for row in rows:
                    event = str(row["frigate_event"])
                    entry = get_archive_for_event(event)
                    if entry:
                        image_url = url_for(
                            "gallery.archive_snapshot", frigate_event=event
                        )
                        snapshot_url = image_url
                        archived = True
                    else:
                        image_url = url_for(
                            "frigate_thumbnail", frigate_event=event
                        )
                        snapshot_url = url_for(
                            "frigate_snapshot", frigate_event=event
                        )
                        archived = False
                    detections.append(
                        {
                            "frigate_event": event,
                            "detection_time": str(row["detection_time"] or ""),
                            "score": float(row["score"]) if row["score"] is not None else 0.0,
                            "camera_name": str(row["camera_name"] or ""),
                            "image_url": image_url,
                            "snapshot_url": snapshot_url,
                            "clip_url": url_for("frigate_clip", frigate_event=event),
                            "archived": archived,
                        }
                    )
            finally:
                conn.close()
        except Exception as exc:
            error = str(exc)
    common_name = display_name(scientific, cfg=cfg)
    english_name = english_common_name(scientific) or ""
    return render_template(
        "species.html",
        scientific_name=scientific,
        common_name=common_name,
        english_name=english_name if english_name != common_name else "",
        detections=detections,
        total=total,
        limit=200,
        db_error=error,
    )


@gallery_bp.route("/archive/<frigate_event>/snapshot.jpg")
def archive_snapshot(frigate_event):
    entry = get_archive_for_event(frigate_event)
    if entry is None:
        abort(404)
    try:
        return send_file(
            entry["path"], mimetype="image/jpeg", max_age=60, conditional=True
        )
    except Exception:
        abort(404)
