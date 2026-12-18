# 🐦 WhosAtMyFeeder – Proxmox-Installer

Ein-Klick-Installer für [WhosAtMyFeeder](https://github.com/mmcc-xx/WhosAtMyFeeder) auf
Proxmox VE – im Stil der [Proxmox VE Community Scripts](https://community-scripts.org/).

**WhosAtMyFeeder** ist ein Sidecar für [Frigate](https://frigate.video/): Frigate erkennt
Vögel an der Futterstelle/Tränke und schickt Snapshots; WhosAtMyFeeder holt sich den
besten Snapshot jedes Frigate-Events über MQTT, klassifiziert die Vogelart mit einem
TFLite-Modell (Birdnet-ähnliches AIY-Modell), schreibt die Art als Frigate-Sublabel
zurück und speichert die Erkennungen in SQLite. Dazu gibt es eine Web-UI mit
Dashboard, Tages-/Stunden-/Arten-Auswertung, Snapshots und Video-Clips (direkt aus
Frigate).

**Erweiterungen des Installers (v1.2.0):** Einstellungen, Kamera-Auswahl und
Verbindungstest direkt in der Web-UI, Vogel-Galerie mit Vorschaubildern, Suche/Filter
und Art-Verlauf, lokales Snapshot-Archiv mit Rotation (Fallback, wenn Frigate Events
löscht), Statistik-Seite mit CSV-Export, Benachrichtigungen (ntfy, Telegram, Discord,
E-Mail; neue Art + Tages-/Wochenzusammenfassung), deutsche Vogelnamen,
Home-Assistant-MQTT-Discovery, Diagnose-Assistent (Systemschnellcheck, MQTT-Mitschnitt,
Frigate-Events) sowie Backup/Wartung (ZIP-Download, Config-Restore, VACUUM, Aufräumen).

## Voraussetzungen (für den Betrieb)

1. **Frigate** läuft und ist vom Container aus erreichbar (Default-Port `5000`).
2. Frigate trackt und snapshottet das Objekt `bird` (`objects.track: [bird]`,
   `snapshots.enabled: true`).
3. Frigate nutzt einen **MQTT-Broker**, den der Container erreichen kann.
4. Bei HAOS-Frigate: Port `5000` im Frigate-Add-on explizit exponieren
   (Configuration → Network → Web Interface `5000`).

**Nur die Vogelhaus-/Futterstellen-Kamera(n):** WhosAtMyFeeder ist ein Sidecar für
genau diesen einen Stream (z. B. per RTSP in Frigate eingebunden) – **nicht** für alle
Frigate-Kameras. In der Config steht unter `frigate.camera` nur die Liste der
Kameras, die ausgewertet werden; Events aller anderen Frigate-Kameras werden ignoriert
(`after_data['camera'] in config['frigate']['camera']` im Upstream-Code). Frigate
selbst kann weiterhin beliebig viele Kameras überwachen. Die Settings-UI holt die
Kameranamen direkt aus Frigate und zeigt sie als Auswahl an (siehe unten).

Der Installer fragt Frigate-URL, MQTT-Server, MQTT-Auth, Kameras, Objekt und Threshold
interaktiv ab. Ohne Angaben landen die Upstream-Beispielwerte in der Config (mit
deutlicher Warnung).

## Installation (Einzeiler, auf dem Proxmox-Host als root)

```bash
bash -c "$(wget --no-cache --no-cookies --header="Cache-Control: no-cache" -qLO - https://raw.githubusercontent.com/HatchetMan111/WhosAtMyFeederServer/main/install/whosatmyfeeder.sh)"
```

Das Script:

- erstellt einen **unprivilegierten LXC** (Default: 2 vCPU, 2048 MB RAM, 10 GB Disk,
  1024 MB Swap, Debian 13 bevorzugt, `nesting=1,keyctl=1`, `onboot=1`, Hostname
  `whosatmyfeeder`, nächste freie CT-ID ab 200; Storage-Auto-Wahl: Thin-Pool zuerst).
  Das Template wird **arch-bewusst** gewählt (amd64/arm64 passend zum Host) und der
  Container-Start aktiv verifiziert (`pct create --start` meldet Spawn-Fehler nicht
  über den Exit-Code).
- installiert **Docker CE** (offizielles `get.docker.com`) und baut **aus dem
  gepinnten Upstream-Commit** `787c6656` (letzter Master-Stand, 2023-07-23) das
  winzige offizielle `Dockerfile` (`python:3.8` + `tflite_support`-Wheels, amd64 und
  arm64). **Kein** `:latest` vom Docker Hub: das Image `mmcc73/whosatmyfeeder:latest`
  ist veraltet (2023-06-14) und nur amd64.
- ergänzt im Build-Context `libgl1` + `libglib2.0-0` im Dockerfile (OpenCV braucht
  `libGL.so.1`; Upstream installierte nur `ffmpeg libsm6 libxext6` – idempotenter Patch).
- schreibt `/opt/whosatmyfeeder/config/config.yml` (chmod 600) mit deinen
  Frigate-/MQTT-/Kamera-Werten, `mqtt_auth`/Zugangsdaten und Threshold.
- startet den Compose-Stack `whosatmyfeeder` (Port `7766`, Volumes `./config:/config`
  und `./data:/data`, `restart: unless-stopped`, Zeitzone vom Host) und richtet
  **systemd** ein (`whosatmyfeeder.service`, `Restart=always`, `ExecStartPre=build`,
  `Requires=docker.service`) → reboot-sicher.
- verifiziert: Service aktiv, Compose-Service läuft, Web-UI antwortet im CT (HTTP 2xx)
  und vom Proxmox-Host aus erreichbar, MQTT-Verbindung wird in den Logs geprüft
  (nicht-blockierende Warnung, falls der Broker noch nicht erreichbar ist).

Am Ende bekommst du die URLs:

- **Web-UI:** `http://<LXC-IP>:7766`
- **Einstellungen (gleiche Web-UI, integriert):** `http://<LXC-IP>:7766/settings` –
  Frigate-URL, MQTT-Server/Auth/Zugangsdaten, Kameras, Objekt und Threshold bequem im
  Browser bearbeiten, Verbindungen testen und mit automatischem Container-Neustart
  speichern (siehe unten).
- **🖼️ Vogel-Galerie:** `http://<LXC-IP>:7766/gallery` – Vorschau-Karten der
  erkannten Vogelarten mit Thumbnail (bevorzugt lokales Archiv, sonst live aus
  Frigate), Anzahl, zuletzt gesehen, Score; Klick aufs Bild öffnet Schnappschuss +
  Video-Clip.
- **📊 Statistik:** `http://<LXC-IP>:7766/stats` – Top-Arten, Aktivität nach
  Tageszeit, 14-Tage-Verlauf und CSV-Export (`/stats/export.csv`).
- **🩺 Diagnose:** `http://<LXC-IP>:7766/diagnose` – Systemschnellcheck,
  MQTT-Live-Mitschnitt, letzte Frigate-Events, Worker-Status, Warnungen.
- **💾 Backup & Wartung:** `http://<LXC-IP>:7766/backup` – ZIP-Backup,
  Config-Wiederherstellung, VACUUM, alte Erkennungen/Archiv aufräumen.
- **Config:** `/opt/whosatmyfeeder/config/config.yml` (im Container)
- **Daten:** `/opt/whosatmyfeeder/data/speciesid.db` (SQLite, im Container); dazu
  `data/extras.db` (Archiv-Index, Benachrichtigungs-/Erstmeldungs-Status) und
  `data/archive/` (lokale Snapshots)

### Optionen (hinter dem schließenden Anführungszeichen anhängen)

```bash
... " --id 210 --cores 2 --memory 2048 --rootfs 10
... " --ip 192.168.1.50/24 --gateway 192.168.1.1                    # statische IP
... " --frigate-url http://192.168.1.75:5000 --mqtt-server 192.168.1.75
... " --mqtt-user bird --mqtt-password geheim --cameras birdcam,garden --threshold 0.7
... " --mqtt-no-auth                                                # MQTT ohne Auth
... " --port 8776 --tz Europe/Berlin                                # Host-Port / Zeitzone
... " --version 0123456789abcdef...                                  # Upstream-Commit/Ref
... " --sshkey /root/.ssh/id_ed25519.pub
... " --yes                                                          # keine Prompts/Defaults
... " --force                                                        # bestehenden CT neu aufsetzen
```

| Option | Bedeutung | Default |
|---|---|---|
| `--id ID` | Container-ID | nächste freie ab 200 |
| `--hostname NAME` | Container-Hostname | `whosatmyfeeder` |
| `--storage NAME` | Storage für rootfs | automatisch (Thin-Pool zuerst) |
| `--rootfs GB` | Disk-Größe | `10` |
| `--cores N` | vCPUs | `2` |
| `--memory MB` | RAM | `2048` |
| `--swap MB` | Swap | `1024` |
| `--bridge BR` | Netzwerk-Bridge | `vmbr0` |
| `--ip CIDR` / `--gateway GW` | statische IP statt DHCP | `dhcp` |
| `--password PW` | Root-Passwort des CT | automatisch generiert |
| `--sshkey PFAD/URL` | Public-Key für SSH-Login als root | – |
| `--port PORT` | Web-UI-Port auf dem Host | `7766` |
| `--tz ZONE` | Zeitzone (App-Container) | Host-Zeitzone, sonst `Europe/Berlin` |
| `--frigate-url URL` | Frigate-URL | `http://192.168.1.75:5000` (Beispiel!) |
| `--mqtt-server HOST` | MQTT-Broker, den Frigate nutzt | `192.168.1.75` (Beispiel!) |
| `--mqtt-user` / `--mqtt-password` | MQTT-Zugangsdaten (Auth an) | `username` / `password` |
| `--mqtt-no-auth` | MQTT ohne Benutzer/Passwort | Auth aus |
| `--cameras LISTE` | Frigate-Kameranamen, kommagetrennt | `birdcam` |
| `--object OBJ` | Frigate-Objekt | `bird` |
| `--threshold N` | Klassifikations-Schwelle 0–1 | `0.7` |
| `--version REF` | Upstream-Commit/Branch/Tag | gepinnter Commit `787c6656…` |
| `--privileged` | Privileged Container (**nicht empfohlen**) | unprivileged |
| `--force` | bestehenden CT löschen und neu anlegen | – |
| `--yes` / `-y`, `--non-interactive` | Prompts/Rückfragen überspringen | interaktiv bei TTY |
| `--update` / `--uninstall` / `--status` / `--debug` | Modi | Install |

## Einstellungen direkt in der Web-UI (`/settings`)

Der Installer erweitert die bestehende Flask-Web-UI um einen
**⚙️ Einstellungen**-Link in der Navigation (kein zweiter Dienst/Port nötig):

- **Kameras auswählen (nur die Vogelhaus-Kamera!):** Die Settings-UI fragt Frigate
  (`/api/config`, Fallback `/api/stats`) nach den vorhandenen Kameranamen und zeigt
  **Checkboxen** – nur angehakte Kameras landen in `frigate.camera`, alle anderen
  Frigate-Kameras bleiben unberührt. Über **📷 Kameras laden** lässt sich die Liste
  mit der eingegebenen Frigate-URL neu abrufen; ist Frigate nicht erreichbar, gibt
  es ein manuelles Komma-Feld als Fallback
- **Frigate-URL**, **Objekt** und **Threshold**
- **MQTT-Broker-Host**, **Authentifizierung** (Checkbox), **Benutzername** und
  **Passwort** (das gespeicherte Passwort wird nie angezeigt; leer lassen behält es bei)
- **🔌 Verbindungen testen:** prüft Frigate (`/api/version`, 3 s Timeout) und den
  MQTT-Broker (TCP Port 1883) direkt aus dem Container und zeigt grüne/rote Hinweise
- **🗄️ Vogel-Archiv:** lokale Speicherung der besten Snapshots ein/aus + Größenlimit
  in MB (älteste Bilder werden automatisch gelöscht)
- **🔔 Benachrichtigungen:** neue-Art-Meldung aktivieren, Tages-/Wochenzusammenfassung
  (Uhrzeit + Wochentag) und Kanäle **ntfy** (URL + optionaler Token), **Telegram**
  (Bot-Token + Chat-ID), **Discord** (Webhook-URL) und **E-Mail** (SMTP-Host/Port/
  Benutzer/Passwort/From/To/STARTTLS); **📨 Testnachricht senden** prüft die
  eingegebenen Werte ohne zu speichern
- **🇩🇪 Deutsche Vogelnamen** (an/aus) und **Home-Assistant-MQTT-Discovery**
  (an/aus + Discovery-Prefix, Standard `homeassistant`)
- **💾 Speichern & Neu starten:** schreibt `/opt/whosatmyfeeder/config/config.yml`
  atomar (chmod 600, Format wie der Installer – `--update`-Merge bleibt kompatibel)
  und startet den App-Container automatisch neu (Docker `restart: unless-stopped`,
  ca. 5–15 s); die Seite lädt sich danach selbst neu
- Ungültige Eingaben (URL-Schema, Kameranamen, Threshold 0–1, Archivgröße, Uhrzeit,
  E-Mail-Adressen, Telegram-Paar, fehlender Benutzername bei Auth) werden mit klaren
  Fehlermeldungen abgefangen, ohne die Config zu ändern
- Passwörter, Tokens und Webhook-URLs werden **nie** in die Seite geschrieben
  („gespeichert“-Badge; leer lassen behält den Wert)
- Intern bleibt der Container-Port `7766`; `main_topic`, `model` und Web-Port werden
  beim Speichern aus der bestehenden Config übernommen

Die UI-Erweiterung liegt als `ui/settings_routes.py`, `ui/wamf_*.py`,
`ui/birdnames_de.json` und `ui/templates/{settings,gallery,stats}.html` im Repo und
wird beim Install/Update in den Build-Kontext (`src/`) gelegt (Blueprints + Nav-Links
in `webui.py`/`base.html`, Worker-Hook in `speciesid.py`, Namens-Hook in `queries.py`,
`Dockerfile`-`COPY` – alles idempotent gepatcht). Bestehende Configs ohne die neuen
Bereiche werden beim `--update` automatisch ergänzt (bestehende Werte bleiben erhalten).
Für sehr alte Browser ohne JS zeigt die Seite nach dem Speichern einen Hinweis mit
manueller Neu-Lade-Empfehlung.

### 🖼️ Vogel-Galerie (`/gallery`) – Vorschau-Bilder der erkannten Vögel

Die Upstream-UI zeigt Thumbnails bereits in den Tabellen „Recent Detections“,
„By Hour“ und „By Species“ (live von Frigate proxyiert, nicht lokal gespeichert).
Zusätzlich gibt es jetzt eine visuelle **Vogel-Galerie** in der Navigation
(🖼️ Galerie):

- eine Karte pro erkannter Vogelart mit **Vorschaubild** (bevorzugt der beste lokale
  Archiv-Snapshot; sonst bester Snapshot des neuesten Frigate-Events), Trivialname +
  optional englischer Untertitel + wissenschaftlicher Name, „N× erkannt“, zuletzt
  gesehen, Kamera, Score
- **Klick aufs Bild** öffnet den Schnappschuss und den Video-Clip direkt aus Frigate
  (gleiche Modal-Logik wie im Dashboard); „Verlauf“ öffnet die Art-Zeitleiste,
  „Details“ die Arten-/Datumsliste; bei lokal archivierten Karten zeigt ein grünes
  „Archiv“-Badge den Fallback
- **Suche & Filter:** Suchfeld (deutsch/englisch/wissenschaftlich, z. B. „Amsel“,
  „Blackbird“, „Turdus“), Kamera-Auswahl und Zeitraum (7/30/90 Tage/Gesamt);
  „Zurücksetzen“ leert die Filter; leere Filter-Ergebnisse werden klar angezeigt
- **🕘 Art-Verlauf** (`/gallery/species?scientific=…`): alle Erkennungen einer Art
  (neueste 200) mit Vorschaubild (Archiv bevorzugt), Zeit, Kamera, Score, Event-ID,
  „Archiv“-Badge sowie Links zu Schnappschuss/Clip (Klick aufs Bild öffnet das Modal)
- **Leerer Zustand** erklärt verständlich: *„Noch keine erkannten Vögel“* – Bilder
  erscheinen automatisch, sobald Frigate ein `bird`-Event auf der ausgewählten
  Vogelhaus-Kamera über MQTT meldet; Link zu ⚙️ Einstellungen
- Ist ein Snapshot lokal archiviert, liefert `/archive/<event>/snapshot.jpg` das Bild
  direkt aus dem Container – auch wenn Frigate das Event längst gelöscht hat. Ohne
  Archiv werden Bilder live über `/frigate/<event>/thumbnail.jpg` proxyiert; ist
  Frigate nicht erreichbar, wird der 1×1-Platzhalter ausgeblendet (Karte bleibt mit
  Namen/Zähler sichtbar)

### 🗄️ Lokales Vogel-Archiv (Fallback + Rotation)

- aktiv per Default (`archive.enabled: true`, `archive.max_mb: 200`; in `/settings`
  einstellbar)
- ein Hintergrund-Worker (`wamf_worker.py`, gestartet aus `speciesid.py`) holt für
  jede neue Erkennung den Snapshot (`/api/events/<event>/snapshot.jpg?crop=1`) und
  speichert ihn unter `/data/archive/<event>.jpg`; wird der Score eines Events höher,
  wird das Bild aktualisiert („bester Snapshot“)
- Metadaten/Index liegen in `/data/extras.db` (`snapshots`, `archive_attempts` …);
  ist ein Event bei Frigate schon gelöscht (HTTP 404/410), wird es nicht endlos neu
  versucht, bei transienten Fehlern bis zu 5 Versuche
- Überschreitet das Archiv `max_mb`, werden die **ältesten** Bilder automatisch
  gelöscht (Quota/Rotation); verwaiste Dateien werden aufgeräumt

### 🔔 Benachrichtigungen (neue Art + Zusammenfassung)

- **Neue Vogelart:** Sobald eine Art zum ersten Mal erkannt wird, wird eine
  Nachricht mit deutschem/englischem Namen, wissenschaftlichem Namen, Zeit, Kamera
  und Score an alle konfigurierten Kanäle gesendet. Der erste Worker-Lauf nach
  Installation/Update baselined den Altbestand, damit keine Massenmeldungen für alte
  Erkennungen entstehen; jede Art wird nur einmal gemeldet (Status in `extras.db`).
- **Tages-/Wochenzusammenfassung:** zur konfigurierten Uhrzeit (Default 20:00) bzw.
  am gewählten Wochentag mit Erkennungen insgesamt und Arten-Ranking; Versand genau
  einmal pro Tag/Woche, keine leere Nachricht bei 0 Erkennungen.
- **Tests:** Der Button **📨 Testnachricht senden** schickt eine Testnachricht über
  die eingegebenen (nicht gespeicherten) Kanäle und zeigt pro Kanal Erfolg/Fehler.
- E-Mails gehen per SMTP (Port 587 STARTTLS oder 465 SSL) mit optionalem Login.

### 📊 Statistik & CSV-Export (`/stats`)

- Zeitraum-Auswahl **7 Tage / 30 Tage / 90 Tage / Gesamt**
- Kennzahlen: Erkennungen/Arten gesamt und im Zeitraum
- **Top-Arten** mit Balken, Anzahl, zuletzt gesehen (deutscher Name + englischer
  Untertitel + wissenschaftlicher Name)
- **Aktivität nach Tageszeit** (0–23 Uhr) und **Verlauf der letzten 14 Tage**
- **⬇ CSV-Export** (`/stats/export.csv`, UTF-8 mit BOM, Semikolon-getrennt für
  deutsches Excel): Erkennungszeit, Vogelart, wissenschaftlicher Name, Score, Kamera,
  Frigate-Event

### 🇩🇪 Deutsche Vogelnamen & Home Assistant

- **Deutsche Namen:** `ui/birdnames_de.json` enthält ~198 verbreitete Arten
  (Amsel, Kohlmeise, Blaumeise, Haussperling, Rotkehlchen, Buntspecht …); bekannte
  Arten erscheinen auf Deutsch, sonst greift der englische Name aus `birdnames.db`.
  Umschaltbar in `/settings` (`ui.german_names`); wirkt in Galerie, Statistik,
  Dashboard/Upstream-Tabellen (über `queries.py`-Hook) und Frigate-Sublabeln.
- **Home-Assistant-MQTT-Discovery:** standardmäßig aktiv
  (`homeassistant.enabled: true`, Prefix `homeassistant`). Der Worker veröffentlicht
  Discovery + Zustände für 5 Sensoren: **Letzte Vogelart** (inkl. Attribute
  wissenschaftlicher Name, Score, Kamera, Event), **Letzte Erkennung**, **Erkennungen
  heute**, **Arten heute**, **Erkennungen gesamt**; Availability-Topic
  `wamf/availability`. Sensoren erscheinen in Home Assistant automatisch (gerät
  „WhosAtMyFeeder“). Prefix/aus in `/settings`.

### 🩺 Diagnose & Einrichtung (`/diagnose`)

- **Konfigurationsübersicht ohne Secrets** (Frigate-URL, MQTT-Broker/Auth/User,
  Kameras, Objekt/Threshold, Port, Archiv, deutsche Namen, HA, Kanäle, Digest,
  Neue-Art-Meldung) + automatische Warnungen (Upstream-Platzhalter `192.168.1.75`,
  Objekt ≠ `bird`-Hinweis, Digest ohne Kanal, fehlende Namensliste, fehlende DB/Config)
- **✅ Systemschnellcheck:** Frigate `/api/version` (mit Version) und `/api/config`
  (Kameranamen gegen `frigate.camera` abgleichen), MQTT-TCP 1883, Archiv-Status,
  Datenbank lesbar (Erkennungen/Arten)
- **📡 MQTT-Live-Mitschnitt (5 s):** verbindet sich mit dem konfigurierten Broker
  (inkl. Auth), lauscht auf `<main_topic>/events` und listet empfangene Events mit
  Zeit, Typ, Kamera, Objekt, Event-ID, Score; markiert **„wird verarbeitet“** oder
  **„ignoriert“** inkl. Grund (Kamera nicht in `frigate.camera`, Objekt ist nicht
  `bird`, ungültiges JSON). Ohne Events erscheint eine geführte Fehler-Checkliste
- **🎬 Letzte Frigate-Events:** holt `/api/events?limit=5` direkt von Frigate, zeigt
  Vorschaubilder (Klick = Snapshot/Clip-Modal), Kamera, Objekt, Score und ob das Event
  zur Konfiguration passt
- **Worker-/Systemstatus:** letzter Worker-Lauf (JSON aus `extras.db`), letzte
  Benachrichtigungen inkl. Fehlermeldungen, DB-/Archivgrößen, freier Speicher,
  Python-/Erweiterungs-Version, Container-Zeit

### 💾 Backup & Wartung (`/backup`)

- **⬇ Backup-ZIP:** `config.yml` (enthält Zugangsdaten/Tokens – Hinweis in der UI),
  konsistente SQLite-Snapshots von `speciesid.db` und `extras.db` (über die
  SQLite-Backup-API, auch bei laufender App), optional `archive/*.jpg` (Checkbox,
  max. 5000 Dateien), `manifest.json` (Version, Zeitpunkt, Dateiliste, Zähler) und
  `README.txt` mit Wiederherstellungs-Anleitung; Download über temporäre Datei mit
  automatischer Bereinigung
- **⬆ Config wiederherstellen:** Upload einer Backup-ZIP oder einzelnen `config.yml`;
  Validierung (gültiges YAML mit `frigate`/`classification`/`webui`), atomares
  Schreiben (chmod 600), automatischer Container-Neustart. DBs/Archiv werden dabei
  nicht überschrieben (manuelle Anleitung im Backup/README)
- **🧹 Wartung:** `VACUUM` für beide Datenbanken (Größe vorher/nachher), **alte
  Erkennungen löschen** (Tage 1–3650) inkl. zugehöriger Archivbilder/Dateien und
  Aufräumen von `notify_log`/`processed_events` älter als der Stichtag sowie
  **Archiv komplett leeren** – alle Löschaktionen benötigen eine Bestätigungs-Checkbox
  (plus Browser-Rückfrage)

## Config nachträglich ändern

Interaktiv (im Container):

```bash
pct enter <CTID>      # im Container: vi /opt/whosatmyfeeder/config/config.yml
pct exec <CTID> -- docker compose --project-directory /opt/whosatmyfeeder restart
```

Oder per Installer-Flags (bestehende Config wird gemerged – nur die genannten Werte
ändern sich):

```bash
... " --update --frigate-url http://192.168.1.75:5000 --mqtt-server 192.168.1.75 --cameras birdcam
... " --update --mqtt-user bird --mqtt-password geheim        # Auth aktivieren
... " --update --mqtt-no-auth                                  # Auth deaktivieren
... " --update --threshold 0.8
```

Wichtig: `--update` ohne Config-Flags lässt bestehende Werte in `config.yml` und
`/data` (SQLite-DB, Archiv) unangetastet; fehlende neue Bereiche (`ui`, `archive`,
`homeassistant`, `notifications`) werden idempotent ergänzt. `--update` mit
Config-Flags erhält die Zusatz-Bereiche ebenfalls.

## Update

```bash
bash -c "$(wget --no-cache --no-cookies --header="Cache-Control: no-cache" -qLO - https://raw.githubusercontent.com/HatchetMan111/WhosAtMyFeederServer/main/install/whosatmyfeeder.sh)" --update
```

- holt den im Installer gepinnten Upstream-Stand (oder `--version REF`), baut das Image
  neu (Layer-Cache macht unveränderte Stände schnell), startet den Stack neu
- **Config + SQLite-DB bleiben erhalten**
- beliebiger Stand: `... " --update --version <sha|branch|tag>`

## Status / Deinstallation / Debug

```bash
... " --status      # Container, Service, Stack, Config-Übersicht, Image-Tag, MQTT, Web-UI
... " --uninstall   # Container stoppen + löschen (ALLE Daten weg!); --yes überspringt Rückfrage
... " --debug       # voller bash -x-Trace
```

Bei Fehlern gibt das Script die **komplette Fehlerkette** aus (Zeile, Befehl,
Exit-Code, Log-Auszug, Container-Logs, `docker compose ps/logs`) und bleibt zur
Inspektion stehen (`pct enter <CT-ID>`).

## Ressourcen

| Lastprofil | vCPU | RAM | Disk |
|---|---|---|---|
| leicht (wenige Events/Tag) | 1 | 1024 MB | 8 GB |
| **Default** (Docker + Python/OpenCV/TFLite + Flask-UI) | 2 | 2048 MB | 10 GB |
| build-/datenintensiv (viele Kameras, große DB) | 2 | 3072 MB | 16 GB+ |

Der Build lädt `python:3.8` (~1 GB Basis) + pip-Wheels (~250 MB) – 10 GB Disk und
2048 MB RAM (plus 1 GB Swap) sind für den Erst-Build komfortabel. Kein GPU/Coral
nötig (TFLite läuft auf der CPU; `num_threads=4` im Upstream-Code).

## Architektur im LXC

```
┌─ LXC „whosatmyfeeder“ (unprivileged, Docker-in-LXC) ─────────────┐
│  systemd: whosatmyfeeder.service (Restart=always)                │
│    ExecStartPre: docker compose build                            │
│    ExecStart:    docker compose up --remove-orphans              │
│                                                                  │
│  docker compose (name: whosatmyfeeder):                          │
│    whosatmyfeeder (build ./src, image whosatmyfeeder:<sha>)      │
│      python speciesid.py (Flask-Web-UI + MQTT-Client)            │
│        └─ wamf_worker.py (Archiv, Benachrichtigungen, HA-Thread)  │
│      0.0.0.0:7766 → Host 0.0.0.0:<UI_PORT>                       │
│      ./config → /config/config.yml                               │
│      ./data   → /data (speciesid.db, extras.db, archive/)         │
│                                                                  │
│  /opt/whosatmyfeeder/src        Upstream-Repo @ gepinntem Commit │
│  /opt/whosatmyfeeder/config.yml  600 – Frigate/MQTT/Kameras/Extras│
│  /opt/whosatmyfeeder/data/       DB + Archiv (persistent)        │
└──────────────────────────────────────────────────────────────────┘
```

Ablauf: Frigate erkennt `bird` → MQTT-Event auf `<main_topic>/events` → WhosAtMyFeeder
lädt den Snapshot (`/api/events/<id>/snapshot.jpg?crop=1`) → TFLite klassifiziert →
bei Score > Threshold: Art in SQLite + Frigate-Sublabel (`common_name`, max. 20 Zeichen).
Die Web-UI holt Snapshots/Clips/Thumbnails live aus Frigate (oder aus dem lokalen
Archiv); der Hintergrund-Worker archiviert Snapshots, verschickt Neue-Art-/Digest-
Benachrichtigungen und veröffentlicht Home-Assistant-Discovery über MQTT.

## Bekannte Stolpersteine

- **Frigate-URL & MQTT müssen stimmen:** Ohne erreichbaren Broker bleibt die Web-UI
  erreichbar (HTTP 200), aber es kommen keine Erkennungen an. Der Installer warnt
  („MQTT-Verbindung (noch) nicht bestätigt“) und `--status` zeigt den MQTT-Status.
- **Frigate-Konfiguration:** `objects.track: [bird]`, `snapshots.enabled: true`,
  Kamera-Snapshots aktiv, MQTT bei Frigate aktiv. Ohne das gibt es keine Events.
- **HAOS-Frigate:** Port `5000` im Add-on unter Configuration → Network → Web Interface
  `5000` freigeben, sonst ist die API nicht im LAN erreichbar.
- **Docker Hub `mmcc73/whosatmyfeeder:latest`:** veraltet (2023-06, amd64-only) –
  deshalb wird lokal aus dem gepinnten Commit gebaut. Der letzte Upstream-Commit
  (`787c6656`) setzte den UI-Port auf `7766` (passend zur Compose-Datei).
- **`tflite_support==0.4.3`:** PyPI-Wheels existieren nur für Python 3.7–3.9 → deshalb
  `python:3.8` wie im offiziellen Dockerfile. Ein Upgrade auf ein neueres Python
  erfordert ein neueres `tflite-support`/`tflite-runtime` (dann Upstream-Code anpassen).
- **`paho-mqtt==1.6.1`:** nur noch als Quell-Paket (pure Python) auf PyPI – pip baut es
  beim Image-Build selbst; kein Problem, braucht nur Netz zu PyPI.
- **OpenCV/libGL:** Upstream-Dockerfile installierte `libgl1` nicht; der Installer
  patcht `libgl1` + `libglib2.0-0` idempotent in die apt-Zeile des Dockerfiles.
- **Leere DB / erster Start:** Die Web-UI antwortet auch ohne Frigate-Verbindung mit
  `200` (leere Tabellen). TFLite lädt das Modell beim Start – der erste Health-Check
  kann einige Sekunden dauern.
- **arm64/x86:** Template wird arch-bewusst gewählt (amd64/arm64); das Image baut auf
  beiden Archs (`python:3.8` + cp38-Wheels für x86_64/aarch64). Auf arm64-Hosts läuft
  der Build rein mit Wheels (kein gcc nötig).
- **DNS im CT:** DHCP-DNS war auf Test-Hosts flaky; der Installer pollt 3× `getent`,
  setzt sonst Fallback-Nameserver + dhclient-Hook (verhindert DHCP-Überschreiben).
- **Firewall/LAN:** Port nur im LAN nutzen, keine pauschale Internet-Freigabe. Der CT
  wird mit `--firewall 0` auf `vmbr0` erstellt; PVE-Firewall-Regeln bei Bedarf ergänzen.
- **DHCP:** Der CT nutzt standardmäßig DHCP – Reservierung im Router empfohlen, damit
  die URL stabil bleibt (statische IP geht per `--ip/--gateway`).
- **Daten/Backup:** SQLite-DB + Config liegen unter `/opt/whosatmyfeeder` im CT. Ein
  `--update`/Reinstall über `--update` erhält sie; `pct destroy`/`--uninstall` löscht
  alles. Backup per `vzdump`/`pct backup` oder regelmäßigem Snapshot.
- **Root-Passwort:** Wird beim Install einmal angezeigt – danach ändern.
- **App läuft als root im unprivilegierten CT:** Das offizielle Image bringt keinen
  `USER` mit; der LXC selbst ist unprivileged (Default). Unnötige Host-Rechte hat der
  Container nicht.

## Sicherheitshinweis

Vor Installation eine Sicherung/Snapshot der bestehenden CTs/VMs bzw. der
PVE-Konfiguration anlegen (`vzdump` / Snapshot). Das Script legt ausschließlich den
neuen Container `whosatmyfeeder` an und löscht nichts anderes (außer mit `--force` /
`--uninstall`). MQTT-Zugangsdaten stehen in `config.yml` (chmod 600, im CT).

## Tests

- `bash -n install/whosatmyfeeder.sh`, `shellcheck -S warning install/whosatmyfeeder.sh` – sauber
- `bash harness/run.sh` – **384/384 Assertions grün** (Mock-Harness: pct/pveam/pvesm/qm/
  curl/apt/git/docker/systemctl/ip/hostname/getent; prüft Install-E2E, Bootstrap,
  Config-Flags, Update-Merge, Port/TZ/IP/Version, Arch-Filter, Settings-/Galerie-/
  Statistik-/Diagnose-/Backup-UI-Patches, Worker-/Namen-Hooks, Config-Migration,
  Idempotenz, Fehlerketten, Status, Uninstall)
- `python3 ui/test_settings_routes.py` – **29/29 Tests grün** (Flask-Testclient:
  Formular/Passwort-Hiding, Validierung, Verbindungstest, atomisches Speichern,
  YAML-Escaping, Passwort-Erhalt, Auth-Toggle, Layout-Kompatibilität, Frigate-
  Kamera-Abruf `/api/config` + `/api/stats`-Fallback, Checkbox-Mehrfachauswahl,
  „Kameras laden“-Button, manueller Fallback bei nicht erreichbarem Frigate,
  Galerie-Karten/Vorschaubilder/Leerer-Zustand/DB-Fehler, lokales Archiv-Fallback,
  deutsche Namen, neue Settings-Felder/Validierung/Secret-Hiding, Testnachricht,
  Statistik-Seite + CSV-Export, Galerie-Suche/Filter/Art-Verlauf, Diagnose-Seite +
  Aktionen, Backup-ZIP/Config-Restore/VACUUM/Purge/Archiv leeren)
- `python3 ui/test_features.py` – **22/22 Tests grün** (Archiv-Speichern/Update/404/
  Retry/Quota-Rotation/Deaktivierung, Neue-Art-Meldung mit Baseline + Einmaligkeit,
  Tages-/Wochen-Digest ohne Doppelversand, ntfy/Telegram/Discord/E-Mail-Versand,
  Formatter, HA-Discovery-Payloads + Publish-nur-bei-Änderung, deutsche Namen,
  Diagnose-Warnungen/Systeminfo, Systemschnellcheck, MQTT-Sniff-Klassifikation,
  Frigate-Events, Worker-Status)
- **Live-Lauf auf ProxSmartHome (PVE 9.1.1, 2026-12-17):** One-Liner installiert
  CT 203 (`10.120.1.184:7766`) erfolgreich, Web-UI HTTP 200 (im CT + vom Host),
  SQLite-DB + Config (600) angelegt; `--status`, `--update` (Config-/DB-Erhalt) und
  `--update --threshold 0.8` (Config-Merge) grün; `pct reboot 203` → Service nach 8 s
  wieder aktiv, UI 200, `onboot: 1`. Der Build (Docker-Image aus `python:3.8` +
  Wheels) dauert auf dem Host ca. 17 min (erster Export/Unpack via containerd-
  Snapshotter), danach sind 10 GB Disk ausreichend (≈4 GB frei). MQTT-Warnung im
  Test war erwartet (kein Broker unter der Test-IP). **Settings-UI live getestet:**
  `/settings` HTTP 200 + Nav-Link im Dashboard; Validierungsfehler und
  Verbindungstest (Frigate/MQTT nicht erreichbar) zeigen korrekte Meldungen ohne
  Config-Änderung; „Speichern & Neu starten“ schreibt `config.yml` atomar (600),
  erhält das Passwort, startet den Container neu (`RestartCount` 0→1, systemd aktiv,
  UI wieder 200) und zeigt das `saved=1`-Banner; `/settings` nach Reboot wieder 200.
  **Kamera-Auswahl live getestet** (Mock-Frigate mit `vogelhaus`, `garten`, `einfahrt`):
  „Kameras laden“ zeigt Checkboxen (konfigurierte Kamera vorausgewählt, neue ergänzt),
  Auswahl nur `vogelhaus` + Speichern → `config.yml` enthält ausschließlich
  `- 'vogelhaus'` (andere Frigate-Kameras bleiben unberührt), Auto-Restart grün;
  „Verbindungen testen“ meldet Frigate HTTP 200 / MQTT nicht erreichbar korrekt;
  ohne erreichbares Frigate erscheint das manuelle Komma-Eingabefeld mit Hinweis.
  **Vogel-Galerie live getestet** (`--update` mit Commit `d0db2d6`): `/gallery` HTTP 200
  mit Empty-State „Noch keine erkannten Vögel“ und Nav-Link 🖼️ Galerie im Dashboard;
  mit temporärem Mock-Frigate + zwei Test-Detections (Amsel, Kohlmeise) zeigt die
  Galerie 2 Karten mit „Eurasian Blackbird“/„Great Tit“, „2× erkannt“,
  `/frigate/test-event-N/thumbnail.jpg`, Details-Link und Klick-Modal; der
  Thumbnail-Proxy liefert `HTTP 200 image/png` (95 Bytes) aus dem Mock-Frigate;
  Test-Detections + Mock entfernt → DB wieder 0 Erkennungen, Empty-State wieder da.
  **Top-3-Features live getestet (v1.1.0, 2026-12-18):** `--update` migriert die
  bestehende Config (`ui`, `archive`, `homeassistant`, `notifications` ergänzt, alte
  Werte inkl. Frigate-URL/MQTT erhalten); `/stats` + `/stats/export.csv` HTTP 200,
  Nav-Links Einstellungen/Galerie/Statistik vorhanden, Worker startet im Container.
  Mit temporären Mock-Diensten auf dem PVE-Host (Frigate :5000, MQTT :1883, ntfy :5051):
  `/settings`-Save (Mock-URLs, daily Digest 00:00) schreibt die neue Config atomar
  und startet den Container neu; Worker archiviert 2 Snapshots (`/data/archive/
  test-event-*.jpg`), veröffentlicht HA-Discovery (5 Sensoren + Availability,
  Zustände) an den Mock-Broker und sendet 2 Neue-Art-Meldungen (Amsel, Kohlmeise)
  plus Tageszusammenfassung (2 Arten) per ntfy; dritte Art (Blaumeise) → dritte
  Neue-Art-Meldung, Digest bleibt bei genau 1; Galerie zeigt 3 Karten mit deutschen
  Namen, „Archiv“-Badge und `/archive/.../snapshot.jpg` (HTTP 200 `image/jpeg`),
  auch nach Stoppen des Mock-Frigate (Fallback); Dashboard zeigt deutsche Namen,
  CSV enthält die 3 Testzeilen, Settings zeigt „gespeichert“ und versteckt die
  ntfy-URL. Danach Config/DB/Extras wiederhergestellt: 0 Erkennungen, 0 Archiv-
  Dateien, 0 `first_seen`/`notify_log`/`snapshots`, Galerie/Statistik wieder
  Empty-State. Live gefundene und gefixte Bugs: ntfy-`Title`-Header mit führendem
  Leerzeichen nach Emoji-Strip (`InvalidHeader`, `e193ac1`) und Digest-State bei
  leerem Tag fälschlich als erledigt markiert (`859ff06`, jetzt wird bei späteren
  Erkennungen am selben Tag nachgesendet).
  **v1.2.0 live getestet (2026-12-18, CT 203, Commit `b1c9da4`):** `--update` lädt
  die neuen Module/Templates und patcht Web-UI, `base.html`-Navigation und Dockerfile;
  `/diagnose`, `/backup`, `/gallery` und `/stats` sind HTTP 200, die Nav-Links
  Diagnose/Backup vorhanden, die bestehende Config/DB bleibt erhalten. Zunächst wird
  das Original-Backup über `/backup/download?archive=1` geladen (ZIP mit `config.yml`,
  `speciesid.db`, `extras.db`, `README.txt`, `manifest.json`). Mit temporärem Mock-
  Frigate (:5000) und Mock-MQTT-Broker (:1883) auf dem PVE-Host wird die Config per
  `/settings` auf die Mocks umgestellt (Auto-Restart). Fünf Test-Detections (Amsel mit
  zwei Zeitpunkten inkl. 10 Tage alt, Kohlmeise auf `garten`, Blaumeise, Elster
  45 Tage alt) werden eingefügt; der Worker archiviert die Snapshots und schreibt
  `worker_status` in `meta`. **Diagnose:** `/diagnose` zeigt Config ohne Secrets und
  Worker-Status; „Systemschnellcheck“ meldet Frigate `0.14.1-mock` erreichbar,
  2 Frigate-Kameras inkl. konfigurierter `b1p_hof`, MQTT-Broker TCP erreichbar,
  lokales Archiv aktiv und DB lesbar; „Letzte Frigate-Events“ markiert `mock-frig-1`
  als „passt“ und `mock-frig-2` (Kamera `garten`) bzw. `mock-frig-3` (Objekt `cat`)
  als „passt nicht“; der MQTT-Mitschnitt empfängt 3 Events auf `frigate/events`,
  davon 1 passend (`sniff-ok-1`), und klassifiziert die beiden anderen korrekt als
  ignoriert (Kamera nicht in `frigate.camera`; Objekt `person` ist nicht `bird`).
  **Galerie:** 4 Artenkarten mit deutschen Namen + Archiv-Badge; `?q=Amsel` zeigt nur
  Amsel, `?q=Turdus` findet über den wissenschaftlichen Namen, `?camera=garten` nur
  die Kohlmeise, `?days=7` blendet die alte Elster aus, unbekannter Suchbegriff zeigt
  den gefilterten Empty-State; `/gallery/species?scientific=Turdus%20merula` zeigt
  den Verlauf mit 2 Events, ohne Parameter 404, `/archive/test-event-ams/snapshot.jpg`
  liefert HTTP 200 `image/jpeg`, unbekanntes Event 404. **Backup/Wartung:**
  `/backup/download?archive=1` liefert ZIP mit 5 Archivbildern, SQLite-Backups,
  Config, README und manifest (5 Erkennungen, 4 Arten, 5 Snapshots), `archive=0`
  enthält keine Archivdateien; VACUUM meldet beide DBs komprimiert; Purge ohne
  Bestätigung wird abgelehnt, mit Bestätigung (30 Tage) werden 1 Erkennung + 1
  Archivbild (Elster) gelöscht; „Archiv leeren“ ohne Bestätigung abgelehnt, mit
  Bestätigung werden 4 Dateien gelöscht (`snapshots`/`archive_attempts` 0, Ordner
  leer). **Config-Restore:** ungültige Datei zeigt Fehlermeldung; Upload des
  Original-Backup-ZIPs über `/backup/restore-config` stellt die Config wieder her
  (`Config wiederhergestellt … Container startet jetzt neu`, Container-Neustart,
  44 Zeilen identisch zum Original, Rechte 600, `/diagnose` wieder mit Original-
  Frigate-URL). Danach Testdaten/Extras/Archiv entfernt, Mocks gestoppt: 0
  Erkennungen, leere Extras-Tabellen, Worker-Status mit 0-Aktivität, alle Seiten
  HTTP 200, Galerie zeigt wieder „Noch keine erkannten Vögel.“.

## Lizenz

MIT – siehe [LICENSE](LICENSE). Upstream WhosAtMyFeeder hat keine deklarierte Lizenz
im Repo; dieses Repository liefert nur den Installer, keinen Upstream-Code.
