// Cloudflare Worker + Static Assets: /api/gps (auto-login icargps.net) + env.ASSETS

const SUPABASE_URL_DEFAULT = 'https://tfwcqwxnbxzijuzgnbso.supabase.co';
const SUPABASE_ANON_DEFAULT =
  'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InRmd2Nxd3huYnh6aWp1emduYnNvIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODk3NDA1NjksImV4cCI6MjEwNTMxNjU2OX0.tvLfMZJNVAPn3_YDF6_MljN66MHGOUgzg1KU3VBNto4';

const ICAR_BASE = 'http://www.icargps.net';
const UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36';

let cachedCookie = '';
let cachedUserId = '';
let cachedReferer = `${ICAR_BASE}/map.aspx`;
let cachedDebug = '';
let lastRawD = '';
let cachedDevices = null;
let cachedAt = 0;
const CACHE_TTL_MS = 8000;
const verifiedTokens = new Map();

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
    },
  });
}

async function verifyWildTrackUser(request, env) {
  const auth = request.headers.get('Authorization') || '';
  const token = auth.replace(/^Bearer\s+/i, '').trim();
  if (!token) return false;

  const now = Date.now();
  const cachedExp = verifiedTokens.get(token);
  if (cachedExp && now < cachedExp) return true;

  const sbUrl = (env.SUPABASE_URL || SUPABASE_URL_DEFAULT).replace(/\/+$/, '');
  const sbAnon = env.SUPABASE_ANON_KEY || SUPABASE_ANON_DEFAULT;

  try {
    const res = await fetch(`${sbUrl}/auth/v1/user`, {
      method: 'GET',
      headers: { Authorization: `Bearer ${token}`, apikey: sbAnon },
    });
    if (!res.ok) return false;
    verifiedTokens.set(token, now + 60000);
    if (verifiedTokens.size > 100) {
      verifiedTokens.delete(verifiedTokens.keys().next().value);
    }
    return true;
  } catch {
    return false;
  }
}

function collectCookies(res, jar) {
  let list = [];
  if (typeof res.headers.getSetCookie === 'function') {
    list = res.headers.getSetCookie();
  } else {
    const single = res.headers.get('set-cookie');
    if (single) list = [single];
  }
  for (const raw of list) {
    const pair = String(raw).split(';')[0];
    const eq = pair.indexOf('=');
    if (eq > 0) {
      const k = pair.slice(0, eq).trim();
      const v = pair.slice(eq + 1).trim();
      if (k) jar.set(k, v);
    }
  }
}

function jarToString(jar) {
  return Array.from(jar.entries()).map(([k, v]) => `${k}=${v}`).join('; ');
}

function extractInputVal(html, name) {
  const r1 = new RegExp(`name=["']${name}["'][^>]*value=["']([^"']*)["']`, 'i');
  const m1 = html.match(r1);
  if (m1) return m1[1];
  const r2 = new RegExp(`value=["']([^"']*)["'][^>]*name=["']${name}["']`, 'i');
  const m2 = html.match(r2);
  return m2 ? m2[1] : '';
}

async function fetchWithJar(startUrl, jar, opts = {}) {
  let url = startUrl;
  let lastRes = null;
  let lastText = '';

  for (let hop = 0; hop < 5; hop++) {
    const headers = { 'User-Agent': UA, ...(opts.headers || {}) };
    if (jar.size > 0) headers.Cookie = jarToString(jar);

    const reqInit = {
      method: hop === 0 && opts.method ? opts.method : 'GET',
      redirect: 'manual',
      headers,
    };
    if (hop === 0 && opts.body !== undefined) {
      reqInit.body = opts.body;
    }

    const res = await fetch(url, reqInit);
    collectCookies(res, jar);
    lastRes = res;

    if (res.status >= 300 && res.status < 400) {
      const loc = res.headers.get('location');
      if (!loc) break;
      url = new URL(loc, url).toString();
    } else {
      lastText = await res.text();
      break;
    }
  }
  return { res: lastRes, text: lastText, finalUrl: url };
}

async function loginViaUrlGet(username, password, fallbackUserId) {
  const jar = new Map();
  jar.set('Language', 'lan=en-us');
  const url = `${ICAR_BASE}/UrlLoginGet.aspx?loginType=0&txtUserName=${encodeURIComponent(username)}&txtUserPassword=${encodeURIComponent(password)}`;
  const { res, text, finalUrl } = await fetchWithJar(url, jar);

  let userId = fallbackUserId || '';
  const m = (finalUrl + ' ' + text).match(/Monitor\.aspx\?[^'"\s>]*\bid=(\d+)/i);
  if (m) userId = m[1];

  const monMatch = text.match(/\/Monitor\.aspx\?[^'"\s;]+/i);
  if (monMatch) {
    const monUrl = new URL(monMatch[0], ICAR_BASE).toString();
    const mon = await fetchWithJar(monUrl, jar, { headers: { Referer: finalUrl } });
    const mapMatch = mon.text.match(/\/map\.aspx\?[^'"\s;]+/i);
    if (mapMatch) {
      const mapUrl = new URL(mapMatch[0], ICAR_BASE).toString();
      await fetchWithJar(mapUrl, jar, { headers: { Referer: monUrl } });
      cachedReferer = mapUrl;
    }
  }

  return {
    cookie: jarToString(jar),
    userId,
    debug: `urlGet=${res?.status},uid=${userId},cookies=[${Array.from(jar.keys()).join(',')}]`,
  };
}

async function loginViaWebForm(username, password, fallbackUserId) {
  const jar = new Map();
  jar.set('Language', 'lan=en-us');

  // 1. გარე ჩარჩოდან GUID-ის წამოღება (თუ არის)
  const outer = await fetchWithJar(`${ICAR_BASE}/index.aspx`, jar);
  const guidMatch = outer.text.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i);

  // 2. loginpage/icargps/index.aspx ფორმის ტოკენების წამოღება
  const loginPageUrl = `${ICAR_BASE}/loginpage/icargps/index.aspx?language=en-us`;
  const formPage = await fetchWithJar(loginPageUrl, jar, { headers: { Referer: `${ICAR_BASE}/index.aspx` } });

  const viewState = extractInputVal(formPage.text, '__VIEWSTATE');
  const viewGen = extractInputVal(formPage.text, '__VIEWSTATEGENERATOR');
  const eventVal = extractInputVal(formPage.text, '__EVENTVALIDATION');
  const hidGuid2 = (guidMatch && guidMatch[0]) || extractInputVal(formPage.text, 'hidYiwenGUID2');

  const formParams = new URLSearchParams();
  if (viewState) formParams.set('__VIEWSTATE', viewState);
  if (viewGen) formParams.set('__VIEWSTATEGENERATOR', viewGen);
  if (eventVal) formParams.set('__EVENTVALIDATION', eventVal);
  formParams.set('LType', '0');
  formParams.set('txtUserName', username);
  formParams.set('txtImeiNo', '');
  formParams.set('txtAccountPassword', password);
  formParams.set('txtImeiPassword', '');
  if (hidGuid2) formParams.set('hidYiwenGUID2', hidGuid2);
  formParams.set('btnLogin', 'Login');

  // 3. POST შესვლა
  const postRes = await fetchWithJar(loginPageUrl, jar, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded',
      Origin: ICAR_BASE,
      Referer: loginPageUrl,
    },
    body: formParams.toString(),
  });

  let userId = fallbackUserId || '';
  const monMatch = postRes.text.match(/\/Monitor\.aspx\?[^'"\s;]+/i);
  if (monMatch) {
    const monUrl = new URL(monMatch[0], ICAR_BASE).toString();
    const idM = monUrl.match(/\bid=(\d+)/i);
    if (idM) userId = idM[1];
    const mon = await fetchWithJar(monUrl, jar, { headers: { Referer: loginPageUrl } });
    const mapMatch = mon.text.match(/\/map\.aspx\?[^'"\s;]+/i);
    if (mapMatch) {
      const mapUrl = new URL(mapMatch[0], ICAR_BASE).toString();
      await fetchWithJar(mapUrl, jar, { headers: { Referer: monUrl } });
      cachedReferer = mapUrl;
    } else {
      cachedReferer = monUrl;
    }
  }

  return {
    cookie: jarToString(jar),
    userId,
    debug: `webForm=${postRes.res?.status},mon=${!!monMatch},uid=${userId},cookies=[${Array.from(jar.keys()).join(',')}]`,
  };
}

function parseIcarLooseObject(str) {
  const sanitized = String(str)
    .replace(/("(?:\\.|[^"\\])*")|([{,]\s*)([A-Za-z_$][A-Za-z0-9_$]*)\s*:/g, (match, strLit, prefix, key) => {
      if (strLit) return strLit;
      return `${prefix}"${key}":`;
    })
    .replace(/("(?:\\.|[^"\\])*")|,\s*([}\]])/g, (match, strLit, closer) => {
      if (strLit) return strLit;
      return closer;
    });
  return JSON.parse(sanitized);
}

function normalizeDevices(rawDevices) {
  return (rawDevices || [])
    .map((dev) => {
      const parts = String(dev.dataContext || '').split('-');
      const battRaw = parts.length >= 3 ? Number(parts[2]) : NaN;
      const battery = Number.isFinite(battRaw) ? Math.max(0, Math.min(100, battRaw)) : null;

      const lat = Number(dev.latitude);
      const lng = Number(dev.longitude);
      const speed = Number(dev.speed) || 0;
      const bearing = Number(dev.course) || 0;
      const distanceKm = dev.distance != null ? Number((Number(dev.distance) / 1000).toFixed(2)) : 0;
      const oflMin = dev.ofl != null && dev.ofl !== '' ? Number(dev.ofl) : null;
      const status = String(dev.status || '');
      const isOffline =
        status.toLowerCase() === 'offline' ||
        (Number.isFinite(oflMin) && oflMin > 15);

      let state = 'resting';
      if (isOffline) state = 'offline';
      else if (dev.isStop === 0 || speed > 1.5) state = 'running';

      return {
        icarId: String(dev.id),
        sn: String(dev.sn || dev.id),
        name: String(dev.name || dev.sn || dev.id),
        modelName: String(dev.modelName || 'IK122T'),
        lat: Number.isFinite(lat) ? lat : null,
        lng: Number.isFinite(lng) ? lng : null,
        speed,
        bearing,
        battery,
        distanceKm,
        status,
        isStop: Number(dev.isStop) === 1,
        stopTimeMinute: Number(dev.stopTimeMinute) || 0,
        oflMin,
        state,
        deviceUtcDate: dev.deviceUtcDate || null,
        serverUtcDate: dev.serverUtcDate || null,
      };
    })
    .filter((d) => d.lat !== null && d.lng !== null);
}

async function fetchIcarDevices(userId, cookie, referer) {
  const headers = {
    'Content-Type': 'application/json; charset=utf-8',
    Accept: 'application/json, text/javascript, */*; q=0.01',
    'X-Requested-With': 'XMLHttpRequest',
    Origin: ICAR_BASE,
    Referer: referer || `${ICAR_BASE}/map.aspx`,
    'User-Agent': UA,
  };
  if (cookie) headers.Cookie = cookie;

  const res = await fetch(`${ICAR_BASE}/Ajax/DevicesAjax.asmx/GetDevicesByUserID`, {
    method: 'POST',
    redirect: 'manual',
    headers,
    body: JSON.stringify({
      UserID: Number(userId),
      isFirst: true,
      TimeZones: '4:00',
      DeviceID: 0,
    }),
  });

  const ct = res.headers.get('content-type') || '';
  const rawText = await res.text();
  if (res.status !== 200) {
    const err = new Error(`apiStatus=${res.status}, body=${rawText.slice(0, 120)}`);
    err.isSession = true;
    throw err;
  }
  if (!ct.includes('json')) {
    const err = new Error(`notJson(${ct}), body=${rawText.slice(0, 120)}`);
    err.isSession = true;
    throw err;
  }

  const outer = JSON.parse(rawText);
  lastRawD = String(outer?.d || rawText);
  if (!outer || !outer.d || !String(outer.d).includes('devices')) {
    const err = new Error(`noDevices, d=${lastRawD.slice(0, 120)}`);
    err.isSession = true;
    throw err;
  }

  const inner = parseIcarLooseObject(outer.d);
  return normalizeDevices(inner.devices || []);
}

async function loginAndFetch(username, password, fallbackUid) {
  // 1. სწრაფი UrlLoginGet მცდელობა
  const s1 = await loginViaUrlGet(username, password, fallbackUid);
  cachedCookie = s1.cookie;
  cachedUserId = s1.userId || fallbackUid;
  cachedDebug = s1.debug;
  try {
    if (cachedUserId) {
      const d1 = await fetchIcarDevices(cachedUserId, cachedCookie, cachedReferer);
      if (d1.length > 0) return d1;
    }
  } catch (e1) {
    if (!e1.isSession) throw e1;
  }

  // 2. სრული WebForms POST შესვლა (ზუსტად როგორც ბრაუზერი)
  const s2 = await loginViaWebForm(username, password, fallbackUid);
  cachedCookie = s2.cookie;
  cachedUserId = s2.userId || fallbackUid;
  cachedDebug = s1.debug + ' -> ' + s2.debug;
  if (!cachedUserId) {
    throw new Error('Login did not return UserID');
  }
  return await fetchIcarDevices(cachedUserId, cachedCookie, cachedReferer);
}

async function handleGpsApi(request, env) {
  if (request.method === 'OPTIONS') return new Response(null, { status: 204 });
  if (request.method !== 'GET' && request.method !== 'POST') {
    return jsonResponse({ error: 'Method not allowed' }, 405);
  }

  const okUser = await verifyWildTrackUser(request, env);
  if (!okUser) return jsonResponse({ error: 'Unauthorized' }, 401);

  const username = (env.ICAR_USERNAME || '').trim();
  const password = (env.ICAR_PASSWORD || '').trim();
  if (!username || !password) {
    return jsonResponse({ error: 'ICAR_USERNAME / ICAR_PASSWORD secrets not set in Cloudflare' }, 500);
  }

  let fallbackUid = (env.ICAR_USER_ID || '').trim();
  if (!fallbackUid && env.ICAR_LOGIN_URL) {
    try {
      fallbackUid = new URL(env.ICAR_LOGIN_URL).searchParams.get('id') || '';
    } catch {}
  }

  const now = Date.now();
  if (cachedDevices && now - cachedAt < CACHE_TTL_MS) {
    return jsonResponse({ devices: cachedDevices, cached: true, fetchedAt: cachedAt });
  }

  try {
    let devices;
    if (cachedCookie && cachedUserId) {
      try {
        devices = await fetchIcarDevices(cachedUserId, cachedCookie, cachedReferer);
      } catch (e) {
        if (e.isSession) {
          devices = await loginAndFetch(username, password, fallbackUid);
        } else {
          throw e;
        }
      }
    } else {
      devices = await loginAndFetch(username, password, fallbackUid);
    }

    if (devices.length > 0) {
      cachedDevices = devices;
      cachedAt = Date.now();
      return jsonResponse({ devices, cached: false, fetchedAt: cachedAt });
    }
    return jsonResponse({
      devices: [],
      cached: false,
      debug: cachedDebug,
      rawD: lastRawD.slice(0, 500),
    });
  } catch (err) {
    return jsonResponse(
      { error: `${cachedDebug} | ${err && err.message ? err.message : String(err)}` },
      502
    );
  }
}


async function handleAiApi(request, env) {
  if (request.method === 'OPTIONS') return new Response(null, { status: 204 });
  if (request.method !== 'POST') {
    return jsonResponse({ error: 'Method not allowed' }, 405);
  }

  const okUser = await verifyWildTrackUser(request, env);
  if (!okUser) return jsonResponse({ error: 'Unauthorized' }, 401);

  let payload;
  try {
    payload = await request.json();
  } catch {
    return jsonResponse({ error: 'Invalid JSON body' }, 400);
  }

  const apiKey = (env.GROQ_API_KEY || '').trim();
  if (!apiKey) {
    return jsonResponse({ error: 'GROQ_API_KEY secret not set in Cloudflare' }, 500);
  }

  const rawMessages = Array.isArray(payload?.messages) ? payload.messages : null;
  if (!rawMessages || rawMessages.length === 0) {
    return jsonResponse({ error: 'messages array is required' }, 400);
  }

  // Groq Qwen 3.8 27B expects standard 'system' role (avoid 'developer' role)
  const normalizedMessages = rawMessages.map((m) => ({
    role: m?.role === 'developer' ? 'system' : (m?.role || 'user'),
    content: m?.content ?? '',
  }));

  const maxCompletionTokens = Math.min(
    Math.max(128, Number(payload?.max_completion_tokens ?? payload?.max_tokens) || 1200),
    4096
  );
  const temperature =
    typeof payload?.temperature === 'number' && Number.isFinite(payload.temperature)
      ? Math.min(Math.max(0, payload.temperature), 1.5)
      : 0.6;

  // Enforce single default LLM on Groq (even if an older cached client sends another model/provider)
  const forwardBody = {
    model: 'qwen/qwen3.8-27b',
    messages: normalizedMessages,
    temperature,
    max_completion_tokens: maxCompletionTokens,
    reasoning_effort: 'none',
  };

  try {
    const upRes = await fetch('https://api.groq.com/openai/v1/chat/completions', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${apiKey}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(forwardBody),
    });
    const text = await upRes.text();
    return new Response(text, {
      status: upRes.status,
      headers: {
        'Content-Type': upRes.headers.get('content-type') || 'application/json; charset=utf-8',
        'Cache-Control': 'no-store',
      },
    });
  } catch (err) {
    return jsonResponse({ error: 'AI upstream failed: ' + (err?.message || String(err)) }, 502);
  }
}

async function handleTtsApi(request, env) {
  if (request.method === 'OPTIONS') return new Response(null, { status: 204 });
  if (request.method !== 'POST') {
    return jsonResponse({ error: 'Method not allowed' }, 405);
  }

  const okUser = await verifyWildTrackUser(request, env);
  if (!okUser) return jsonResponse({ error: 'Unauthorized' }, 401);

  let payload;
  try {
    payload = await request.json();
  } catch {
    return jsonResponse({ error: 'Invalid JSON body' }, 400);
  }

  const apiKey = (env.BOSON_API_KEY || '').trim();
  if (!apiKey) {
    return jsonResponse({ error: 'BOSON_API_KEY secret not set in Cloudflare' }, 500);
  }

  const rawText = String(payload?.text || '').trim();
  if (!rawText) {
    return jsonResponse({ error: 'text is required' }, 400);
  }

  // Higgs TTS 3.1 supports up to 5,000 chars without streaming; trim safely
  const input = rawText.slice(0, 4500);
  const voice = (typeof payload?.voice === 'string' && payload.voice.trim())
    ? payload.voice.trim()
    : 'mary';

  try {
    const upRes = await fetch('https://api.boson.ai/v1/audio/speech', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${apiKey}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        model: 'higgs-tts-3.1',
        input,
        voice,
      }),
    });

    if (!upRes.ok) {
      const errText = await upRes.text().catch(() => '');
      return jsonResponse(
        { error: `Boson TTS (${upRes.status}): ${errText.slice(0, 200)}` },
        upRes.status >= 400 && upRes.status < 600 ? upRes.status : 502
      );
    }

    const audioBuf = await upRes.arrayBuffer();
    return new Response(audioBuf, {
      status: 200,
      headers: {
        'Content-Type': upRes.headers.get('content-type') || 'audio/mpeg',
        'Cache-Control': 'no-store',
      },
    });
  } catch (err) {
    return jsonResponse({ error: 'TTS upstream failed: ' + (err?.message || String(err)) }, 502);
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === '/api/gps' || url.pathname === '/api/gps/') {
      return handleGpsApi(request, env);
    }
    if (url.pathname === '/api/ai' || url.pathname === '/api/ai/') {
      return handleAiApi(request, env);
    }
    if (url.pathname === '/api/tts' || url.pathname === '/api/tts/') {
      return handleTtsApi(request, env);
    }
    const assetRes = await env.ASSETS.fetch(request);
    const p = url.pathname;
    if (
      (p === '/' || p === '/index.html' || p === '/sw.js' || p === '/manifest.json') &&
      assetRes.status === 200
    ) {
      const nextHeaders = new Headers(assetRes.headers);
      nextHeaders.set('Cache-Control', 'no-cache, max-age=0, must-revalidate');
      if (p === '/manifest.json') {
        nextHeaders.set('Content-Type', 'application/manifest+json; charset=utf-8');
      }
      return new Response(assetRes.body, {
        status: assetRes.status,
        statusText: assetRes.statusText,
        headers: nextHeaders,
      });
    }
    return assetRes;
  },
};
