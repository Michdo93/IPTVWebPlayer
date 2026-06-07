#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPTV Web Player - HTTP Server für Enigma2/OpenATV
Basiert auf dem fakehls-Plugin Ansatz:
- ffmpeg schreibt MPEG-TS in eine Named Pipe
- Python-Segmenter liest aus der Pipe und erzeugt HLS-Segmente
- hls.js spielt die Segmente im Browser ab
"""

import hashlib
import json
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT         = 8766
E2_WEB       = 80
E2_STREAM    = 8001   # Roher MPEG-TS, kein Auth
E2_STREAM_HW = 8002   # Hardware-Transcoding, Basic Auth erforderlich
HLS_DIR      = '/tmp/iptv_hls'
FFMPEG_BIN   = '/usr/bin/ffmpeg'

# Credentials aus Enigma2-Settings lesen
def read_e2_credentials():
    try:
        with open('/etc/enigma2/settings', 'r') as f:
            user, pw = 'root', ''
            for line in f:
                if line.startswith('config.OpenWebif.auth_user='):
                    user = line.split('=', 1)[1].strip()
                elif line.startswith('config.ipboxclient.password='):
                    pw = line.split('=', 1)[1].strip()
            return user, pw
    except Exception:
        return 'root', ''

E2_USER, E2_PASS = read_e2_credentials()

SEG_DURATION  = 2    # Sekunden pro Segment
PLAYLIST_SIZE = 5    # Anzahl Segmente in der Playlist
INACTIVITY    = 300  # Sekunden bis inaktiver Stream gestoppt wird

# Auf dem Receiver: copy-Modus, Latenz-Stufen + Hardware-Transcoding
QUALITY_PRESETS = {
    'hw_transcode': {'label': 'Hardware-Transcode (Port 8002)', 'seg_duration': 2},
    'low_latency':  {'label': 'Niedrige Latenz (1s)',           'seg_duration': 1},
    'balanced':     {'label': 'Ausgewogen (2s)',                 'seg_duration': 2},
    'stable':       {'label': 'Stabil (4s)',                     'seg_duration': 4},
}

os.makedirs(HLS_DIR, exist_ok=True)
os.makedirs(os.path.join(HLS_DIR, 'logs'), exist_ok=True)


# ── ffmpeg ────────────────────────────────────────────────────────────────────

def build_stream_url(ref, hw=False):
    if hw:
        return 'http://127.0.0.1:' + str(E2_STREAM_HW) + '/' + ref
    return 'http://127.0.0.1:' + str(E2_STREAM) + '/' + ref


def build_ffmpeg_cmd(stream_url, pipe_path, hw=False):
    import base64
    cmd = [
        FFMPEG_BIN,
        '-hide_banner',
        '-loglevel', 'warning',
        '-reconnect', '1',
        '-reconnect_streamed', '1',
        '-reconnect_delay_max', '5',
        '-timeout', '30000000',
    ]
    if hw and E2_PASS:
        # Basic Auth Header für Port 8002
        creds = base64.b64encode((E2_USER + ':' + E2_PASS).encode()).decode()
        cmd += ['-headers', 'Authorization: Basic ' + creds + '\r\n']
    cmd += [
        '-i', stream_url,
        '-map', '0:v:0?',
        '-map', '0:a:0?',
        '-sn', '-dn',
        '-c', 'copy',
        '-copyts',
        '-start_at_zero',
        '-f', 'mpegts',
        '-y',
        pipe_path,
    ]
    return cmd


# ── Segmenter ─────────────────────────────────────────────────────────────────

class Segmenter(threading.Thread):
    PIPE_READ_SIZE = 65536

    def __init__(self, stream_id, seg_duration=SEG_DURATION):
        threading.Thread.__init__(self)
        self.stream_id    = stream_id
        self.seg_duration = seg_duration
        self.daemon       = True
        self._stop        = threading.Event()
        self.seg_index    = 0
        self.segments     = []  # list of (index, path, created_at)
        self.pipe_path    = os.path.join(HLS_DIR, stream_id + '_pipe')
        self.playlist     = os.path.join(HLS_DIR, 'live_' + stream_id + '.m3u8')

    def seg_path(self, idx):
        slot = idx % (PLAYLIST_SIZE + 1)
        return os.path.join(HLS_DIR, self.stream_id + '_ring%02d.ts' % slot)

    def create_pipe(self):
        if os.path.exists(self.pipe_path):
            os.unlink(self.pipe_path)
        os.mkfifo(self.pipe_path, 0o600)

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.is_set():
            try:
                self._segment()
            except Exception as e:
                print('[IPTVWebPlayer] Segmenter error: ' + str(e))
                time.sleep(2)

    def _segment(self):
        try:
            fd = open(self.pipe_path, 'rb')
        except Exception as e:
            print('[IPTVWebPlayer] Cannot open pipe: ' + str(e))
            time.sleep(1)
            return

        buf  = bytearray()
        t0   = time.time()

        try:
            while not self._stop.is_set():
                chunk = fd.read(self.PIPE_READ_SIZE)
                if not chunk:
                    break
                buf.extend(chunk)
                if time.time() - t0 >= self.seg_duration:
                    if buf:
                        self._write_seg(bytes(buf))
                        buf = bytearray()
                    t0 = time.time()
        finally:
            fd.close()
            if buf and not self._stop.is_set():
                self._write_seg(bytes(buf))

    def _write_seg(self, data):
        if len(data) < 8192:
            return
        path = self.seg_path(self.seg_index)
        try:
            with open(path, 'wb') as f:
                f.write(data)
            self.segments.append((self.seg_index, path, time.time()))
            self.seg_index += 1
            if len(self.segments) > PLAYLIST_SIZE + 1:
                self.segments = self.segments[-(PLAYLIST_SIZE + 1):]
            self._write_playlist()
        except Exception as e:
            print('[IPTVWebPlayer] Write seg error: ' + str(e))

    def _write_playlist(self):
        active    = self.segments[-PLAYLIST_SIZE:]
        first_seq = active[0][0] if active else 0
        lines = [
            '#EXTM3U',
            '#EXT-X-VERSION:3',
            '#EXT-X-TARGETDURATION:' + str(self.seg_duration + 1),
            '#EXT-X-MEDIA-SEQUENCE:' + str(first_seq),
        ]
        for idx, _path, _t in active:
            slot = idx % (PLAYLIST_SIZE + 1)
            lines.append('#EXTINF:' + str(float(self.seg_duration)) + ',')
            lines.append('/hls/' + self.stream_id + '_ring%02d.ts' % slot)
        tmp = self.playlist + '.tmp'
        with open(tmp, 'w') as f:
            f.write('\n'.join(lines) + '\n')
        os.rename(tmp, self.playlist)

    def cleanup(self):
        for slot in range(PLAYLIST_SIZE + 1):
            p = os.path.join(HLS_DIR, self.stream_id + '_ring%02d.ts' % slot)
            try:
                if os.path.exists(p): os.unlink(p)
            except Exception: pass
        for p in [self.playlist, self.playlist + '.tmp', self.pipe_path]:
            try:
                if os.path.exists(p): os.unlink(p)
            except Exception: pass
        self.segments = []


# ── Stream-Manager ────────────────────────────────────────────────────────────

_streams_lock = threading.Lock()
_streams      = {}   # stream_id -> {process, segmenter, last_access, ...}


def stream_id(ref):
    return hashlib.md5(ref.encode()).hexdigest()[:8]


def get_or_create_stream(ref, quality='balanced'):
    preset = QUALITY_PRESETS.get(quality, QUALITY_PRESETS['balanced'])
    # hw_transcode Modus: Port 8002 direkt als Streamquelle
    hw = (quality == 'hw_transcode')
    sid = stream_id(ref + ':' + quality)
    with _streams_lock:
        if sid in _streams:
            _streams[sid]['last_access'] = time.time()
            return sid, _streams[sid]['playlist']

    # Alte Dateien aufräumen
    _cleanup_files(sid)

    seg = Segmenter(sid, seg_duration=preset['seg_duration'])
    seg.create_pipe()

    stream_url = build_stream_url(ref, hw=hw)
    cmd        = build_ffmpeg_cmd(stream_url, seg.pipe_path, hw=hw)
    log_path   = os.path.join(HLS_DIR, 'logs', sid + '_ffmpeg.log')

    try:
        with open(log_path, 'w') as log_f:
            proc = subprocess.Popen(
                cmd,
                stdout=log_f,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
            )
    except Exception as e:
        seg.cleanup()
        raise RuntimeError('ffmpeg start failed: ' + str(e))

    seg.start()

    with _streams_lock:
        _streams[sid] = {
            'process':     proc,
            'segmenter':   seg,
            'last_access': time.time(),
            'playlist':    'live_' + sid + '.m3u8',
            'ref':         ref,
        }

    print('[IPTVWebPlayer] Stream ' + sid + ' started (PID ' + str(proc.pid) + ')')

    # Warten bis erste Playlist da ist (max 30s)
    playlist_path = os.path.join(HLS_DIR, 'live_' + sid + '.m3u8')
    for _ in range(300):
        if os.path.exists(playlist_path):
            break
        if proc.poll() is not None:
            _stop_stream(sid)
            raise RuntimeError('ffmpeg exited with code ' + str(proc.returncode))
        time.sleep(0.1)
    else:
        _stop_stream(sid)
        raise RuntimeError('Timeout: stream did not start within 30s')

    return sid, 'live_' + sid + '.m3u8'


def _stop_stream(sid):
    with _streams_lock:
        s = _streams.pop(sid, None)
    if not s:
        return
    s['segmenter'].stop()
    proc = s['process']
    if proc.poll() is None:
        proc.terminate()
        try: proc.wait(timeout=3)
        except subprocess.TimeoutExpired: proc.kill()
    s['segmenter'].cleanup()
    print('[IPTVWebPlayer] Stream ' + sid + ' stopped')


def _cleanup_files(sid):
    for f in os.listdir(HLS_DIR):
        if f.startswith(sid):
            try: os.unlink(os.path.join(HLS_DIR, f))
            except Exception: pass


def _cleanup_loop():
    while True:
        time.sleep(30)
        now = time.time()
        with _streams_lock:
            stale = [sid for sid, s in _streams.items()
                     if now - s['last_access'] > INACTIVITY
                     or s['process'].poll() is not None]
        for sid in stale:
            _stop_stream(sid)


# ── Enigma2 API ───────────────────────────────────────────────────────────────

def e2_get(path):
    url = 'http://localhost:' + str(E2_WEB) + path
    req = urllib.request.Request(url, headers={'User-Agent': 'IPTVWebPlayer'})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode('utf-8'))


def get_bouquets():
    data = e2_get('/api/getservices')
    return [{'name': s['servicename'], 'ref': s['servicereference']}
            for s in data.get('services', [])]


def get_channels(ref):
    encoded = urllib.parse.quote(ref, safe='')
    data    = e2_get('/api/getservices?sRef=' + encoded)
    out     = []
    for s in data.get('services', []):
        r = s.get('servicereference', '')
        if r and not r.startswith('1:64:') and '::' not in r:
            out.append({'name': s.get('servicename', 'Unbekannt'), 'ref': r})
    return out


# ── HTML ──────────────────────────────────────────────────────────────────────

HTML = r"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>IPTV</title>
<script src="https://cdn.jsdelivr.net/npm/hls.js@latest/dist/hls.min.js"></script>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { background: #0d0d0d; color: #f0f0f0; font-family: sans-serif; height: 100vh; display: flex; flex-direction: column; overflow: hidden; }

#bouquet-bar { display: none; gap: 0.4rem; padding: 0.5rem 1rem; background: #111; border-bottom: 1px solid #2a2a2a; flex-shrink: 0; flex-wrap: wrap; align-items: center; }
#bouquet-bar span { font-size: 0.8rem; color: #555; margin-right: 0.3rem; }
.bq-btn { background: #1a1a1a; border: 1px solid #2a2a2a; border-radius: 3px; color: #aaa; padding: 0.3rem 0.8rem; font-size: 0.85rem; cursor: pointer; }
.bq-btn:hover { border-color: #00cc88; color: #00cc88; }
.bq-btn.active { background: #003322; border-color: #00cc88; color: #00cc88; }

#main { flex: 1; display: flex; overflow: hidden; }
#list { width: 300px; flex-shrink: 0; display: flex; flex-direction: column; border-right: 1px solid #2a2a2a; background: #111; overflow: hidden; transition: width 0.25s ease, opacity 0.25s ease; }
#list.hidden { width: 0; opacity: 0; border-right: none; pointer-events: none; }
#search { background: #1a1a1a; border: none; border-bottom: 1px solid #2a2a2a; padding: 0.7rem 1rem; color: #f0f0f0; font-size: 0.9rem; outline: none; flex-shrink: 0; width: 100%; }
#channels { flex: 1; overflow-y: auto; }
.ch { padding: 0.65rem 1rem; cursor: pointer; border-bottom: 1px solid #1a1a1a; font-size: 0.9rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ch:hover { background: #1e1e1e; }
.ch.active { background: #003322; color: #00cc88; border-left: 3px solid #00cc88; padding-left: calc(1rem - 3px); }

#right { flex: 1; display: flex; flex-direction: column; overflow: hidden; min-width: 0; }
#video-area { flex: 1; background: #000; display: flex; align-items: center; justify-content: center; position: relative; }
video { width: 100%; height: 100%; display: block; }
#placeholder { color: #444; font-size: 1rem; text-align: center; line-height: 2.2; }
#toggle-list { position: absolute; top: 50%; left: 0; transform: translateY(-50%); z-index: 10; background: rgba(0,0,0,0.7); border: 1px solid #333; border-left: none; border-radius: 0 6px 6px 0; color: #aaa; font-size: 1.1rem; width: 22px; height: 56px; cursor: pointer; display: flex; align-items: center; justify-content: center; user-select: none; }
#toggle-list:hover { background: rgba(0,204,136,0.2); color: #00cc88; }
#now { position: absolute; top: 0.8rem; left: 0.8rem; background: rgba(0,0,0,0.75); border: 1px solid #00cc88; border-radius: 3px; padding: 0.3rem 0.7rem; font-size: 0.85rem; color: #00cc88; display: none; }
#loading { position: absolute; inset: 0; background: rgba(0,0,0,0.6); display: none; align-items: center; justify-content: center; flex-direction: column; gap: 1rem; }
#loading.show { display: flex; }
.spinner { width: 40px; height: 40px; border: 3px solid rgba(0,204,136,0.2); border-top-color: #00cc88; border-radius: 50%; animation: spin 0.8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
#msg { position: absolute; bottom: 0.8rem; left: 50%; transform: translateX(-50%); background: rgba(0,0,0,0.75); border-radius: 3px; padding: 0.3rem 0.8rem; font-size: 0.85rem; color: #aaa; display: none; white-space: nowrap; }
#msg.show { display: block; }

#url-bar { flex-shrink: 0; display: none; align-items: center; gap: 0.5rem; padding: 0.4rem 1rem; background: #0d0d0d; border-top: 1px solid #1e1e1e; font-size: 0.8rem; }
#url-bar span { color: #444; white-space: nowrap; }
#url-text { flex: 1; background: #111; border: 1px solid #222; border-radius: 3px; padding: 0.3rem 0.6rem; color: #555; font-family: monospace; font-size: 0.78rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; cursor: text; user-select: all; }
#url-text:hover { color: #888; border-color: #333; }
#copy-btn { background: #1a1a1a; border: 1px solid #2a2a2a; border-radius: 3px; color: #555; font-size: 0.78rem; padding: 0.3rem 0.7rem; cursor: pointer; }
#copy-btn:hover { color: #00cc88; border-color: #00cc88; }
</style>
</head>
<body>
<div id="top-bar" style="display:flex;gap:0.5rem;padding:0.5rem 1rem;background:#1a1a1a;border-bottom:1px solid #2a2a2a;flex-shrink:0;align-items:center;">
  <span style="font-size:0.8rem;color:#555;">Qualität:</span>
  <select id="quality-select" onchange="onQualityChange()" style="background:#0d0d0d;border:1px solid #333;border-radius:4px;padding:0.4rem 0.7rem;color:#f0f0f0;font-size:0.85rem;outline:none;cursor:pointer;">
    <option value="hw_transcode">Hardware-Transcode (H.264)</option>
    <option value="low_latency">Original Niedrige Latenz (1s)</option>
    <option value="balanced" selected>Original Ausgewogen (2s)</option>
    <option value="stable">Original Stabil (4s)</option>
  </select>
</div>
<div id="bouquet-bar"><span>Bouquet:</span></div>
<div id="main">
  <div id="list">
    <input id="search" type="text" placeholder="Sender suchen…" oninput="filterChannels(this.value)" />
    <div id="channels"></div>
  </div>
  <div id="right">
    <div id="video-area">
      <button id="toggle-list" onclick="toggleList()">&#9664;</button>
      <div id="placeholder">Lade Senderliste…</div>
      <video id="v" controls autoplay style="display:none"></video>
      <div id="now"></div>
      <div id="loading"><div class="spinner"></div><span style="color:#aaa;font-size:0.9rem">Starte Stream…</span></div>
      <div id="msg"></div>
    </div>
    <div id="url-bar">
      <span>HLS-URL:</span>
      <div id="url-text"></div>
      <button id="copy-btn" onclick="copyUrl()">Kopieren</button>
    </div>
  </div>
</div>
<script>
let all = [], filtered = [], cur = -1, listVisible = true, hls = null;

function onQualityChange() { if (cur >= 0) play(cur); }

function toggleList() {
  listVisible = !listVisible;
  document.getElementById('list').classList.toggle('hidden', !listVisible);
  document.getElementById('toggle-list').innerHTML = listVisible ? '&#9664;' : '&#9654;';
}

async function loadBouquets() {
  try {
    const r = await fetch('/api/bouquets');
    const bqs = await r.json();
    if (!bqs.length) { setPlaceholder('Keine Bouquets'); return; }
    renderBouquets(bqs);
    loadChannels(bqs[0].ref);
  } catch(e) { setPlaceholder('Fehler: ' + e.message); }
}

function renderBouquets(bqs) {
  const bar = document.getElementById('bouquet-bar');
  while (bar.children.length > 1) bar.removeChild(bar.lastChild);
  bqs.forEach((bq, i) => {
    const btn = document.createElement('button');
    btn.className = 'bq-btn' + (i === 0 ? ' active' : '');
    btn.textContent = bq.name;
    btn.onclick = () => {
      document.querySelectorAll('.bq-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      loadChannels(bq.ref);
    };
    bar.appendChild(btn);
  });
  bar.style.display = 'flex';
}

async function loadChannels(ref) {
  try {
    const r = await fetch('/api/channels?ref=' + encodeURIComponent(ref));
    const chs = await r.json();
    if (!chs.length) { setPlaceholder('Keine Sender'); return; }
    all = chs; filtered = [...chs]; cur = -1;
    document.getElementById('search').value = '';
    renderList();
    setPlaceholder(filtered.length + ' Sender — Antippen zum Starten');
  } catch(e) { showMsg('Fehler: ' + e.message); }
}

function renderList() {
  const div = document.getElementById('channels');
  div.innerHTML = '';
  filtered.forEach((ch, i) => {
    const el = document.createElement('div');
    el.className = 'ch' + (i === cur ? ' active' : '');
    el.textContent = (i+1) + '. ' + ch.name;
    el.onclick = () => play(i);
    div.appendChild(el);
  });
}

function filterChannels(q) {
  q = q.toLowerCase();
  filtered = q ? all.filter(c => c.name.toLowerCase().includes(q)) : [...all];
  cur = -1; renderList();
}

async function play(i) {
  cur = i;
  const ch = filtered[i];
  const v = document.getElementById('v');

  document.getElementById('placeholder').style.display = 'none';
  document.getElementById('loading').classList.add('show');
  v.style.display = 'block';

  if (hls) { hls.destroy(); hls = null; }
  v.pause(); v.removeAttribute('src'); v.load();

  try {
    const quality = document.getElementById('quality-select').value;
    const r = await fetch('/api/start?ref=' + encodeURIComponent(ch.ref) + '&quality=' + quality);
    if (!r.ok) throw new Error('HTTP ' + r.status + ': ' + await r.text());
    const data = await r.json();
    const hlsUrl = '/hls/' + data.playlist;

    document.getElementById('url-bar').style.display = 'flex';
    document.getElementById('url-text').textContent = window.location.origin + hlsUrl;

    if (Hls.isSupported()) {
      hls = new Hls({
        liveSyncDurationCount: 2,
        liveMaxLatencyDurationCount: 5,
        manifestLoadingMaxRetry: 10,
        manifestLoadingRetryDelay: 500,
        fragLoadingMaxRetry: 10,
        levelLoadingMaxRetry: 10,
        liveSyncOnStallEnabled: true,
        maxLiveSyncPlaybackRate: 1.5,
      });
      hls.loadSource(hlsUrl);
      hls.attachMedia(v);
      hls.on(Hls.Events.MANIFEST_PARSED, () => {
        document.getElementById('loading').classList.remove('show');
        v.play().catch(()=>{});
      });
      hls.on(Hls.Events.ERROR, (_, d) => {
        if (d.fatal) {
          document.getElementById('loading').classList.remove('show');
          showMsg('Stream-Fehler: ' + d.type);
        }
      });
    } else if (v.canPlayType('application/vnd.apple.mpegurl')) {
      v.src = hlsUrl;
      v.oncanplay = () => { document.getElementById('loading').classList.remove('show'); v.play().catch(()=>{}); };
    }
  } catch(e) {
    document.getElementById('loading').classList.remove('show');
    showMsg('Fehler: ' + e.message);
  }

  document.getElementById('now').style.display = 'block';
  document.getElementById('now').textContent = ch.name;
  document.title = ch.name + ' — IPTV';
  renderList();
  document.querySelectorAll('.ch')[i]?.scrollIntoView({block:'nearest'});
}

function copyUrl() {
  navigator.clipboard.writeText(document.getElementById('url-text').textContent)
    .then(() => { const b = document.getElementById('copy-btn'); b.textContent='✓'; setTimeout(()=>b.textContent='Kopieren',2000); });
}
function showMsg(t, ms=3000) {
  const el = document.getElementById('msg');
  el.textContent = t; el.classList.add('show');
  if (ms) setTimeout(() => el.classList.remove('show'), ms);
}
function setPlaceholder(t) {
  const el = document.getElementById('placeholder');
  el.style.display = 'block'; el.textContent = t;
}

document.addEventListener('keydown', e => {
  if (e.target.tagName === 'INPUT') return;
  if (e.key === 'ArrowDown') play(Math.min(cur+1, filtered.length-1));
  if (e.key === 'ArrowUp')   play(Math.max(cur-1, 0));
  if (e.key === 'Escape' || e.key === 'Tab') toggleList();
});
window.addEventListener('load', loadBouquets);
</script>
</body>
</html>
"""


# ── HTTP Handler ──────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        if parsed.path == '/favicon.ico':
            self.send_response(204); self.end_headers()

        elif parsed.path in ('/', '/index.html'):
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(HTML.encode('utf-8'))

        elif parsed.path == '/api/bouquets':
            try: self.json_ok(get_bouquets())
            except Exception as e: self.json_error(str(e))

        elif parsed.path == '/api/channels':
            ref = params.get('ref', [''])[0]
            try: self.json_ok(get_channels(ref))
            except Exception as e: self.json_error(str(e))

        elif parsed.path == '/api/start':
            ref     = params.get('ref', [''])[0]
            quality = params.get('quality', ['balanced'])[0]
            if quality not in QUALITY_PRESETS:
                quality = 'balanced'
            if not ref:
                self.send_response(400); self.end_headers()
                self.wfile.write(b'Missing ref'); return
            try:
                sid, playlist = get_or_create_stream(ref, quality)
                self.json_ok({'id': sid, 'playlist': playlist})
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'text/plain')
                self.end_headers()
                self.wfile.write(str(e).encode())

        elif parsed.path.startswith('/hls/'):
            filename = os.path.basename(parsed.path)
            filepath = os.path.join(HLS_DIR, filename)

            # last_access aktualisieren
            if filename.startswith('live_') and filename.endswith('.m3u8'):
                sid = filename[5:-5]
                with _streams_lock:
                    if sid in _streams:
                        _streams[sid]['last_access'] = time.time()

            if not os.path.exists(filepath):
                self.send_response(404); self.end_headers(); return

            ct = 'application/vnd.apple.mpegurl' if filename.endswith('.m3u8') else 'video/mp2t'
            with open(filepath, 'rb') as f:
                data = f.read()
            self.send_response(200)
            self.send_header('Content-Type', ct)
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(data)

        else:
            self.send_response(404); self.end_headers()

    def json_ok(self, data):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(body)

    def json_error(self, msg):
        self.send_response(500)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps({'error': msg}).encode())

    def log_message(self, fmt, *args):
        pass


# ── Server ────────────────────────────────────────────────────────────────────

class IPTVServer:

    def __init__(self):
        self._server = None
        self._thread = None

    def start(self):
        import socket, time as _time

        # Alte Session-Dateien aufräumen
        for f in os.listdir(HLS_DIR):
            if f.endswith('.ts') or f.endswith('.m3u8') or f.endswith('_pipe'):
                try: os.unlink(os.path.join(HLS_DIR, f))
                except Exception: pass

        # Port freimachen
        try:
            t = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            t.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            t.bind(('0.0.0.0', PORT)); t.close()
        except OSError:
            os.system('fuser -k ' + str(PORT) + '/tcp 2>/dev/null')
            _time.sleep(1)

        self._server = ThreadingHTTPServer(('0.0.0.0', PORT), Handler)
        self._server.socket.setsockopt(
            __import__('socket').SOL_SOCKET,
            __import__('socket').SO_SNDBUF, 524288)

        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

        threading.Thread(target=_cleanup_loop, daemon=True).start()

        print('[IPTVWebPlayer] Server läuft auf Port ' + str(PORT))
        print('[IPTVWebPlayer] Webplayer: http://<box-ip>:' + str(PORT) + '/')

    def stop(self):
        with _streams_lock:
            sids = list(_streams.keys())
        for sid in sids:
            _stop_stream(sid)
        if self._server:
            self._server.shutdown()
        print('[IPTVWebPlayer] Server gestoppt')
