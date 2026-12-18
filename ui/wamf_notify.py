"""Notification channels and message formatting (ntfy, Telegram, Discord, E-Mail)."""

import smtplib
from email.message import EmailMessage

from wamf_core import notifications_config

try:
    import requests
except Exception:  # pragma: no cover - requests is an upstream dependency
    requests = None

CHANNEL_LABELS = {
    "ntfy": "ntfy",
    "telegram": "Telegram",
    "discord": "Discord",
    "email": "E-Mail",
}


def configured_channels(notif):
    channels = []
    if str(notif.get("ntfy_url") or "").strip():
        channels.append("ntfy")
    if str(notif.get("telegram_bot_token") or "").strip() and str(
        notif.get("telegram_chat_id") or ""
    ).strip():
        channels.append("telegram")
    if str(notif.get("discord_webhook_url") or "").strip():
        channels.append("discord")
    if str(notif.get("smtp_host") or "").strip() and str(
        notif.get("smtp_to") or ""
    ).strip():
        channels.append("email")
    return channels


def _short_error(exc):
    text = "%s: %s" % (type(exc).__name__, exc)
    return text[:240]


def send_ntfy(notif, subject, message):
    if requests is None:
        return False, "Python-Paket 'requests' ist nicht verfügbar."
    url = str(notif.get("ntfy_url") or "").strip()
    headers = {"Title": _header_value(subject), "Priority": "default"}
    token = str(notif.get("ntfy_token") or "").strip()
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        resp = requests.post(
            url,
            data=message.encode("utf-8"),
            headers=headers,
            timeout=10,
        )
        if 200 <= resp.status_code < 300:
            return True, "HTTP %s" % resp.status_code
        return False, "HTTP %s" % resp.status_code
    except Exception as exc:
        return False, _short_error(exc)


def send_telegram(notif, subject, message):
    if requests is None:
        return False, "Python-Paket 'requests' ist nicht verfügbar."
    token = str(notif.get("telegram_bot_token") or "").strip()
    chat_id = str(notif.get("telegram_chat_id") or "").strip()
    url = "https://api.telegram.org/bot%s/sendMessage" % token
    text = (subject + "\n\n" + message)[:4096]
    try:
        resp = requests.post(
            url,
            json={
                "chat_id": chat_id,
                "text": text,
                "disable_web_page_preview": True,
            },
            timeout=10,
        )
        if resp.status_code == 200:
            try:
                payload = resp.json()
            except Exception:
                payload = {}
            if isinstance(payload, dict) and payload.get("ok") is False:
                return False, "Telegram-API meldet Fehler."
            return True, "HTTP 200"
        return False, "HTTP %s" % resp.status_code
    except Exception as exc:
        # Exception-Text kann die Bot-URL enthalten -> nur generische Meldung
        return False, "Telegram nicht erreichbar (%s)" % type(exc).__name__


def send_discord(notif, subject, message):
    if requests is None:
        return False, "Python-Paket 'requests' ist nicht verfügbar."
    url = str(notif.get("discord_webhook_url") or "").strip()
    content = (subject + "\n" + message)[:2000]
    try:
        resp = requests.post(url, json={"content": content}, timeout=10)
        if 200 <= resp.status_code < 300:
            return True, "HTTP %s" % resp.status_code
        return False, "HTTP %s" % resp.status_code
    except Exception as exc:
        return False, _short_error(exc)


def send_email(notif, subject, message):
    host = str(notif.get("smtp_host") or "").strip()
    port = int(notif.get("smtp_port") or 587)
    username = str(notif.get("smtp_username") or "").strip()
    password = str(notif.get("smtp_password") or "")
    sender = str(notif.get("smtp_from") or "").strip() or username
    recipients_raw = str(notif.get("smtp_to") or "")
    recipients = [
        part.strip()
        for part in recipients_raw.replace(";", ",").split(",")
        if part.strip()
    ]
    if not host or not recipients or not sender:
        return False, "SMTP-Host, Absender und Empfänger erforderlich."
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.set_content(message)
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=15)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
        try:
            if bool(notif.get("smtp_tls")) and port != 465:
                server.starttls()
            if username:
                server.login(username, password)
            server.send_message(msg, from_addr=sender, to_addrs=recipients)
        finally:
            try:
                server.quit()
            except Exception:
                pass
        return True, "versendet an %d Empfänger" % len(recipients)
    except Exception as exc:
        return False, _short_error(exc)


_SENDERS = {
    "ntfy": send_ntfy,
    "telegram": send_telegram,
    "discord": send_discord,
    "email": send_email,
}


def _header_value(value):
    # HTTP headers must be latin-1 safe and must not start/end with whitespace
    # or contain CR/LF (urllib3 rejects e.g. a leading space left behind after
    # stripping an emoji from an ASCII-only fallback).
    text = str(value).replace("\r", " ").replace("\n", " ")
    try:
        cleaned = text.encode("latin-1").decode("latin-1")
    except Exception:
        cleaned = text.encode("ascii", "ignore").decode("ascii")
    cleaned = cleaned.strip()
    return cleaned or "WhosAtMyFeeder"


def send_notifications(cfg, subject, message, channels=None):
    """Send subject/message to all configured channels.

    Returns a list of dicts: {"channel", "ok", "error"}.
    """
    notif = notifications_config(cfg)
    if channels is None:
        channels = configured_channels(notif)
    results = []
    for channel in channels:
        sender = _SENDERS.get(channel)
        if sender is None:
            results.append({"channel": channel, "ok": False, "error": "unbekannter Kanal"})
            continue
        try:
            ok, detail = sender(notif, subject, message)
        except Exception as exc:
            ok, detail = False, _short_error(exc)
        results.append(
            {
                "channel": channel,
                "ok": bool(ok),
                "error": "" if ok else str(detail or "fehlgeschlagen"),
                "detail": str(detail or ""),
            }
        )
    return results


def format_new_species(
    display, scientific, timestamp, camera="", score=0.0, english=""
):
    subject = "🐦 Neue Vogelart: %s" % display
    lines = [
        "WhosAtMyFeeder hat eine neue Vogelart erkannt:",
        "",
        "Art: %s" % display,
    ]
    if english and english != display:
        lines.append("Englisch: %s" % english)
    if scientific:
        lines.append("Wissenschaftlich: %s" % scientific)
    if timestamp:
        lines.append("Zeit: %s" % timestamp)
    if camera:
        lines.append("Kamera: %s" % camera)
    if score:
        lines.append("Score: %.2f" % float(score))
    lines.append("")
    lines.append("Tipp: In der Galerie siehst du das Vorschaubild des Vogels.")
    return subject, "\n".join(lines)


def format_digest(kind, start_date, end_date, total, species_counts):
    if kind == "weekly":
        subject = "🐦 Wochenzusammenfassung %s – %s" % (start_date, end_date)
    else:
        subject = "🐦 Tageszusammenfassung %s" % end_date
    lines = [
        "WhosAtMyFeeder – %s" % ("Wochenübersicht" if kind == "weekly" else "Tagesübersicht"),
        "Zeitraum: %s bis %s" % (start_date, end_date),
        "",
        "Erkennungen insgesamt: %d" % total,
        "Vogelarten: %d" % len(species_counts),
    ]
    if species_counts:
        lines.append("")
        lines.append("Arten (absteigend nach Anzahl):")
        for name, count in species_counts:
            lines.append("- %s: %d×" % (name, count))
    return subject, "\n".join(lines)
