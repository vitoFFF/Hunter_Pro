#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WildTrack: ქმნის ან უსაფრთხოდ ანახლებს worker.js, .assetsignore და wrangler.jsonc ფაილებს
Cloudflare Workers + Static Assets-ზე /api/gps-ის გასაშვებად.
"""

import json
import re
import shutil
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


WORKER_JS = r"""// Cloudflare Worker + Static Assets: /api/gps + env.ASSETS

const SUPABASE_URL_DEFAULT = 'https://tfwcqwxnbxzijuzgnbso.supabase.co';
const SUPABASE_ANON_DEFAULT =
  'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InRmd2Nxd3huYnh6aWp1emduYnNvIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODk3NDA1NjksImV4cCI6MjEwNTMxNjU2OX0.tvLfMZJNVAPn3_YDF6_MljN66MHGOUgzg1KU3VBNto4';

const UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36';

let cachedCookie = '';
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
      headers: {
        Authorization: `Bearer ${token}`,
        apikey: sbAnon,
      },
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
  return Array.from(jar.entries())
    .map(([k, v]) => `${k}=${v}`)
    .join('; ');
}

async function refreshIcarSession(loginUrl) {
  const jar = new Map();
  let url = loginUrl;

  for (let hop = 0; hop < 4; hop++) {
    const headers = { 'User-Agent': UA };
    if (jar.size > 0) headers.Cookie = jarToString(jar);

    const res = await fetch(url, {
      method: 'GET',
      redirect: 'manual',
      headers,
    });
    collectCookies(res, jar);

    if (res.status >= 300 && res.status < 400) {
      const loc = res.headers.get('location');
      if (!loc) break;
      url = new URL(loc, url).toString();
    } else {
      break;
    }
  }
  return jarToString(jar);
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

async function fetchIcarDevices(userId, cookie, loginUrl) {
  const headers = {
    'Content-Type': 'application/json; charset=utf-8',
    Accept: 'application/json, text/javascript, */*; q=0.01',
    'X-Requested-With': 'XMLHttpRequest',
    Origin: 'http://www.icargps.net',
    Referer: loginUrl,
    'User-Agent': UA,
  };
  if (cookie) headers.Cookie = cookie;

  const res = await fetch('http://www.icargps.net/Ajax/DevicesAjax.asmx/GetDevicesByUserID', {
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

  if (res.status >= 300) throw new Error('SESSION_EXPIRED');
  const ct = res.headers.get('content-type') || '';
  if (!ct.includes('json')) throw new Error('SESSION_EXPIRED');

  const outer = await res.json();
  if (!outer || !outer.d || !String(outer.d).includes('devices')) {
    throw new Error('SESSION_EXPIRED');
  }

  const inner = parseIcarLooseObject(outer.d);
  return normalizeDevices(inner.devices || []);
}

async function handleGpsApi(request, env) {
  if (request.method === 'OPTIONS') return new Response(null, { status: 204 });
  if (request.method !== 'GET' && request.method !== 'POST') {
    return jsonResponse({ error: 'Method not allowed' }, 405);
  }

  const okUser = await verifyWildTrackUser(request, env);
  if (!okUser) return jsonResponse({ error: 'Unauthorized' }, 401);

  const loginUrl = (env.ICAR_LOGIN_URL || '').trim();
  if (!loginUrl) {
    return jsonResponse({ error: 'ICAR_LOGIN_URL secret not configured in Cloudflare' }, 500);
  }

  let userId = (env.ICAR_USER_ID || '').trim();
  if (!userId) {
    try {
      userId = new URL(loginUrl).searchParams.get('id') || '';
    } catch {}
  }
  if (!userId) return jsonResponse({ error: 'ICAR_USER_ID missing' }, 500);

  const now = Date.now();
  if (cachedDevices && now - cachedAt < CACHE_TTL_MS) {
    return jsonResponse({ devices: cachedDevices, cached: true, fetchedAt: cachedAt });
  }

  try {
    if (!cachedCookie) {
      cachedCookie = await refreshIcarSession(loginUrl);
    }

    let devices;
    try {
      devices = await fetchIcarDevices(userId, cachedCookie, loginUrl);
    } catch (e) {
      if (e.message === 'SESSION_EXPIRED') {
        cachedCookie = await refreshIcarSession(loginUrl);
        devices = await fetchIcarDevices(userId, cachedCookie, loginUrl);
      } else {
        throw e;
      }
    }

    cachedDevices = devices;
    cachedAt = Date.now();
    return jsonResponse({ devices, cached: false, fetchedAt: cachedAt });
  } catch (err) {
    return jsonResponse(
      { error: 'ICAR fetch failed: ' + (err && err.message ? err.message : String(err)) },
      502
    );
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === '/api/gps' || url.pathname === '/api/gps/') {
      return handleGpsApi(request, env);
    }
    return env.ASSETS.fetch(request);
  },
};
"""

ASSETS_IGNORE_REQUIRED = [
    "worker.js",
    "wrangler.jsonc",
    "wrangler.toml",
    "functions",
    "tools",
    "*.py",
    "*.bak",
    "*.sql",
    "daculi_teritoriebi.geojson",
    ".git",
]


def strip_jsonc(text: str) -> str:
    comment_re = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*[\s\S]*?\*/')
    no_comments = comment_re.sub(lambda m: m.group(1) if m.group(1) else "", text)
    trailing_re = re.compile(r'("(?:\\.|[^"\\])*")|,\s*([}\]])')
    return trailing_re.sub(lambda m: m.group(1) if m.group(1) else m.group(2), no_comments)


def ensure_wrangler_jsonc():
    toml_path = Path("wrangler.toml")
    if toml_path.is_file():
        print("! გაფრთხილება: საქაღალდეში არის wrangler.toml. Cloudflare-ზე wrangler.jsonc და wrangler.toml ერთად კონფლიქტს იწვევს — სჯობს wrangler.toml წაშალოთ/გადაარქვათ.")

    path = Path("wrangler.jsonc")
    cfg = {}
    existed = path.is_file()
    if existed:
        raw = path.read_text(encoding="utf-8")
        try:
            parsed = json.loads(strip_jsonc(raw))
            if isinstance(parsed, dict):
                cfg = parsed
        except Exception as exc:
            raise RuntimeError(f"არსებული wrangler.jsonc ვერ დაიპარსა: {exc}")
        bak = Path("wrangler.jsonc.bak")
        if not bak.exists():
            shutil.copy2(path, bak)
            print(f"+ შეიქმნა სარეზერვო ასლი: {bak.name}")

    cfg.setdefault("name", "wildtrack")
    cfg["main"] = "./worker.js"
    cfg.setdefault("compatibility_date", "2026-12-14")

    assets = cfg.get("assets")
    if not isinstance(assets, dict):
        assets = {}
    assets.setdefault("directory", "./")
    assets["binding"] = "ASSETS"
    rwf = assets.get("run_worker_first")
    if isinstance(rwf, list):
        if "/api/*" not in rwf:
            rwf.append("/api/*")
        assets["run_worker_first"] = rwf
    elif rwf is not True:
        assets["run_worker_first"] = ["/api/*"]
    cfg["assets"] = assets

    path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"+ {'განახლდა' if existed else 'შეიქმნა'}: wrangler.jsonc")


def ensure_assetsignore():
    path = Path(".assetsignore")
    existed = path.is_file()
    lines = []
    if existed:
        bak = Path(".assetsignore.bak")
        if not bak.exists():
            shutil.copy2(path, bak)
            print(f"+ შეიქმნა სარეზერვო ასლი: {bak.name}")
        lines = path.read_text(encoding="utf-8").splitlines()

    existing_norm = {line.strip() for line in lines if line.strip() and not line.strip().startswith("#")}
    added = 0
    for item in ASSETS_IGNORE_REQUIRED:
        if item not in existing_norm:
            lines.append(item)
            existing_norm.add(item)
            added += 1

    content = "\n".join(lines).rstrip() + "\n"
    path.write_text(content, encoding="utf-8")
    print(f"+ {'განახლდა' if existed else 'შეიქმნა'}: .assetsignore (+{added} ჩანაწერი)")


def ensure_worker_js():
    path = Path("worker.js")
    if path.is_file():
        old = path.read_text(encoding="utf-8")
        if "handleGpsApi" in old and "parseIcarLooseObject" in old:
            print("= worker.js უკვე განახლებულია.")
            return
        bak = Path("worker.js.bak")
        if not bak.exists():
            shutil.copy2(path, bak)
            print(f"+ შეიქმნა სარეზერვო ასლი: {bak.name}")
        path.write_text(WORKER_JS, encoding="utf-8")
        print("+ განახლდა: worker.js")
    else:
        path.write_text(WORKER_JS, encoding="utf-8")
        print("+ შეიქმნა: worker.js")


def main():
    ensure_wrangler_jsonc()
    ensure_assetsignore()
    ensure_worker_js()
    print("\nშემდეგი ნაბიჯები:")
    print("1. git add wrangler.jsonc .assetsignore worker.js index.html assets/")
    print('2. git commit -m "Configure Worker script with static assets and ICAR GPS"')
    print("3. git push")
    print("4. Cloudflare-ზე Active გახდომის შემდეგ -> Settings -> Variables and secrets -> დაამატეთ ICAR_LOGIN_URL")


if __name__ == "__main__":
    main()