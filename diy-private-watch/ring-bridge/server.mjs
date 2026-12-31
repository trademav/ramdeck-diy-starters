import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import { fileURLToPath } from 'node:url';
import { RingApi } from 'ring-client-api';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const TOKEN_PATH = process.env.RING_BRIDGE_TOKEN_PATH
  ? path.resolve(process.env.RING_BRIDGE_TOKEN_PATH)
  : path.join(__dirname, 'token.json');
const HOST = process.env.RING_BRIDGE_HOST || '127.0.0.1';
const PORT = Number(process.env.RING_BRIDGE_PORT || 8769);
const CACHE_TTL_MS = Number(process.env.RING_BRIDGE_CACHE_MS || 8000);
const SNAP_TIMEOUT_MS = Number(process.env.RING_BRIDGE_SNAP_TIMEOUT_MS || 9000);
const STALE_FALLBACK_MS = Number(process.env.RING_BRIDGE_STALE_FALLBACK_MS || 30000);

let ringApi = null;
let lastTokenRaw = '';
let connecting = false;
let lastAuthError = '';
let camerasById = new Map();
const snapshotCache = new Map();
const inFlightSnaps = new Map();
const motionTimestamps = new Map();

function writeTokenAtomic(refreshToken) {
  fs.mkdirSync(path.dirname(TOKEN_PATH), { recursive: true });
  const tmp = `${TOKEN_PATH}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify({ refreshToken, updatedAt: new Date().toISOString() }, null, 2), 'utf8');
  fs.renameSync(tmp, TOKEN_PATH);
  lastTokenRaw = JSON.stringify({ refreshToken });
}

function readTokenFile() {
  if (!fs.existsSync(TOKEN_PATH)) return null;
  try {
    const raw = fs.readFileSync(TOKEN_PATH, 'utf8');
    const parsed = JSON.parse(raw);
    const token = String(parsed?.refreshToken || '').trim();
    return token ? { token, raw } : null;
  } catch (err) {
    lastAuthError = `Could not parse token file: ${err?.message || err}`;
    return null;
  }
}

async function fetchFreshSnapshot(camId, cam, force = false) {
  const cached = snapshotCache.get(camId);
  if (!force && cached && Date.now() - cached.ts < CACHE_TTL_MS) {
    return cached.buf;
  }
  if (inFlightSnaps.has(camId)) {
    return inFlightSnaps.get(camId);
  }
  const p = (async () => {
    let timer = null;
    const timeoutPromise = new Promise((_, reject) => {
      timer = setTimeout(() => {
        const err = new Error(`Ring snapshot timed out after ${SNAP_TIMEOUT_MS}ms`);
        err.code = 'SNAPSHOT_TIMEOUT';
        reject(err);
      }, SNAP_TIMEOUT_MS);
    });
    try {
      const buf = await Promise.race([cam.getSnapshot(), timeoutPromise]);
      if (!buf || !buf.length) {
        throw new Error('Ring returned an empty snapshot.');
      }
      snapshotCache.set(camId, { buf, ts: Date.now() });
      return buf;
    } finally {
      if (timer) clearTimeout(timer);
    }
  })();
  inFlightSnaps.set(camId, p);
  try {
    return await p;
  } catch (err) {
    if (!force && cached && Date.now() - cached.ts < STALE_FALLBACK_MS) {
      console.warn(`[ring-bridge] Serving recent cached snapshot for ${cam.name} after error: ${err?.message || err}`);
      return cached.buf;
    }
    throw err;
  } finally {
    inFlightSnaps.delete(camId);
  }
}

async function connectWithToken(token) {
  if (connecting) return;
  connecting = true;
  lastAuthError = '';
  try {
    if (ringApi) {
      try { ringApi.disconnect(); } catch {}
      ringApi = null;
      camerasById = new Map();
    }
    const api = new RingApi({
      refreshToken: token,
      cameraStatusPollingSeconds: 20,
    });
    api.onRefreshTokenUpdated.subscribe(({ newRefreshToken }) => {
      try {
        if (newRefreshToken) {
          writeTokenAtomic(newRefreshToken);
          console.log(`[ring-bridge] Refresh token rotated at ${new Date().toISOString()}`);
        }
      } catch (err) {
        console.error('[ring-bridge] Failed to persist rotated refresh token:', err?.message || err);
      }
    });
    const cams = await api.getCameras();
    const nextMap = new Map();
    for (const cam of cams) {
      const id = String(cam.id);
      nextMap.set(id, cam);
      if (cam.onNewNotification) {
        cam.onNewNotification.subscribe((notif) => {
          const kind = String(notif?.action || notif?.android_config?.category || '').toLowerCase();
          if (kind.includes('motion') || kind.includes('ding') || !kind) {
            motionTimestamps.set(id, Date.now());
            fetchFreshSnapshot(id, cam, true).catch((err) => {
              console.warn(`[ring-bridge] Motion snapshot failed for ${cam.name}:`, err?.message || err);
            });
          }
        });
      }
    }
    ringApi = api;
    camerasById = nextMap;
    console.log(`[ring-bridge] Connected! Discovered ${cams.length} Ring camera(s): ${cams.map((c) => c.name).join(', ') || '(none)'}`);
  } catch (err) {
    lastAuthError = String(err?.message || err);
    console.error('[ring-bridge] Connection error:', lastAuthError);
  } finally {
    connecting = false;
  }
}

function getCameraList() {
  return Array.from(camerasById.entries()).map(([id, cam]) => {
    const cached = snapshotCache.get(id);
    return {
      id,
      name: String(cam.name || `Ring ${id}`),
      model: String(cam.model || ''),
      is_doorbot: Boolean(cam.isDoorbot),
      last_snapshot_ts: cached ? Math.round(cached.ts / 1000) : null,
      last_motion_ts: motionTimestamps.has(id) ? Math.round(motionTimestamps.get(id) / 1000) : null,
      snapshot_url: `http://${HOST}:${PORT}/snapshot/${id}.jpg`,
    };
  });
}

async function pollTokenFile() {
  const tok = readTokenFile();
  if (!tok) {
    if (ringApi) {
      try { ringApi.disconnect(); } catch {}
      ringApi = null;
      camerasById = new Map();
      lastTokenRaw = '';
    }
    return;
  }
  const normalized = JSON.stringify({ refreshToken: tok.token });
  if (!ringApi && !connecting) {
    lastTokenRaw = normalized;
    await connectWithToken(tok.token);
  } else if (ringApi && normalized !== lastTokenRaw && !connecting) {
    lastTokenRaw = normalized;
    await connectWithToken(tok.token);
  }
}

function sendJson(res, code, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(code, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    'Content-Length': Buffer.byteLength(body),
  });
  res.end(body);
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', `http://${HOST}:${PORT}`);
  const pathname = url.pathname;

  if (pathname === '/health') {
    const authenticated = Boolean(ringApi);
    const cameras = getCameraList();
    sendJson(res, 200, {
      ok: authenticated,
      authenticated,
      connecting,
      camera_count: cameras.length,
      cameras,
      error: authenticated ? '' : (lastAuthError || 'Run "npm run auth" to link your Ring account.'),
    });
    return;
  }

  if (pathname === '/cameras') {
    sendJson(res, 200, {
      ok: Boolean(ringApi),
      authenticated: Boolean(ringApi),
      cameras: getCameraList(),
    });
    return;
  }

  const mSnap = pathname.match(/^\/snapshot\/([a-zA-Z0-9_-]+)\.jpg$/);
  if (mSnap) {
    if (!ringApi) {
      sendJson(res, 503, { ok: false, error: 'Ring bridge is not authenticated. Run "npm run auth" first.' });
      return;
    }
    const camId = mSnap[1];
    const cam = camerasById.get(camId);
    if (!cam) {
      sendJson(res, 404, { ok: false, error: `Unknown Ring camera id: ${camId}` });
      return;
    }
    try {
      const force = url.searchParams.get('fresh') === '1';
      const jpeg = await fetchFreshSnapshot(camId, cam, force);
      res.writeHead(200, {
        'Content-Type': 'image/jpeg',
        'Cache-Control': 'no-store',
        'Content-Length': jpeg.length,
      });
      res.end(jpeg);
    } catch (err) {
      const status = err?.code === 'SNAPSHOT_TIMEOUT' ? 504 : 502;
      console.warn(`[ring-bridge] Snapshot error for ${cam.name}:`, err?.message || err);
      sendJson(res, status, { ok: false, error: String(err?.message || err) });
    }
    return;
  }

  sendJson(res, 404, { ok: false, error: 'Not found' });
});

server.listen(PORT, HOST, () => {
  console.log(`[ring-bridge] Listening on http://${HOST}:${PORT}`);
  pollTokenFile();
  setInterval(pollTokenFile, 5000);
});
