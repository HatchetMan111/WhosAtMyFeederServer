"""Local snapshot archive with size quota/rotation.

The archive lives next to speciesid.db (default: /data/archive + /data/extras.db)
and is populated by wamf_worker from Frigate snapshots. The web UI uses it as a
fallback when Frigate has already expired an event, and the gallery prefers it
for preview cards.
"""

import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from wamf_core import archive_config, archive_dir, connect_extras


def _safe_event(event):
    value = re.sub(r"[^A-Za-z0-9_.-]", "_", str(event or "event"))
    return value[:200] or "event"


def _row_to_dict(row):
    return dict(row) if row is not None else None


def _entry_if_exists(conn, row):
    if row is None:
        return None
    entry = dict(row)
    path = archive_dir() / entry["filename"]
    if not path.is_file():
        return None
    entry["path"] = str(path)
    entry["size"] = path.stat().st_size
    return entry


def get_archive_for_event(event):
    try:
        conn = connect_extras()
        try:
            row = conn.execute(
                "SELECT * FROM snapshots WHERE frigate_event = ?", (str(event),)
            ).fetchone()
            return _entry_if_exists(conn, row)
        finally:
            conn.close()
    except Exception:
        return None


def get_species_archive(scientific_name):
    try:
        conn = connect_extras()
        try:
            rows = conn.execute(
                "SELECT * FROM snapshots WHERE scientific_name = ? "
                "ORDER BY detection_time DESC, saved_at DESC",
                (str(scientific_name),),
            ).fetchall()
            for row in rows:
                entry = _entry_if_exists(conn, row)
                if entry is not None:
                    return entry
            return None
        finally:
            conn.close()
    except Exception:
        return None


def save_archive_snapshot(
    event, scientific_name, score, detection_time, camera_name, content
):
    """Persist snapshot bytes atomically and upsert the archive index.

    Returns the stored relative filename or None when content is empty.
    """
    if not content:
        return None
    target_dir = archive_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    filename = _safe_event(event) + ".jpg"
    target = target_dir / filename
    tmp_path = target.with_name(filename + ".tmp")
    with open(tmp_path, "wb") as fh:
        fh.write(content)
    try:
        os.chmod(tmp_path, 0o644)
    except OSError:
        pass
    os.replace(tmp_path, target)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = connect_extras()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO snapshots "
            "(frigate_event, scientific_name, score, detection_time, camera_name, "
            "filename, saved_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                str(event),
                str(scientific_name or ""),
                float(score or 0.0),
                str(detection_time or ""),
                str(camera_name or ""),
                filename,
                now,
            ),
        )
        conn.execute(
            "DELETE FROM archive_attempts WHERE frigate_event = ?", (str(event),)
        )
        conn.commit()
    finally:
        conn.close()
    return filename


def enforce_quota(max_mb=None, remove_orphans=True):
    """Delete oldest archived snapshots until the quota is satisfied."""
    if max_mb is None:
        max_mb = archive_config().get("max_mb", 200)
    max_mb = max(1, int(max_mb))
    limit = max_mb * 1024 * 1024
    target_dir = archive_dir()
    conn = connect_extras()
    removed = 0
    try:
        rows = conn.execute(
            "SELECT frigate_event, filename FROM snapshots "
            "ORDER BY detection_time ASC, saved_at ASC"
        ).fetchall()
        sizes = {}
        total = 0
        known = set()
        for row in rows:
            filename = row["filename"]
            known.add(filename)
            path = target_dir / filename
            try:
                size = path.stat().st_size
            except OSError:
                conn.execute(
                    "DELETE FROM snapshots WHERE frigate_event = ?",
                    (row["frigate_event"],),
                )
                continue
            sizes[row["frigate_event"]] = size
            total += size

        for row in rows:
            if total <= limit:
                break
            event = row["frigate_event"]
            if event not in sizes:
                continue
            path = target_dir / row["filename"]
            try:
                path.unlink()
            except OSError:
                pass
            conn.execute("DELETE FROM snapshots WHERE frigate_event = ?", (event,))
            total -= sizes[event]
            removed += 1

        if remove_orphans and target_dir.is_dir():
            for path in target_dir.iterdir():
                if not path.is_file():
                    continue
                if path.name.endswith(".tmp") or path.name in known:
                    continue
                try:
                    path.unlink()
                except OSError:
                    pass
        conn.commit()
    finally:
        conn.close()
    return removed


def archive_stats():
    cfg = archive_config()
    target_dir = archive_dir()
    conn = connect_extras()
    try:
        rows = conn.execute("SELECT filename FROM snapshots").fetchall()
    finally:
        conn.close()
    count = 0
    total = 0
    for row in rows:
        path = target_dir / row["filename"]
        if path.is_file():
            count += 1
            total += path.stat().st_size
    return {
        "enabled": cfg["enabled"],
        "max_mb": cfg["max_mb"],
        "count": count,
        "bytes": total,
        "mb": round(total / (1024.0 * 1024.0), 2),
    }
