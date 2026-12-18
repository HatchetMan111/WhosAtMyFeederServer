"""In-UI settings page for WhosAtMyFeeder (added by the Proxmox installer).

Adds /settings to the existing Flask app: edit Frigate URL, MQTT broker/auth,
cameras, object and classification threshold, test connectivity, save the YAML
config and restart the app container automatically (Docker restart policy).

Camera picker: WhosAtMyFeeder is a sidecar meant for the birdhouse/feeder
camera(s). It only processes events from cameras listed in config.yml; all other
Frigate cameras are ignored. The settings page fetches the camera names from the
Frigate API (/api/config, fallback /api/stats) and shows checkboxes, with a
manual comma-separated fallback when Frigate is not reachable.
"""

import os
import re
import signal
import socket
import sqlite3
import threading
from pathlib import Path
from urllib.parse import urlparse

import yaml
from flask import Blueprint, render_template, request

try:
    import requests
except Exception:  # pragma: no cover - requests is an upstream dependency
    requests = None

settings_bp = Blueprint("settings", __name__)
gallery_bp = Blueprint("gallery", __name__)

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(
    os.environ.get("WAMF_CONFIG_PATH", str(BASE_DIR / "config" / "config.yml"))
)
DATA_DB_PATH = Path(
    os.environ.get("WAMF_DB_PATH", str(BASE_DIR / "data" / "speciesid.db"))
)
BIRD_DB_PATH = Path(
    os.environ.get("WAMF_BIRD_DB_PATH", str(BASE_DIR / "birdnames.db"))
)


def _as_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "ja", "on")


def _yaml_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def _load_config():
    if not CONFIG_PATH.exists():
        return {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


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


def _display_values(cfg):
    frigate = cfg.get("frigate") or {}
    classification = cfg.get("classification") or {}
    threshold = classification.get("threshold", 0.7)
    return {
        "frigate_url": str(frigate.get("frigate_url", "http://192.168.1.75:5000")),
        "mqtt_server": str(frigate.get("mqtt_server", "192.168.1.75")),
        "mqtt_auth": _as_bool(frigate.get("mqtt_auth", False)),
        "mqtt_username": str(frigate.get("mqtt_username", "")),
        "cameras": ", ".join(_cameras_from_config(frigate)),
        "object": str(frigate.get("object", "bird")),
        "threshold": str(threshold),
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

    lines = [
        "frigate:",
        "  frigate_url: " + _yaml_quote(new_values["frigate_url"]),
        "  mqtt_server: " + _yaml_quote(new_values["mqtt_server"]),
        "  mqtt_auth: " + ("true" if new_values["mqtt_auth"] else "false"),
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
        "",
    ]

    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, CONFIG_PATH)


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


def _form_values(form):
    return {
        "frigate_url": (form.get("frigate_url") or "").strip(),
        "mqtt_server": (form.get("mqtt_server") or "").strip(),
        "mqtt_auth": _as_bool(form.get("mqtt_auth")),
        "mqtt_username": (form.get("mqtt_username") or "").strip(),
        "cameras": ", ".join(_parse_cameras_form(form)),
        "object": (form.get("object") or "").strip(),
        "threshold": (form.get("threshold") or "").strip(),
    }


@settings_bp.route("/settings", methods=["GET", "POST"])
def settings():
    cfg = _load_config()
    values = _display_values(cfg)
    errors = []
    results = []
    saved = request.args.get("saved") == "1"
    restarting = False
    available_cameras = None
    camera_fetch_msg = None

    if request.method == "POST":
        action = request.form.get("action", "save")
        values = _form_values(request.form)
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
        config_path=str(CONFIG_PATH),
        model=str(classification.get("model", "model.tflite")),
        port=webui.get("port", 7766),
        main_topic=str(frigate.get("main_topic", "frigate")),
    )


def _common_name_for(scientific_name, cache):
    if scientific_name in cache:
        return cache[scientific_name]
    name = scientific_name
    if BIRD_DB_PATH.exists():
        try:
            conn = sqlite3.connect(str(BIRD_DB_PATH))
            try:
                row = conn.execute(
                    "SELECT common_name FROM birdnames WHERE scientific_name = ?",
                    (scientific_name,),
                ).fetchone()
            finally:
                conn.close()
            if row and row[0]:
                name = str(row[0])
        except Exception:
            pass
    cache[scientific_name] = name
    return name


def _load_gallery_items(limit=60):
    """One gallery card per detected species, with the latest Frigate event thumbnail."""
    if not DATA_DB_PATH.exists():
        return [], 0, None
    try:
        conn = sqlite3.connect(str(DATA_DB_PATH))
        conn.row_factory = sqlite3.Row
        try:
            total = int(conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0])
            species_rows = conn.execute(
                "SELECT display_name, COUNT(*) AS total, MAX(detection_time) AS last_seen "
                "FROM detections GROUP BY display_name ORDER BY last_seen DESC LIMIT ?",
                (limit,),
            ).fetchall()
            cache = {}
            items = []
            for row in species_rows:
                display_name = str(row["display_name"])
                latest = conn.execute(
                    "SELECT frigate_event, detection_time, score, camera_name FROM detections "
                    "WHERE display_name = ? ORDER BY detection_time DESC, score DESC LIMIT 1",
                    (display_name,),
                ).fetchone()
                if latest is None:
                    continue
                last_seen = str(row["last_seen"] or latest["detection_time"] or "")
                items.append(
                    {
                        "scientific_name": display_name,
                        "common_name": _common_name_for(display_name, cache),
                        "total": int(row["total"]),
                        "last_seen": last_seen,
                        "last_date": last_seen[:10] if len(last_seen) >= 10 else last_seen,
                        "frigate_event": str(latest["frigate_event"]),
                        "score": float(latest["score"]) if latest["score"] is not None else 0.0,
                        "camera_name": str(latest["camera_name"] or ""),
                    }
                )
        finally:
            conn.close()
        return items, total, None
    except Exception as exc:
        return [], 0, str(exc)


@gallery_bp.route("/gallery")
def gallery():
    items, total, error = _load_gallery_items()
    return render_template(
        "gallery.html",
        items=items,
        total_detections=total,
        db_error=error,
    )
