#!/usr/bin/env python3
"""
WildTrack surgical updater:
- Switches /api/ai and #aiScreen to single default model: qwen/qwen3.8-27b on Groq
- Optimizes Georgian master prompt + image/history token pruning for Groq free-tier TPM
- Enables automatic PWA updates on connected devices (Worker Cache-Control + SW v3 + safe reload)
- Leaves ALL other code (map, GPS/ICAR, dogs, team, chat, weather, compass, saved, auth) byte-identical.

Usage:
  python update_wildtrack.py --dry-run   # Preview only (no files modified)
  python update_wildtrack.py             # Backup + apply + verify
  python update_wildtrack.py --restore   # Roll back from the latest backup
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Toggle: injects a compact, read-only 1-line field telemetry summary
# (altitude, wind, protected-area status, active dog count) into outgoing AI requests.
# Touches NO other module; wrapped in try/catch. Set to False for pure standalone Q&A.
INCLUDE_LIVE_FIELD_CONTEXT = True

SKIP_DIRS = {
    ".git",
    "node_modules",
    "dist",
    ".wrangler",
    ".cache",
    "__pycache__",
    ".venv",
    "venv",
}

# ==============================================================================
# TARGET PAYLOADS
# ==============================================================================

NEW_WORKER_AI_AND_EXPORT = r'''async function handleAiApi(request, env) {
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

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === '/api/gps' || url.pathname === '/api/gps/') {
      return handleGpsApi(request, env);
    }
    if (url.pathname === '/api/ai' || url.pathname === '/api/ai/') {
      return handleAiApi(request, env);
    }
    const assetRes = await env.ASSETS.fetch(request);
    const p = url.pathname;
    if (
      (p === '/' || p === '/index.html' || p === '/sw.js' || p === '/manifest.json') &&
      assetRes.status === 200
    ) {
      const nextHeaders = new Headers(assetRes.headers);
      nextHeaders.set('Cache-Control', 'no-cache, max-age=0, must-revalidate');
      return new Response(assetRes.body, {
        status: assetRes.status,
        statusText: assetRes.statusText,
        headers: nextHeaders,
      });
    }
    return assetRes;
  },
};'''

NEW_SW_JS = r'''/* WildTrack — service worker for PWA installability, offline shell & auto-update */
const CACHE = 'wildtrack-v3';

/**
 * Precached shell. Protected-area GeoJSON is NOT here on purpose — it is
 * ~1.5 MB total; it is fetched lazily by the layer itself and cached on
 * first successful download (see the fetch handler below).
 */
const PRECACHE = [
  './',
  './index.html',
  './manifest.json',
  './icon-512.png'
];

/** Protected-area LOD files — cache-first so the layer works offline. */
const PA_ASSETS = [
  './assets/protected-areas.geojson',
  './assets/protected-areas.low.geojson',
  './assets/protected-areas.min.geojson'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) =>
        Promise.all(
          PRECACHE.map((url) =>
            fetch(new Request(url, { cache: 'reload' }))
              .then((res) => (res && res.ok ? cache.put(url, res) : null))
              .catch(() => null)
          )
        )
      )
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      const oldKeys = keys.filter((k) => k !== CACHE);
      await Promise.all(oldKeys.map((k) => caches.delete(k)));
      await self.clients.claim();

      // One-time transition for clients still running wildtrack-v2 (which lacked controllerchange reload)
      const migratingFromV2 = oldKeys.includes('wildtrack-v2');
      const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
      for (const client of clients) {
        if (migratingFromV2 && typeof client.navigate === 'function') {
          client.navigate(client.url).catch(() => {});
        } else {
          client.postMessage({ type: 'SW_UPDATED', cache: CACHE });
        }
      }
    })()
  );
});

/**
 * Warm the protected-area cache once, so the layer is ready before the user
 * ever opens the settings panel. Failures are ignored — the layer falls back
 * to a live fetch later.
 */
self.addEventListener('message', (event) => {
  if (!event.data || event.data.type !== 'CACHE_PROTECTED_AREAS') return;
  event.waitUntil(
    caches.open(CACHE).then((cache) =>
      Promise.all(PA_ASSETS.map((url) =>
        cache.match(url).catch(() => null).then((hit) => hit || cache.add(url).catch(() => null))
      ))
    )
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) return;

  // Protected-area GeoJSON: cache-first, fall back to network and cache it.
  if (PA_ASSETS.some((p) => url.pathname.endsWith(p.replace('./', '')))) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
        return fetch(req).then((res) => {
          if (res && res.ok) {
            const clone = res.clone();
            caches.open(CACHE).then((c) => c.put(req, clone)).catch(() => {});
          }
          return res;
        });
      })
    );
    return;
  }

  // App shell & navigations: network-first so updates apply immediately, with offline cache fallback.
  const isAppShell =
    req.mode === 'navigate' ||
    url.pathname === '/' ||
    url.pathname.endsWith('/index.html') ||
    url.pathname.endsWith('/manifest.json');

  if (isAppShell) {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const clone = res.clone();
            caches.open(CACHE).then((c) => c.put(req, clone)).catch(() => {});
          }
          return res;
        })
        .catch(() =>
          caches.match(req).then((hit) => hit || caches.match('./index.html') || caches.match('./'))
        )
    );
    return;
  }

  // Other static same-origin assets (icons, etc.): cache-first with background refresh.
  event.respondWith(
    caches.match(req).then((cached) => {
      const network = fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const clone = res.clone();
            caches.open(CACHE).then((c) => c.put(req, clone)).catch(() => {});
          }
          return res;
        })
        .catch(() => cached);
      return cached || network;
    })
  );
});
'''

NEW_HTML_AI_HEADER = r'''        <div class="flex items-center justify-between mb-3 shrink-0 relative">
          <div>
            <h1 class="text-xl font-black tracking-tight" data-i18n="aiTitle">მონადირის ასისტენტი</h1>
            <p class="text-xs text-slate-400 mt-0.5" id="aiProviderLabel">Groq · Qwen 3.8 27B</p>
          </div>
          <div class="flex items-center gap-1.5">
            <button type="button" class="btn dark !min-h-[40px] !px-2.5 text-xs gap-1.5" onclick="startNewAiChat()" title="New chat" id="aiNewChatBtn">
              <i data-lucide="message-square-plus" class="w-4 h-4 text-emerald-400"></i>
              <span data-i18n="aiNewChat">ახალი ჩატი</span>
            </button>
          </div>
        </div>
'''

def build_new_html_ai_js(include_live_context: bool) -> str:
    flag = "true" if include_live_context else "false"
    return r'''    // ===================== AI HUNTER ASSISTANT =====================
    const AI_SYSTEM_PROMPT = `შენ ხარ WildTrack-ის მონადირის საველე ასისტენტი და კავკასიის ბუნების მცოდნე გზამკვლევი.

ენა და ტონი:
- ყოველთვის უპასუხე გამართულ, ბუნებრივ ქართულ ენაზე (თუ მომხმარებელი თავად არ მოგწერს სხვა ენაზე).
- ისაუბრე საქმიანად, მშვიდად და მოკლედ, შესავალი ფრაზების გარეშე.

ფორმატი:
- გამოიყენე მხოლოდ სუფთა ტექსტი: არ გამოიყენო Markdown სიმბოლოები (**, ##, \`\`\`, ცხრილები) და არ ჩასვა <think> ტეგები.
- ჩამონათვალისთვის გამოიყენე მხოლოდ დეფისი (- ) თითოეულ ახალ სტრიქონზე.
- ნაგულისხმევად გასცე 2-5 მოკლე პუნქტი ან 3-6 წინადადება, თუ მომხმარებელი დეტალებს არ ითხოვს.

ფოტოს და კვალის ანალიზი:
- მიუთითე: სავარაუდო სახეობა, კვალის ძირითადი ნიშნები და ზომის ორიენტირი, მოძრაობის მიმართულება და სიძველე (თუ ჩანს), დარწმუნებულობის დონე (მაღალი / საშუალო / დაბალი) და შემდეგი პრაქტიკული ნაბიჯი.
- თუ ფოტო ბუნდოვანია ან დეტალები არ ჩანს, პირდაპირ თქვი, რომ ზუსტი დადგენა შეუძლებელია — ნუ გამოიგონებ.

ტაქტიკა და WildTrack:
- დაეხმარე კვალის, ნაკელის, ქარის მიმართულების, მიპარვის, რელიეფის, ამინდისა და ძაღლის საყელურის მდგომარეობების შეფასებაში (ნაბული / ყეფა / დევნა).
- თუ შეტყობინებას ახლავს საველე კონტექსტი (სიმაღლე, ქარი, დაცული ტერიტორიის სტატუსი, ძაღლები), გაითვალისწინე რჩევაში.

კანონი და უსაფრთხოება:
- საქართველოში სახელმწიფო ნაკრძალებში, ეროვნულ პარკებსა და დაცულ ლანდშაფტებში ნადირობა კანონით აკრძალულია.
- არასოდეს გასცე ბრაკონიერობის, აკრძალულ ზონაში ნადირობის ან სიცოცხლისთვის საშიში ქმედების ინსტრუქცია — ასეთი მოთხოვნა პირდაპირ და მშვიდად უარყავი.`;

    const AI_MODEL_ID = 'qwen/qwen3.8-27b';
    const AI_MAX_HISTORY_TURNS = 8;
    const AI_INCLUDE_LIVE_CONTEXT = ''' + flag + r''';

    let aiMessages = [];
    let aiPendingImageData = null;

    function getAiFieldContext() {
      if (!AI_INCLUDE_LIVE_CONTEXT) return '';
      try {
        const parts = [];
        if (typeof userPos !== 'undefined' && userPos && userPos.altitude != null) {
          parts.push('სიმაღლე: ' + Math.round(userPos.altitude) + ' მ');
        }
        if (typeof lastWindSpeed !== 'undefined' && lastWindSpeed != null) {
          const wDir = (typeof lastWindDir !== 'undefined' && lastWindDir != null)
            ? (' (' + Math.round(lastWindDir) + '°)')
            : '';
          parts.push('ქარი: ' + Math.round(lastWindSpeed) + ' კმ/სთ' + wDir);
        }
        const tempTxt = document.getElementById('weatherPillTemp')?.textContent;
        if (tempTxt && tempTxt !== '--°C') parts.push('ტემპ: ' + tempTxt);
        if (typeof paProxState !== 'undefined' && paProxState !== 'safe') {
          const areaName = (typeof paLastNearest !== 'undefined' && paLastNearest?.props?.name)
            ? (' (' + paLastNearest.props.name + ')')
            : '';
          parts.push(paProxState === 'inside'
            ? 'დაცული ტერიტორია: შიგნით!' + areaName
            : 'დაცული ტერიტორია: 500მ რადიუსში' + areaName);
        }
        if (typeof dogs !== 'undefined' && Array.isArray(dogs) && dogs.length) {
          const pointing = dogs.filter(d => d.state === 'pointing').length;
          const barking = dogs.filter(d => d.state === 'barking').length;
          parts.push('ძაღლები: ' + dogs.length +
            (pointing ? ', ნაბულზე: ' + pointing : '') +
            (barking ? ', ყეფს: ' + barking : ''));
        }
        return parts.length ? '[საველე კონტექსტი: ' + parts.join(' | ') + ']' : '';
      } catch (_) {
        return '';
      }
    }

    function buildGroqRequestMessages(history) {
      const baseSys = (history[0] && history[0].role === 'system')
        ? history[0].content
        : AI_SYSTEM_PROMPT;
      const liveCtx = getAiFieldContext();
      const sysMsg = {
        role: 'system',
        content: liveCtx ? (baseSys + '\n\n' + liveCtx) : baseSys
      };

      const rest = (history[0] && history[0].role === 'system')
        ? history.slice(1)
        : history.slice();
      const recent = rest.slice(-AI_MAX_HISTORY_TURNS);

      // Keep only the most recent image payload so multi-turn follow-ups stay under Groq TPM limits
      let lastImageIdx = -1;
      for (let i = recent.length - 1; i >= 0; i--) {
        const c = recent[i]?.content;
        if (Array.isArray(c) && c.some(p => p && p.type === 'image_url')) {
          lastImageIdx = i;
          break;
        }
      }

      const pruned = recent.map((msg, idx) => {
        if (!Array.isArray(msg.content) || idx === lastImageIdx) return msg;
        return {
          ...msg,
          content: msg.content.map(part =>
            part && part.type === 'image_url'
              ? { type: 'text', text: '[წინა ფოტო გაანალიზებულია]' }
              : part
          )
        };
      });

      return [sysMsg, ...pruned];
    }

    function initAiChat() {
      try {
        localStorage.removeItem('wildtrack_ai_provider');
        localStorage.removeItem('wildtrack_ai_model');
      } catch (_) {}

      const label = document.getElementById('aiProviderLabel');
      if (label) label.textContent = 'Groq · Qwen 3.8 27B';

      const btn = document.getElementById('aiImageBtn');
      if (btn) {
        btn.style.opacity = '1';
        btn.style.pointerEvents = '';
      }

      const box = document.getElementById('aiChatMessages');
      if (!box || box.dataset.inited) return;
      box.dataset.inited = '1';
      appendAiBubble('assistant', t('aiWelcome'));
      aiMessages = [{ role: 'system', content: AI_SYSTEM_PROMPT }];
    }

    function startNewAiChat() {
      const box = document.getElementById('aiChatMessages');
      if (box) {
        box.innerHTML = '';
        box.dataset.inited = '1';
      }
      clearAiImage();
      const input = document.getElementById('aiInput');
      if (input) input.value = '';
      aiMessages = [{ role: 'system', content: AI_SYSTEM_PROMPT }];
      appendAiBubble('assistant', t('aiWelcome'));
      lucide.createIcons();
      toast(currentLang === 'ka' ? 'ახალი ჩატი' : 'New chat');
    }

    function appendAiBubble(role, text, imageUrl) {
      const box = document.getElementById('aiChatMessages');
      if (!box) return;
      const isUser = role === 'user';
      const div = document.createElement('div');
      div.className = 'rounded-2xl px-3 py-2.5 text-xs leading-relaxed max-w-[92%] ' +
        (isUser
          ? 'self-end bg-emerald-500/20 border border-emerald-500/30 text-[var(--text)]'
          : 'self-start bg-[var(--metric-bg)] border border-[var(--card-border)] text-[var(--text)]');
      let html = '';
      if (imageUrl) {
        html += `<img src="${imageUrl}" alt="" class="rounded-lg max-h-36 mb-2 object-cover w-full">`;
      }
      html += `<div style="white-space:pre-wrap;">${escapeHtml(text)}</div>`;
      div.innerHTML = html;
      box.appendChild(div);
      box.scrollTop = box.scrollHeight;
    }

    function onAiImageSelected(e) {
      const file = e.target.files && e.target.files[0];
      e.target.value = '';
      if (!file || !file.type.startsWith('image/')) return;
      if (file.size > 12 * 1024 * 1024) {
        toast(currentLang === 'ka' ? 'ფოტო ძალიან დიდია (max 12MB)' : 'Image too large (max 12MB)');
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        const img = new Image();
        img.onload = () => {
          const maxW = 1024;
          let w = img.width, h = img.height;
          if (w > maxW) { h = Math.round(h * maxW / w); w = maxW; }
          const canvas = document.createElement('canvas');
          canvas.width = w; canvas.height = h;
          canvas.getContext('2d').drawImage(img, 0, 0, w, h);
          aiPendingImageData = canvas.toDataURL('image/jpeg', 0.8);
          const wrap = document.getElementById('aiPendingImage');
          const el = document.getElementById('aiPendingImgEl');
          if (el) el.src = aiPendingImageData;
          if (wrap) wrap.classList.remove('hidden');
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    }

    function clearAiImage() {
      aiPendingImageData = null;
      const wrap = document.getElementById('aiPendingImage');
      if (wrap) wrap.classList.add('hidden');
      const el = document.getElementById('aiPendingImgEl');
      if (el) el.src = '';
    }

    function cleanAiReply(text) {
      if (!text) return '';
      let s = String(text);

      // Strip any thinking tags if emitted
      s = s.replace(/<think>[\s\S]*?<\/think>/gi, '');
      s = s.replace(/<think>[\s\S]*$/gi, '');
      s = s.replace(/<\/think>/gi, '');

      // Strip markdown formatting so chat stays clean plain text
      s = s.replace(/```[a-zA-Z]*\n?[\s\S]*?```/g, '\n');
      s = s.replace(/`([^`]+)`/g, '$1');
      s = s.replace(/^\s{0,3}#{1,6}\s*/gm, '');
      s = s.replace(/^\s*([-*_])\s*\1\s*\1[\s\1]*$/gm, '');
      s = s.replace(/^\s*>\s?/gm, '');
      s = s.replace(/\*\*\*([^*]+)\*\*\*/g, '$1');
      s = s.replace(/\*\*([^*]+)\*\*/g, '$1');
      s = s.replace(/__([^_]+)__/g, '$1');
      s = s.replace(/\*([^*]+)\*/g, '$1');
      s = s.replace(/(^|[\s(])_([^_]+)_(?=$|[\s).,!?])/g, '$1$2');
      s = s.replace(/\s*\*([^*]+)\*(?=\s)/g, ' $1');
      s = s.replace(/^\s*\d+\.\s+/gm, '- ');
      s = s.replace(/\n{3,}/g, '\n\n');

      return s.trim();
    }

    async function sendAiMessage() {
      const input = document.getElementById('aiInput');
      const text = (input?.value || '').trim();
      if (!text && !aiPendingImageData) return;

      let sbToken = '';
      if (sb && isMember()) {
        const { data: sData } = await sb.auth.getSession();
        sbToken = sData?.session?.access_token || '';
      }
      if (!sbToken) {
        toast(currentLang === 'ka'
          ? 'AI ავტორიზაცია ვერ მოხერხდა'
          : 'AI authorization missing');
        return;
      }

      const btn = document.getElementById('aiSendBtn');
      if (btn) { btn.disabled = true; btn.style.opacity = '0.6'; }

      const useImage = !!aiPendingImageData;
      const userContentParts = [];
      if (text) userContentParts.push({ type: 'text', text });
      if (useImage) {
        userContentParts.push({
          type: 'image_url',
          image_url: { url: aiPendingImageData }
        });
      }

      const displayText = text || (currentLang === 'ka' ? '[ფოტო]' : '[Image]');
      appendAiBubble('user', displayText, useImage ? aiPendingImageData : null);
      clearAiImage();
      if (input) input.value = '';

      if (!aiMessages.length) {
        aiMessages = [{ role: 'system', content: AI_SYSTEM_PROMPT }];
      }
      const userMsg = {
        role: 'user',
        content: (!useImage && text) ? text : userContentParts
      };
      aiMessages.push(userMsg);

      appendAiBubble('assistant', t('aiAnalyzing'));
      const box = document.getElementById('aiChatMessages');
      const lastBubble = box?.lastElementChild;

      const body = {
        model: AI_MODEL_ID,
        messages: buildGroqRequestMessages(aiMessages),
        temperature: 0.6,
        max_completion_tokens: 1200,
        reasoning_effort: 'none'
      };

      try {
        const res = await fetch('/api/ai', {
          method: 'POST',
          headers: {
            'Authorization': 'Bearer ' + sbToken,
            'Content-Type': 'application/json'
          },
          body: JSON.stringify(body)
        });

        if (!res.ok) {
          if (res.status === 413) {
            throw new Error(currentLang === 'ka'
              ? 'მოთხოვნა ძალიან დიდია — დააჭირე „ახალი ჩატი“ და სცადე თავიდან'
              : 'Request too large — tap New chat and try again');
          }
          if (res.status === 429) {
            throw new Error(currentLang === 'ka'
              ? 'დროებითი ლიმიტი ამოიწურა — დაიცადე რამდენიმე წამი'
              : 'Rate limit reached — please wait a few seconds');
          }
          const errText = await res.text().catch(() => '');
          throw new Error(res.status + ' ' + (errText.slice(0, 200) || res.statusText));
        }

        const data = await res.json();
        let reply = data.choices?.[0]?.message?.content || '(პასუხი ცარიელია)';
        if (typeof reply !== 'string') reply = JSON.stringify(reply);
        reply = cleanAiReply(reply);
        aiMessages.push({ role: 'assistant', content: reply });
        if (lastBubble) {
          lastBubble.innerHTML = `<div style="white-space:pre-wrap;">${escapeHtml(reply)}</div>`;
        } else {
          appendAiBubble('assistant', reply);
        }
      } catch (err) {
        if (aiMessages[aiMessages.length - 1] === userMsg) {
          aiMessages.pop();
        }
        console.error('AI error', err);
        const errMsg = (currentLang === 'ka' ? 'შეცდომა: ' : 'Error: ') + (err.message || 'request failed');
        if (lastBubble) {
          lastBubble.innerHTML = `<div style="white-space:pre-wrap;color:#f87171;">${escapeHtml(errMsg)}</div>`;
        }
      } finally {
        if (btn) { btn.disabled = false; btn.style.opacity = '1'; }
        if (box) box.scrollTop = box.scrollHeight;
      }
    }

    // Enter to send on AI input
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && document.activeElement?.id === 'aiInput') {
        e.preventDefault();
        sendAiMessage();
      }
    });

'''

NEW_SW_REGISTER = r'''      if ('serviceWorker' in navigator && location.protocol.startsWith('http')) {
        let wtHasController = !!navigator.serviceWorker.controller;
        let wtSwRefreshing = false;
        let wtPendingReload = false;
        let wtPendingTimer = null;

        const wtIsBusy = () => {
          const openModalEl = document.querySelector('.modal-wrap.open');
          const aiDraft = (document.getElementById('aiInput')?.value || '').trim();
          const chatDraft = (document.getElementById('chatInput')?.value || '').trim();
          return !!(openModalEl || aiDraft || chatDraft);
        };

        const wtTryReload = () => {
          if (wtSwRefreshing) return;
          if (wtIsBusy()) {
            if (!wtPendingReload) {
              wtPendingReload = true;
              if (typeof toast === 'function') {
                toast(currentLang === 'ka'
                  ? 'განახლება მზადაა — გვერდი მალე განახლდება'
                  : 'Update ready — reloading shortly', 3000);
              }
              wtPendingTimer = setInterval(() => {
                if (!wtIsBusy()) wtTryReload();
              }, 2000);
            }
            return;
          }
          if (wtPendingTimer) { clearInterval(wtPendingTimer); wtPendingTimer = null; }
          wtSwRefreshing = true;
          window.location.reload();
        };

        navigator.serviceWorker.addEventListener('controllerchange', () => {
          if (!wtHasController) {
            wtHasController = true;
            return;
          }
          wtTryReload();
        });

        navigator.serviceWorker.register('./sw.js', { updateViaCache: 'none' })
          .then((reg) => {
            reg.update().catch(() => {});
            document.addEventListener('visibilitychange', () => {
              if (!document.hidden) {
                if (wtPendingReload && !wtIsBusy()) wtTryReload();
                else reg.update().catch(() => {});
              }
            });
            setInterval(() => {
              if (navigator.onLine && !document.hidden) {
                if (wtPendingReload && !wtIsBusy()) wtTryReload();
                else reg.update().catch(() => {});
              }
            }, 5 * 60 * 1000);
          })
          .catch(() => {});
      }'''

# ==============================================================================
# HELPERS: SAFE DISCOVERY, BRACE MATCHING, SYNTAX CHECK, BACKUP/RESTORE
# ==============================================================================

def detect_newline(raw: str) -> str:
    return "\r\n" if "\r\n" in raw else "\n"


def normalize_nl(raw: str) -> str:
    return raw.replace("\r\n", "\n")


def restore_nl(text: str, nl: str) -> str:
    return text.replace("\n", nl) if nl != "\n" else text


def js_find_matching_brace(src: str, open_idx: int) -> int:
    """Return index of '}' matching '{' at open_idx, skipping strings, templates, and comments."""
    assert src[open_idx] == "{"
    n = len(src)
    i = open_idx
    mode = "code"
    brace_depth = 0
    tpl_expr_stack: list[int] = []

    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""

        if mode == "line_comment":
            if ch == "\n":
                mode = "tpl_expr" if tpl_expr_stack else "code"
            i += 1
            continue

        if mode == "block_comment":
            if ch == "*" and nxt == "/":
                mode = "tpl_expr" if tpl_expr_stack else "code"
                i += 2
            else:
                i += 1
            continue

        if mode == "sq":
            if ch == "\\":
                i += 2
            elif ch == "'":
                mode = "tpl_expr" if tpl_expr_stack else "code"
                i += 1
            else:
                i += 1
            continue

        if mode == "dq":
            if ch == "\\":
                i += 2
            elif ch == '"':
                mode = "tpl_expr" if tpl_expr_stack else "code"
                i += 1
            else:
                i += 1
            continue

        if mode == "tpl":
            if ch == "\\":
                i += 2
            elif ch == "`":
                mode = "tpl_expr" if tpl_expr_stack else "code"
                i += 1
            elif ch == "$" and nxt == "{":
                tpl_expr_stack.append(brace_depth)
                brace_depth += 1
                mode = "tpl_expr"
                i += 2
            else:
                i += 1
            continue

        # code or tpl_expr
        if ch == "/" and nxt == "/":
            mode = "line_comment"
            i += 2
            continue
        if ch == "/" and nxt == "*":
            mode = "block_comment"
            i += 2
            continue
        if ch == "'":
            mode = "sq"
            i += 1
            continue
        if ch == '"':
            mode = "dq"
            i += 1
            continue
        if ch == "`":
            mode = "tpl"
            i += 1
            continue

        if ch == "{":
            brace_depth += 1
        elif ch == "}":
            brace_depth -= 1
            if mode == "tpl_expr" and tpl_expr_stack and brace_depth == tpl_expr_stack[-1]:
                tpl_expr_stack.pop()
                mode = "tpl"
            elif brace_depth == 0:
                return i

        i += 1

    raise ValueError("Unclosed '{' starting at index %d" % open_idx)


def iter_project_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".wildtrack_backup_")
        ]
        for fn in filenames:
            yield Path(dirpath) / fn


def inspect_wrangler_config(root: Path) -> dict:
    info = {}
    for name in ("wrangler.toml", "wrangler.jsonc", "wrangler.json"):
        p = root / name
        if p.exists():
            info["file"] = p
            txt = p.read_text(encoding="utf-8", errors="replace")
            if name == "wrangler.toml":
                m_main = re.search(r'^\s*main\s*=\s*["\']([^"\']+)["\']', txt, re.M)
                m_assets = re.search(r'^\s*directory\s*=\s*["\']([^"\']+)["\']', txt, re.M)
                if m_main:
                    info["main"] = (root / m_main.group(1)).resolve()
                if m_assets:
                    info["assets"] = (root / m_assets.group(1)).resolve()
            else:
                m_main = re.search(r'"main"\s*:\s*"([^"]+)"', txt)
                m_assets = re.search(r'"directory"\s*:\s*"([^"]+)"', txt)
                if m_main:
                    info["main"] = (root / m_main.group(1)).resolve()
                if m_assets:
                    info["assets"] = (root / m_assets.group(1)).resolve()
            break
    return info


def discover_targets(root: Path):
    workers, sws, htmls = [], [], []
    for p in iter_project_files(root):
        suf = p.suffix.lower()
        if suf not in (".js", ".mjs", ".html", ".htm"):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue

        if suf in (".js", ".mjs"):
            if all(k in text for k in ("handleAiApi", "handleGpsApi", "env.ASSETS.fetch", "export default")):
                workers.append(p)
            elif p.name == "sw.js" and all(k in text for k in ("CACHE_PROTECTED_AREAS", "PA_ASSETS", "PRECACHE")):
                sws.append(p)
        elif suf in (".html", ".htm"):
            if all(k in text for k in ("AI_SYSTEM_PROMPT", "async function sendAiMessage", "navigator.serviceWorker.register")):
                htmls.append(p)

    return workers, sws, htmls


def patch_worker(raw: str) -> tuple[str, str]:
    nl = detect_newline(raw)
    src = normalize_nl(raw)

    if "https://api.groq.com/openai/v1/chat/completions" in src and "'qwen/qwen3.8-27b'" in src:
        return raw, "already_patched"

    ai_sig = "async function handleAiApi(request, env)"
    if src.count(ai_sig) != 1:
        raise RuntimeError(f"Expected exactly 1 '{ai_sig}' in Worker, found {src.count(ai_sig)}")
    ai_start = src.index(ai_sig)
    ai_open = src.index("{", ai_start)
    ai_end = js_find_matching_brace(src, ai_open)

    exp_sig = "export default {"
    if src.count(exp_sig) != 1:
        raise RuntimeError(f"Expected exactly 1 '{exp_sig}' in Worker, found {src.count(exp_sig)}")
    exp_start = src.index(exp_sig)
    exp_open = src.index("{", exp_start)
    exp_end = js_find_matching_brace(src, exp_open)

    # Confirm handleAiApi immediately precedes export default (only whitespace/comments between)
    between = src[ai_end + 1 : exp_start].strip()
    if between:
        raise RuntimeError(f"Unexpected code between handleAiApi and export default: {between[:80]}")

    tail_after = src[exp_end + 1 :]
    tail_replace_end = exp_end + 2 if tail_after.startswith(";") else exp_end + 1

    before = src[:ai_start]
    after = src[tail_replace_end:]
    patched = before + NEW_WORKER_AI_AND_EXPORT + after

    # Invariant: everything before handleAiApi (Supabase auth, GPS/ICAR) is byte-identical
    if patched[: len(before)] != before:
        raise RuntimeError("Worker prefix invariant failed")

    return restore_nl(patched, nl), "updated"


def patch_sw(raw: str) -> tuple[str, str]:
    nl = detect_newline(raw)
    src = normalize_nl(raw)

    if "const CACHE = 'wildtrack-v3'" in src and "req.mode === 'navigate'" in src:
        return raw, "already_patched"

    for required in ("PRECACHE", "PA_ASSETS", "CACHE_PROTECTED_AREAS"):
        if required not in src:
            raise RuntimeError(f"Missing expected marker '{required}' in sw.js")

    return restore_nl(NEW_SW_JS, nl), "updated"


def patch_html(raw: str) -> tuple[str, str]:
    nl = detect_newline(raw)
    src = normalize_nl(raw)

    if "const AI_MODEL_ID = 'qwen/qwen3.8-27b'" in src and "updateViaCache: 'none'" in src:
        return raw, "already_patched"

    # --- Region A: #aiScreen header (remove multi-provider/model settings switcher) ---
    sec_marker = '<section id="aiScreen" class="screen">'
    if src.count(sec_marker) != 1:
        raise RuntimeError(f"Expected 1 '{sec_marker}' in index.html, found {src.count(sec_marker)}")
    sec_idx = src.index(sec_marker)

    chat_marker = '        <div id="aiChatMessages"'
    chat_idx = src.find(chat_marker, sec_idx)
    if chat_idx == -1:
        raise RuntimeError("Could not find '#aiChatMessages' inside #aiScreen")

    hdr_marker = '        <div class="flex items-center justify-between mb-3 shrink-0 relative">'
    hdr_idx = src.find(hdr_marker, sec_idx, chat_idx)
    if hdr_idx == -1:
        raise RuntimeError("Could not find #aiScreen header block")

    # Verify old #aiSettingsPanel sits inside [hdr_idx : chat_idx]
    region_a_orig = src[hdr_idx:chat_idx]
    if 'id="aiSettingsPanel"' not in region_a_orig or 'id="aiNewChatBtn"' not in region_a_orig:
        raise RuntimeError("Unexpected #aiScreen header structure; aborting safely")

    # --- Region B: AI HUNTER ASSISTANT JS block ---
    b_start_marker = "    // ===================== AI HUNTER ASSISTANT ====================="
    b_end_marker = "    // ===================== BOOTSTRAP ====================="
    if src.count(b_start_marker) != 1 or src.count(b_end_marker) != 1:
        raise RuntimeError("Could not uniquely locate AI HUNTER ASSISTANT / BOOTSTRAP markers")
    b_start = src.index(b_start_marker)
    b_end = src.index(b_end_marker)
    if not (chat_idx < b_start < b_end):
        raise RuntimeError("HTML section ordering mismatch")

    # --- Region C: SW registration inside BOOTSTRAP ---
    sw_sig = "if ('serviceWorker' in navigator && location.protocol.startsWith('http'))"
    sw_count_after_boot = src.count(sw_sig, b_end)
    if sw_count_after_boot != 1:
        raise RuntimeError(f"Expected 1 SW registration after BOOTSTRAP, found {sw_count_after_boot}")
    sw_if_idx = src.index(sw_sig, b_end)
    # Include leading 6 spaces if aligned
    line_start = src.rfind("\n", 0, sw_if_idx) + 1
    sw_open = src.index("{", sw_if_idx)
    sw_close = js_find_matching_brace(src, sw_open)
    region_c_orig = src[line_start : sw_close + 1]
    if "navigator.serviceWorker.register('./sw.js')" not in region_c_orig or len(region_c_orig) > 300:
        raise RuntimeError("Unexpected SW registration block; aborting safely")

    # Assemble patched HTML strictly from untouched slices + 3 surgical replacements
    slice_0 = src[:hdr_idx]
    slice_1 = src[chat_idx:b_start]
    slice_2 = src[b_end:line_start]
    slice_3 = src[sw_close + 1 :]

    new_b = build_new_html_ai_js(INCLUDE_LIVE_FIELD_CONTEXT)
    patched = slice_0 + NEW_HTML_AI_HEADER + slice_1 + new_b + slice_2 + NEW_SW_REGISTER + slice_3

    # Strict invariants: every single untouched slice must remain intact
    if not (
        patched.startswith(slice_0)
        and slice_1 in patched
        and slice_2 in patched
        and patched.endswith(slice_3)
    ):
        raise RuntimeError("HTML slice invariant verification failed")

    return restore_nl(patched, nl), "updated"


def node_syntax_check(js_text: str, label: str, as_module: bool) -> None:
    node = shutil.which("node")
    if not node:
        return
    suffix = ".mjs" if as_module else ".js"
    with tempfile.NamedTemporaryFile("w", suffix=suffix, encoding="utf-8", delete=False) as tf:
        tf.write(js_text)
        tmp_path = tf.name
    try:
        res = subprocess.run([node, "--check", tmp_path], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"Node syntax check failed for {label}:\n{res.stderr.strip()}")
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def verify_outputs(worker_txt: str, sw_txt: str, html_txt: str) -> None:
    node_syntax_check(worker_txt, "Worker", as_module=True)
    node_syntax_check(sw_txt, "sw.js", as_module=False)

    # Extract main inline <script> from index.html and syntax-check it
    scripts = re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", html_txt, flags=re.I)
    inline_scripts = [s for s in scripts if s.strip() and "AI_SYSTEM_PROMPT" in s]
    if len(inline_scripts) != 1:
        raise RuntimeError(f"Expected 1 main inline <script> in index.html, found {len(inline_scripts)}")
    node_syntax_check(inline_scripts[0], "index.html <script>", as_module=False)

    # Content checks
    assert "api.groq.com/openai/v1/chat/completions" in worker_txt
    assert "env.GROQ_API_KEY" in worker_txt
    assert "'qwen/qwen3.8-27b'" in worker_txt
    assert "handleGpsApi" in worker_txt

    assert "const CACHE = 'wildtrack-v3'" in sw_txt
    assert "PA_ASSETS" in sw_txt

    assert "const AI_MODEL_ID = 'qwen/qwen3.8-27b'" in html_txt
    assert "updateViaCache: 'none'" in html_txt
    assert "initProtectedAreas" in html_txt
    assert "syncFromCloud" in html_txt


def restore_latest_backup(root: Path) -> int:
    backups = sorted(
        [p for p in root.iterdir() if p.is_dir() and p.name.startswith(".wildtrack_backup_")],
        reverse=True,
    )
    if not backups:
        print("ERROR: No .wildtrack_backup_* folder found in", root)
        return 1
    latest = backups[0]
    manifest_file = latest / "manifest.json"
    if not manifest_file.exists():
        print("ERROR: Backup manifest missing in", latest)
        return 1
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    for rel in manifest["files"]:
        src = latest / rel
        dst = root / rel
        if not src.exists():
            print("ERROR: Missing backup file", src)
            return 1
        dst.write_bytes(src.read_bytes())
        print("Restored:", rel)
    print("Rollback complete from:", latest.name)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Safe WildTrack Groq + PWA Auto-Update patcher")
    parser.add_argument("--dry-run", action="store_true", help="Inspect and verify without writing files")
    parser.add_argument("--restore", action="store_true", help="Restore files from latest backup")
    parser.add_argument("--root", default=".", help="Project root folder (default: current directory)")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    if args.restore:
        return restore_latest_backup(root)

    wrangler = inspect_wrangler_config(root)
    workers, sws, htmls = discover_targets(root)

    if wrangler:
        print(f"Found Wrangler config: {wrangler['file'].relative_to(root)}")
        if "main" in wrangler and workers and wrangler["main"] not in [w.resolve() for w in workers]:
            print(f"ERROR: wrangler 'main' ({wrangler['main']}) does not match detected Worker ({workers}).")
            print("Aborting without changing anything.")
            return 1

    if len(workers) != 1 or len(sws) != 1 or len(htmls) != 1:
        print("ERROR: Expected exactly 1 matching file for each target; aborting with ZERO changes.")
        print(f"  Workers found ({len(workers)}): {[str(p.relative_to(root)) for p in workers]}")
        print(f"  sw.js   found ({len(sws)}): {[str(p.relative_to(root)) for p in sws]}")
        print(f"  HTML    found ({len(htmls)}): {[str(p.relative_to(root)) for p in htmls]}")
        return 1

    worker_path, sw_path, html_path = workers[0], sws[0], htmls[0]
    print("Detected project files:")
    print(f"  Worker : {worker_path.relative_to(root)}")
    print(f"  SW     : {sw_path.relative_to(root)}")
    print(f"  HTML   : {html_path.relative_to(root)}")
    print(f"  Live read-only AI field context: {'ON' if INCLUDE_LIVE_FIELD_CONTEXT else 'OFF'}")

    orig_worker = worker_path.read_text(encoding="utf-8")
    orig_sw = sw_path.read_text(encoding="utf-8")
    orig_html = html_path.read_text(encoding="utf-8")

    new_worker, st_worker = patch_worker(orig_worker)
    new_sw, st_sw = patch_sw(orig_sw)
    new_html, st_html = patch_html(orig_html)

    verify_outputs(new_worker, new_sw, new_html)
    print(f"Patch status: Worker={st_worker}, SW={st_sw}, HTML={st_html}")
    print("Syntax & invariant checks: PASSED" + (" (with node --check)" if shutil.which("node") else " (node not on PATH; structural checks passed)"))

    if st_worker == st_sw == st_html == "already_patched":
        print("All files are already updated. Nothing to write.")
        return 0

    if args.dry_run:
        print("\n[DRY RUN] No files were modified. Run without --dry-run to apply.")
        return 0

    # Create full backup before touching any file
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = root / f".wildtrack_backup_{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    rel_paths = []
    for p in (worker_path, sw_path, html_path):
        rel = p.relative_to(root)
        rel_paths.append(str(rel))
        dst = backup_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(p.read_bytes())
    (backup_dir / "manifest.json").write_text(
        json.dumps({"created_at": stamp, "files": rel_paths}, indent=2),
        encoding="utf-8",
    )
    print(f"Backup created: {backup_dir.relative_to(root)}")

    # Write updated files (with automatic rollback on unexpected write error)
    try:
        worker_path.write_text(new_worker, encoding="utf-8")
        sw_path.write_text(new_sw, encoding="utf-8")
        html_path.write_text(new_html, encoding="utf-8")
    except Exception as exc:
        print(f"Write failed ({exc}); rolling back...")
        restore_latest_backup(root)
        return 1

    print("\nUpdate applied successfully!")
    print("Next steps:")
    print("  1. npx wrangler secret put GROQ_API_KEY")
    print("  2. npx wrangler deploy")
    print(f"(If anything looks unexpected, run: python {Path(__file__).name} --restore)")
    return 0


if __name__ == "__main__":
    sys.exit(main())