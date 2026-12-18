"""Backup, config restore and maintenance routes (/backup).

Python 3.8 compatible. Backup creates a ZIP with:
  config.yml, consistent SQLite snapshots of speciesid.db + extras.db,
  optional archive snapshots (archive/*.jpg), manifest.json and README.txt.
Config restore accepts the ZIP or a plain config.yml, validates the basic YAML
structure, writes atomically (chmod 600) and restarts the app container.
Maintenance: VACUUM, purge old detections (+ their archive snapshots),
clear archive.
"""

import io
import json
import os
import shutil
import signal
import sqlite3
import tempfile
import threading
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml
from flask import Blueprint, Response, render_template, request, send_file

from wamf_archive import archive_stats, enforce_quota
from wamf_core import (
    EXTENSIONS_VERSION,
    archive_dir,
    as_bool,
    config_path,
    connect_extras,
    data_db_path,
    extras_db_path,
    load_config,
)

backup_bp = Blueprint("backup", __name__)

MAX_RESTORE_BYTES = 2 * 1024 * 1024

RESTORE_TEXT = """WhosAtMyFeeder – Backup

Inhalt:
  config.yml     – Konfiguration inkl. Zugangsdaten/Tokens (vertraulich behandeln!)
  speciesid.db   – Erkennungen (SQLite)
  extras.db      – Archiv-Index, Benachrichtigungs-/Worker-Status (SQLite)
  archive/       – lokal archivierte Snapshots (optional)
  manifest.json  – Zeitpunkt, Version, Dateiliste

Wiederherstellen (im Proxmox-Host):
  1. pct exec <CTID> -- systemctl stop whosatmyfeeder
  2. Backup entpacken und kopieren:
       config.yml   -> /opt/whosatmyfeeder/config/config.yml  (chmod 600)
       speciesid.db -> /opt/whosatmyfeeder/data/speciesid.db
       extras.db    -> /opt/whosatmyfeeder/data/extras.db
       archive/     -> /opt/whosatmyfeeder/data/archive/
  3. pct exec <CTID> -- systemctl start whosatmyfeeder

Alternativ kann die config.yml direkt in der Web-UI unter Backup wiederhergestellt
werden (Container startet danach automatisch neu).
"""


def _fmt_bytes(value):
    try:
        size = float(value or 0)
    except Exception:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return ("%d B" % int(size)) if unit == "B" else ("%.1f %s" % (size, unit))
        size /= 1024.0
    return "%.1f GB" % size


def _snapshot_sqlite(src, dst):
    src_conn = sqlite3.connect(str(src))
    dst_conn = sqlite3.connect(str(dst))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


def _db_counts():
    counts = {"detections": 0, "species": 0, "snapshots": 0}
    DB = data_db_path()
    try:
        if DB.exists():
            conn = sqlite3.connect(str(DB))
            try:
                counts["detections"] = int(
                    conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0] or 0
                )
                counts["species"] = int(
                    conn.execute("SELECT COUNT(DISTINCT display_name) FROM detections").fetchone()[0]
                    or 0
                )
            finally:
                conn.close()
    except Exception:
        pass
    try:
        ex = connect_extras()
        try:
            counts["snapshots"] = int(
                ex.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] or 0
            )
        finally:
            ex.close()
    except Exception:
        pass
    return counts


def _storage_info():
    DB = data_db_path()
    EX = extras_db_path()
    info = {
        "db_size": "0 B",
        "extras_size": "0 B",
        "config_size": "0 B",
        "detections": 0,
        "species": 0,
        "oldest": "",
        "newest": "",
        "archive": {"enabled": True, "max_mb": 200, "count": 0, "bytes": 0, "mb": 0.0},
        "archive_size": "0 B",
        "disk_free": "",
        "disk_total": "",
    }
    try:
        if DB.exists():
            info["db_size"] = _fmt_bytes(DB.stat().st_size)
            conn = sqlite3.connect(str(DB))
            try:
                row = conn.execute(
                    "SELECT COUNT(*), COUNT(DISTINCT display_name), MIN(detection_time), "
                    "MAX(detection_time) FROM detections"
                ).fetchone()
                if row:
                    info["detections"] = int(row[0] or 0)
                    info["species"] = int(row[1] or 0)
                    info["oldest"] = str(row[2] or "")
                    info["newest"] = str(row[3] or "")
            finally:
                conn.close()
    except Exception:
        pass
    try:
        if EX.exists():
            info["extras_size"] = _fmt_bytes(EX.stat().st_size)
    except Exception:
        pass
    try:
        cfgp = config_path()
        if cfgp.exists():
            info["config_size"] = _fmt_bytes(cfgp.stat().st_size)
    except Exception:
        pass
    try:
        stats = archive_stats()
        info["archive"] = stats
        info["archive_size"] = _fmt_bytes(stats.get("bytes", 0))
    except Exception:
        pass
    try:
        target = DB.parent if DB.parent.exists() else DB.parent.parent
        usage = shutil.disk_usage(str(target))
        info["disk_free"] = _fmt_bytes(usage.free)
        info["disk_total"] = _fmt_bytes(usage.total)
    except Exception:
        pass
    return info


def _create_backup_zip(tmpdir, include_archive=True):
    tmp = Path(tmpdir)
    tmp.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    filename = "whosatmyfeeder-backup-%s.zip" % stamp
    zip_path = tmp / filename
    manifest = {
        "version": EXTENSIONS_VERSION,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "include_archive": bool(include_archive),
        "files": [],
        "counts": _db_counts(),
    }
    with zipfile.ZipFile(str(zip_path), "w", zipfile.ZIP_DEFLATED) as zf:
        cfgp = config_path()
        if cfgp.exists():
            zf.write(str(cfgp), "config.yml")
            manifest["files"].append("config.yml")
        for name, src in (
            ("speciesid.db", data_db_path()),
            ("extras.db", extras_db_path()),
        ):
            if src.exists():
                snap = tmp / name
                _snapshot_sqlite(src, snap)
                try:
                    zf.write(str(snap), name)
                    manifest["files"].append(name)
                finally:
                    try:
                        snap.unlink()
                    except OSError:
                        pass
        if include_archive:
            arc = archive_dir()
            if arc.is_dir():
                count = 0
                for path in sorted(arc.iterdir()):
                    if path.is_file() and not path.name.endswith(".tmp"):
                        zf.write(str(path), "archive/" + path.name)
                        manifest["files"].append("archive/" + path.name)
                        count += 1
                        if count >= 5000:
                            break
        zf.writestr("README.txt", RESTORE_TEXT)
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return zip_path, filename, manifest


def restart_soon(delay=2.5):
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


@backup_bp.route("/backup")
def backup_page():
    return render_template(
        "backup.html",
        storage=_storage_info(),
        results=[],
        errors=[],
        restore_message=None,
        restarting=False,
    )


@backup_bp.route("/backup/download")
def download():
    include_archive = True
    if "archive" in request.args:
        include_archive = any(as_bool(v) for v in request.args.getlist("archive"))
    tmpdir = tempfile.mkdtemp(prefix="wamf-backup-")
    try:
        zip_path, filename, _manifest = _create_backup_zip(
            tmpdir, include_archive=include_archive
        )
    except Exception as exc:
        shutil.rmtree(tmpdir, ignore_errors=True)
        return Response(
            "Backup fehlgeschlagen: %s\n" % exc,
            status=500,
            mimetype="text/plain",
        )
    response = send_file(
        str(zip_path),
        as_attachment=True,
        download_name=filename,
        mimetype="application/zip",
    )
    try:
        response.call_on_close(lambda: shutil.rmtree(tmpdir, ignore_errors=True))
    except Exception:
        pass
    return response


@backup_bp.route("/backup/restore-config", methods=["POST"])
def restore_config():
    errors = []
    restore_message = None
    restarting = False
    uploaded = request.files.get("config_file")
    try:
        if uploaded is None or not uploaded.filename:
            raise ValueError("Bitte eine Backup-ZIP oder config.yml auswählen.")
        raw = uploaded.read(MAX_RESTORE_BYTES + 1)
        if len(raw) > MAX_RESTORE_BYTES:
            raise ValueError("Datei zu groß (max. 2 MB).")
        if not raw:
            raise ValueError("Datei ist leer.")
        content = raw
        if raw[:2] == b"PK" or uploaded.filename.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                names = [
                    n for n in zf.namelist() if n == "config.yml" or n.endswith("/config.yml")
                ]
                if not names:
                    raise ValueError("Keine config.yml im ZIP gefunden.")
                info = zf.getinfo(names[0])
                if info.file_size > MAX_RESTORE_BYTES:
                    raise ValueError("config.yml im ZIP ist zu groß.")
                content = zf.read(names[0])
        text = content.decode("utf-8-sig")
        parsed = yaml.safe_load(text)
        if (
            not isinstance(parsed, dict)
            or not isinstance(parsed.get("frigate"), dict)
            or not isinstance(parsed.get("classification"), dict)
            or not isinstance(parsed.get("webui"), dict)
        ):
            raise ValueError(
                "Ungültige config.yml: Bereiche frigate/classification/webui fehlen."
            )
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".restore.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text if text.endswith("\n") else text + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        restore_message = "Config wiederhergestellt – der App-Container startet jetzt neu."
        restarting = True
        restart_soon()
    except Exception as exc:
        errors.append("Wiederherstellung fehlgeschlagen: %s" % exc)
    return render_template(
        "backup.html",
        storage=_storage_info(),
        results=[],
        errors=errors,
        restore_message=restore_message,
        restarting=restarting,
    )


@backup_bp.route("/backup/maintenance", methods=["POST"])
def maintenance():
    action = request.form.get("action", "")
    results = []
    errors = []
    if action == "vacuum":
        try:
            before = {}
            after = {}
            for key, path in (
                ("speciesid.db", data_db_path()),
                ("extras.db", extras_db_path()),
            ):
                if not path.exists():
                    continue
                before[key] = path.stat().st_size
                conn = sqlite3.connect(str(path))
                try:
                    conn.execute("VACUUM")
                    conn.commit()
                finally:
                    conn.close()
                after[key] = path.stat().st_size
            if not before:
                results.append(("warn", "Keine Datenbankdateien zum Komprimieren gefunden."))
            else:
                freed = sum(max(0, before[k] - after[k]) for k in before)
                details = ", ".join(
                    "%s: %s → %s" % (k, _fmt_bytes(before[k]), _fmt_bytes(after[k]))
                    for k in sorted(before)
                )
                results.append(
                    (
                        "ok",
                        "Datenbanken komprimiert (%s) – freigegeben: %s"
                        % (details, _fmt_bytes(freed)),
                    )
                )
        except Exception as exc:
            errors.append("VACUUM fehlgeschlagen: %s" % exc)
    elif action == "purge":
        days_raw = str(request.form.get("days", "365")).strip()
        try:
            days = int(days_raw)
            if not (1 <= days <= 3650):
                raise ValueError
        except Exception:
            days = None
            errors.append("Zeitraum muss eine ganze Zahl zwischen 1 und 3650 Tagen sein.")
        confirmed = any(as_bool(v) for v in request.form.getlist("confirm"))
        if days is not None and not confirmed:
            errors.append("Löschen nicht bestätigt – es wurden keine Daten gelöscht.")
        elif days is not None and confirmed:
            cutoff = (date.today() - timedelta(days=days)).strftime("%Y-%m-%d")
            try:
                deleted = 0
                events = []
                DB = data_db_path()
                if DB.exists():
                    conn = sqlite3.connect(str(DB))
                    try:
                        rows = conn.execute(
                            "SELECT frigate_event FROM detections WHERE DATE(detection_time) < ?",
                            (cutoff,),
                        ).fetchall()
                        events = [str(r[0]) for r in rows]
                        if events:
                            conn.executemany(
                                "DELETE FROM detections WHERE frigate_event = ?",
                                [(e,) for e in events],
                            )
                        conn.commit()
                        deleted = len(events)
                    finally:
                        conn.close()
                files_deleted = 0
                bytes_freed = 0
                ex = connect_extras()
                try:
                    snap_rows = []
                    old_rows = ex.execute(
                        "SELECT frigate_event, filename FROM snapshots "
                        "WHERE DATE(detection_time) < ?",
                        (cutoff,),
                    ).fetchall()
                    seen = set()
                    for row in old_rows:
                        snap_rows.append((str(row["frigate_event"]), str(row["filename"])))
                    # Snapshots zu gelöschten Events (auch bei abweichendem Datum)
                    if events:
                        chunk = 400
                        for i in range(0, len(events), chunk):
                            part = events[i : i + chunk]
                            marks = ",".join("?" for _ in part)
                            for row in ex.execute(
                                "SELECT frigate_event, filename FROM snapshots "
                                "WHERE frigate_event IN (%s)" % marks,
                                part,
                            ).fetchall():
                                snap_rows.append(
                                    (str(row["frigate_event"]), str(row["filename"]))
                                )
                    for event, filename in snap_rows:
                        if event in seen:
                            continue
                        seen.add(event)
                        fp = archive_dir() / filename
                        try:
                            bytes_freed += fp.stat().st_size
                            fp.unlink()
                            files_deleted += 1
                        except OSError:
                            pass
                        ex.execute(
                            "DELETE FROM snapshots WHERE frigate_event = ?", (event,)
                        )
                    if events:
                        chunk = 400
                        for i in range(0, len(events), chunk):
                            part = events[i : i + chunk]
                            marks = ",".join("?" for _ in part)
                            ex.execute(
                                "DELETE FROM archive_attempts WHERE frigate_event IN (%s)"
                                % marks,
                                part,
                            )
                    ex.execute("DELETE FROM notify_log WHERE DATE(created_at) < ?", (cutoff,))
                    ex.execute(
                        "DELETE FROM processed_events WHERE DATE(processed_at) < ?",
                        (cutoff,),
                    )
                    ex.commit()
                finally:
                    ex.close()
                try:
                    enforce_quota(remove_orphans=True)
                except Exception:
                    pass
                level = "ok" if (deleted or files_deleted) else "warn"
                results.append(
                    (
                        level,
                        "Aufgeräumt (Stichtag %s): %d Erkennung(en) und %d Archivbild(er) "
                        "gelöscht, %s freigegeben."
                        % (cutoff, deleted, files_deleted, _fmt_bytes(bytes_freed)),
                    )
                )
            except Exception as exc:
                errors.append("Aufräumen fehlgeschlagen: %s" % exc)
    elif action == "clear_archive":
        confirmed = any(as_bool(v) for v in request.form.getlist("confirm"))
        if not confirmed:
            errors.append("Archiv-Löschen nicht bestätigt – es wurde nichts gelöscht.")
        else:
            try:
                removed = 0
                freed = 0
                ex = connect_extras()
                try:
                    rows = ex.execute("SELECT frigate_event, filename FROM snapshots").fetchall()
                    for row in rows:
                        fp = archive_dir() / row["filename"]
                        try:
                            freed += fp.stat().st_size
                            fp.unlink()
                            removed += 1
                        except OSError:
                            pass
                    ex.execute("DELETE FROM snapshots")
                    ex.execute("DELETE FROM archive_attempts")
                    ex.commit()
                finally:
                    ex.close()
                # Übrig gebliebene Dateien im Archivverzeichnis entfernen
                arc = archive_dir()
                if arc.is_dir():
                    for path in arc.iterdir():
                        if path.is_file():
                            try:
                                freed += path.stat().st_size
                                path.unlink()
                                removed += 1
                            except OSError:
                                pass
                results.append(
                    (
                        "ok" if removed else "warn",
                        "Archiv geleert: %d Datei(en), %s freigegeben."
                        % (removed, _fmt_bytes(freed)),
                    )
                )
            except Exception as exc:
                errors.append("Archiv leeren fehlgeschlagen: %s" % exc)
    else:
        errors.append("Unbekannte Wartungsaktion.")
    return render_template(
        "backup.html",
        storage=_storage_info(),
        results=results,
        errors=errors,
        restore_message=None,
        restarting=False,
    )
