"""Statistics page and CSV export (German UI)."""

import csv
import io
import sqlite3
from datetime import date, datetime, timedelta

from flask import Blueprint, Response, render_template, request

from wamf_core import data_db_path, display_name, english_common_name, load_config

stats_bp = Blueprint("stats", __name__)

DAY_OPTIONS = [
    ("7", "7 Tage"),
    ("30", "30 Tage"),
    ("90", "90 Tage"),
    ("all", "Gesamt"),
]
DEFAULT_DAYS = "30"


def parse_days(value):
    raw = str(value or DEFAULT_DAYS).strip().lower()
    if raw == "all":
        return "all"
    try:
        days = int(raw)
    except Exception:
        return DEFAULT_DAYS
    if days in (7, 30, 90):
        return str(days)
    return DEFAULT_DAYS


def _range_start(days_label, today):
    if days_label == "all":
        return None
    days = int(days_label)
    return today - timedelta(days=days - 1)


def _connect_data():
    DB = data_db_path()
    if not DB.exists():
        return None
    conn = sqlite3.connect(str(DB))
    conn.row_factory = sqlite3.Row
    return conn


def load_stats(days_label="30", now=None):
    cfg = load_config()
    days_label = parse_days(days_label)
    now = now or datetime.now()
    today = now.date()
    start = _range_start(days_label, today)
    start_str = start.strftime("%Y-%m-%d") if start else None
    today_str = today.strftime("%Y-%m-%d")
    result = {
        "days": days_label,
        "day_options": DAY_OPTIONS,
        "start_date": start_str or "",
        "end_date": today_str,
        "total_all": 0,
        "total_period": 0,
        "species_all": 0,
        "species_period": 0,
        "top_species": [],
        "hourly": [0] * 24,
        "hourly_max": 0,
        "daily": [],
        "daily_max": 0,
        "has_data": False,
        "db_error": None,
    }
    conn = None
    try:
        conn = _connect_data()
        if conn is None:
            return result
        try:
            result["total_all"] = int(
                conn.execute("SELECT COUNT(*) FROM detections").fetchone()[0] or 0
            )
            result["species_all"] = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT display_name) FROM detections"
                ).fetchone()[0]
                or 0
            )
            if start_str:
                where = "WHERE DATE(detection_time) >= ? AND DATE(detection_time) <= ?"
                params = (start_str, today_str)
            else:
                where = "WHERE DATE(detection_time) <= ?"
                params = (today_str,)

            result["total_period"] = int(
                conn.execute(
                    "SELECT COUNT(*) FROM detections " + where, params
                ).fetchone()[0]
                or 0
            )
            result["species_period"] = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT display_name) FROM detections " + where,
                    params,
                ).fetchone()[0]
                or 0
            )

            top_rows = conn.execute(
                "SELECT display_name, COUNT(*) AS c, MAX(detection_time) AS last_seen "
                "FROM detections "
                + where
                + " GROUP BY display_name ORDER BY c DESC, display_name ASC LIMIT 15",
                params,
            ).fetchall()
            top = []
            for row in top_rows:
                scientific = str(row["display_name"] or "")
                top.append(
                    {
                        "scientific_name": scientific,
                        "common_name": display_name(scientific, cfg=cfg),
                        "english_name": english_common_name(scientific) or "",
                        "count": int(row["c"] or 0),
                        "last_seen": str(row["last_seen"] or ""),
                    }
                )
            result["top_species"] = top

            hourly_rows = conn.execute(
                "SELECT CAST(strftime('%H', detection_time) AS INTEGER) AS h, "
                "COUNT(*) AS c FROM detections "
                + where
                + " GROUP BY h",
                params,
            ).fetchall()
            hourly = [0] * 24
            for row in hourly_rows:
                try:
                    hour = int(row["h"])
                except Exception:
                    continue
                if 0 <= hour < 24:
                    hourly[hour] = int(row["c"] or 0)
            result["hourly"] = hourly
            result["hourly_max"] = max(hourly) if hourly else 0

            # Last 14 days trend (always independent of the selected period).
            trend_start = today - timedelta(days=13)
            day_rows = conn.execute(
                "SELECT DATE(detection_time) AS d, COUNT(*) AS c FROM detections "
                "WHERE DATE(detection_time) >= ? AND DATE(detection_time) <= ? "
                "GROUP BY d",
                (trend_start.strftime("%Y-%m-%d"), today_str),
            ).fetchall()
            counts = {str(row["d"]): int(row["c"] or 0) for row in day_rows}
            daily = []
            day_max = 0
            for offset in range(14):
                day = trend_start + timedelta(days=offset)
                key = day.strftime("%Y-%m-%d")
                count = counts.get(key, 0)
                day_max = max(day_max, count)
                daily.append(
                    {
                        "date": key,
                        "label": day.strftime("%d.%m."),
                        "count": count,
                    }
                )
            for item in daily:
                item["pct"] = (
                    int(round(item["count"] * 100.0 / day_max)) if day_max else 0
                )
            result["daily"] = daily
            result["daily_max"] = day_max
            result["has_data"] = result["total_all"] > 0
        finally:
            conn.close()
    except Exception as exc:
        result["db_error"] = str(exc)
    return result


@stats_bp.route("/stats")
def stats():
    days_label = parse_days(request.args.get("days", DEFAULT_DAYS))
    data = load_stats(days_label)
    return render_template("stats.html", **data)


@stats_bp.route("/stats/export.csv")
def export_csv():
    cfg = load_config()
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(
        [
            "Erkennungszeit",
            "Vogelart",
            "Wissenschaftlicher_Name",
            "Score",
            "Kamera",
            "Frigate-Event",
        ]
    )
    conn = None
    try:
        conn = _connect_data()
        if conn is not None:
            rows = conn.execute(
                "SELECT detection_time, display_name, score, camera_name, frigate_event "
                "FROM detections ORDER BY detection_time DESC, id DESC"
            ).fetchall()
            for row in rows:
                scientific = str(row["display_name"] or "")
                writer.writerow(
                    [
                        str(row["detection_time"] or ""),
                        display_name(scientific, cfg=cfg),
                        scientific,
                        "%.3f" % (float(row["score"] or 0.0)),
                        str(row["camera_name"] or ""),
                        str(row["frigate_event"] or ""),
                    ]
                )
    finally:
        if conn is not None:
            conn.close()
    payload = ("\ufeff" + buf.getvalue()).encode("utf-8")
    filename = "whosatmyfeeder-erkennungen-%s.csv" % datetime.now().strftime("%Y%m%d")
    return Response(
        payload,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="%s"' % filename},
    )
