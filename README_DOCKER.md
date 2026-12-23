<h1 align="center"><sub><img alt="AniLoader-Logo" src="https://raw.githubusercontent.com/WimWamWom/AniLoader/refs/heads/main/web/static/AniLoader.png" width="35"></sub>AniLoader v1</h1>

Anime & Serien Download-Manager mit Web-Interface
Automatisches Herunterladen von aniworld.to und serienstream.to mit Jellyfin-Struktur

---

## TL;DR

### Docker Run

```bash
docker run -d -p 5050:5050 -v ./data:/app/data -v ./Downloads:/app/Downloads wimwamwom/aniloader:latest
```

**Web-Interface:** `http://localhost:5050` → Serie hinzufügen → Download starten → Fertig!

> Quellcode & Doku: [GitHub/WimWamWom/AniLoader](https://github.com/WimWamWom/AniLoader) — ein ⭐ freut mich!

---

## Inhaltsübersicht

- [Funktionen](#funktionen)
- [Installation](#installation)
  - [Docker Run](#docker-run)
  - [Docker Compose](#docker-compose)
  - [Unraid](#unraid)
- [Verwendung](#verwendung)
  - [Web-Interface](#web-interface)
  - [API](#api)
  - [Tampermonkey](#tampermonkey)
- [Konfiguration](#konfiguration)
  - [Konto-Token (aniworld.to / serienstream.to)](#konto-token-aniworldto--serienstreamto)
- [Automation](#automation)
- [Volumes & Pfade](#volumes--pfade)
- [Datei-Struktur](#datei-struktur)
  - [Standard-Modus](#standard-modus)
  - [Separate-Modus](#separate-modus)
- [FAQ](#faq)

---

## Funktionen

- **🐋 Docker-Ready:** Multi-Arch Images (amd64/arm64) mit Health-Checks
- **🌐 Web-Interface:** Moderne Dark-Theme Oberfläche mit Live-Status  
- **📥 5 Download-Modi:** Default, German, New Episode Check, German+New, Integrity Check
- **🤖 Automation:** Geplante Läufe per Cron-Schedule oder Intervall mit Discord-Benachrichtigungen
- **🔍 Suche + Poster:** Durchsuche Aniworld und SerieStream
- **🇩🇪 Sprach-Priorität:** German Dub → Sub → English (automatischer Fallback)
- **🌍 Mehrsprach-Download:** Pro Serie mehrere Sprachen gleichzeitig – jede als eigene Datei, sequenziell geladen (kein Merging durch aniworld)
- **📁 Jellyfin-Ready:** `Title (Year) [IMDB]/Season/Episode.mkv`
- **💾 Persistent:** SQLite-DB und Config überleben Container-Neustarts
- **📄 AniLoader.txt Import:** Automatischer Import beim Container-Start
- **💾 Export-Funktionen:** Datenbank + Links als Download exportieren
- **🔓 Anti-Sperre:** DNS-over-HTTPS umgeht Provider-Blocks
- **⚡ Autostart:** Optional bei Container-Start Download-Modus starten
- **📂 Separate Filmpfade:** Anime-Filme und Serien-Filme in eigene Ordner
- **🎬 Film-Benennung:** Umschaltbar zwischen Lokal (`Film01`) und Jellyfin (`S00E001`) – mit automatischer Migration aller vorhandenen Dateien

---

## Installation

> **Image verfügbar auf:** Docker Hub `wimwamwom/aniloader:latest` · GHCR `ghcr.io/wimwamwom/aniloader:latest`

### Docker Run

```bash
# Minimale Konfiguration
docker run -d \
  --name aniloader \
  -p 5050:5050 \
  -v ./data:/app/data \
  -v ./Downloads:/app/Downloads \
  -e TZ=Europe/Berlin \
  --restart unless-stopped \
  wimwamwom/aniloader:latest

# Separate Modus (Anime/Serien getrennt)
docker run -d \
  --name aniloader \
  -p 5050:5050 \
  -v ./data:/app/data \
  -v ./Downloads:/app/Downloads \
  -v ./Anime:/app/Anime \
  -v ./Serien:/app/Serien \
  -v ./Anime-Filme:/app/Anime-Filme \
  -v ./Serien-Filme:/app/Serien-Filme \
  -e TZ=Europe/Berlin \
  --dns 8.8.8.8 \
  --restart unless-stopped \
  wimwamwom/aniloader:latest
```

### Docker Compose

```yaml
# docker-compose.yml
services:
  aniloader:
    image: wimwamwom/aniloader:latest
    container_name: aniloader
    hostname: aniloader
    ports:
      - "5050:5050"
    volumes:
      # Persistente Daten (Config, DB, Logs)
      - ./data:/app/data
      # Downloads (Standard-Modus)
      - ./Downloads:/app/Downloads
      # Separate Pfade (Optional)
      - ./Anime:/app/Anime              # aniworld.to
      - ./Serien:/app/Serien            # serienstream.to
      - ./Anime-Filme:/app/Anime-Filme  # Separate Filme
      - ./Serien-Filme:/app/Serien-Filme
    environment:
      - TZ=Europe/Berlin
      - PYTHONUNBUFFERED=1
    # Optional: Konto-Token (siehe "Konto-Token" unten). Die Datei muss
    # existieren, sobald die Zeile aktiv ist.
    # env_file:
    #   - ./aniloader.env
    dns:
      - 8.8.8.8
      - 1.1.1.1
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:5050/health"]
      interval: 30s
      timeout: 10s
      retries: 3
```

```bash
# Ordner erstellen + Rechte
mkdir -p data Downloads Anime Serien Anime-Filme Serien-Filme
chmod 777 Downloads Anime Serien

# Starten
docker compose up -d

# Logs verfolgen
docker compose logs -f
```

### Unraid

**Community Apps:** AniLoader Template  
**Docker Hub:** `wimwamwom/aniloader:latest`

**Port Mapping:**

- Container: `5050` → Host: `5050`

**Volume Mappings:**

| Container-Pfad | Host-Pfad | Beschreibung |
|---|---|---|
| `/app/data` | `/mnt/user/appdata/aniloader` | Config, DB, Logs |
| `/app/Downloads` | `/mnt/user/data/Downloads` | Standard-Downloads |
| `/app/Anime` | `/mnt/user/data/Anime` | Anime (separate mode) |
| `/app/Serien` | `/mnt/user/data/Serien` | Serien (separate mode) |
| `/app/Anime-Filme` | `/mnt/user/data/Anime-Filme` | Anime-Filme (separate mode) |
| `/app/Serien-Filme` | `/mnt/user/data/Serien-Filme` | Serien-Filme (separate mode) |

**Environment Variables:**

- `TZ=Europe/Berlin`
- `PYTHONUNBUFFERED=1`

**WebUI:** `http://[IP]:5050`

---

## Verwendung

### Web-Interface

**URL:** `http://localhost:5050`

#### 📥 Download-Tab

- Download-Modi starten/stoppen (default, german, new, german_new, check)
- Live-Status mit aktueller Serie/Episode/Fortschritt  
- Echtzeit-Logs des laufenden Downloads

#### 📂 Hinzufügen-Tab

- URLs einzeln eingeben oder per TXT-Upload
- Integrierte Suche mit Poster-Vorschau
- Drag & Drop für Bulk-Import

#### 🗃️ Datenbank-Tab

- Alle Serien mit Status, Fortschritt, fehlende DE-Episoden
- Sortierung, Filter, Löschen/Wiederherstellen
- **🌍 Sprachen-Spalte:** Pro Serie die gewünschten Sprachen anhaken (Mehrsprach-Download). Chip `Kaskade` = keine eigene Auswahl. Beim Abwählen einer Sprache zeigt der Dialog vorab alle Dateien, die gelöscht würden
- **💾 Export DB:** Komplette SQLite-Datenbank herunterladen
- **📄 Export Links:** Alle URLs als AniLoader.txt herunterladen

#### 📋 Logs-Tab

- Echtzeit-Logs mit Filter-Funktionen
- Archivierte Logs nach Datum durchsuchen  
- Automatische Bereinigung nach konfigurierbaren Tagen

#### 🤖 Automation-Tab

- Cron-Schedules oder Intervall-basierte Läufe konfigurieren
- Modi: `german`, `new`, `german_new`
- Discord-Webhook für Benachrichtigungen pro Modus
- Whitelist/Blacklist-Filter pro Modus
- Lauf-Historie einsehen und Läufe manuell triggern

#### ⚙️ Einstellungen-Tab

- Storage-Mode (Standard vs Separate) mit Ordner-Browser
- Separate Filmpfade für Anime-Filme und Serien-Filme
- **Film-Benennung:** Lokal (`Film01 - Titel.mkv`) oder Jellyfin (`S00E001 - Titel.mkv`) wählbar; bei Modusänderung erscheint ein Button zum automatischen Umbenennen aller vorhandenen Dateien
- Sprachpriorität per Drag & Drop
- Autostart, Titel-Refresh, System-Settings
- **🔑 Konten:** Login-Token (`remember_token`) für aniworld.to / serienstream.to als Passwortfeld (siehe [Konto-Token](#konto-token-aniworldto--serienstreamto))

### API

**Base URL:** `http://localhost:5050`  
**Swagger Docs:** `/docs`

```bash
# Container-Status + AniLoader-Status
docker ps  # Container läuft?
curl http://localhost:5050/health  # {"status": "ok"}
curl http://localhost:5050/status  # Download-Status

# Downloads steuern
curl -X POST http://localhost:5050/start_download \
  -H "Content-Type: application/json" \
  -d '{"mode": "default"}'  # default | german | new | check | german_new

curl -X POST http://localhost:5050/stop_download

# URLs hinzufügen
curl -X POST http://localhost:5050/add_link \
  -H "Content-Type: application/json" \
  -d '{"url": "https://aniworld.to/anime/stream/naruto"}'

# Suchen mit Platform
curl -X POST http://localhost:5050/search \
  -H "Content-Type: application/json" \
  -d '{"query": "demon slayer", "platform": "both"}'

# Datenbank
curl http://localhost:5050/database?q=naruto
curl http://localhost:5050/database/stats

# Mehrsprach-Download: gewünschte Sprachen eines Eintrags
curl http://localhost:5050/anime/12/languages
curl -X PUT http://localhost:5050/anime/12/languages \
  -H "Content-Type: application/json" \
  -d '{"languages": ["German Dub", "English Sub"]}'
# Erlaubt: German Dub | German Sub | English Dub | English Sub
# Leere Liste = globale Kaskade aus config.yaml (löscht nichts)
# Entfernte Sprachen: nur DEREN Episodendateien werden gelöscht
#   "dry_run": true      → nur anzeigen, was gelöscht würde
#   "delete_files": false → Dateien behalten, nur DB ändern

# Export-Funktionen
curl http://localhost:5050/export/database  # SQLite-DB Download
curl http://localhost:5050/export/links     # AniLoader.txt Download

# Automation
curl http://localhost:5050/automation/status
curl -X POST http://localhost:5050/automation/trigger/german
curl -X POST http://localhost:5050/automation/trigger/new
curl -X POST http://localhost:5050/automation/trigger/german_new
curl http://localhost:5050/automation/history

# Speicherplatz
curl http://localhost:5050/disk

# AniLoader-Version
curl http://localhost:5050/aniloader/version         # installiert / neuester GitHub-Tag
curl -X POST http://localhost:5050/aniloader/check   # GitHub sofort prüfen

# aniworld-Bibliothek
curl http://localhost:5050/aniworld/version          # installiert / neuester GitHub-Tag
curl -X POST http://localhost:5050/aniworld/check    # GitHub/PyPI sofort prüfen
curl -X POST http://localhost:5050/aniworld/update \
  -H "Content-Type: application/json" -d '{"version": "latest"}'   # oder z. B. "5.8.2"
```

### Tampermonkey

1. **Tampermonkey Extension** installieren  
2. **`Tampermonkey.user.js`** vom Repository → Install
3. **Docker-IP konfigurieren** im Skript:

```javascript
const USE_DOMAIN = false;
const SERVER_IP = "192.168.1.100";    // Docker-Host-IP
const SERVER_PORT = 5050;
```

1. **Button auf aniworld.to/serienstream.to** nutzen
2. Optional: Tampermonkey-Menü → **„AniLoader – Konto-Token senden“** überträgt den Login-Token der aktuellen Seite (siehe [Konto-Token](#konto-token-aniworldto--serienstreamto))

---

## Konfiguration

**Automatische Erstellung:** `data/config.yaml`  
**Änderung:** Web-Interface → Einstellungen oder Datei editieren

```yaml
server:
  port: 5050
  allowed_origins: []           # Zusätzliche Browser-Origins für schreibende API-Requests (z.B. Reverse-Proxy-Domain)

domains:                      # Domains der Plattformen (Umzüge/Mirrors)
  serienstream:
    canonical: serienstream.to  # einzige Domain, die gespeichert/ausgegeben wird
    aliases:                    # nur Eingabe, werden normalisiert
      - serienstream.cx
      - 186.2.175.5
      - s.to
  # Neue Mirror-Domain: hier unter aliases ergänzen (kein Neustart nötig) und
  # im Tampermonkey.user.js unter PLATFORMS + @match eintragen.
  # ⚠ Die aniworld-Library hat eine eigene Domainliste – eine ihr unbekannte
  #   Domain wird zwar akzeptiert, der Download schlägt aber fehl.
  # Alt-Einträge (s.to) werden beim Container-Start automatisch migriert.

languages:                    # Download-Priorität
  - German Dub               # 1. Erste verfügbare Sprache
  - German Sub               # 2. Fallback  
  - English Sub              # 3. Fallback
  - English Dub              # 4. Letztmöglicher Fallback

storage:
  mode: separate             # standard | separate
  download_path: /app/Downloads        # Standard-Modus
  anime_path: /app/Anime              # aniworld.to → hier
  series_path: /app/Serien            # serienstream.to → hier
  anime_movies_path: /app/Anime-Filme  # Optional: Separate Filme
  serien_movies_path: /app/Serien-Filme
  anime_separate_movies: false
  serien_separate_movies: false
  film_naming_mode: local               # local | jellyfin
  # ⚠ Der finale Ordnername (letztes Pfadsegment) darf nicht mit '.' beginnen.
  #   Erlaubt:  /app/Downloads  oder  /mnt/.cache/Downloads
  #   Verboten: /app/.Downloads

download:
  autostart_mode: null       # null, default, german, new, check, german_new
  refresh_titles: false      # Titel beim Start aktualisieren
  min_free_gb: 2.0           # Mindest-Speicherplatz in GB
  timeout_seconds: 900       # Download-Timeout pro Episode in Sekunden
  min_duration_minutes: 10   # Kürzere Folgen gelten als defekt (ffprobe), 0 = aus
  min_duration_exceptions: [] # Serien-URLs mit echten Kurzfolgen

data:
  backup_keep: 7             # Tägliche DB-Sicherungen in data/backups behalten (0 = aus)

logging:
  log_retention_days: 7      # Logs nach X Tagen automatisch löschen

accounts:                    # Login-Token (remember_token), wie Passwörter behandeln
  aniworld_remember_token: ""      # leer = Gast bzw. Wert aus env_file
  serienstream_remember_token: ""

data:
  folder: /app/data          # Config, DB, Logs (gemounted!)
```

**Autostart-Modi:**

- **null:** Kein Autostart
- **default:** Alle unvollständigen Serien beim Container-Start  
- **german:** Fehlende deutsche Episoden
- **new:** Neue Episoden-Check
- **german_new:** German + New in einem Lauf
- **check:** Integritätsprüfung

### Konto-Token (aniworld.to / serienstream.to)

Seit **AniWorld-Downloader v5.8.0** kann der Download mit dem Login deines Kontos laufen. Nimmt die Seite die
Anmeldung an, öffnet aniworld den Hoster oft **ohne Verifizierungsfenster**. Andere Mirrors und Hoster können
trotzdem eine Verifizierung verlangen.

> ⚠️ **Nutzung auf eigenes Risiko.** Es ist nicht bekannt, wie die Seiten viele Downloads über ein angemeldetes
> Konto bewerten. **Dein Konto kann eingeschränkt oder gesperrt werden.** Im Zweifel leer lassen oder ein
> separates Konto nur für den Downloader nutzen. Sperren liegen außerhalb des Supports von AniLoader und
> AniWorld-Downloader.

| Seite | Umgebungsvariable der aniworld-Library | Feld in AniLoader |
|---|---|---|
| `aniworld.to` | `ANIWORLD_ANIWORLD_REMEMBER_TOKEN` | `accounts.aniworld_remember_token` |
| `serienstream.to` | `ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN` | `accounts.serienstream_remember_token` |

**Token holen:** Im normalen Browser auf der Seite anmelden → F12 → Chrome: *Application → Storage → Cookies*,
Firefox: *Web-Speicher → Cookies* → Zeile `remember_token` → nur den **Wert** kopieren. Jede Seite hat ihren
eigenen Wert.

**Eintragen – drei Wege (einer reicht):**

1. **Web-UI:** Einstellungen → 🔑 Konten → Wert einfügen → Speichern. Wirkt ab dem nächsten Download, kein
   Neustart nötig. Der Token landet in `data/config.yaml` und wird von der API nie im Klartext zurückgegeben.
2. **Tampermonkey:** Auf der angemeldeten Seite Tampermonkey-Menü → „AniLoader – Konto-Token senden“.
   Das Cookie ist HttpOnly, deshalb muss Tampermonkey Cookies lesen dürfen:
   *Tampermonkey → Einstellungen → Konfigurationsmodus „Fortgeschritten“ → Sicherheit →
   „Skripten erlauben, auf Cookies zuzugreifen“ = „Alle“*. Ohne diese Einstellung meldet das Skript, dass kein
   Token gefunden wurde.
3. **Docker `env_file`:** Datei auf dem Host anlegen (nicht ins Git!) und in der `docker-compose.yml` unter
   `env_file` einbinden, danach den Container **neu erstellen** (`docker compose up -d --force-recreate`):

   ```bash
   # aniloader.env  – chmod 600 aniloader.env
   ANIWORLD_ANIWORLD_REMEMBER_TOKEN=dein_wert
   ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN=
   ```

**Vorrang:** Ein in AniLoader gespeicherter Token (Web-UI/Tampermonkey) überschreibt den Wert aus `env_file`.
Ist das Feld in AniLoader leer, greift der Wert aus `env_file`. AniLoader gibt an jeden Download nur den Token
der passenden Seite weiter; die aniworld-Library schickt ihn ausschließlich an den HTTPS-Player-Endpunkt
(`/r`) dieser Seite.

**Voraussetzung:** aniworld **≥ 5.8.0** im Container. Das Image installiert beim Build die neueste Version von
PyPI; im laufenden Container lässt sie sich unter **Einstellungen → System → aniworld-Bibliothek** aktualisieren
(siehe [aniworld aktualisieren](#aniworld-aktualisieren)). Ist eine ältere Version installiert, steht beim ersten
Download mit Token eine Warnung im Log.

### AniLoader aktualisieren

AniLoader prüft alle 6 Stunden die [Versions-Tags auf GitHub](https://github.com/WimWamWom/AniLoader/tags) und
vergleicht sie mit der installierten Version (oben neben dem Logo). Gibt es eine neuere, erscheint im Download-Tab ein
Hinweis mit Link zu den Änderungen (pro Version ausblendbar). Details unter **Einstellungen → System → AniLoader**.

AniLoader selbst steckt im Image und wird so aktualisiert (Daten und Einstellungen in den Volumes bleiben):

```bash
docker compose pull && docker compose up -d          # fertiges Image
git pull && docker compose up -d --build             # selbst gebaut
```

Unraid: im Docker-Tab bei AniLoader auf **Update** klicken.

Die installierte Version wird automatisch erkannt: Der Docker-Build ermittelt sie per `git describe --tags`
aus dem Git-Repository (z. B. `v1.0.3` oder `v1.0.3 +2 (abc1234)` für einen Stand zwischen zwei Tags). Für einen
Release genügt also ein neuer Tag `vX.Y.Z`. Ohne `.git` im Build-Kontext (z. B. ZIP-Download) steht dort „unbekannt“;
dann hilft `docker compose build --build-arg ANILOADER_VERSION=v1.2.3` oder die Umgebungsvariable `ANILOADER_VERSION`.

### aniworld aktualisieren

AniLoader prüft alle 6 Stunden die neuesten [GitHub-Tags](https://github.com/phoenixthrush/AniWorld-Downloader/tags)
und die auf [PyPI](https://pypi.org/project/aniworld/) verfügbaren Versionen der aniworld-Bibliothek und vergleicht
sie mit der installierten Version (gespeichert in `data/aniworld_version.json`).

Unter **Einstellungen → System → aniworld-Bibliothek** (gespeichert in `config.yaml` unter `aniworld_update`):

| Einstellung | Werte | Wirkung |
|---|---|---|
| **Aktualisierung** (`mode`) | `manual` (Standard) / `auto` | Manuell: Hinweis im Download-Tab, wenn es eine neue Version gibt. Automatisch: AniLoader installiert die gewählte Version selbst, sobald kein Download läuft. |
| **Version** (`version`) | `latest` (Standard) / z. B. `5.8.2` | `latest` folgt jeder neuen Version, eine feste Version bleibt (auch Downgrade). |

Dazu die Knöpfe **Jetzt prüfen** und **Gewählte Version installieren** (per `pip`, kein Neustart nötig).
Während der Installation startet kein Download; geplante Automation-Läufe warten. Schlägt ein automatisches
Update fehl, erscheint ein Hinweis im Download-Tab und es wird erst nach dem nächsten Prüfintervall erneut versucht.

Downloads nutzen die neue Version sofort. Suche und Titelabfrage laden die Bibliothek nur beim Start –
für sie `docker restart aniloader` (das Update bleibt dabei erhalten). Wird der Container **neu erstellt**
(`docker compose up --build`, neues Image, Unraid-Update), gilt wieder die Version aus dem Image.
Ein frischer Build holt automatisch die neueste Version: `docker compose build --no-cache`.

**Token ungültig?** Meldet das Log „did not return a hoster for the saved login“, nimmt die Seite den Token
nicht mehr an: neu anmelden, neuen Wert eintragen.

---

### Login

Einstellungen → System → *Login*: Benutzername + Passwort setzen und „Login aktiv“ einschalten.
Danach braucht jede Anfrage eine Anmeldung:

- **Web-UI:** Login-Seite, Sitzung bleibt X Tage gültig (einstellbar).
- **Skripte / curl:** Basic-Auth mit denselben Daten (`curl -u wim:passwort …`) – die Skripte unter
  `Skripte/` können das über `API_AUTH` schon.
- **Tampermonkey / Dashboards:** API-Key erzeugen und als Header `X-API-Key` mitschicken
  (Tampermonkey: Menü „AniLoader – Einstellungen“ → *AniLoader API-Key*).

Nach 10 Fehlversuchen innerhalb von 15 Minuten wird die IP für 15 Minuten gesperrt.
Basic-Auth eines vorgeschalteten Reverse-Proxys mit anderem Benutzernamen zählt nicht als Fehlversuch.
**Passwort vergessen:** in `data/config.yaml` `auth.enabled: false` setzen und neu starten.

### Jellyfin

Einstellungen → System → *Jellyfin*: Adresse (z. B. `http://192.168.1.10:8096`) und API-Key
(Jellyfin → Dashboard → API-Schlüssel) eintragen. Nach jedem Lauf mit mindestens einer neuen Folge
startet AniLoader einen Bibliotheks-Scan.

### Warteschlange, einzelne Serie, Verlauf

- Läuft schon ein Download, werden weitere Starts **eingereiht** statt abgewiesen (Download-Tab).
  Stop leert die Warteschlange. API: `POST /queue {"mode": "new"}`, `GET /queue`, `DELETE /queue/{id}`.
- Datenbank-Tab → **▶ Laden** lädt genau diese Serie sofort (oder reiht sie ein).
- Datenbank-Tab → **📊 Folgen** zeigt pro Staffel, welche Folgen vorhanden, fehlgeschlagen oder
  (noch) nicht in der Sprache verfügbar sind.
- Download-Tab → **Verlauf**: zuletzt geladene bzw. fehlgeschlagene Folgen, mit
  „Alle fehlgeschlagenen erneut laden“. Grundlage ist eine Episoden-Tabelle in der Datenbank,
  die beim ersten Start einmalig aus den vorhandenen Dateien befüllt wird.

### Staffel-Zuordnung

Wenn die Seite Staffeln anders aufteilt als IMDb/Jellyfin (z. B. Dragons: Staffel 3–8 der Seite =
„Auf zu neuen Ufern“ Staffel 1–6): Datenbank-Tab → **🗂 Staffel-Zuordnung**. Pro Regel: Quell-Staffel,
optional Folge von/bis, Art (Serie/Film), Zielordner (Format `Name (Jahr) [imdbid-tt1234567]`),
Ziel-Staffel und Versatz (Zielfolge = Quellfolge − von + 1 + Versatz). Einzelne Filme/Specials
(Quell-Staffel 0, Art *Film*) landen als `<Film-Pfad>/<Ordner>/<Ordner>.mkv`.

Intern (Stand, Fehlende-DE-Liste, Episoden-Tabelle) bleibt die Nummerierung der Seite; neue Folgen
landen direkt am Ziel, der Check erkennt vorhandene Dateien am Ziel und am alten Ort. **Vorschau**
zeigt Quelle → Ziel, **Dateien umziehen** verschiebt vorhandene Dateien (Probelauf, dann Bestätigung,
nie überschreibend). Jellyfin-Begleitdateien der Folge (Trickplay, Thumbs, nfo, Untertitel,
`metadata/`) ziehen mit und werden umbenannt; der alte Season-Ordner wird gelöscht, wenn darin nur
noch Jellyfin-Staffeldateien liegen (fehlende Staffelbilder wandern ins Ziel). API: `GET/PUT /anime/{id}/season-mapping`, `POST …/season-mapping/preview`,
`POST …/season-mapping/apply?dry_run=true|false`.

### Datenbank-Sicherungen

Vor jedem Datenbank-Update und einmal täglich legt AniLoader eine Sicherung in `data/backups/` an
(Anzahl: Einstellungen → System → *DB-Sicherungen behalten*). Wiederherstellen: Container stoppen,
gewünschte Sicherung nach `data/AniLoader.db` kopieren, starten.

## Automation

Geplante Download-Läufe per Cron-Schedule oder Intervall.

```yaml
automation:
  enabled: true

  german:
    enabled: true
    schedule: "0 3 * * 0"    # Cron: jeden Sonntag um 3 Uhr
    interval_minutes: 0       # Alternativ: Intervall in Minuten (0 = cron)
    discord_webhook: ""       # Optional: Discord-Webhook URL
    notify_on_empty: false    # Benachrichtigen wenn keine neuen Episoden
    filter_mode: whitelist    # whitelist | blacklist
    whitelist: []             # Nur diese Serien prüfen (leer = alle)
    blacklist: []             # Diese Serien überspringen

  new:
    enabled: true
    schedule: "0 */6 * * *"   # Alle 6 Stunden
    interval_minutes: 0
    discord_webhook: ""
    notify_on_empty: false
    filter_mode: whitelist
    whitelist: []
    blacklist: []

  german_new:
    enabled: false
    schedule: ""
    interval_minutes: 0
    discord_webhook: ""
    notify_on_empty: false
    filter_mode: whitelist
    whitelist: []
    blacklist: []
```

---

## Volumes & Pfade

### Pflicht-Volumes

```bash
-v ./data:/app/data                    # Config + SQLite-DB + Logs
-v ./Downloads:/app/Downloads          # Downloads (Standard-Modus)
```

### Optional-Volumes (Separate-Modus)

```bash
-v ./Anime:/app/Anime                  # aniworld.to Content
-v ./Serien:/app/Serien                # serienstream.to Content  
-v ./Anime-Filme:/app/Anime-Filme      # Separate Anime-Filme
-v ./Serien-Filme:/app/Serien-Filme    # Separate Serien-Filme
```

**Wichtig:** Container-Pfade (rechts) müssen mit `config.yaml` übereinstimmen!

### Berechtigungen (PUID / PGID)

AniLoader läuft nicht mehr zwingend als `root`. Mit `PUID`/`PGID` gehören alle
neuen Dateien dem angegebenen Benutzer (z. B. dem, unter dem Jellyfin/Plex läuft):

```yaml
environment:
  - PUID=1000          # Linux meist 1000, Unraid 99
  - PGID=1000          # Linux meist 1000, Unraid 100
  - UMASK=022          # 002 = Gruppe darf schreiben
  - FIX_PERMISSIONS=false
```

- `PUID`/`PGID` leer lassen → Container läuft wie bisher als `root`.
- `data/` wird beim Start automatisch auf PUID/PGID umgestellt.
- Medienordner werden **nicht** rekursiv umgestellt (können riesig sein).
  Wer vorher als root geladen hat, setzt **einmalig** `FIX_PERMISSIONS=true`,
  startet den Container neu und stellt danach wieder auf `false`.
  Sonst kann AniLoader in bestehenden Serienordnern keine neuen Folgen ablegen.
- Alternativ auf dem Host: `chown -R 1000:1000 data Downloads Anime Serien`
- **Bequemer in der Web-UI:** Einstellungen → System → *Benutzer & Rechte*. Die Werte dort haben
  Vorrang vor den Umgebungsvariablen. **Jetzt anwenden** speichert, übernimmt beim Neustart einmalig
  alle Medienordner (wie `FIX_PERMISSIONS=true`) und startet AniLoader neu – dafür muss der Container
  `restart: unless-stopped` (oder `always`) haben.

---

## Datei-Struktur

### Standard-Modus

**Ein Volume für alles** (`storage.mode: standard`)

**Lokal-Modus** (`film_naming_mode: local`):

```text
Downloads/
├── Naruto (2002) [imdbid-tt0409591]/
│   ├── Season 01/
│   │   ├── S01E001 - Erste Episode.mkv
│   │   ├── S01E002 - Zweite Episode [Sub].mkv
│   │   └── S01E003 - Episode 3 [English].mkv
│   ├── Season 02/
│   └── Filme/
│       └── Film01 - Naruto Movie.mkv
└── Avatar (2009) [imdbid-tt0499549]/
    └── Filme/
        └── Film01 - Avatar.mkv
```

**Jellyfin-Modus** (`film_naming_mode: jellyfin`):

```text
Downloads/
├── Naruto (2002) [imdbid-tt0409591]/
│   ├── Season 00/                          # Jellyfin "Specials"
│   │   └── S00E001 - Naruto Movie.mkv
│   ├── Season 01/
│   │   └── S01E001 - Erste Episode.mkv
│   └── Season 02/
└── Avatar (2009) [imdbid-tt0499549]/
    └── Season 00/
        └── S00E001 - Avatar.mkv
```

### Separate-Modus

**Getrennte Volumes** (`storage.mode: separate`)

```text
Anime/                        # aniworld.to Serien
├── Naruto (2002)/
│   ├── Season 01/
│   └── Season 02/ 
└── Attack on Titan (2013)/
    └── Season 01/

Anime-Filme/                  # aniworld.to Filme (anime_separate_movies: true)
└── Naruto Movie (2004)/
    └── Filme/

Serien/                       # serienstream.to Serien  
├── Breaking Bad (2008)/
│   └── Season 01/
└── Game of Thrones (2011)/
    └── Season 01/

Serien-Filme/                 # serienstream.to Filme (serien_separate_movies: true)
└── Some Movie (2010)/
    └── Filme/
```

**Datei-Benennung:**

- **Serien:** `S01E001 - Titel.mkv`, `S01E002 - Titel [Sub].mkv`
- **Nummer:** pro Staffel ab 1 (Naruto Shippuden Staffel 2 Folge 1 = `S02E001`), **Titel** von der Webseite. AniLoader startet die aniworld-CLI mit `ANIWORLD_SEASON_EPISODE_NUMBERS=1`, weil sie ab v5.8 sonst absolut zählt (`S02E033`). So benannte Dateien werden trotzdem als vorhanden erkannt (Quell-Tag in der Datei, Titel im Dateinamen) und nicht doppelt geladen. Umstellen/Aufräumen: `Skripte/find_duplicate_episodes.py`, im Container unter `/app/Skripte/`:

```bash
# Probelauf (ändert nichts)
docker exec -it aniloader python /app/Skripte/find_duplicate_episodes.py /app/Anime
# Dubletten löschen und absolut nummerierte Dateien umbenennen
docker exec -it aniloader python /app/Skripte/find_duplicate_episodes.py /app/Anime --ausfuehren
```

- **Filme (Lokal):** `Filme/Film01 - Titel.mkv` – Standard, unabhängig von Jellyfin
- **Filme (Jellyfin):** `Season 00/S00E001 - Titel.mkv` – Jellyfin erkennt Season 00 als "Specials"
- **Suffixe:** `""` (German Dub), `[Sub]` (German Sub), `[English Dub]`, `[English Sub]`
- **Beschreibung/Metadaten:** Die aniworld-CLI schreibt die Episoden-URL in den Tag `comment`, den Jellyfin als Beschreibung anzeigt. AniLoader verschiebt sie nach jedem Download verlustfrei in den Tag `ANILOADER_SOURCE_URL` (für Jellyfin unsichtbar, für die Zuordnung Datei → Folge weiter lesbar). Bereits vorhandene Folgen bereinigen:

```bash
docker exec -it aniloader python /app/Skripte/remove_url_description.py /app/Anime              # Probelauf
docker exec -it aniloader python /app/Skripte/remove_url_description.py /app/Anime --ausfuehren
```

  Danach in Jellyfin *Metadaten aktualisieren → Alle Metadaten ersetzen*, sonst bleibt die alte Beschreibung gespeichert.

> **Mehrere Sprachen pro Serie:** Bei Einträgen mit eigener Sprachauswahl (`PUT /anime/{id}/languages`) liegt pro Sprache eine eigene Datei nebeneinander: `S01E001 - Titel.mkv` + `S01E001 - Titel [English Sub].mkv`. Die Sprachen werden strikt nacheinander geladen und sofort aus dem TMP-Ordner ins Ziel verschoben, damit aniworld sie nicht zusammenführt. Das Suffix dient gleichzeitig als Sprach-Kennung für inkrementelle Downloads und für gezieltes Löschen.
>
> **🎬 In Jellyfin zusammenführen:** Damit die Sprachversionen nicht als mehrere Episoden erscheinen, das Plugin **[jellyfin-plugin-mergeversions](https://github.com/danieladov/jellyfin-plugin-mergeversions)** installieren – es fasst sie clientseitig zu einer Episode mit Versionsauswahl zusammen. Repository-URL: `https://raw.githubusercontent.com/danieladov/JellyfinPluginManifest/master/manifest.json` → Katalog → *Merge Versions* → Neustart → Geplante Aufgabe *Merge All Versions* ausführen.
>
> **Film-Benennung wechseln:** Einstellungen → Film-Benennung → Modus wählen → "Dateien jetzt umbenennen & verschieben". Die Migration ist transaktional – bei einem Abbruch können `.migrate_tmp`-Dateien beim nächsten Wechsel aufgeräumt werden. Wechsel in beide Richtungen möglich.

---

## FAQ

### Q: Container startet, aber Web-Interface nicht erreichbar

A: `docker ps` → Port-Mapping korrekt? `docker logs aniloader` → Startup-Fehler?

### Q: "Permission denied" für Download-Ordner

A: `chmod 777 Downloads Anime Serien` oder `chown -R 1000:1000 Downloads`

### Q: Downloads funktionieren nicht im Container

A: ffmpeg und aniworld-CLI sind pre-installiert. `docker logs -f aniloader` für Details

### Q: "DNS-Fehler" oder Seiten nicht erreichbar

A: AniLoader nutzt DNS-over-HTTPS automatisch. Firewall für ausgehende HTTPS-Verbindungen prüfen

### Q: Konfiguration geht bei Container-Neustart verloren

A: `data/` Volume gemounted? Ohne Volume wird config.yaml nicht gespeichert!

### Q: Autostart aktivieren bei Docker-Start

A: `data/config.yaml` → `autostart_mode: default` oder Web-UI → Einstellungen → System

### Q: AniLoader.txt Import im Container?

A: `AniLoader.txt` ins Host-Verzeichnis (wird zu Container-Root gemounted) → automatischer Import beim Start

### Q: Export-Funktionen nutzen?

A: Web-UI → Datenbank-Tab → "💾 Export DB" oder "📄 Export Links" für Downloads

### Q: Separate vs Standard Mode?

A: **Standard** = Alles in Downloads. **Separate** = Anime/Serien getrennt für bessere Jellyfin-Organisation

### Q: Welche Sprache wird heruntergeladen?

A: Erste verfügbare aus der `languages`-Liste. Kaskade: German Dub → German Sub → English Sub → English Dub

### Q: Kann ich eine Serie in mehreren Sprachen gleichzeitig laden?

A: Ja – Datenbank-Tab → Spalte **Sprachen** → Zeile anklicken → Sprachen anhaken (oder per `PUT /anime/{id}/languages`). Jede Sprache wird nacheinander geladen und als eigene Datei abgelegt. Zum Zusammenführen in Jellyfin das Plugin [jellyfin-plugin-mergeversions](https://github.com/danieladov/jellyfin-plugin-mergeversions) nutzen.

### Q: Was passiert, wenn ich eine Sprache wieder entferne?

A: Nur die Episodendateien genau dieser Sprache werden gelöscht (erkannt am Suffix im Dateinamen). Andere Sprachen, Episoden und Serien bleiben unberührt. Mit `"dry_run": true` vorher prüfen.

### Q: Was ist der Unterschied zwischen `german` und `german_new`?

A: `german` sucht nur fehlende deutsche Episoden bei bereits vorhandenen Serien. `german_new` prüft zusätzlich auf neue Episoden – beides in einem Lauf.

### Q: Lokal vs. Jellyfin Filmbenennung – was ist der Unterschied?

A: **Lokal** speichert Filme als `Filme/Film01 - Titel.mkv` – übersichtlich und unabhängig von Jellyfin. **Jellyfin** speichert als `Season 00/S00E001 - Titel.mkv` – Jellyfin erkennt Season 00 automatisch als Specials-Staffel und zeigt Poster/Metadaten korrekt an. Umschalten jederzeit möglich, alle Dateien werden automatisch umbenannt und verschoben.

### Q: Wie richte ich Automation ein?

A: Web-UI → Automation-Tab → gewünschten Modus aktivieren, Cron-Schedule eintragen, optional Discord-Webhook hinzufügen.

### Q: Wie richte ich Discord-Benachrichtigungen ein?

A: Im Automation-Tab pro Modus einen Discord-Webhook eintragen. AniLoader sendet eine Zusammenfassung nach jedem automatischen Lauf.

### Q: Separate Filmpfade einrichten?

A: Im Separate-Modus: `anime_separate_movies: true` und/oder `serien_separate_movies: true` in `config.yaml` setzen. Die Volumes `./Anime-Filme:/app/Anime-Filme` und `./Serien-Filme:/app/Serien-Filme` einbinden.

### Q: Container nutzt zu viel CPU/RAM

A: Download-Modi sind CPU-intensiv (Video-Processing). Normal während aktiver Downloads

### Q: Multi-Arch Support (ARM/Intel)

A: `wimwamwom/aniloader:latest` unterstützt automatisch amd64 + arm64

### Q: Reverse Proxy (nginx/Traefik)

A: Container-Port 5050, externe URL im Tampermonkey-Skript anpassen. Sonst ist meist nichts zu tun: aktuelle Browser melden selbst, dass Aktionen von der AniLoader-Oberfläche kommen. Nur wenn Speichern/Starten mit „fremder Origin blockiert“ (HTTP 403) fehlschlägt, die öffentliche Adresse unter *Einstellungen → System → Zugriff & Reverse Proxy* eintragen (`server.allowed_origins`) oder im Proxy den Host-Header durchreichen (Nginx: `proxy_set_header Host $host;`).

## ⚠️ Disclaimer

I provide this tool for educational and informational purposes only.
You are solely responsible for how you use it.
Any actions taken using this tool are entirely your own responsibility.
I do not condone or support illegal use

---

<p align="center">
  <img src="https://raw.githubusercontent.com/WimWamWom/AniLoader/main/web/static/AniLoader.png" alt="AniLoader" width="60"><br>
  <sub>Made with ❤️ for Anime & Serien</sub>
</p>
