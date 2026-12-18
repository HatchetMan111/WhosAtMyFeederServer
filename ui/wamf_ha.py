"""Home-Assistant MQTT discovery/state publisher (optional, enabled by default)."""

import hashlib
import json
import socket
import sqlite3
import uuid
from datetime import datetime

from wamf_core import (
    data_db_path,
    display_name,
    english_common_name,
    homeassistant_config,
    load_config,
)

try:
    import paho.mqtt.client as mqtt
except Exception:  # pragma: no cover - paho-mqtt is an upstream dependency
    mqtt = None

AVAILABILITY_TOPIC = "wamf/availability"
STATE_BASE = "wamf"

SENSOR_DEFINITIONS = [
    {
        "id": "last_species",
        "name": "Letzte Vogelart",
        "icon": "mdi:bird",
        "attributes": True,
    },
    {
        "id": "last_detection",
        "name": "Letzte Erkennung",
        "icon": "mdi:clock-outline",
        "attributes": True,
    },
    {
        "id": "today_count",
        "name": "Erkennungen heute",
        "icon": "mdi:counter",
        "unit": "Erkennungen",
        "state_class": "measurement",
    },
    {
        "id": "today_species",
        "name": "Arten heute",
        "icon": "mdi:format-list-numbered",
        "unit": "Arten",
        "state_class": "measurement",
    },
    {
        "id": "total_count",
        "name": "Erkennungen gesamt",
        "icon": "mdi:database",
        "unit": "Erkennungen",
        "state_class": "measurement",
    },
]


def _iso_local(value):
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.replace(" ", "T", 1)
    try:
        offset = datetime.now().astimezone().strftime("%z")  # e.g. +0100
        if len(offset) == 5:
            offset = offset[:3] + ":" + offset[3:]
        return text + offset
    except Exception:
        return text


def build_state(cfg=None, now=None):
    now = now or datetime.now()
    DB = data_db_path()
    state = {
        "has_detections": False,
        "latest": None,
        "today_count": 0,
        "today_species": 0,
        "total_count": 0,
    }
    if not DB.exists():
        return state
    try:
        conn = sqlite3.connect(str(DB))
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT detection_time, display_name, score, camera_name, frigate_event "
                "FROM detections ORDER BY detection_time DESC, id DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                scientific = str(row["display_name"] or "")
                state["has_detections"] = True
                state["latest"] = {
                    "detection_time": str(row["detection_time"] or ""),
                    "scientific_name": scientific,
                    "display_name": display_name(scientific, cfg=cfg),
                    "english_name": english_common_name(scientific) or scientific,
                    "score": float(row["score"]) if row["score"] is not None else 0.0,
                    "camera_name": str(row["camera_name"] or ""),
                    "frigate_event": str(row["frigate_event"] or ""),
                }
            today = now.strftime("%Y-%m-%d")
            row = conn.execute(
                "SELECT COUNT(*) AS c, COUNT(DISTINCT display_name) AS s "
                "FROM detections WHERE DATE(detection_time) = ?",
                (today,),
            ).fetchone()
            state["today_count"] = int(row["c"] or 0) if row else 0
            state["today_species"] = int(row["s"] or 0) if row else 0
            state["total_count"] = int(
                conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0] or 0
            )
        finally:
            conn.close()
    except Exception:
        return state
    return state


def build_ha_payloads(cfg=None, now=None):
    cfg = cfg if cfg is not None else load_config()
    ha = homeassistant_config(cfg)
    state = build_state(cfg, now=now)
    latest = state["latest"]
    prefix = ha["discovery_prefix"]
    device = {
        "identifiers": ["whosatmyfeeder"],
        "name": "WhosAtMyFeeder",
        "manufacturer": "WhosAtMyFeeder Server",
        "model": "Frigate Bird Sidecar",
    }
    topics = {}
    state_topics = {
        "last_species": str(latest["display_name"]) if latest else "unbekannt",
        "last_detection": _iso_local(latest["detection_time"]) if latest else "",
        "today_count": str(state["today_count"]),
        "today_species": str(state["today_species"]),
        "total_count": str(state["total_count"]),
    }
    attrs = {}
    if latest:
        attrs["last_species"] = {
            "scientific_name": latest["scientific_name"],
            "english_name": latest["english_name"],
            "score": round(latest["score"], 3),
            "camera_name": latest["camera_name"],
            "frigate_event": latest["frigate_event"],
            "detection_time": latest["detection_time"],
        }
        attrs["last_detection"] = attrs["last_species"]

    for sensor in SENSOR_DEFINITIONS:
        sid = sensor["id"]
        state_topic = "%s/sensor/%s/state" % (STATE_BASE, sid)
        config_topic = "%s/sensor/whosatmyfeeder_%s/config" % (prefix, sid)
        payload = {
            "name": sensor["name"],
            "unique_id": "whosatmyfeeder_%s" % sid,
            "state_topic": state_topic,
            "availability_topic": AVAILABILITY_TOPIC,
            "icon": sensor["icon"],
            "device": device,
        }
        if sensor.get("unit"):
            payload["unit_of_measurement"] = sensor["unit"]
        if sensor.get("state_class"):
            payload["state_class"] = sensor["state_class"]
        if sensor.get("attributes"):
            attr_topic = "%s/sensor/%s/attributes" % (STATE_BASE, sid)
            payload["json_attributes_topic"] = attr_topic
            topics[attr_topic] = json.dumps(
                attrs.get(sid, {}), ensure_ascii=False, sort_keys=True
            )
        topics[config_topic] = json.dumps(
            payload, ensure_ascii=False, sort_keys=True
        )
        topics[state_topic] = state_topics[sid]

    topics[AVAILABILITY_TOPIC] = "online"
    signature = hashlib.sha1(
        json.dumps(topics, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return topics, signature


def _publish_mqtt(cfg, topics):
    if mqtt is None:
        return False, "Python-Paket 'paho-mqtt' ist nicht verfügbar."
    frigate = cfg.get("frigate") or {}
    host = str(frigate.get("mqtt_server") or "").strip()
    if not host:
        return False, "MQTT-Server ist nicht konfiguriert."
    try:
        with socket.create_connection((host, 1883), timeout=2):
            pass
    except Exception as exc:
        return False, "MQTT-Broker %s:1883 nicht erreichbar (%s)" % (
            host,
            type(exc).__name__,
        )
    client = None
    try:
        client_id = "wamf-ha-" + uuid.uuid4().hex[:10]
        client = mqtt.Client(client_id)
        try:
            client.will_set(AVAILABILITY_TOPIC, payload="offline", qos=1, retain=True)
        except Exception:
            pass
        if frigate.get("mqtt_auth"):
            username = str(frigate.get("mqtt_username") or "")
            password = str(frigate.get("mqtt_password") or "")
            client.username_pw_set(username, password)
        client.connect(host, 1883, 30)
        client.loop_start()
        for topic, payload in topics.items():
            info = client.publish(topic, payload=payload, qos=1, retain=True)
            wait = getattr(info, "wait_for_publish", None)
            if callable(wait):
                try:
                    wait(3)
                except Exception:
                    pass
        return True, "%d MQTT-Nachrichten veröffentlicht" % len(topics)
    except Exception as exc:
        return False, "MQTT-Veröffentlichung fehlgeschlagen (%s)" % type(exc).__name__
    finally:
        if client is not None:
            for action in ("disconnect", "loop_stop"):
                try:
                    getattr(client, action)()
                except Exception:
                    pass


def publish_ha(cfg, topics, publisher=None):
    if publisher is not None:
        return publisher(cfg, topics)
    return _publish_mqtt(cfg, topics)
