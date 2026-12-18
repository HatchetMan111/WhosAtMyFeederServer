#!/usr/bin/env python3
"""Lokale Tests für die Settings-UI (settings_routes.py).

Läuft ohne Container/Netz:
    python3 ui/test_settings_routes.py
"""

import importlib.util
import io
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import yaml
from flask import Flask

UI_DIR = Path(__file__).resolve().parent
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

SEED_CONFIG = """frigate:
  frigate_url: 'http://10.120.9.9:5000'
  mqtt_server: '10.120.9.8'
  mqtt_auth: false
  mqtt_username: 'birduser'
  mqtt_password: 'secret-pass'
  main_topic: 'frigate'
  camera:
    - 'birdcam'
    - 'garden'
  object: 'bird'
classification:
  model: 'model.tflite'
  threshold: 0.7
webui:
  port: 7766
  host: 0.0.0.0
ui:
  german_names: false
archive:
  enabled: true
  max_mb: 150
homeassistant:
  enabled: false
  discovery_prefix: 'homeassistant'
notifications:
  notify_new_species: true
  digest: 'off'
  digest_time: '20:00'
  digest_weekday: 6
  ntfy_url: 'https://ntfy.sh/geheim-thema'
  ntfy_token: 'ntfy-secret-token'
  telegram_bot_token: 'tg-secret-token'
  telegram_chat_id: '12345'
  discord_webhook_url: 'https://discord.com/api/webhooks/secret'
  smtp_host: ''
  smtp_port: 587
  smtp_username: ''
  smtp_password: ''
  smtp_from: ''
  smtp_to: ''
  smtp_tls: true
"""

BASE_TEMPLATE = """<!doctype html>
<html><head><title>{% block title %}{% endblock %}</title></head>
<body>{% block content %}{% endblock %}</body></html>
"""


class SettingsUiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "config").mkdir()
        (root / "templates").mkdir()
        (root / "config" / "config.yml").write_text(SEED_CONFIG, encoding="utf-8")
        (root / "templates" / "base.html").write_text(BASE_TEMPLATE, encoding="utf-8")
        for name in ("settings.html", "gallery.html", "stats.html", "diagnose.html", "species.html", "backup.html"):
            (root / "templates" / name).write_text(
                (UI_DIR / "templates" / name).read_text(encoding="utf-8"),
                encoding="utf-8",
            )
        (root / "templates" / "modals_and_scripts.html").write_text(
            '<div id="snapshotModal"></div><div id="videoModal"></div>',
            encoding="utf-8",
        )
        (root / "data").mkdir()
        (root / "birdnames.db").write_text("", encoding="utf-8")
        names = sqlite3.connect(str(root / "birdnames.db"))
        names.execute("CREATE TABLE birdnames (scientific_name TEXT PRIMARY KEY, common_name TEXT)")
        names.executemany(
            "INSERT INTO birdnames VALUES (?, ?)",
            [("Turdus merula", "Eurasian Blackbird"), ("Parus major", "Great Tit")],
        )
        names.commit()
        names.close()
        data = sqlite3.connect(str(root / "data" / "speciesid.db"))
        data.execute(
            "CREATE TABLE detections ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, detection_time TIMESTAMP NOT NULL, "
            "detection_index INTEGER NOT NULL, score REAL NOT NULL, "
            "display_name TEXT NOT NULL, category_name TEXT NOT NULL, "
            "frigate_event TEXT NOT NULL UNIQUE, camera_name TEXT NOT NULL)"
        )
        data.commit()
        data.close()
        self.data_db = root / "data" / "speciesid.db"
        os.environ["WAMF_CONFIG_PATH"] = str(root / "config" / "config.yml")
        os.environ["WAMF_DB_PATH"] = str(self.data_db)
        os.environ["WAMF_BIRD_DB_PATH"] = str(root / "birdnames.db")
        os.environ["WAMF_EXTRAS_DB_PATH"] = str(root / "data" / "extras.db")
        os.environ["WAMF_ARCHIVE_DIR"] = str(root / "data" / "archive")
        os.environ["WAMF_GERMAN_NAMES"] = str(UI_DIR / "birdnames_de.json")
        os.environ["WAMF_DISABLE_RESTART"] = "1"

        spec = importlib.util.spec_from_file_location(
            "settings_routes_test", str(UI_DIR / "settings_routes.py")
        )
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.config_path = root / "config" / "config.yml"

        # Kein echtes Netz in den Tests: standardmäßig "Frigate nicht erreichbar"
        self.mod.requests = mock.Mock()
        self.mod.requests.get = mock.Mock(side_effect=Exception("Connection refused"))

        app = Flask(__name__, template_folder=str(root / "templates"))
        app.register_blueprint(self.mod.settings_bp)
        app.register_blueprint(self.mod.gallery_bp)
        app.register_blueprint(self.mod.stats_bp)
        app.register_blueprint(self.mod.diag_bp)
        app.register_blueprint(self.mod.backup_bp)
        app.add_url_rule("/", "index", lambda: "ok")
        app.add_url_rule(
            "/frigate/<frigate_event>/thumbnail.jpg",
            "frigate_thumbnail",
            lambda frigate_event: "thumb",
        )
        app.add_url_rule(
            "/frigate/<frigate_event>/snapshot.jpg",
            "frigate_snapshot",
            lambda frigate_event: "snap",
        )
        app.add_url_rule(
            "/frigate/<frigate_event>/clip.mp4",
            "frigate_clip",
            lambda frigate_event: "clip",
        )
        app.add_url_rule(
            "/detections/by_scientific_name/<scientific_name>/<date>",
            "show_detections_by_scientific_name",
            lambda scientific_name, date, end_date=None: "details",
        )
        self.client = app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def cfg(self):
        return yaml.safe_load(self.config_path.read_text(encoding="utf-8"))

    def test_get_shows_form_without_password(self):
        resp = self.client.get("/settings")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Frigate-URL", html)
        self.assertIn("MQTT-Broker-Host", html)
        self.assertIn("10.120.9.9:5000", html)
        self.assertIn("birdcam, garden", html)
        self.assertNotIn("secret-pass", html)
        self.assertIn("Speichern &amp; Neu starten", html)
        self.assertIn("Verbindungen testen", html)
        # Frigate nicht erreichbar → manuelles Kamera-Feld + Hinweis
        self.assertIn("Frigate nicht erreichbar", html)
        self.assertIn('name="cameras"', html)
        self.assertNotIn('name="camera_options"', html)

    @staticmethod
    def _resp(payload, status=200):
        r = mock.Mock()
        r.status_code = status
        r.json.return_value = payload
        return r

    def test_get_fetches_cameras_and_renders_checkboxes(self):
        self.mod.requests.get = mock.Mock(
            return_value=self._resp({"cameras": {"birdcam": {}, "garden": {}, "einfahrt": {}}})
        )
        resp = self.client.get("/settings")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('name="camera_options"', html)
        self.assertIn('value="birdcam"', html)
        self.assertIn('value="garden"', html)
        self.assertIn('value="einfahrt"', html)
        self.assertIn("3 Kamera(s)", html)
        self.assertIn("nur diese werden verarbeitet", html)
        self.assertIn("alle anderen Frigate-Kameras bleiben unberührt", html)
        # Konfigurierte Kameras sind vorausgewählt, neue nicht
        self.assertRegex(html, r'value="birdcam"\s+checked')
        self.assertRegex(html, r'value="garden"\s+checked')
        self.assertNotRegex(html, r'value="einfahrt"\s+checked')
        args, _kwargs = self.mod.requests.get.call_args
        self.assertEqual(args[0], "http://10.120.9.9:5000/api/config")

    def test_get_falls_back_to_stats_endpoint(self):
        def fake_get(url, timeout=0):
            if url.endswith("/api/config"):
                return self._resp({}, status=404)
            return self._resp({"cameras": ["birdcam", "garden"]})
        self.mod.requests.get = mock.Mock(side_effect=fake_get)
        html = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('name="camera_options"', html)
        self.assertIn('value="birdcam"', html)
        self.assertIn('value="garden"', html)

    def test_load_cameras_button_uses_submitted_url(self):
        self.mod.requests.get = mock.Mock(
            return_value=self._resp({"cameras": {"vogelhaus": {}, "hof": {}}})
        )
        resp = self.client.post(
            "/settings",
            data={
                "action": "load_cameras",
                "frigate_url": "http://192.168.1.99:5000",
                "mqtt_server": "192.168.1.60",
                "mqtt_username": "birduser",
                "cameras": "vogelhaus",
                "object": "bird",
                "threshold": "0.7",
            },
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("2 Kamera(s)", html)
        self.assertRegex(html, r'value="vogelhaus"\s+checked')
        self.assertIn('value="hof"', html)
        args, _kwargs = self.mod.requests.get.call_args
        self.assertEqual(args[0], "http://192.168.1.99:5000/api/config")
        # Konfiguration wurde nicht verändert
        self.assertEqual(self.cfg()["frigate"]["frigate_url"], "http://10.120.9.9:5000")

    def test_load_cameras_failure_keeps_manual_input(self):
        resp = self.client.post(
            "/settings",
            data={
                "action": "load_cameras",
                "frigate_url": "http://10.0.0.99:5000",
                "mqtt_server": "10.0.0.2",
                "cameras": "birdcam",
                "object": "bird",
                "threshold": "0.7",
            },
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Frigate nicht erreichbar", html)
        self.assertIn('name="cameras"', html)
        self.assertNotIn('name="camera_options"', html)

    def test_save_with_checkbox_selection(self):
        resp = self.client.post(
            "/settings",
            data={
                "action": "save",
                "frigate_url": "http://192.168.1.50:5000",
                "mqtt_server": "192.168.1.60",
                "mqtt_username": "birduser",
                "cameras": ["vogelhaus", "garten"],
                "camera_options": "vogelhaus,garten,hof",
                "object": "bird",
                "threshold": "0.7",
            },
        )
        self.assertEqual(resp.status_code, 200)
        cfg = self.cfg()
        self.assertEqual(cfg["frigate"]["camera"], ["vogelhaus", "garten"])
        self.assertNotIn("hof", cfg["frigate"]["camera"])

    def test_validation_errors_keep_config(self):
        before = self.config_path.read_text(encoding="utf-8")
        resp = self.client.post(
            "/settings",
            data={
                "action": "save",
                "frigate_url": "ftp://bad",
                "mqtt_server": "bad host",
                "mqtt_auth": "on",
                "mqtt_username": "",
                "cameras": "bad cam!",
                "object": "bird",
                "threshold": "2",
            },
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Bitte korrigieren", html)
        self.assertIn("Frigate-URL muss", html)
        self.assertIn("MQTT-Server", html)
        self.assertIn("Threshold muss zwischen 0 und 1", html)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), before)

    def test_test_action_does_not_save(self):
        before = self.config_path.read_text(encoding="utf-8")
        resp = self.client.post(
            "/settings",
            data={
                "action": "test",
                "frigate_url": "http://127.0.0.1:9",
                "mqtt_server": "127.0.0.1",
                "mqtt_username": "birduser",
                "cameras": "birdcam",
                "object": "bird",
                "threshold": "0.7",
            },
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Testergebnis", html)
        self.assertIn("Frigate nicht erreichbar", html)
        self.assertIn("MQTT-Broker 127.0.0.1:1883 nicht erreichbar", html)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), before)

    def test_save_merges_and_keeps_password_and_layout(self):
        resp = self.client.post(
            "/settings",
            data={
                "action": "save",
                "frigate_url": "http://192.168.1.50:5000/",
                "mqtt_server": "192.168.1.60",
                "mqtt_auth": "on",
                "mqtt_username": "newuser",
                "mqtt_password": "",
                "cameras": "birdcam, garten",
                "object": "bird",
                "threshold": "0.85",
            },
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Container startet jetzt neu", html)
        cfg = self.cfg()
        self.assertEqual(cfg["frigate"]["frigate_url"], "http://192.168.1.50:5000")
        self.assertEqual(cfg["frigate"]["mqtt_server"], "192.168.1.60")
        self.assertIs(cfg["frigate"]["mqtt_auth"], True)
        self.assertEqual(cfg["frigate"]["mqtt_username"], "newuser")
        self.assertEqual(cfg["frigate"]["mqtt_password"], "secret-pass")
        self.assertEqual(cfg["frigate"]["camera"], ["birdcam", "garten"])
        self.assertEqual(cfg["frigate"]["main_topic"], "frigate")
        self.assertEqual(cfg["classification"]["model"], "model.tflite")
        self.assertAlmostEqual(cfg["classification"]["threshold"], 0.85)
        self.assertEqual(cfg["webui"]["port"], 7766)
        self.assertEqual(cfg["webui"]["host"], "0.0.0.0")
        # Layout, das der Host-Installer beim --update-Merge erwartet
        text = self.config_path.read_text(encoding="utf-8")
        self.assertIn("    - 'birdcam'", text)
        self.assertIn("    - 'garten'", text)
        self.assertEqual((self.config_path.stat().st_mode & 0o777), 0o600)

    def test_save_quotes_password_and_toggles_auth_off(self):
        resp = self.client.post(
            "/settings",
            data={
                "action": "save",
                "frigate_url": "https://frigate.local:5000",
                "mqtt_server": "10.0.0.2",
                "mqtt_username": "u",
                "mqtt_password": "pa'ss",
                "cameras": "birdcam",
                "object": "bird",
                "threshold": "0,5",
            },
        )
        self.assertEqual(resp.status_code, 200)
        cfg = self.cfg()
        self.assertIs(cfg["frigate"]["mqtt_auth"], False)
        self.assertEqual(cfg["frigate"]["mqtt_password"], "pa'ss")
        self.assertAlmostEqual(cfg["classification"]["threshold"], 0.5)
        self.assertIn("mqtt_password: 'pa''ss'", self.config_path.read_text(encoding="utf-8"))

    def test_saved_flag_banner(self):
        resp = self.client.get("/settings?saved=1")
        html = resp.get_data(as_text=True)
        self.assertIn("Einstellungen gespeichert und neu gestartet", html)

    def _insert_detection(self, scientific, event, when, score=0.8, camera="vogelhaus"):
        conn = sqlite3.connect(str(self.data_db))
        conn.execute(
            "INSERT INTO detections (detection_time, detection_index, score, display_name, "
            "category_name, frigate_event, camera_name) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (when, 1, score, scientific, scientific, event, camera),
        )
        conn.commit()
        conn.close()

    def test_gallery_empty_state(self):
        resp = self.client.get("/gallery")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Vogel-Galerie", html)
        self.assertIn("Noch keine erkannten Vögel", html)
        self.assertIn("/settings", html)
        self.assertNotIn("card-img-top", html)

    def test_gallery_species_cards_and_preview_images(self):
        self._insert_detection("Turdus merula", "ev-old", "2026-12-17 10:00:00", 0.80)
        self._insert_detection("Turdus merula", "ev-best", "2026-12-17 11:30:00", 0.92)
        self._insert_detection("Parus major", "ev-tit", "2026-12-17 12:00:00", 0.75)
        self._insert_detection("Unknownus birdus", "ev-unknown", "2026-12-16 09:00:00", 0.71)
        resp = self.client.get("/gallery")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Eurasian Blackbird", html)
        self.assertIn("Great Tit", html)
        self.assertIn("Unknownus birdus", html)
        self.assertIn("2× erkannt", html)
        self.assertIn("/frigate/ev-best/thumbnail.jpg", html)
        self.assertIn("/frigate/ev-tit/thumbnail.jpg", html)
        self.assertNotIn("/frigate/ev-old/thumbnail.jpg", html)
        self.assertIn("showSnapshot('/frigate/ev-best/snapshot.jpg', '/frigate/ev-best/clip.mp4')", html)
        self.assertIn("3 Vogelart(en) · 4 Erkennung(en) insgesamt", html)
        self.assertIn("/detections/by_scientific_name/", html)
        self.assertIn("2026-12-17 11:30:00", html)

    def test_gallery_db_error_is_shown(self):
        self.data_db.write_text("not a sqlite database", encoding="utf-8")
        resp = self.client.get("/gallery")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Datenbank konnte nicht gelesen werden", html)
        self.assertIn("Noch keine erkannten Vögel", html)

    def _base_post_data(self, **overrides):
        data = {
            "settings_form_version": "2",
            "action": "save",
            "frigate_url": "http://10.120.9.9:5000",
            "mqtt_server": "10.120.9.8",
            "mqtt_username": "birduser",
            "cameras": "birdcam, garden",
            "object": "bird",
            "threshold": "0.7",
            "archive_enabled": ["0", "1"],
            "archive_max_mb": "150",
            "german_names": ["0"],
            "ha_enabled": ["0"],
            "ha_discovery_prefix": "homeassistant",
            "notify_new_species": ["0", "1"],
            "digest": "off",
            "digest_time": "20:00",
            "digest_weekday": "6",
            "ntfy_url": "",
            "ntfy_token": "",
            "telegram_bot_token": "",
            "telegram_chat_id": "12345",
            "discord_webhook_url": "",
            "smtp_host": "",
            "smtp_port": "587",
            "smtp_username": "",
            "smtp_password": "",
            "smtp_from": "",
            "smtp_to": "",
            "smtp_tls": ["0"],
        }
        data.update(overrides)
        return data

    def test_settings_form_extended_sections_and_secret_hiding(self):
        resp = self.client.get("/settings")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        for label in (
            "Vogel-Archiv",
            "Archiv-Größe (MB)",
            "Benachrichtigungen",
            "Zusammenfassung",
            "ntfy",
            "Telegram Bot-Token",
            "Discord-Webhook-URL",
            "smtp.example.com",
            "Deutsche Vogelnamen anzeigen",
            "Home-Assistant-MQTT-Discovery",
            "Testnachricht senden",
        ):
            self.assertIn(label, html)
        for secret in (
            "ntfy-secret-token",
            "tg-secret-token",
            "https://ntfy.sh/geheim-thema",
            "https://discord.com/api/webhooks/secret",
        ):
            self.assertNotIn(secret, html)
        self.assertIn("gespeichert", html)

    def test_save_extended_settings_and_preserves_secrets(self):
        resp = self.client.post(
            "/settings",
            data=self._base_post_data(
                archive_enabled=["0", "1"],
                archive_max_mb="321",
                german_names=["0", "1"],
                ha_enabled=["0", "1"],
                ha_discovery_prefix="ha-test",
                notify_new_species=["0", "1"],
                digest="weekly",
                digest_time="7:05",
                digest_weekday="0",
                ntfy_url="https://ntfy.sh/neu",
                ntfy_token="",
                telegram_bot_token="",
                telegram_chat_id="999",
                discord_webhook_url="",
                smtp_host="smtp.example.com",
                smtp_port="465",
                smtp_username="mailer",
                smtp_password="mail-pass",
                smtp_from="vogel@example.com",
                smtp_to="ich@example.com, du@example.com",
                smtp_tls=["0"],
            ),
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Container startet jetzt neu", html)
        cfg = self.cfg()
        self.assertIs(cfg["archive"]["enabled"], True)
        self.assertEqual(cfg["archive"]["max_mb"], 321)
        self.assertIs(cfg["ui"]["german_names"], True)
        self.assertIs(cfg["homeassistant"]["enabled"], True)
        self.assertEqual(cfg["homeassistant"]["discovery_prefix"], "ha-test")
        notif = cfg["notifications"]
        self.assertIs(notif["notify_new_species"], True)
        self.assertEqual(notif["digest"], "weekly")
        self.assertEqual(notif["digest_time"], "07:05")
        self.assertEqual(notif["digest_weekday"], 0)
        self.assertEqual(notif["ntfy_url"], "https://ntfy.sh/neu")
        self.assertEqual(notif["ntfy_token"], "ntfy-secret-token")
        self.assertEqual(notif["telegram_bot_token"], "tg-secret-token")
        self.assertEqual(notif["telegram_chat_id"], "999")
        self.assertEqual(
            notif["discord_webhook_url"], "https://discord.com/api/webhooks/secret"
        )
        self.assertEqual(notif["smtp_host"], "smtp.example.com")
        self.assertEqual(notif["smtp_port"], 465)
        self.assertEqual(notif["smtp_password"], "mail-pass")
        self.assertEqual(notif["smtp_to"], "ich@example.com, du@example.com")
        self.assertIs(notif["smtp_tls"], False)
        self.assertEqual(cfg["frigate"]["mqtt_password"], "secret-pass")
        self.assertEqual((self.config_path.stat().st_mode & 0o777), 0o600)

    def test_extended_validation_errors_keep_config(self):
        before = self.config_path.read_text(encoding="utf-8")
        resp = self.client.post(
            "/settings",
            data=self._base_post_data(
                archive_max_mb="5",
                ha_discovery_prefix="bad prefix!",
                digest="monthly",
                digest_time="25:99",
                digest_weekday="9",
                ntfy_url="ftp://bad",
                discord_webhook_url="not a url",
                smtp_host="smtp.example.com",
                smtp_port="70000",
                smtp_to="kein-empfaenger",
                smtp_from="kein-absender",
            ),
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        for msg in (
            "Bitte korrigieren",
            "Archiv-Größe muss",
            "Home-Assistant-Discovery-Prefix",
            "Zusammenfassung:",
            "Uhrzeit der Zusammenfassung",
            "Wochentag der Zusammenfassung",
            "ntfy-URL muss",
            "Discord-Webhook-URL muss",
            "SMTP-Port muss",
            "Empfänger-Adresse",
            "Absender-Adresse",
        ):
            self.assertIn(msg, html)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), before)

    def test_test_notify_action_does_not_save(self):
        before = self.config_path.read_text(encoding="utf-8")
        self.mod.send_notifications = mock.Mock(
            return_value=[
                {"channel": "ntfy", "ok": True, "error": "", "detail": "HTTP 200"}
            ]
        )
        resp = self.client.post(
            "/settings",
            data=self._base_post_data(action="test_notify"),
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Testergebnis (nicht gespeichert)", html)
        self.assertIn("ntfy: Testnachricht gesendet (HTTP 200)", html)
        self.assertNotIn("Bitte korrigieren", html)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), before)
        self.mod.send_notifications.assert_called_once()
        call_cfg = self.mod.send_notifications.call_args[0][0]
        self.assertEqual(call_cfg["notifications"]["ntfy_url"], "https://ntfy.sh/geheim-thema")
        self.assertEqual(call_cfg["notifications"]["ntfy_token"], "ntfy-secret-token")
        self.assertEqual(call_cfg["notifications"]["telegram_chat_id"], "12345")

    def test_test_notify_without_channel_warns(self):
        results = self.mod._test_notifications(
            {}, {"notify_new_species": True, "digest": "off", "digest_time": "20:00"}
        )
        self.assertEqual(results[0][0], "warn")
        self.assertIn("Kein Benachrichtigungskanal konfiguriert", results[0][1])

    def test_gallery_prefers_local_archive_snapshot(self):
        import wamf_archive

        self._insert_detection("Turdus merula", "ev-best", "2026-12-17 11:30:00", 0.92)
        wamf_archive.save_archive_snapshot(
            "ev-best",
            "Turdus merula",
            0.92,
            "2026-12-17 11:30:00",
            "vogelhaus",
            b"\xff\xd8JPEGDATA",
        )
        resp = self.client.get("/gallery")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("/archive/ev-best/snapshot.jpg", html)
        self.assertIn(
            "showSnapshot('/archive/ev-best/snapshot.jpg', '/frigate/ev-best/clip.mp4')",
            html,
        )
        self.assertIn("Archiv", html)
        self.assertIn("Lokales Archiv: 1 Bild(er)", html)
        self.assertNotIn("/frigate/ev-best/thumbnail.jpg", html)
        img = self.client.get("/archive/ev-best/snapshot.jpg")
        self.assertEqual(img.status_code, 200)
        self.assertEqual(img.data, b"\xff\xd8JPEGDATA")
        self.assertTrue(img.mimetype.startswith("image/jpeg"))
        self.assertEqual(self.client.get("/archive/unknown/snapshot.jpg").status_code, 404)

    def test_gallery_german_names_toggle(self):
        self._insert_detection("Turdus merula", "ev-ms", "2026-12-17 10:00:00", 0.9)
        self._insert_detection("Parus major", "ev-mj", "2026-12-17 11:00:00", 0.8)
        html = self.client.get("/gallery").get_data(as_text=True)
        self.assertIn("Eurasian Blackbird", html)
        self.assertNotIn('card-title mb-1">Amsel', html)
        self.config_path.write_text(
            self.config_path.read_text(encoding="utf-8").replace(
                "german_names: false", "german_names: true"
            ),
            encoding="utf-8",
        )
        html = self.client.get("/gallery").get_data(as_text=True)
        self.assertIn('card-title mb-1">Amsel', html)
        self.assertIn('card-title mb-1">Kohlmeise', html)
        self.assertIn("Eurasian Blackbird", html)  # englischer Untertitel bleibt sichtbar

    def test_stats_page_and_csv_export(self):
        from datetime import datetime, timedelta

        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        conn = sqlite3.connect(str(self.data_db))
        conn.executemany(
            "INSERT INTO detections (detection_time, detection_index, score, display_name, "
            "category_name, frigate_event, camera_name) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (today + " 10:00:00", 1, 0.92, "Turdus merula", "Turdus merula", "ev-a", "vogelhaus"),
                (today + " 11:00:00", 2, 0.80, "Turdus merula", "Turdus merula", "ev-b", "vogelhaus"),
                (yesterday + " 12:00:00", 3, 0.75, "Parus major", "Parus major", "ev-c", "vogelhaus"),
            ],
        )
        conn.commit()
        conn.close()
        resp = self.client.get("/stats?days=7")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        for text in (
            "Statistik",
            "Erkennungen gesamt",
            "Top-Arten",
            "Eurasian Blackbird",
            "Great Tit",
            "Aktivität nach Tageszeit",
            "Verlauf der letzten 14 Tage",
            "CSV-Export",
            "2×",
        ):
            self.assertIn(text, html)
        csv_resp = self.client.get("/stats/export.csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertTrue(csv_resp.data.startswith(b"\xef\xbb\xbf"))
        text = csv_resp.data.decode("utf-8-sig")
        lines = text.strip().split("\r\n")
        self.assertEqual(
            lines[0],
            "Erkennungszeit;Vogelart;Wissenschaftlicher_Name;Score;Kamera;Frigate-Event",
        )
        self.assertIn("Eurasian Blackbird;Turdus merula;0.920;vogelhaus;ev-a", text)
        self.assertIn("Eurasian Blackbird;Turdus merula;0.800;vogelhaus;ev-b", text)
        self.assertIn("Great Tit;Parus major;0.750;vogelhaus;ev-c", text)

    def test_stats_empty_state(self):
        resp = self.client.get("/stats")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Noch keine Daten für die Statistik", html)
        self.assertIn("/settings", html)

    def test_gallery_filters_search_camera_days(self):
        from datetime import datetime, timedelta

        today = datetime.now().strftime("%Y-%m-%d")
        old = (datetime.now() - timedelta(days=400)).strftime("%Y-%m-%d")
        self._insert_detection("Turdus merula", "ev-f1", today + " 10:00:00", 0.9, "vogelhaus")
        self._insert_detection("Turdus merula", "ev-f2", old + " 10:00:00", 0.8, "vogelhaus")
        self._insert_detection("Parus major", "ev-f3", today + " 11:00:00", 0.85, "garten")
        html = self.client.get("/gallery?camera=garten").get_data(as_text=True)
        self.assertIn("Great Tit", html)
        self.assertNotIn("Eurasian Blackbird", html)
        self.assertIn("1 Vogelart(en) · 1 Erkennung(en) insgesamt", html)
        self.assertIn("Zurücksetzen", html)
        html = self.client.get("/gallery?q=Blackbird").get_data(as_text=True)
        self.assertIn("Eurasian Blackbird", html)
        self.assertNotIn("Great Tit", html)
        html = self.client.get("/gallery?q=turdus").get_data(as_text=True)
        self.assertIn("Eurasian Blackbird", html)
        html = self.client.get("/gallery?days=7").get_data(as_text=True)
        self.assertIn("Eurasian Blackbird", html)
        self.assertIn("Great Tit", html)
        self.assertIn("2 Vogelart(en) · 2 Erkennung(en) insgesamt", html)
        html = self.client.get("/gallery?q=Gibtsnicht").get_data(as_text=True)
        self.assertIn("Keine Erkennungen für die gewählten Filter", html)
        self.assertIn("Zurücksetzen", html)

    def test_gallery_species_timeline(self):
        import wamf_archive

        self._insert_detection("Turdus merula", "ev-ts1", "2026-12-17 10:00:00", 0.8)
        self._insert_detection("Turdus merula", "ev-ts2", "2026-12-18 11:00:00", 0.92)
        wamf_archive.save_archive_snapshot(
            "ev-ts2", "Turdus merula", 0.92, "2026-12-18 11:00:00", "vogelhaus", b"\xff\xd8IMG"
        )
        resp = self.client.get("/gallery/species?scientific=Turdus%20merula")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Verlauf: Eurasian Blackbird", html)
        self.assertIn("Turdus merula", html)
        self.assertIn("2 Erkennung(en) insgesamt", html)
        self.assertIn("ev-ts1", html)
        self.assertIn("ev-ts2", html)
        self.assertIn("/archive/ev-ts2/snapshot.jpg", html)
        self.assertIn("/frigate/ev-ts1/thumbnail.jpg", html)
        self.assertIn("Archiv", html)
        self.assertEqual(self.client.get("/gallery/species").status_code, 404)
        resp = self.client.get("/gallery/species?scientific=Unknownus%20birdus")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Keine Erkennungen für", resp.get_data(as_text=True))

    def test_diagnose_page_and_actions(self):
        import wamf_diag

        resp = self.client.get("/diagnose")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        for text in (
            "Diagnose &amp; Einrichtung",
            "Systemschnellcheck",
            "MQTT-Events mitschneiden",
            "Letzte Frigate-Events holen",
            "Konfiguration (ohne Passwörter/Tokens)",
            "10.120.9.9:5000",
            "birdcam, garden",
            "Letzter Worker-Lauf",
        ):
            self.assertIn(text, html)
        self.assertNotIn("secret-pass", html)
        self.assertNotIn("ntfy-secret-token", html)
        with mock.patch.object(
            wamf_diag, "run_checks", return_value=[("ok", "Frigate mock ok"), ("warn", "MQTT Hinweis")]
        ):
            resp = self.client.post("/diagnose", data={"action": "check"})
        html = resp.get_data(as_text=True)
        self.assertIn("Ergebnis: Systemschnellcheck", html)
        self.assertIn("Frigate mock ok", html)
        self.assertIn("MQTT Hinweis", html)
        fake_sniff = {
            "ok": True,
            "error": None,
            "topic": "frigate/events",
            "host": "10.120.9.8",
            "duration": 5.0,
            "count": 2,
            "accepted": 1,
            "messages": [
                {
                    "type": "new",
                    "camera": "birdcam",
                    "label": "bird",
                    "frigate_event": "ev-ok",
                    "score": 0.91,
                    "start_time": "2026-12-18 10:00:00",
                    "camera_ok": True,
                    "label_ok": True,
                    "accepted": True,
                    "reason": "Kamera und Objekt passen – Event wird verarbeitet",
                },
                {
                    "type": "new",
                    "camera": "garten",
                    "label": "bird",
                    "frigate_event": "ev-no",
                    "score": 0.8,
                    "start_time": "2026-12-18 10:01:00",
                    "camera_ok": False,
                    "label_ok": True,
                    "accepted": False,
                    "reason": "Kamera 'garten' ist nicht in frigate.camera",
                },
            ],
        }
        with mock.patch.object(wamf_diag, "sniff_mqtt", return_value=fake_sniff):
            resp = self.client.post("/diagnose", data={"action": "sniff"})
        html = resp.get_data(as_text=True)
        self.assertIn("MQTT-Mitschnitt", html)
        self.assertIn("2</strong> Nachricht(en), davon <strong>1</strong>", html)
        self.assertIn("wird verarbeitet", html)
        self.assertIn("ignoriert", html)
        self.assertIn("Kamera &#39;garten&#39; ist nicht in frigate.camera", html)
        fake_events = [
            {
                "id": "ev-frig",
                "camera": "birdcam",
                "label": "bird",
                "score": 0.88,
                "start_time": "2026-12-18 10:02:00",
                "type": "end",
                "accepted": True,
                "has_snapshot": True,
                "has_clip": True,
            }
        ]
        with mock.patch.object(
            wamf_diag, "recent_frigate_events", return_value=(fake_events, None)
        ):
            resp = self.client.post("/diagnose", data={"action": "frigate_events"})
        html = resp.get_data(as_text=True)
        self.assertIn("Letzte Frigate-Events", html)
        self.assertIn("ev-frig", html)
        self.assertIn("/frigate/ev-frig/thumbnail.jpg", html)
        self.assertIn("passt", html)

    def test_backup_page_and_zip_download(self):
        import wamf_archive

        self._insert_detection("Turdus merula", "ev-bk", "2026-12-17 10:00:00", 0.9)
        wamf_archive.save_archive_snapshot(
            "ev-bk", "Turdus merula", 0.9, "2026-12-17 10:00:00", "vogelhaus", b"\xff\xd8ARCHIV"
        )
        resp = self.client.get("/backup")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Backup &amp; Wartung", html)
        self.assertIn("Backup-ZIP herunterladen", html)
        self.assertIn("Config wiederherstellen", html)
        self.assertIn("VACUUM", html)

        resp = self.client.get("/backup/download?archive=1")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.mimetype.startswith("application/zip"))
        data = resp.get_data()
        resp.close()
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            self.assertIn("config.yml", names)
            self.assertIn("speciesid.db", names)
            self.assertIn("extras.db", names)
            self.assertIn("archive/ev-bk.jpg", names)
            self.assertIn("manifest.json", names)
            self.assertIn("README.txt", names)
            db_bytes = zf.read("speciesid.db")
            self.assertIn(b"ev-bk", db_bytes)
            self.assertEqual(zf.read("archive/ev-bk.jpg"), b"\xff\xd8ARCHIV")
            import json as _json

            manifest = _json.loads(zf.read("manifest.json"))
            self.assertEqual(manifest["version"], "1.2.0")
            self.assertEqual(manifest["counts"]["detections"], 1)
            self.assertIn("Wiederherstellen", zf.read("README.txt").decode("utf-8"))
        resp = self.client.get("/backup/download?archive=0")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_data()
        resp.close()
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            self.assertNotIn("archive/ev-bk.jpg", zf.namelist())

    def test_backup_restore_config_zip_and_plain(self):
        new_config = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        new_config["classification"]["threshold"] = 0.93
        new_config["frigate"]["frigate_url"] = "http://restore.local:5000"
        cfg_bytes = yaml.safe_dump(new_config, sort_keys=False).encode("utf-8")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("config.yml", cfg_bytes)
        buf.seek(0)
        resp = self.client.post(
            "/backup/restore-config",
            data={"config_file": (buf, "backup.zip")},
            content_type="multipart/form-data",
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Config wiederhergestellt", html)
        cfg = self.cfg()
        self.assertAlmostEqual(cfg["classification"]["threshold"], 0.93)
        self.assertEqual(cfg["frigate"]["frigate_url"], "http://restore.local:5000")
        self.assertEqual((self.config_path.stat().st_mode & 0o777), 0o600)

        before = self.config_path.read_text(encoding="utf-8")
        resp = self.client.post(
            "/backup/restore-config",
            data={"config_file": (io.BytesIO(b"not: [valid"), "kaputt.yml")},
            content_type="multipart/form-data",
        )
        html = resp.get_data(as_text=True)
        self.assertIn("Wiederherstellung fehlgeschlagen", html)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), before)

    def test_backup_maintenance_vacuum_purge_and_clear_archive(self):
        import wamf_archive

        old_day = "2020-01-01 10:00:00"
        self._insert_detection("Turdus merula", "ev-old", old_day, 0.8)
        self._insert_detection("Parus major", "ev-new", "2026-12-18 10:00:00", 0.9)
        wamf_archive.save_archive_snapshot(
            "ev-old", "Turdus merula", 0.8, old_day, "vogelhaus", b"OLD"
        )
        wamf_archive.save_archive_snapshot(
            "ev-new", "Parus major", 0.9, "2026-12-18 10:00:00", "vogelhaus", b"NEW"
        )
        resp = self.client.post("/backup/maintenance", data={"action": "vacuum"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Datenbanken komprimiert", resp.get_data(as_text=True))

        # Ohne Bestätigung wird nichts gelöscht
        resp = self.client.post(
            "/backup/maintenance", data={"action": "purge", "days": "30", "confirm": "0"}
        )
        self.assertIn("nicht bestätigt", resp.get_data(as_text=True))
        conn = sqlite3.connect(str(self.data_db))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0], 2)
        conn.close()

        resp = self.client.post(
            "/backup/maintenance",
            data={"action": "purge", "days": "30", "confirm": ["0", "1"]},
        )
        html = resp.get_data(as_text=True)
        self.assertIn("Aufgeräumt", html)
        conn = sqlite3.connect(str(self.data_db))
        rows = conn.execute("SELECT frigate_event FROM detections").fetchall()
        conn.close()
        self.assertEqual(rows, [("ev-new",)])
        self.assertIsNone(wamf_archive.get_archive_for_event("ev-old"))
        self.assertIsNotNone(wamf_archive.get_archive_for_event("ev-new"))

        resp = self.client.post(
            "/backup/maintenance", data={"action": "clear_archive", "confirm": "0"}
        )
        self.assertIn("nicht bestätigt", resp.get_data(as_text=True))
        self.assertIsNotNone(wamf_archive.get_archive_for_event("ev-new"))
        resp = self.client.post(
            "/backup/maintenance",
            data={"action": "clear_archive", "confirm": ["0", "1"]},
        )
        self.assertIn("Archiv geleert", resp.get_data(as_text=True))
        self.assertIsNone(wamf_archive.get_archive_for_event("ev-new"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
