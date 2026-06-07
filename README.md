# IPTV Web Player — Enigma2 Plugin

Ein Enigma2-Plugin das einen HLS-Webplayer direkt auf dem Receiver bereitstellt. Jedes Gerät mit einem modernen Browser (Smart TV, Tablet, Smartphone, PC) kann darüber live Sat-TV schauen — ohne externe Software, ohne zusätzlichen Server.

---

## Funktionsweise

```
Browser → Plugin (Port 8766) → ffmpeg (Named Pipe) → Enigma2 (Port 8001/8002)
```

- ffmpeg liest den MPEG-TS Stream vom Receiver und konvertiert Audio zu AAC (browser-kompatibel)
- Ein Python-Segmenter zerlegt den Stream in HLS-Segmente
- hls.js spielt die Segmente in jedem modernen Browser ab
- Optional: Hardware-Transcoding über Port 8002 (`transtreamproxy`)

---

## Voraussetzungen

- **Enigma2-Receiver** mit OpenATV 7.x (getestet auf Gigablue UHD Experience 4K)
- **OpenWebif** Plugin installiert und aktiv
- **ffmpeg** auf dem Receiver installiert
- SSH-Zugang zum Receiver

---

## Installation

### 1. ffmpeg auf dem Receiver installieren

```bash
ssh root@192.168.x.x
opkg update && opkg install ffmpeg
```

### 2. Plugin-Verzeichnis erstellen

```bash
mkdir -p /usr/lib/enigma2/python/Plugins/Extensions/IPTVWebPlayer
```

### 3. Dateien auf den Receiver kopieren

```bash
scp __init__.py root@192.168.x.x:/usr/lib/enigma2/python/Plugins/Extensions/IPTVWebPlayer/
scp plugin.py   root@192.168.x.x:/usr/lib/enigma2/python/Plugins/Extensions/IPTVWebPlayer/
scp server.py   root@192.168.x.x:/usr/lib/enigma2/python/Plugins/Extensions/IPTVWebPlayer/
scp package.xml root@192.168.x.x:/usr/lib/enigma2/python/Plugins/Extensions/IPTVWebPlayer/
```

### 4. Receiver neu starten

```bash
reboot
```

### 5. Webplayer aufrufen

```
http://<receiver-ip>:8766/
```

---

## Bedienung

- **Bouquet-Leiste** oben: zwischen Senderlisten wechseln
- **Senderliste** links: Sender antippen zum Abspielen
- **Senderliste ein-/ausblenden**: Pfeil-Button am linken Videorand, oder `Escape` / `Tab`
- **Sender suchen**: Suchfeld oben in der Senderliste
- **Zappen**: Pfeiltasten `↑` / `↓`
- **Stream-URL**: wird unter dem Video angezeigt und kann in VLC/mpv geöffnet werden

---

## Stream-Modi

| Modus | Beschreibung | CPU-Last |
|---|---|---|
| Hardware-Transcode | H.264 via Port 8002 (`transtreamproxy`) | ~0% |
| Original Niedrige Latenz | MPEG-TS copy, 1s Segmente, ~2s Verzögerung | ~2% |
| Original Ausgewogen | MPEG-TS copy, 2s Segmente, ~4s Verzögerung | ~2% |
| Original Stabil | MPEG-TS copy, 4s Segmente, ~8s Verzögerung | ~2% |

**Empfehlung:** Hardware-Transcode für beste Performance. Bei schlechtem Netz: Stabil wählen.

---

## Audio

Sat-TV sendet Audio meist als AC3 (Dolby Digital), das Browser nicht abspielen können. Das Plugin konvertiert Audio automatisch zu AAC — Video wird dabei nicht neu kodiert (`-c:v copy`).

---

## Hardware-Transcoding (Port 8002)

Der `transtreamproxy` auf Port 8002 nutzt den eingebauten Hardware-H.264-Encoder des Receivers. Voraussetzungen:

- OpenWebif Authentication muss aktiv sein (`config.OpenWebif.auth=True`)
- Das Plugin liest Credentials automatisch aus `/etc/enigma2/settings`
- Getestet auf HiSilicon Hi3798MV200 (Gigablue UHD Experience 4K)

Ob Hardware-Transcoding auf anderen Chips funktioniert, hängt vom jeweiligen Receiver-Modell ab.

---

## Technische Details

| Komponente | Funktion |
|---|---|
| `plugin.py` | Enigma2 Plugin-Einstieg, Autostart beim Receiver-Start |
| `server.py` | HTTP-Server, HLS-Segmenter, Enigma2 API-Anbindung |
| `__init__.py` | Python-Paket-Datei |
| `package.xml` | Plugin-Metadaten |
| Port 8766 | Webplayer und HLS-Segmente |
| `/tmp/iptv_hls/` | Temporäre HLS-Segmente (werden automatisch aufgeräumt) |

### HLS-Segmentierung

ffmpeg schreibt MPEG-TS in eine Named Pipe (`mkfifo`). Ein Python-Thread liest aus der Pipe und schreibt zeitbasierte `.ts`-Segmente mit einer `.m3u8`-Playlist. Inaktive Streams werden nach 5 Minuten automatisch beendet.

### Browser-Kompatibilität

Getestet mit Chrome, Firefox, Edge. Verwendet hls.js für die Wiedergabe. Die HLS-URL kann auch direkt in VLC, mpv oder anderen HLS-fähigen Playern geöffnet werden.

---

## Bekannte Einschränkungen

- Nur ein Stream gleichzeitig pro Client empfohlen (Receiver-Hardware)
- Hardware-Transcoding (Port 8002) erfordert aktiven Tuner für den gewählten Sender
- ffmpeg auf dem Receiver hat keinen HLS-Muxer — daher Python-seitiger Segmenter

---

## Getestete Hardware

| Receiver | Chip | Status |
|---|---|---|
| Gigablue UHD Experience 4K | HiSilicon Hi3798MV200 | ✓ vollständig getestet |

---

## Lizenz

MIT License
