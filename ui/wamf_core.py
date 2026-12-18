"""Shared helpers for the WhosAtMyFeeder installer extensions.

Python 3.8 compatible (the upstream container image uses python:3.8).
All paths are resolved dynamically so tests can point WAMF_* env vars at
temporary directories without reloading modules.
"""

import json
import os
import sqlite3
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent
EXTENSIONS_VERSION = "1.2.0"

EXTRAS_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    frigate_event TEXT PRIMARY KEY,
    scientific_name TEXT NOT NULL,
    score REAL NOT NULL DEFAULT 0,
    detection_time TEXT NOT NULL DEFAULT '',
    camera_name TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL,
    saved_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_attempts (
    frigate_event TEXT PRIMARY KEY,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    last_attempt TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS processed_events (
    frigate_event TEXT PRIMARY KEY,
    processed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS first_seen (
    scientific_name TEXT PRIMARY KEY,
    first_event TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS digest_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS notify_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT '',
    success INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);
"""


def config_path():
    return Path(
        os.environ.get("WAMF_CONFIG_PATH", str(BASE_DIR / "config" / "config.yml"))
    )


def data_db_path():
    return Path(os.environ.get("WAMF_DB_PATH", str(BASE_DIR / "data" / "speciesid.db")))


def bird_db_path():
    return Path(os.environ.get("WAMF_BIRD_DB_PATH", str(BASE_DIR / "birdnames.db")))


def extras_db_path():
    override = os.environ.get("WAMF_EXTRAS_DB_PATH")
    if override:
        return Path(override)
    return data_db_path().parent / "extras.db"


def archive_dir():
    override = os.environ.get("WAMF_ARCHIVE_DIR")
    if override:
        return Path(override)
    return data_db_path().parent / "archive"


def german_names_path():
    return Path(
        os.environ.get("WAMF_GERMAN_NAMES", str(BASE_DIR / "birdnames_de.json"))
    )


def as_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "ja", "on")


def yaml_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def load_config():
    path = config_path()
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _section(cfg, name):
    sec = cfg.get(name) if isinstance(cfg, dict) else None
    return sec if isinstance(sec, dict) else {}


def _int_value(value, default, minimum=None, maximum=None):
    try:
        out = int(float(str(value).strip().replace(",", ".")))
    except Exception:
        return default
    if minimum is not None and out < minimum:
        return default
    if maximum is not None and out > maximum:
        return default
    return out


def archive_config(cfg=None):
    cfg = cfg if cfg is not None else load_config()
    sec = _section(cfg, "archive")
    return {
        "enabled": as_bool(sec.get("enabled", True)),
        "max_mb": _int_value(sec.get("max_mb", 200), 200, minimum=1, maximum=100000),
    }


def ui_config(cfg=None):
    cfg = cfg if cfg is not None else load_config()
    sec = _section(cfg, "ui")
    return {"german_names": as_bool(sec.get("german_names", True))}


def homeassistant_config(cfg=None):
    cfg = cfg if cfg is not None else load_config()
    sec = _section(cfg, "homeassistant")
    prefix = str(sec.get("discovery_prefix", "homeassistant") or "homeassistant")
    prefix = prefix.strip().strip("/") or "homeassistant"
    return {
        "enabled": as_bool(sec.get("enabled", True)),
        "discovery_prefix": prefix,
    }


NOTIFICATION_DEFAULTS = {
    "notify_new_species": True,
    "digest": "off",
    "digest_time": "20:00",
    "digest_weekday": 6,
    "ntfy_url": "",
    "ntfy_token": "",
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "discord_webhook_url": "",
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_username": "",
    "smtp_password": "",
    "smtp_from": "",
    "smtp_to": "",
    "smtp_tls": True,
}


def notifications_config(cfg=None):
    cfg = cfg if cfg is not None else load_config()
    sec = _section(cfg, "notifications")
    out = {}
    out["notify_new_species"] = as_bool(
        sec.get("notify_new_species", NOTIFICATION_DEFAULTS["notify_new_species"])
    )
    digest = str(sec.get("digest", NOTIFICATION_DEFAULTS["digest"]) or "off").strip().lower()
    out["digest"] = digest if digest in ("off", "daily", "weekly") else "off"
    digest_time = str(
        sec.get("digest_time", NOTIFICATION_DEFAULTS["digest_time"]) or "20:00"
    ).strip()
    if not _valid_time(digest_time):
        digest_time = "20:00"
    out["digest_time"] = digest_time
    out["digest_weekday"] = _int_value(
        sec.get("digest_weekday", NOTIFICATION_DEFAULTS["digest_weekday"]),
        6,
        minimum=0,
        maximum=6,
    )
    for key in (
        "ntfy_url",
        "ntfy_token",
        "telegram_bot_token",
        "telegram_chat_id",
        "discord_webhook_url",
        "smtp_host",
        "smtp_username",
        "smtp_password",
        "smtp_from",
        "smtp_to",
    ):
        value = sec.get(key, "")
        out[key] = str(value) if value is not None else ""
    out["smtp_port"] = _int_value(
        sec.get("smtp_port", 587), 587, minimum=1, maximum=65535
    )
    out["smtp_tls"] = as_bool(sec.get("smtp_tls", True))
    return out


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


def connect_extras():
    """Open (and initialise) the installer's sidecar SQLite database."""
    path = extras_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(EXTRAS_SCHEMA)
    return conn


_german_cache = {"key": None, "data": {}}


def german_names():
    path = german_names_path()
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return {}
    if _german_cache["key"] == key:
        return _german_cache["data"]
    data = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            data = {str(k): str(v) for k, v in raw.items() if k and v}
    except Exception:
        data = {}
    _german_cache["key"] = key
    _german_cache["data"] = data
    return data


_english_cache = {"key": None, "data": {}}


def _load_english_names():
    path = bird_db_path()
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        return {}
    if _english_cache["key"] == key:
        return _english_cache["data"]
    data = {}
    try:
        conn = sqlite3.connect(str(path))
        try:
            for scientific, common in conn.execute(
                "SELECT scientific_name, common_name FROM birdnames"
            ):
                if scientific and common:
                    data[str(scientific)] = str(common)
        finally:
            conn.close()
    except Exception:
        data = {}
    _english_cache["key"] = key
    _english_cache["data"] = data
    return data


def english_common_name(scientific_name):
    return _load_english_names().get(str(scientific_name or ""))


def display_name(scientific_name, fallback=None, cfg=None):
    """German common name when enabled/available, otherwise the English one."""
    sci = str(scientific_name or "")
    english = english_common_name(sci)
    name = english or fallback or sci
    cfg = cfg if cfg is not None else load_config()
    if ui_config(cfg).get("german_names", True):
        german = german_names().get(sci)
        if german:
            return german
    return name


def quote_identifier(name):
    """Quote a SQLite identifier (table/column) safely."""
    return '"' + str(name).replace('"', '""') + '"'
