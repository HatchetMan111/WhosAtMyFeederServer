#!/usr/bin/env python3
"""Tests für die Zusatz-Features: Archiv, Benachrichtigungen, Statistik, HA, Worker.

Läuft ohne Container/Netz:
    python3 ui/test_features.py
"""

import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

UI_DIR = Path(__file__).resolve().parent
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

import wamf_archive  # noqa: E402
import wamf_core  # noqa: E402
import wamf_diag  # noqa: E402
import wamf_ha  # noqa: E402
import wamf_notify  # noqa: E402
import wamf_worker  # noqa: E402

DATA_SCHEMA = (
    "CREATE TABLE detections ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, detection_time TIMESTAMP NOT NULL, "
    "detection_index INTEGER NOT NULL, score REAL NOT NULL, "
    "display_name TEXT NOT NULL, category_name TEXT NOT NULL, "
    "frigate_event TEXT NOT NULL UNIQUE, camera_name TEXT NOT NULL)"
)


class FeaturesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "data").mkdir()
        (self.root / "birdnames.db").write_bytes(b"")
        names = sqlite3.connect(str(self.root / "birdnames.db"))
        names.execute(
            "CREATE TABLE birdnames (scientific_name TEXT PRIMARY KEY, common_name TEXT)"
        )
        names.executemany(
            "INSERT INTO birdnames VALUES (?, ?)",
            [
                ("Turdus merula", "Eurasian Blackbird"),
                ("Parus major", "Great Tit"),
                ("Cyanistes caeruleus", "Eurasian Blue Tit"),
            ],
        )
        names.commit()
        names.close()
        self.data_db = self.root / "data" / "speciesid.db"
        conn = sqlite3.connect(str(self.data_db))
        conn.execute(DATA_SCHEMA)
        conn.commit()
        conn.close()
        self.config_path = self.root / "config" / "config.yml"
        self.write_config()
        os.environ["WAMF_CONFIG_PATH"] = str(self.config_path)
        os.environ["WAMF_DB_PATH"] = str(self.data_db)
        os.environ["WAMF_BIRD_DB_PATH"] = str(self.root / "birdnames.db")
        os.environ["WAMF_EXTRAS_DB_PATH"] = str(self.root / "data" / "extras.db")
        os.environ["WAMF_ARCHIVE_DIR"] = str(self.root / "data" / "archive")
        os.environ["WAMF_GERMAN_NAMES"] = str(UI_DIR / "birdnames_de.json")
        os.environ["WAMF_DISABLE_RESTART"] = "1"
        os.environ["WAMF_DISABLE_WORKER"] = "1"
        wamf_core._german_cache.update({"key": None, "data": {}})
        wamf_core._english_cache.update({"key": None, "data": {}})
        wamf_worker._HA_CACHE.update({"signature": None, "published": False})
        wamf_worker._HA_LAST_ERROR_LOG[0] = 0.0

    def tearDown(self):
        self.tmp.cleanup()

    def write_config(
        self,
        ui_german=True,
        archive_enabled=True,
        archive_max_mb=200,
        notif=None,
        ha=None,
    ):
        notif = notif or {}
        ha = ha or {}
        self.config_path.write_text(
            "frigate:\n"
            "  frigate_url: 'http://10.0.0.5:5000'\n"
            "  mqtt_server: '10.0.0.2'\n"
            "  mqtt_auth: false\n"
            "  mqtt_username: 'username'\n"
            "  mqtt_password: 'password'\n"
            "  main_topic: 'frigate'\n"
            "  camera:\n"
            "    - 'vogelhaus'\n"
            "  object: 'bird'\n"
            "classification:\n"
            "  model: 'model.tflite'\n"
            "  threshold: 0.7\n"
            "webui:\n"
            "  port: 7766\n"
            "  host: '0.0.0.0'\n"
            "ui:\n"
            "  german_names: %s\n"
            "archive:\n"
            "  enabled: %s\n"
            "  max_mb: %d\n"
            "homeassistant:\n"
            "  enabled: %s\n"
            "  discovery_prefix: '%s'\n"
            "notifications:\n"
            "  notify_new_species: %s\n"
            "  digest: '%s'\n"
            "  digest_time: '20:00'\n"
            "  digest_weekday: %d\n"
            "  ntfy_url: '%s'\n"
            "  ntfy_token: ''\n"
            "  telegram_bot_token: ''\n"
            "  telegram_chat_id: ''\n"
            "  discord_webhook_url: ''\n"
            "  smtp_host: ''\n"
            "  smtp_port: 587\n"
            "  smtp_username: ''\n"
            "  smtp_password: ''\n"
            "  smtp_from: ''\n"
            "  smtp_to: ''\n"
            "  smtp_tls: true\n"
            % (
                "true" if ui_german else "false",
                "true" if archive_enabled else "false",
                archive_max_mb,
                "true" if ha.get("enabled", True) else "false",
                ha.get("discovery_prefix", "homeassistant"),
                "true" if notif.get("notify_new_species", True) else "false",
                notif.get("digest", "off"),
                int(notif.get("digest_weekday", 6)),
                notif.get("ntfy_url", ""),
            ),
            encoding="utf-8",
        )
        return wamf_core.load_config()

    def insert(
        self,
        scientific,
        event,
        when="2026-12-18 10:00:00",
        score=0.8,
        camera="vogelhaus",
    ):
        conn = sqlite3.connect(str(self.data_db))
        conn.execute(
            "INSERT INTO detections (detection_time, detection_index, score, display_name, "
            "category_name, frigate_event, camera_name) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (when, 1, score, scientific, scientific, event, camera),
        )
        conn.commit()
        conn.close()

    # ── deutsche Namen ──────────────────────────────────────────────────────
    def test_german_names_toggle_and_fallback(self):
        cfg_de = {"ui": {"german_names": True}}
        cfg_en = {"ui": {"german_names": False}}
        self.assertEqual(wamf_core.display_name("Turdus merula", cfg=cfg_de), "Amsel")
        self.assertEqual(wamf_core.display_name("Turdus merula", cfg=cfg_en), "Eurasian Blackbird")
        self.assertEqual(wamf_core.display_name("Unknownus birdus", cfg=cfg_de), "Unknownus birdus")
        self.assertEqual(
            wamf_core.display_name("Parus major", fallback="Fallback", cfg=cfg_de),
            "Kohlmeise",
        )

    # ── Archiv ──────────────────────────────────────────────────────────────
    def test_archive_pending_saves_and_updates_best_snapshot(self):
        cfg = self.write_config(archive_enabled=True)
        self.insert("Turdus merula", "ev-1", "2026-12-18 10:00:00", 0.80)
        self.insert("Turdus merula", "ev-2", "2026-12-18 11:00:00", 0.85)
        calls = []
        payload = {"ev-1": b"IMG-1", "ev-2": b"IMG-2"}

        def fetch(url, event):
            calls.append(event)
            return payload[event], None, False

        stats = wamf_worker.archive_pending(cfg, fetch=fetch)
        self.assertEqual(stats["archived"], 2)
        self.assertEqual(sorted(calls), ["ev-1", "ev-2"])
        entry = wamf_archive.get_archive_for_event("ev-1")
        self.assertIsNotNone(entry)
        self.assertEqual(Path(entry["path"]).read_bytes(), b"IMG-1")
        self.assertEqual(wamf_archive.get_archive_for_event("ev-2")["scientific_name"], "Turdus merula")

        # Zweiter Lauf: nichts zu tun
        calls.clear()
        stats = wamf_worker.archive_pending(cfg, fetch=fetch)
        self.assertEqual(stats["archived"], 0)
        self.assertEqual(calls, [])

        # Höherer Score für dasselbe Event → Snapshot wird aktualisiert
        conn = sqlite3.connect(str(self.data_db))
        conn.execute("UPDATE detections SET score = 0.98 WHERE frigate_event = 'ev-1'")
        conn.commit()
        conn.close()
        payload["ev-1"] = b"IMG-1-BEST"

        def fetch_best(url, event):
            calls.append(event)
            return payload[event], None, False

        stats = wamf_worker.archive_pending(cfg, fetch=fetch_best)
        self.assertEqual(stats["updated"], 1)
        self.assertEqual(calls, ["ev-1"])
        self.assertEqual(
            Path(wamf_archive.get_archive_for_event("ev-1")["path"]).read_bytes(),
            b"IMG-1-BEST",
        )

    def test_archive_handles_gone_events_permanently(self):
        cfg = self.write_config(archive_enabled=True)
        self.insert("Turdus merula", "ev-gone")
        calls = []

        def fetch(url, event):
            calls.append(event)
            return None, "HTTP 404", True

        stats = wamf_worker.archive_pending(cfg, fetch=fetch)
        self.assertEqual(stats["skipped"], 1)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(wamf_archive.get_archive_for_event("ev-gone"))
        stats = wamf_worker.archive_pending(cfg, fetch=fetch)
        self.assertEqual(stats["skipped"], 0)
        self.assertEqual(len(calls), 1)

    def test_archive_transient_errors_retry_then_skip(self):
        cfg = self.write_config(archive_enabled=True)
        self.insert("Turdus merula", "ev-flaky")
        calls = []

        def fetch(url, event):
            calls.append(event)
            return None, "HTTP 500", False

        for _ in range(wamf_worker.MAX_ARCHIVE_ATTEMPTS):
            stats = wamf_worker.archive_pending(cfg, fetch=fetch)
            self.assertEqual(stats["failed"], 1)
        self.assertEqual(len(calls), wamf_worker.MAX_ARCHIVE_ATTEMPTS)
        stats = wamf_worker.archive_pending(cfg, fetch=fetch)
        self.assertEqual(stats["failed"], 0)
        self.assertEqual(len(calls), wamf_worker.MAX_ARCHIVE_ATTEMPTS)

    def test_archive_quota_rotates_oldest(self):
        cfg = self.write_config(archive_enabled=True, archive_max_mb=1)
        # 700 KB pro Bild → 2 Bilder = 1,4 MB > 1 MB Quota
        self.insert("Turdus merula", "ev-old", "2026-12-17 10:00:00", 0.8)
        self.insert("Parus major", "ev-new", "2026-12-18 10:00:00", 0.8)
        blob = b"x" * (700 * 1024)

        def fetch(url, event):
            return blob, None, False

        wamf_worker.archive_pending(cfg, fetch=fetch)
        self.assertIsNone(wamf_archive.get_archive_for_event("ev-old"))
        self.assertIsNotNone(wamf_archive.get_archive_for_event("ev-new"))
        stats = wamf_archive.archive_stats()
        self.assertEqual(stats["count"], 1)
        self.assertLessEqual(stats["bytes"], 1024 * 1024)

    def test_archive_disabled_does_not_fetch(self):
        cfg = self.write_config(archive_enabled=False)
        self.insert("Turdus merula", "ev-1")
        calls = []

        def fetch(url, event):
            calls.append(event)
            return b"IMG", None, False

        stats = wamf_worker.archive_pending(cfg, fetch=fetch)
        self.assertEqual(stats["archived"], 0)
        self.assertEqual(calls, [])
        self.assertIsNone(wamf_archive.get_archive_for_event("ev-1"))

    # ── Benachrichtigungen ─────────────────────────────────────────────────
    def test_new_species_alert_baseline_then_alert_once(self):
        cfg = self.write_config(
            ui_german=True,
            notif={"ntfy_url": "https://ntfy.sh/test", "notify_new_species": True},
        )
        self.insert("Turdus merula", "ev-old", "2026-12-17 09:00:00", 0.8)
        sent = []

        def sender(cfg_, subject, message):
            sent.append((subject, message))
            return [{"channel": "custom", "ok": True, "error": ""}]

        # Erster Lauf: Altbestand wird nur gebaselined, keine Nachricht
        stats = wamf_worker.process_notifications(cfg, sender=sender)
        self.assertEqual(stats["baseline"], 1)
        self.assertEqual(sent, [])

        # Altbestand wird nur gebaselined: Turdus merula gilt als bekannt,
        # künftige Wiederholungen lösen keine Neue-Art-Meldung aus.
        self.insert("Parus major", "ev-new", "2026-12-18 10:00:00", 0.91)
        stats = wamf_worker.process_notifications(cfg, sender=sender)
        self.assertEqual(stats["processed"], 1)
        self.assertEqual(stats["new_species"], 1)
        self.assertEqual(stats["notified"], 1)
        self.assertEqual(len(sent), 1)
        subject, message = sent[0]
        self.assertIn("Neue Vogelart: Kohlmeise", subject)
        self.assertIn("Parus major", message)
        self.assertIn("Kamera: vogelhaus", message)
        self.assertIn("Score: 0.91", message)

        # Gleiches Event nochmal → keine Doppelmeldung
        stats = wamf_worker.process_notifications(cfg, sender=sender)
        self.assertEqual(stats["processed"], 0)
        self.assertEqual(len(sent), 1)

        # Weitere Erkennung derselben Art → keine Neue-Art-Meldung
        self.insert("Parus major", "ev-new2", "2026-12-18 10:05:00", 0.85)
        stats = wamf_worker.process_notifications(cfg, sender=sender)
        self.assertEqual(stats["processed"], 1)
        self.assertEqual(stats["new_species"], 0)
        self.assertEqual(len(sent), 1)

        # Bestehende Baseline-Art nachträglich erkannt → ebenfalls keine Meldung
        self.insert("Turdus merula", "ev-ms-late", "2026-12-18 10:06:00", 0.80)
        stats = wamf_worker.process_notifications(cfg, sender=sender)
        self.assertEqual(stats["processed"], 1)
        self.assertEqual(stats["new_species"], 0)
        self.assertEqual(len(sent), 1)

        # Neue Art → Meldung (Blaumeise, nur im neuen Format)
        self.insert("Cyanistes caeruleus", "ev-blue", "2026-12-18 10:10:00", 0.80)
        stats = wamf_worker.process_notifications(cfg, sender=sender)
        self.assertEqual(stats["new_species"], 1)
        self.assertEqual(stats["notified"], 1)
        self.assertEqual(len(sent), 2)
        self.assertIn("Blaumeise", sent[1][0])

        conn = sqlite3.connect(str(self.root / "data" / "extras.db"))
        rows = conn.execute(
            "SELECT kind, subject, channel, success FROM notify_log ORDER BY id"
        ).fetchall()
        conn.close()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "new_species")
        self.assertEqual(rows[0][2], "custom")
        self.assertEqual(rows[0][3], 1)

    def test_new_species_alert_respects_disable_and_no_channels(self):
        cfg = self.write_config(notif={"notify_new_species": False, "ntfy_url": "https://ntfy.sh/x"})
        sent = []
        wamf_worker.process_notifications(cfg, sender=lambda *a: sent.append(a) or [])
        self.insert("Turdus merula", "ev-1", "2026-12-18 10:00:00")
        stats = wamf_worker.process_notifications(cfg, sender=lambda *a: sent.append(a) or [])
        self.assertEqual(stats["new_species"], 1)
        self.assertEqual(stats["notified"], 0)
        self.assertEqual(sent, [])

        # Kanal nicht konfiguriert → Erstmeldung wird nicht versucht, Art bleibt bekannt
        cfg2 = self.write_config(notif={"notify_new_species": True, "ntfy_url": ""})
        wamf_worker.process_notifications(cfg2, sender=lambda *a: sent.append(a) or [])
        self.insert("Parus major", "ev-2", "2026-12-18 10:01:00")
        stats = wamf_worker.process_notifications(cfg2, sender=lambda *a: sent.append(a) or [])
        self.assertEqual(stats["new_species"], 1)
        self.assertEqual(stats["notified"], 0)
        self.assertEqual(sent, [])

    def test_daily_digest_sends_once_per_day_and_skips_empty(self):
        cfg = self.write_config(
            notif={"ntfy_url": "https://ntfy.sh/x", "digest": "daily", "digest_time": "20:00"}
        )
        self.insert("Turdus merula", "ev-a", "2026-12-18 09:00:00", 0.8)
        self.insert("Turdus merula", "ev-b", "2026-12-18 11:00:00", 0.9)
        self.insert("Parus major", "ev-c", "2026-12-18 12:00:00", 0.7)
        self.insert("Parus major", "ev-old", "2026-12-16 12:00:00", 0.7)
        sent = []

        def sender(cfg_, subject, message):
            sent.append((subject, message))
            return [{"channel": "custom", "ok": True, "error": ""}]

        self.assertIsNone(
            wamf_worker.maybe_send_digest(cfg, now=datetime(2026, 12, 18, 19, 59), sender=sender)
        )
        result = wamf_worker.maybe_send_digest(
            cfg, now=datetime(2026, 12, 18, 20, 30), sender=sender
        )
        self.assertTrue(result["sent"])
        self.assertEqual(result["total"], 3)
        self.assertEqual(len(sent), 1)
        subject, message = sent[0]
        self.assertIn("Tageszusammenfassung 18.12.2026", subject)
        self.assertIn("Erkennungen insgesamt: 3", message)
        self.assertIn("Amsel: 2×", message)
        self.assertIn("Kohlmeise: 1×", message)
        # Zweiter Lauf am selben Tag → nichts
        self.assertIsNone(
            wamf_worker.maybe_send_digest(cfg, now=datetime(2026, 12, 18, 21, 0), sender=sender)
        )
        # Nächster Tag ohne Erkennungen → kein Versand und noch nicht als erledigt
        # markiert; kommen später am Tag Erkennungen dazu, wird nachgesendet.
        result = wamf_worker.maybe_send_digest(
            cfg, now=datetime(2026, 12, 19, 20, 30), sender=sender
        )
        self.assertFalse(result["sent"])
        self.assertEqual(result["reason"], "keine Erkennungen im Zeitraum")
        self.assertEqual(len(sent), 1)
        self.insert("Turdus merula", "ev-next", "2026-12-19 21:00:00", 0.8)
        result = wamf_worker.maybe_send_digest(
            cfg, now=datetime(2026, 12, 19, 21, 15), sender=sender
        )
        self.assertTrue(result["sent"])
        self.assertEqual(result["total"], 1)
        self.assertEqual(len(sent), 2)
        self.assertIn("Tageszusammenfassung 19.12.2026", sent[1][0])
        # Danach ist der Tag erledigt
        self.assertIsNone(
            wamf_worker.maybe_send_digest(cfg, now=datetime(2026, 12, 19, 21, 30), sender=sender)
        )
        self.assertEqual(len(sent), 2)

    def test_weekly_digest_on_configured_weekday(self):
        fixed = datetime(2026, 12, 18, 20, 30)
        cfg = self.write_config(
            notif={
                "ntfy_url": "https://ntfy.sh/x",
                "digest": "weekly",
                "digest_weekday": fixed.weekday(),
            }
        )
        self.insert("Turdus merula", "ev-a", "2026-12-18 09:00:00", 0.8)
        self.insert("Turdus merula", "ev-old", "2026-12-01 09:00:00", 0.8)
        sent = []
        result = wamf_worker.maybe_send_digest(
            cfg,
            now=fixed,
            sender=lambda cfg_, s, m: sent.append((s, m)) or [{"channel": "c", "ok": True}],
        )
        self.assertTrue(result["sent"])
        self.assertEqual(result["total"], 1)
        subject, message = sent[0]
        self.assertIn("Wochenzusammenfassung 12.12.2026 – 18.12.2026", subject)
        self.assertIn("Amsel: 1×", message)
        # Falscher Wochentag → kein Versand
        other = self.write_config(
            notif={
                "ntfy_url": "https://ntfy.sh/x",
                "digest": "weekly",
                "digest_weekday": (fixed.weekday() + 1) % 7,
            }
        )
        self.assertIsNone(
            wamf_worker.maybe_send_digest(other, now=fixed, sender=lambda *a: [])
        )

    # ── Benachrichtigungskanäle ─────────────────────────────────────────────
    def test_send_notify_channels_http(self):
        calls = []

        class Resp:
            status_code = 200

            def json(self):
                return {"ok": True}

        def fake_post(url, **kwargs):
            calls.append((url, kwargs))
            return Resp()

        fake_requests = mock.Mock()
        fake_requests.post = fake_post
        notif = {
            "ntfy_url": "https://ntfy.sh/mein-thema",
            "ntfy_token": "tok",
            "telegram_bot_token": "BOTTOKEN",
            "telegram_chat_id": "123",
            "discord_webhook_url": "https://discord.com/api/webhooks/1/2",
        }
        with mock.patch.object(wamf_notify, "requests", fake_requests):
            results = wamf_notify.send_notifications(
                {"notifications": notif}, "🐦 Betreff", "Nachricht"
            )
        self.assertEqual([r["channel"] for r in results], ["ntfy", "telegram", "discord"])
        self.assertTrue(all(r["ok"] for r in results))
        self.assertEqual(len(calls), 3)
        ntfy_url, ntfy_kw = calls[0]
        self.assertEqual(ntfy_url, "https://ntfy.sh/mein-thema")
        self.assertEqual(ntfy_kw["headers"]["Authorization"], "Bearer tok")
        # Emoji wird für den HTTP-Header entfernt, ohne führendes Leerzeichen zu hinterlassen
        self.assertEqual(ntfy_kw["headers"]["Title"], "Betreff")
        self.assertEqual(ntfy_kw["data"], "Nachricht".encode("utf-8"))
        tg_url, tg_kw = calls[1]
        self.assertIn("botBOTTOKEN/sendMessage", tg_url)
        self.assertEqual(tg_kw["json"]["chat_id"], "123")
        self.assertIn("🐦 Betreff", tg_kw["json"]["text"])
        discord_url, discord_kw = calls[2]
        self.assertEqual(discord_url, "https://discord.com/api/webhooks/1/2")
        self.assertIn("🐦 Betreff", discord_kw["json"]["content"])
        # Header-Sanitizing: Umlaute bleiben (latin-1), Emojis fliegen raus
        self.assertEqual(
            wamf_notify._header_value("🐦 Neue Vogelart: Grünfink"),
            "Neue Vogelart: Grünfink",
        )
        self.assertEqual(wamf_notify._header_value("🐦"), "WhosAtMyFeeder")
        self.assertEqual(wamf_notify._header_value("a\r\nb"), "a  b")

    def test_send_notify_http_error_reported(self):
        class Resp:
            status_code = 500

            def json(self):
                return {}

        fake_requests = mock.Mock()
        fake_requests.post = mock.Mock(return_value=Resp())
        with mock.patch.object(wamf_notify, "requests", fake_requests):
            results = wamf_notify.send_notifications(
                {"notifications": {"ntfy_url": "https://ntfy.sh/x"}}, "S", "M"
            )
        self.assertFalse(results[0]["ok"])
        self.assertEqual(results[0]["error"], "HTTP 500")

    def test_send_notify_email_smtp(self):
        notif = {
            "smtp_host": "smtp.example.com",
            "smtp_port": 587,
            "smtp_username": "mailer",
            "smtp_password": "secret",
            "smtp_from": "vogel@example.com",
            "smtp_to": "a@example.com, b@example.com",
            "smtp_tls": True,
        }
        server = mock.MagicMock()
        smtp_cls = mock.Mock(return_value=server)
        with mock.patch.object(wamf_notify.smtplib, "SMTP", smtp_cls):
            results = wamf_notify.send_notifications(
                {"notifications": notif}, "Betreff", "Nachricht"
            )
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["channel"], "email")
        smtp_cls.assert_called_once_with("smtp.example.com", 587, timeout=15)
        server.starttls.assert_called_once()
        server.login.assert_called_once_with("mailer", "secret")
        args, kwargs = server.send_message.call_args
        self.assertEqual(kwargs["from_addr"], "vogel@example.com")
        self.assertEqual(kwargs["to_addrs"], ["a@example.com", "b@example.com"])
        self.assertEqual(args[0]["Subject"], "Betreff")

    def test_notify_new_species_and_digest_formatters(self):
        subject, body = wamf_notify.format_new_species(
            "Amsel", "Turdus merula", "2026-12-18 10:00:00", "vogelhaus", 0.91, "Eurasian Blackbird"
        )
        self.assertIn("Neue Vogelart: Amsel", subject)
        self.assertIn("Englisch: Eurasian Blackbird", body)
        self.assertIn("Wissenschaftlich: Turdus merula", body)
        subject, body = wamf_notify.format_digest(
            "weekly", "12.12.2026", "18.12.2026", 2, [("Amsel", 2)]
        )
        self.assertIn("Wochenzusammenfassung 12.12.2026 – 18.12.2026", subject)
        self.assertIn("- Amsel: 2×", body)

    # ── Home Assistant ─────────────────────────────────────────────────────
    def test_homeassistant_discovery_payloads_and_state(self):
        cfg = self.write_config(ui_german=True, ha={"enabled": True, "discovery_prefix": "homeassistant"})
        self.insert("Turdus merula", "ev-old", "2026-12-17 10:00:00", 0.8)
        self.insert("Turdus merula", "ev-new", "2026-12-18 10:00:00", 0.92, "vogelhaus")
        self.insert("Parus major", "ev-tit", "2026-12-18 11:00:00", 0.75, "vogelhaus")
        now = datetime(2026, 12, 18, 12, 0)
        topics, signature = wamf_ha.build_ha_payloads(cfg, now=now)
        self.assertTrue(signature)
        cfg_topic = "homeassistant/sensor/whosatmyfeeder_last_species/config"
        self.assertIn(cfg_topic, topics)
        discovery = __import__("json").loads(topics[cfg_topic])
        self.assertEqual(discovery["name"], "Letzte Vogelart")
        self.assertEqual(discovery["unique_id"], "whosatmyfeeder_last_species")
        self.assertEqual(discovery["state_topic"], "wamf/sensor/last_species/state")
        self.assertEqual(discovery["availability_topic"], "wamf/availability")
        self.assertEqual(discovery["device"]["identifiers"], ["whosatmyfeeder"])
        self.assertEqual(topics["wamf/sensor/last_species/state"], "Kohlmeise")
        attrs = __import__("json").loads(topics["wamf/sensor/last_species/attributes"])
        self.assertEqual(attrs["scientific_name"], "Parus major")
        self.assertEqual(attrs["score"], 0.75)
        self.assertEqual(attrs["camera_name"], "vogelhaus")
        self.assertEqual(topics["wamf/sensor/today_count/state"], "2")
        self.assertEqual(topics["wamf/sensor/today_species/state"], "2")
        self.assertEqual(topics["wamf/sensor/total_count/state"], "3")
        self.assertEqual(topics["wamf/availability"], "online")
        self.assertTrue(
            topics["wamf/sensor/last_detection/state"].startswith("2026-12-18T11:00:00")
        )

    def test_homeassistant_sync_only_publishes_on_change(self):
        cfg = self.write_config(ui_german=True, ha={"enabled": True})
        self.insert("Turdus merula", "ev-1", "2026-12-18 10:00:00", 0.9)
        now = datetime(2026, 12, 18, 12, 0)
        published = []
        cache = {}

        def publisher(cfg_, topics):
            published.append(topics)
            return True, "ok"

        result = wamf_worker.sync_homeassistant(cfg, now=now, publisher=publisher, cache=cache)
        self.assertTrue(result["published"])
        self.assertEqual(len(published), 1)
        result = wamf_worker.sync_homeassistant(cfg, now=now, publisher=publisher, cache=cache)
        self.assertFalse(result["published"])
        self.assertEqual(len(published), 1)
        # Neue Erkennung → Signatur ändert sich → erneut veröffentlichen
        self.insert("Parus major", "ev-2", "2026-12-18 11:30:00", 0.8)
        result = wamf_worker.sync_homeassistant(cfg, now=now, publisher=publisher, cache=cache)
        self.assertTrue(result["published"])
        self.assertEqual(len(published), 2)
        # Deaktiviert → gar nichts
        cfg_off = self.write_config(ha={"enabled": False})
        self.assertIsNone(
            wamf_worker.sync_homeassistant(cfg_off, now=now, publisher=publisher, cache={})
        )
        self.assertEqual(len(published), 2)

    # ── Worker-Start ───────────────────────────────────────────────────────
    def test_worker_start_disabled_by_env(self):
        self.assertIsNone(wamf_worker.start_worker())

    # ── Diagnose ───────────────────────────────────────────────────────────
    def test_diag_summary_warnings_and_system_info(self):
        cfg = self.write_config(ui_german=True)
        cfg["frigate"]["frigate_url"] = "http://192.168.1.75:5000"
        cfg["frigate"]["mqtt_server"] = "192.168.1.75"
        cfg["frigate"]["object"] = "car"
        cfg["notifications"]["digest"] = "daily"
        cfg["notifications"]["ntfy_url"] = ""
        warnings = [m for _lvl, m in wamf_diag._config_warnings(cfg)]
        joined = " | ".join(warnings)
        self.assertIn("Upstream-Beispielwert", joined)
        self.assertIn("Objekt fest auf 'bird'", joined)
        self.assertIn("kein Benachrichtigungskanal", joined)
        summary = dict(wamf_diag._config_summary(cfg))
        self.assertEqual(summary["Frigate-URL"], "http://192.168.1.75:5000")
        self.assertEqual(summary["Kameras (nur diese)"], "vogelhaus")
        self.assertIn("Home Assistant Discovery", summary)
        self.assertNotIn("password", " ".join(str(v) for v in summary.values()))
        info = wamf_diag._system_info(cfg)
        self.assertEqual(info["extensions_version"], "1.2.0")
        self.assertIn("python_version", info)
        self.assertIn("archive", info)
        self.assertTrue(info["bird_db_exists"])
        self.assertIn("db_size", info)

    def test_diag_run_checks_with_mocks(self):
        cfg = self.write_config(ha={"enabled": False})
        self.insert("Turdus merula", "ev-1")

        class Resp:
            def __init__(self, payload):
                self.status_code = 200
                self._payload = payload

            def json(self):
                return self._payload

        class FakeRequests:
            def get(self, url, timeout=0):
                if url.endswith("/api/version"):
                    return Resp({"version": "0.14.1"})
                if url.endswith("/api/config"):
                    return Resp({"cameras": {"vogelhaus": {}, "garten": {}}})
                raise AssertionError(url)

        fake_req = FakeRequests()
        with mock.patch.object(wamf_diag, "requests", fake_req), mock.patch.object(
            wamf_diag.socket, "create_connection", return_value=mock.MagicMock()
        ):
            results = wamf_diag.run_checks(cfg)
        levels = [lvl for lvl, _m in results]
        text = " | ".join(m for _lvl, m in results)
        self.assertEqual(levels.count("err"), 0)
        self.assertIn("Frigate erreichbar", text)
        self.assertIn("Version 0.14.1", text)
        self.assertIn("Frigate-Kameras (2)", text)
        self.assertIn("MQTT-Broker 10.0.0.2:1883 erreichbar", text)
        self.assertIn("Lokales Archiv aktiv", text)
        self.assertIn("Datenbank lesbar: 1 Erkennung(en), 1 Art(en)", text)

        class FailRequests:
            def get(self, url, timeout=0):
                raise OSError("boom")

        with mock.patch.object(wamf_diag, "requests", FailRequests()), mock.patch.object(
            wamf_diag.socket, "create_connection", side_effect=OSError("refused")
        ):
            results = wamf_diag.run_checks(cfg)
        text = " | ".join(m for _lvl, m in results)
        self.assertIn("Frigate nicht erreichbar", text)
        self.assertIn("MQTT-Broker 10.0.0.2:1883 nicht erreichbar", text)

    def test_diag_sniff_mqtt_classifies_events(self):
        import json as _json

        cfg = self.write_config()
        payloads = [
            _json.dumps(
                {
                    "type": "new",
                    "after": {
                        "id": "ev1",
                        "camera": "vogelhaus",
                        "label": "bird",
                        "score": 0.91,
                        "start_time": 1766000000,
                    },
                }
            ),
            _json.dumps(
                {
                    "type": "new",
                    "after": {
                        "id": "ev2",
                        "camera": "garten",
                        "label": "bird",
                        "score": 0.8,
                    },
                }
            ),
            _json.dumps(
                {
                    "type": "update",
                    "after": {
                        "id": "ev3",
                        "camera": "vogelhaus",
                        "label": "car",
                        "score": 0.7,
                    },
                }
            ),
            "not json",
        ]

        class FakeMessage:
            def __init__(self, payload):
                self.payload = payload.encode("utf-8")

        class FakeClient:
            instances = []

            def __init__(self, client_id):
                self.client_id = client_id
                self.on_message = None
                self.calls = []
                FakeClient.instances.append(self)

            def username_pw_set(self, u, p):
                self.calls.append(("auth", u, p))

            def connect(self, host, port, keepalive):
                self.calls.append(("connect", host, port, keepalive))

            def loop_start(self):
                self.calls.append(("loop_start",))

            def subscribe(self, topic):
                self.calls.append(("subscribe", topic))
                for payload in payloads:
                    self.on_message(self, None, FakeMessage(payload))

            def loop_stop(self):
                self.calls.append(("loop_stop",))

            def disconnect(self):
                self.calls.append(("disconnect",))

        class FakeMqtt:
            Client = FakeClient

        with mock.patch.object(
            wamf_diag.socket, "create_connection", return_value=mock.MagicMock()
        ):
            res = wamf_diag.sniff_mqtt(cfg, duration=0.01, mqtt_module=FakeMqtt)
        self.assertTrue(res["ok"])
        self.assertIsNone(res["error"])
        self.assertEqual(res["topic"], "frigate/events")
        self.assertEqual(res["count"], 4)
        self.assertEqual(res["accepted"], 1)
        msgs = res["messages"]
        self.assertEqual(len(msgs), 4)
        self.assertTrue(msgs[0]["accepted"])
        self.assertEqual(msgs[0]["frigate_event"], "ev1")
        self.assertFalse(msgs[1]["accepted"])
        self.assertIn("nicht in frigate.camera", msgs[1]["reason"])
        self.assertFalse(msgs[2]["accepted"])
        self.assertIn("nicht 'bird'", msgs[2]["reason"])
        self.assertEqual(msgs[3]["reason"], "kein gültiges JSON")
        client = FakeClient.instances[0]
        self.assertIn(("connect", "10.0.0.2", 1883, 30), client.calls)
        self.assertIn(("subscribe", "frigate/events"), client.calls)
        self.assertIn(("loop_stop",), client.calls)
        self.assertIn(("disconnect",), client.calls)

        with mock.patch.object(
            wamf_diag.socket, "create_connection", side_effect=OSError("refused")
        ):
            res = wamf_diag.sniff_mqtt(cfg, duration=0.01, mqtt_module=FakeMqtt)
        self.assertFalse(res["ok"])
        self.assertIn("nicht erreichbar", res["error"])

    def test_diag_recent_frigate_events(self):
        cfg = self.write_config()

        class Resp:
            def __init__(self, status, payload):
                self.status_code = status
                self._payload = payload

            def json(self):
                return self._payload

        class FakeReq:
            def __init__(self, resp):
                self.resp = resp
                self.calls = []

            def get(self, url, params=None, timeout=0):
                self.calls.append((url, params, timeout))
                return self.resp

        fake = FakeReq(
            Resp(
                200,
                [
                    {
                        "id": "ev-a",
                        "camera": "vogelhaus",
                        "label": "bird",
                        "top_score": 0.9,
                        "start_time": 1766000000,
                        "has_snapshot": True,
                    },
                    {
                        "id": "ev-b",
                        "camera": "garten",
                        "label": "bird",
                        "score": 0.7,
                    },
                ],
            )
        )
        events, err = wamf_diag.recent_frigate_events(cfg, limit=5, requests_module=fake)
        self.assertIsNone(err)
        self.assertEqual(len(events), 2)
        self.assertTrue(events[0]["accepted"])
        self.assertFalse(events[1]["accepted"])
        self.assertEqual(fake.calls[0][0], "http://10.0.0.5:5000/api/events")
        self.assertEqual(fake.calls[0][1], {"limit": 5})
        fake500 = FakeReq(Resp(500, {}))
        events, err = wamf_diag.recent_frigate_events(cfg, requests_module=fake500)
        self.assertEqual(events, [])
        self.assertIn("HTTP 500", err)

    def test_worker_status_saved(self):
        import json as _json

        cfg = self.write_config(archive_enabled=False, ha={"enabled": False})
        summary = wamf_worker.run_once(cfg)
        self.assertIn("archive", summary)
        conn = sqlite3.connect(str(self.root / "data" / "extras.db"))
        row = conn.execute("SELECT value FROM meta WHERE key='worker_status'").fetchone()
        conn.close()
        self.assertIsNotNone(row)
        data = _json.loads(row[0])
        self.assertIn("last_run", data)
        self.assertIn("summary", data)
        self.assertIn("notifications", data["summary"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
