#!/usr/bin/env python3
"""
WildTrack TTS & Quick UI refinement patcher:
1. Sets Higgs TTS 3.1 voice to 'mary' (female) + pleasant 1.15x pitch-preserved speed.
2. Removes bottom quick-question chips once any question has been asked
   (keeps 2-column starter cards ONLY on fresh/empty chat).
3. Leaves all other WildTrack modules untouched.

Usage:
  python patch_mary_speed_clean_ui.py --dry-run   # Preview & verify only
  python patch_mary_speed_clean_ui.py             # Backup + apply + verify
  python patch_mary_speed_clean_ui.py --restore   # Roll back from latest backup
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

NEW_WORKER_TTS_FN = r'''async function handleTtsApi(request, env) {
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
}'''

NEW_UI_CSS = r'''    /* AI Starter Cards & TTS Button */
    .ai-starter-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 8px;
      margin-top: 4px;
      width: 100%;
    }
    .ai-starter-card {
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: 6px;
      padding: 11px 11px 10px;
      border-radius: 16px;
      border: 1px solid var(--card-border);
      background: linear-gradient(150deg, var(--metric-bg) 0%, rgba(16, 185, 129, 0.05) 100%);
      color: var(--text);
      text-align: left;
      cursor: pointer;
      min-height: 76px;
      transition: transform 0.12s ease, border-color 0.15s ease, background 0.15s ease;
      box-shadow: 0 2px 10px rgba(0, 0, 0, 0.14);
    }
    .ai-starter-card:active {
      transform: scale(0.965);
      border-color: var(--emerald);
      background: rgba(16, 185, 129, 0.13);
    }
    .ai-starter-ico {
      width: 28px;
      height: 28px;
      border-radius: 9px;
      display: grid;
      place-items: center;
      font-size: 15px;
      line-height: 1;
      border: 1px solid rgba(255, 255, 255, 0.08);
    }
    .ai-starter-title {
      font-size: 11.5px;
      font-weight: 800;
      line-height: 1.25;
      color: var(--text);
    }
    .ai-starter-sub {
      font-size: 9.5px;
      font-weight: 600;
      line-height: 1.2;
      color: var(--muted);
    }
    .ai-bubble-actions {
      display: flex;
      align-items: center;
      gap: 8px;
      margin-top: 8px;
      padding-top: 6px;
      border-top: 1px solid rgba(255, 255, 255, 0.06);
    }
    [data-theme="light"] .ai-bubble-actions {
      border-top-color: rgba(20, 32, 26, 0.08);
    }
    .ai-tts-btn {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 5px 10px;
      border-radius: 999px;
      border: 1px solid var(--card-border);
      background: rgba(16, 185, 129, 0.08);
      color: var(--emerald);
      font-size: 10.5px;
      font-weight: 800;
      cursor: pointer;
      transition: transform 0.1s, background 0.15s, border-color 0.15s;
      min-height: 28px;
    }
    .ai-tts-btn:active { transform: scale(0.95); }
    .ai-tts-btn.loading {
      opacity: 0.8;
      color: var(--muted);
    }
    .ai-tts-btn.playing {
      background: rgba(16, 185, 129, 0.2);
      border-color: var(--emerald);
      animation: tts-pulse 1.5s ease-in-out infinite;
    }
    @keyframes tts-pulse {
      0%, 100% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.35); }
      50% { box-shadow: 0 0 0 5px rgba(16, 185, 129, 0); }
    }
'''

NEW_HTML_AI_JS = r'''    // ===================== AI HUNTER ASSISTANT =====================
    const AI_SYSTEM_PROMPT = `შენ ხარ WildTrack-ის მონადირის საველე ასისტენტი და კავკასიის ბუნების მცოდნე გზამკვლევი.

ენა და ტონი:
- ყოველთვის უპასუხე გამართულ, ბუნებრივ ქართულ ენაზე (თუ მომხმარებელი თავად არ მოგწერს სხვა ენაზე).
- ისაუბრე საქმიანად, მშვიდად და მოკლედ, შესავალი ფრაზების გარეშე.

ფორმატი:
- გამოიყენე მხოლოდ სუფთა ტექსტი: არ გამოიყენო Markdown სიმბოლოები (**, ##, \`\`\`, ცხრილები) და არ ჩასვა <think> ტეგები.
- ჩამონათვალისთვის გამოიყენე მხოლოდ დეფისი (- ) თითოეულ ახალ სტრიქონზე.
- ნაგულისხმევად გასცე 2-5 მოკლე პუნქტი ან 3-6 წინადადება, თუ მომხმარებელი დეტალებს არ ითხოვს.

ტელემეტრიის უხილავი და ბუნებრივი გამოყენება:
- ქვემოთ შეიძლება მოჰყვეს მომხმარებლის მიმდინარე ტელემეტრია (მომხმარებელი ამ ბლოკს ვერ ხედავს).
- არასოდეს ახსენო სიტყვები „საველე კონტექსტი“, „ტელემეტრია“, „ფარული მონაცემები“ ან „მოწოდებული ინფორმაცია“.
- უბრალო მისალმებაზე (მაგ. „გამარჯობა“) უპასუხე მოკლედ და ბუნებრივად („გამარჯობა. რით დაგეხმარო?“), ტექნიკური მონაცემების ხსენების გარეშე.
- ქარის, სიმაღლის, ამინდის, ძაღლების ან დაცული ტერიტორიის მონაცემები გამოიყენე ბუნებრივად მხოლოდ მაშინ, როცა კითხვა ამ თემას ეხება ან როცა მონადირე დაცულ ზონაში/500მ საზღვართან იმყოფება.

ფოტოს და კვალის ანალიზი:
- მიუთითე: სავარაუდო სახეობა, კვალის ძირითადი ნიშნები და ზომის ორიენტირი, მოძრაობის მიმართულება და სიძველე (თუ ჩანს), დარწმუნებულობის დონე (მაღალი / საშუალო / დაბალი) და შემდეგი პრაქტიკული ნაბიჯი.
- თუ ფოტო ბუნდოვანია ან დეტალები არ ჩანს, პირდაპირ თქვი, რომ ზუსტი დადგენა შეუძლებელია — ნუ გამოიგონებ.

კანონი და უსაფრთხოება:
- საქართველოში სახელმწიფო ნაკრძალებში, ეროვნულ პარკებსა და დაცულ ლანდშაფტებში ნადირობა კანონით აკრძალულია.
- არასოდეს გასცე ბრაკონიერობის, აკრძალულ ზონაში ნადირობის ან სიცოცხლისთვის საშიში ქმედების ინსტრუქცია — ასეთი მოთხოვნა პირდაპირ და მშვიდად უარყავი.`;

    const AI_MODEL_ID = 'qwen/qwen3.8-27b';
    const AI_MAX_HISTORY_TURNS = 8;
    const AI_INCLUDE_LIVE_CONTEXT = true;

    const WT_TTS_VOICE = 'mary';
    const WT_TTS_SPEED = 1.15;

    const AI_QUICK_CARDS = {
      ka: [
        {
          icon: '🌬️', tint: 'rgba(56, 189, 248, 0.16)',
          title: 'ქარით მიდგომა', sub: 'მიპარვის კუთხე',
          prompt: 'მიმდინარე ქარის მიხედვით, საიდან და როგორ ჯობს ნადირზე მიპარვა?'
        },
        {
          icon: '🛡️', tint: 'rgba(16, 185, 129, 0.16)',
          title: 'დაცული ზონა', sub: 'მანძილი საზღვრამდე',
          prompt: 'შეამოწმე ჩემი ახლანდელი პოზიცია დაცული ტერიტორიების მხრივ — უსაფრთხო მანძილზე ვარ?'
        },
        {
          icon: '🐕', tint: 'rgba(245, 158, 11, 0.16)',
          title: 'ძაღლების სტატუსი', sub: 'ნაბული და მანძილი',
          prompt: 'შეაფასე ჩემი ძაღლების ახლანდელი მდგომარეობა და მოძრაობა — რა ნიშანია?'
        },
        {
          icon: '🌦️', tint: 'rgba(6, 182, 212, 0.16)',
          title: 'ამინდის გავლენა', sub: 'აქტივობის პროგნოზი',
          prompt: 'დღევანდელი ამინდის, ტემპერატურისა და ქარის პირობებში ნადირის როგორი აქტივობაა მოსალოდნელი?'
        },
        {
          icon: '🐾', tint: 'rgba(249, 115, 22, 0.16)',
          title: 'კვალის ფოტო', sub: 'როგორ გადავიღო',
          prompt: 'კვალის გადაღებას ვაპირებ: რა მანძილიდან და რა დეტალები ჩანდეს ფოტოზე ზუსტი ამოცნობისთვის?'
        },
        {
          icon: '🌅', tint: 'rgba(168, 85, 247, 0.16)',
          title: 'დაისი და დრო', sub: 'საღამოს ტაქტიკა',
          prompt: 'დაისის დროისა და ამინდის გათვალისწინებით, საღამოს საათებში რა გავითვალისწინო?'
        }
      ],
      en: [
        {
          icon: '🌬️', tint: 'rgba(56, 189, 248, 0.16)',
          title: 'Wind Approach', sub: 'Best stalk angle',
          prompt: 'Based on the current wind, what is the best approach angle?'
        },
        {
          icon: '🛡️', tint: 'rgba(16, 185, 129, 0.16)',
          title: 'Protected Area', sub: 'Boundary check',
          prompt: 'Check my current proximity to protected areas — am I at a safe distance?'
        },
        {
          icon: '🐕', tint: 'rgba(245, 158, 11, 0.16)',
          title: 'Dogs Status', sub: 'Point & distance',
          prompt: 'Assess my dogs current states and movement — what does it indicate?'
        },
        {
          icon: '🌦️', tint: 'rgba(6, 182, 212, 0.16)',
          title: 'Weather Impact', sub: 'Game activity',
          prompt: 'Given current weather and wind, what game activity should I expect?'
        },
        {
          icon: '🐾', tint: 'rgba(249, 115, 22, 0.16)',
          title: 'Track Photo', sub: 'Capture tips',
          prompt: 'How should I photograph an animal track so you can identify it accurately?'
        },
        {
          icon: '🌅', tint: 'rgba(168, 85, 247, 0.16)',
          title: 'Sunset Tactics', sub: 'Evening window',
          prompt: 'Considering sunset time and conditions, what should I focus on this evening?'
        }
      ]
    };

    let aiMessages = [];
    let aiPendingImageData = null;

    // Boson Higgs TTS 3.1 audio state (Mary, 1.15x pitch-preserved)
    let wtTtsAudio = null;
    let wtTtsActiveBtn = null;
    const wtTtsCache = new Map();

    function applyTtsSpeed(audioEl) {
      if (!audioEl) return;
      audioEl.defaultPlaybackRate = WT_TTS_SPEED;
      audioEl.playbackRate = WT_TTS_SPEED;
      if ('preservesPitch' in audioEl) audioEl.preservesPitch = true;
      if ('webkitPreservesPitch' in audioEl) audioEl.webkitPreservesPitch = true;
    }

    function sanitizeTextForTts(text) {
      return String(text || '')
        .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/gu, '')
        .replace(/\s+/g, ' ')
        .trim()
        .slice(0, 4500);
    }

    function setTtsBtnState(btn, state) {
      if (!btn) return;
      btn.dataset.ttsState = state;
      btn.classList.remove('loading', 'playing');
      const ka = typeof currentLang === 'undefined' || currentLang === 'ka';
      if (state === 'loading') {
        btn.classList.add('loading');
        btn.innerHTML = `<span>⏳</span><span>${ka ? 'იტვირთება...' : 'Loading...'}</span>`;
      } else if (state === 'playing') {
        btn.classList.add('playing');
        btn.innerHTML = `<span>⏹</span><span>${ka ? 'გაჩერება' : 'Stop'}</span>`;
      } else {
        btn.innerHTML = `<span>🔊</span><span>${ka ? 'მოუსმინე' : 'Listen'}</span>`;
      }
    }

    function stopActiveTts() {
      if (wtTtsAudio) {
        try {
          wtTtsAudio.pause();
          wtTtsAudio.currentTime = 0;
        } catch (_) {}
      }
      if (wtTtsActiveBtn) {
        setTtsBtnState(wtTtsActiveBtn, 'idle');
        wtTtsActiveBtn = null;
      }
    }

    async function toggleSpeakAiMessage(btn, rawText) {
      if (!btn) return;

      if (wtTtsActiveBtn === btn && (btn.dataset.ttsState === 'playing' || btn.dataset.ttsState === 'loading')) {
        stopActiveTts();
        return;
      }

      stopActiveTts();

      const cleanText = sanitizeTextForTts(rawText);
      if (!cleanText) return;

      if (!wtTtsAudio) {
        wtTtsAudio = new Audio();
        wtTtsAudio.playsInline = true;
      }
      // Unlock HTMLAudioElement synchronously on user tap for iOS Safari / PWAs
      if (!wtTtsAudio._unlocked && !wtTtsCache.has(cleanText)) {
        wtTtsAudio._unlocked = true;
        try {
          wtTtsAudio.src = 'data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEARKwAAIhYAQACABAAZGF0YQAAAAA=';
          wtTtsAudio.play().catch(() => {});
        } catch (_) {}
      }

      let sbToken = '';
      if (sb && isMember()) {
        const { data: sData } = await sb.auth.getSession();
        sbToken = sData?.session?.access_token || '';
      }
      if (!sbToken) {
        toast(currentLang === 'ka' ? 'ავტორიზაცია ვერ მოხერხდა' : 'Authorization missing');
        return;
      }

      wtTtsActiveBtn = btn;
      const playAudioUrl = async (url) => {
        if (wtTtsActiveBtn !== btn) return;
        applyTtsSpeed(wtTtsAudio);
        wtTtsAudio.src = url;
        applyTtsSpeed(wtTtsAudio);
        wtTtsAudio.onloadedmetadata = () => applyTtsSpeed(wtTtsAudio);
        wtTtsAudio.onended = () => {
          if (wtTtsActiveBtn === btn) stopActiveTts();
        };
        wtTtsAudio.onerror = () => {
          if (wtTtsActiveBtn === btn) {
            stopActiveTts();
            toast(currentLang === 'ka' ? 'აუდიოს დაკვრა ვერ მოხერხდა' : 'Audio playback failed');
          }
        };
        setTtsBtnState(btn, 'playing');
        await wtTtsAudio.play();
        applyTtsSpeed(wtTtsAudio);
      };

      try {
        const cacheKey = WT_TTS_VOICE + ':' + cleanText;
        if (wtTtsCache.has(cacheKey)) {
          await playAudioUrl(wtTtsCache.get(cacheKey));
          return;
        }

        setTtsBtnState(btn, 'loading');
        const res = await fetch('/api/tts', {
          method: 'POST',
          headers: {
            'Authorization': 'Bearer ' + sbToken,
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            text: cleanText,
            voice: WT_TTS_VOICE
          })
        });

        if (wtTtsActiveBtn !== btn) return;

        if (!res.ok) {
          const errJson = await res.json().catch(() => ({}));
          throw new Error(errJson.error || ('HTTP ' + res.status));
        }

        const blob = await res.blob();
        if (wtTtsActiveBtn !== btn) return;

        const audioUrl = URL.createObjectURL(blob);
        wtTtsCache.set(cacheKey, audioUrl);
        if (wtTtsCache.size > 25) {
          const oldestKey = wtTtsCache.keys().next().value;
          const oldestUrl = wtTtsCache.get(oldestKey);
          wtTtsCache.delete(oldestKey);
          if (oldestUrl) URL.revokeObjectURL(oldestUrl);
        }

        await playAudioUrl(audioUrl);
      } catch (err) {
        console.error('TTS error', err);
        if (wtTtsActiveBtn === btn) stopActiveTts();
        const msg = String(err?.message || '');
        if (msg.includes('BOSON_API_KEY')) {
          toast(currentLang === 'ka'
            ? 'BOSON_API_KEY არ არის დაყენებული Cloudflare-ში'
            : 'BOSON_API_KEY secret missing in Cloudflare', 3500);
        } else {
          toast((currentLang === 'ka' ? 'გახმოვანების შეცდომა: ' : 'TTS error: ') + msg.slice(0, 80), 3200);
        }
      }
    }

    function setAssistantBubbleContent(bubbleEl, text, opts = {}) {
      if (!bubbleEl) return;
      const withTts = opts.withTts !== false;
      const isError = !!opts.isError;
      bubbleEl.innerHTML = '';

      const txtDiv = document.createElement('div');
      txtDiv.style.whiteSpace = 'pre-wrap';
      if (isError) txtDiv.style.color = '#f87171';
      txtDiv.textContent = text;
      bubbleEl.appendChild(txtDiv);

      if (withTts && !isError && text) {
        const actions = document.createElement('div');
        actions.className = 'ai-bubble-actions';
        const ttsBtn = document.createElement('button');
        ttsBtn.type = 'button';
        ttsBtn.className = 'ai-tts-btn';
        setTtsBtnState(ttsBtn, 'idle');
        ttsBtn.addEventListener('click', () => toggleSpeakAiMessage(ttsBtn, text));
        actions.appendChild(ttsBtn);
        bubbleEl.appendChild(actions);
      }
    }

    function removeAiStarter() {
      document.getElementById('aiQuickStarter')?.remove();
    }

    function renderAiStarterGrid() {
      const box = document.getElementById('aiChatMessages');
      if (!box) return;
      document.getElementById('aiQuickStarter')?.remove();

      // Only show starter cards when no question has been asked yet
      if (aiMessages.length > 1) return;

      const list = (typeof currentLang !== 'undefined' && currentLang !== 'ka')
        ? AI_QUICK_CARDS.en
        : AI_QUICK_CARDS.ka;

      const grid = document.createElement('div');
      grid.id = 'aiQuickStarter';
      grid.className = 'ai-starter-grid';

      list.forEach((item) => {
        const card = document.createElement('button');
        card.type = 'button';
        card.className = 'ai-starter-card';
        card.innerHTML = `
          <div class="ai-starter-ico" style="background:${item.tint}">${item.icon}</div>
          <div>
            <div class="ai-starter-title">${escapeHtml(item.title)}</div>
            <div class="ai-starter-sub">${escapeHtml(item.sub)}</div>
          </div>`;
        card.addEventListener('click', () => askAiQuick(item.prompt));
        grid.appendChild(card);
      });

      box.appendChild(grid);
      box.scrollTop = box.scrollHeight;
    }

    function askAiQuick(promptText) {
      if (!promptText) return;
      const sendBtn = document.getElementById('aiSendBtn');
      if (sendBtn && sendBtn.disabled) return;
      const input = document.getElementById('aiInput');
      if (!input) return;
      input.value = promptText;
      sendAiMessage();
    }

    function getAiFieldContext() {
      if (!AI_INCLUDE_LIVE_CONTEXT) return '';
      try {
        const parts = [];
        if (typeof userPos !== 'undefined' && userPos && userPos.altitude != null) {
          parts.push('სიმაღლე: ' + Math.round(userPos.altitude) + ' მ');
        }
        if (typeof lastWindSpeed !== 'undefined' && lastWindSpeed != null) {
          const deg = (typeof lastWindDir !== 'undefined' && lastWindDir != null)
            ? Math.round(lastWindDir)
            : null;
          const comp = (deg != null && typeof bearingToCompass === 'function')
            ? bearingToCompass(deg)
            : '';
          const wDir = deg != null ? (' (' + (comp ? comp + ' ' : '') + deg + '°)') : '';
          parts.push('ქარი: ' + Math.round(lastWindSpeed) + ' კმ/სთ' + wDir);
        }
        const tempTxt = document.getElementById('weatherPillTemp')?.textContent;
        if (tempTxt && tempTxt !== '--°C') parts.push('ტემპ: ' + tempTxt);
        const sunsetTxt = document.getElementById('sunset')?.textContent;
        if (sunsetTxt && sunsetTxt !== '—') parts.push('დაისი: ' + sunsetTxt);

        if (typeof paProxState !== 'undefined') {
          const areaName = (typeof paLastNearest !== 'undefined' && paLastNearest?.props?.name)
            ? paLastNearest.props.name
            : '';
          const distM = (typeof paLastNearest !== 'undefined' && typeof paLastNearest?.distM === 'number')
            ? Math.round(paLastNearest.distM)
            : null;
          if (paProxState === 'inside') {
            parts.push('დაცული ტერიტორია: შიგნით!' + (areaName ? ' (' + areaName + ')' : ''));
          } else if (paProxState === 'near') {
            parts.push('დაცული ტერიტორია: ახლოს ' + (distM != null ? distM + 'მ' : '<500მ') + (areaName ? ' (' + areaName + ')' : ''));
          } else if (distM != null && areaName) {
            const distStr = distM < 1000 ? (distM + 'მ') : ((distM / 1000).toFixed(1) + 'კმ');
            parts.push('უახლოესი დაცული ტერიტორია: ' + areaName + ' (' + distStr + ')');
          }
        }

        if (typeof dogs !== 'undefined' && Array.isArray(dogs) && dogs.length) {
          const ref = (typeof userPos !== 'undefined' && userPos) ? userPos : null;
          const stateLabel = (st) => {
            if (st === 'pointing') return 'ნაბულზე';
            if (st === 'barking') return 'ყეფს';
            if (st === 'running') return 'მოძრაობს';
            if (st === 'offline') return 'ოფლაინ';
            return 'დგას';
          };
          const dogSummaries = dogs.slice(0, 6).map((d) => {
            let dStr = '';
            if (ref && typeof haversineMeters === 'function' && Number.isFinite(d.lat) && Number.isFinite(d.lng)) {
              const m = Math.round(haversineMeters(ref.lat, ref.lng, d.lat, d.lng));
              dStr = ' ' + (m < 1000 ? (m + 'მ') : ((m / 1000).toFixed(1) + 'კმ'));
            }
            return (d.name ? d.name.split(' ')[0] : 'ძაღლი') + ':' + stateLabel(d.state) + dStr;
          });
          parts.push('ძაღლები [' + dogSummaries.join(', ') + ']');
        }
        return parts.length ? '[მომხმარებლისთვის უხილავი ტელემეტრია: ' + parts.join(' | ') + ']' : '';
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
      if (!box) return;
      if (!box.dataset.inited) {
        box.dataset.inited = '1';
        aiMessages = [{ role: 'system', content: AI_SYSTEM_PROMPT }];
        appendAiBubble('assistant', t('aiWelcome'), null, { withTts: true });
      }
      renderAiStarterGrid();
    }

    function startNewAiChat() {
      stopActiveTts();
      const box = document.getElementById('aiChatMessages');
      if (box) {
        box.innerHTML = '';
        box.dataset.inited = '1';
      }
      clearAiImage();
      const input = document.getElementById('aiInput');
      if (input) input.value = '';
      aiMessages = [{ role: 'system', content: AI_SYSTEM_PROMPT }];
      appendAiBubble('assistant', t('aiWelcome'), null, { withTts: true });
      renderAiStarterGrid();
      lucide.createIcons();
      toast(currentLang === 'ka' ? 'ახალი ჩატი' : 'New chat');
    }

    function appendAiBubble(role, text, imageUrl, opts = {}) {
      const box = document.getElementById('aiChatMessages');
      if (!box) return null;
      const isUser = role === 'user';
      const div = document.createElement('div');
      div.className = 'rounded-2xl px-3 py-2.5 text-xs leading-relaxed max-w-[92%] ' +
        (isUser
          ? 'self-end bg-emerald-500/20 border border-emerald-500/30 text-[var(--text)]'
          : 'self-start bg-[var(--metric-bg)] border border-[var(--card-border)] text-[var(--text)]');

      if (isUser) {
        let html = '';
        if (imageUrl) {
          html += `<img src="${imageUrl}" alt="" class="rounded-lg max-h-36 mb-2 object-cover w-full">`;
        }
        html += `<div style="white-space:pre-wrap;">${escapeHtml(text)}</div>`;
        div.innerHTML = html;
      } else {
        setAssistantBubbleContent(div, text, opts);
      }

      box.appendChild(div);
      box.scrollTop = box.scrollHeight;
      return div;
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

      s = s.replace(/<think>[\s\S]*?<\/think>/gi, '');
      s = s.replace(/<think>[\s\S]*$/gi, '');
      s = s.replace(/<\/think>/gi, '');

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

      removeAiStarter();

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

      const lastBubble = appendAiBubble('assistant', t('aiAnalyzing'), null, { withTts: false });
      const box = document.getElementById('aiChatMessages');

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
          setAssistantBubbleContent(lastBubble, reply, { withTts: true });
        } else {
          appendAiBubble('assistant', reply, null, { withTts: true });
        }
      } catch (err) {
        if (aiMessages[aiMessages.length - 1] === userMsg) {
          aiMessages.pop();
        }
        console.error('AI error', err);
        const errMsg = (currentLang === 'ka' ? 'შეცდომა: ' : 'Error: ') + (err.message || 'request failed');
        if (lastBubble) {
          setAssistantBubbleContent(lastBubble, errMsg, { withTts: false, isError: true });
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


def detect_nl(raw: str) -> str:
    return "\r\n" if "\r\n" in raw else "\n"


def norm_nl(raw: str) -> str:
    return raw.replace("\r\n", "\n")


def rest_nl(text: str, nl: str) -> str:
    return text.replace("\n", nl) if nl != "\n" else text


def js_find_matching_brace(src: str, open_idx: int) -> int:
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

    raise ValueError("Unclosed '{' starting at %d" % open_idx)


def iter_project_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".wildtrack_backup")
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
                if m_main:
                    info["main"] = (root / m_main.group(1)).resolve()
            else:
                m_main = re.search(r'"main"\s*:\s*"([^"]+)"', txt)
                if m_main:
                    info["main"] = (root / m_main.group(1)).resolve()
            break
    return info


def discover_targets(root: Path):
    workers, htmls = [], []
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
        elif suf in (".html", ".htm"):
            if all(k in text for k in ("AI_SYSTEM_PROMPT", "async function sendAiMessage", 'id="aiScreen"')):
                htmls.append(p)
    return workers, htmls


def patch_worker(raw: str) -> tuple[str, str]:
    nl = detect_nl(raw)
    src = norm_nl(raw)

    tts_sig = "async function handleTtsApi(request, env)"
    if src.count(tts_sig) == 1:
        tts_start = src.index(tts_sig)
        tts_open = src.index("{", tts_start)
        tts_end = js_find_matching_brace(src, tts_open)
        current_tts = src[tts_start : tts_end + 1]
        if ": 'mary'" in current_tts and "/api/tts" in src:
            return raw, "already_patched"
        patched = src[:tts_start] + NEW_WORKER_TTS_FN + src[tts_end + 1 :]
        return rest_nl(patched, nl), "updated"

    if src.count(tts_sig) > 1:
        raise RuntimeError(f"Expected at most 1 '{tts_sig}' in Worker")

    # Fresh insert before export default + /api/tts route inside export default
    exp_sig = "export default {"
    if src.count(exp_sig) != 1:
        raise RuntimeError(f"Expected 1 '{exp_sig}' in Worker, found {src.count(exp_sig)}")
    exp_idx = src.index(exp_sig)

    prefix_before_exp = src[:exp_idx]
    tail_from_exp = src[exp_idx:]

    ai_route_re = re.compile(
        r"(if\s*\(\s*url\.pathname\s*===\s*['\"]/api/ai['\"][^)]*\)\s*\{\s*return\s+handleAiApi\s*\([^)]*\)\s*;\s*\})"
    )
    matches = list(ai_route_re.finditer(tail_from_exp))
    if len(matches) != 1:
        raise RuntimeError(f"Expected 1 /api/ai route inside export default, found {len(matches)}")

    m = matches[0]
    tts_route = (
        "\n    if (url.pathname === '/api/tts' || url.pathname === '/api/tts/') {\n"
        "      return handleTtsApi(request, env);\n"
        "    }"
    )
    new_tail = tail_from_exp[: m.end()] + tts_route + tail_from_exp[m.end() :]
    patched = prefix_before_exp + NEW_WORKER_TTS_FN + "\n\n" + new_tail

    if not patched.startswith(prefix_before_exp):
        raise RuntimeError("Worker prefix invariant failed")

    return rest_nl(patched, nl), "updated"


def patch_html(raw: str) -> tuple[str, str]:
    nl = detect_nl(raw)
    src = norm_nl(raw)

    if (
        "const WT_TTS_VOICE = 'mary'" in src
        and "const WT_TTS_SPEED = 1.15" in src
        and 'id="aiQuickChipsWrap"' not in src
        and 'id="aiQuickChips"' not in src
    ):
        return raw, "already_patched"

    if "const AI_MODEL_ID = 'qwen/qwen3.8-27b'" not in src:
        raise RuntimeError("Expected Groq/Qwen 3.8 27B update in index.html first. Aborting safely.")

    # 1) CSS region inside <head>
    head_end = src.find("</head>")
    if head_end == -1:
        raise RuntimeError("Could not find </head>")
    style_end = src.rfind("</style>", 0, head_end)
    if style_end == -1:
        raise RuntimeError("Could not find </style> in <head>")

    css_start = style_end
    for marker in (
        "    /* AI Quick Starter Cards & Mobile Pills + TTS Button */",
        "    /* AI Starter Cards & TTS Button */",
        "    /* AI Quick Question Chips */",
    ):
        if marker in src[:style_end]:
            css_start = src.index(marker)
            break

    # 2) Remove any old quick-chips strip inside #aiScreen
    ai_sec_start = src.find('<section id="aiScreen" class="screen">')
    if ai_sec_start == -1 or src.count('<section id="aiScreen" class="screen">') != 1:
        raise RuntimeError("Could not uniquely locate #aiScreen")
    ai_sec_end = src.find("</section>", ai_sec_start)

    input_row_marker = '        <div class="flex gap-2 shrink-0 items-end">'
    input_row_idx = src.find(input_row_marker, ai_sec_start, ai_sec_end)
    if input_row_idx == -1:
        raise RuntimeError("Could not locate AI input bar inside #aiScreen")

    wrap_block = (
        '        <div id="aiQuickChipsWrap" class="ai-chips-wrap hidden">\n'
        '          <div id="aiQuickChips" class="ai-chips-bar" aria-label="Quick prompts"></div>\n'
        '        </div>\n'
    )
    single_line = '        <div id="aiQuickChips" class="ai-chips-bar" aria-label="Quick prompts"></div>\n'

    if wrap_block in src[ai_sec_start:input_row_idx]:
        chips_start = src.index(wrap_block, ai_sec_start, input_row_idx)
        chips_end = chips_start + len(wrap_block)
    elif single_line in src[ai_sec_start:input_row_idx]:
        chips_start = src.index(single_line, ai_sec_start, input_row_idx)
        chips_end = chips_start + len(single_line)
    else:
        chips_start = input_row_idx
        chips_end = input_row_idx

    # 3) AI JS section
    b_start_marker = "    // ===================== AI HUNTER ASSISTANT ====================="
    b_end_marker = "    // ===================== BOOTSTRAP ====================="
    if src.count(b_start_marker) != 1 or src.count(b_end_marker) != 1:
        raise RuntimeError("Could not uniquely locate AI HUNTER ASSISTANT / BOOTSTRAP markers")
    b_start = src.index(b_start_marker)
    b_end = src.index(b_end_marker)

    if not (css_start <= style_end < chips_start <= chips_end <= input_row_idx < b_start < b_end):
        raise RuntimeError("Unexpected document section ordering")

    s0 = src[:css_start]
    s1 = src[style_end:chips_start]
    s2 = src[chips_end:b_start]
    s3 = src[b_end:]

    patched = s0 + NEW_UI_CSS + s1 + s2 + NEW_HTML_AI_JS + s3

    if not (patched.startswith(s0) and s1 in patched and s2 in patched and patched.endswith(s3)):
        raise RuntimeError("HTML untouched slice invariant failed")

    return rest_nl(patched, nl), "updated"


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


def verify_outputs(worker_txt: str, html_txt: str) -> None:
    node_syntax_check(worker_txt, "Worker", as_module=True)

    scripts = re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", html_txt, flags=re.I)
    inline_scripts = [s for s in scripts if s.strip() and "AI_SYSTEM_PROMPT" in s]
    if len(inline_scripts) != 1:
        raise RuntimeError(f"Expected 1 main inline <script> in index.html, found {len(inline_scripts)}")
    node_syntax_check(inline_scripts[0], "index.html <script>", as_module=False)

    assert "handleTtsApi" in worker_txt
    assert ": 'mary'" in worker_txt
    assert "api.boson.ai/v1/audio/speech" in worker_txt
    assert "higgs-tts-3.1" in worker_txt
    assert "handleGpsApi" in worker_txt
    assert "handleAiApi" in worker_txt

    assert "const WT_TTS_VOICE = 'mary'" in html_txt
    assert "const WT_TTS_SPEED = 1.15" in html_txt
    assert 'id="aiQuickChipsWrap"' not in html_txt
    assert 'id="aiQuickChips"' not in html_txt
    assert "ai-starter-grid" in html_txt
    assert "initProtectedAreas" in html_txt
    assert "handlePositionUpdate" in html_txt


def restore_backup(root: Path) -> int:
    backups = sorted(
        [p for p in root.iterdir() if p.is_dir() and p.name.startswith(".wildtrack_backup_tts2_")],
        reverse=True,
    )
    if not backups:
        print("ERROR: No .wildtrack_backup_tts2_* folder found")
        return 1
    latest = backups[0]
    manifest = json.loads((latest / "manifest.json").read_text(encoding="utf-8"))
    for rel in manifest["files"]:
        (root / rel).write_bytes((latest / rel).read_bytes())
        print("Restored:", rel)
    print("Rollback complete from:", latest.name)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="WildTrack Mary voice (1.15x) + clean starter-only quick cards")
    parser.add_argument("--dry-run", action="store_true", help="Inspect and verify without writing files")
    parser.add_argument("--restore", action="store_true", help="Restore files from latest backup")
    parser.add_argument("--root", default=".", help="Project root folder")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    if args.restore:
        return restore_backup(root)

    wrangler = inspect_wrangler_config(root)
    workers, htmls = discover_targets(root)

    if wrangler and "main" in wrangler and workers:
        if wrangler["main"] not in [w.resolve() for w in workers]:
            print(f"ERROR: wrangler main ({wrangler['main']}) != detected Worker ({workers}). Aborting.")
            return 1

    if len(workers) != 1 or len(htmls) != 1:
        print("ERROR: Expected 1 Worker and 1 HTML file; aborting safely.")
        print("  Workers:", [str(p.relative_to(root)) for p in workers])
        print("  HTMLs  :", [str(p.relative_to(root)) for p in htmls])
        return 1

    worker_path, html_path = workers[0], htmls[0]
    print("Detected files:")
    print("  Worker:", worker_path.relative_to(root))
    print("  HTML  :", html_path.relative_to(root))

    orig_worker = worker_path.read_text(encoding="utf-8")
    orig_html = html_path.read_text(encoding="utf-8")

    new_worker, st_worker = patch_worker(orig_worker)
    new_html, st_html = patch_html(orig_html)

    verify_outputs(new_worker, new_html)
    print(f"Patch status: Worker={st_worker}, HTML={st_html}")
    print("Syntax & invariant checks: PASSED" + (" (with node --check)" if shutil.which("node") else ""))

    if st_worker == st_html == "already_patched":
        print("Already up to date.")
        return 0

    if args.dry_run:
        print("\n[DRY RUN] No files modified. Run without --dry-run to apply.")
        return 0

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = root / f".wildtrack_backup_tts2_{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    rels = []
    for p in (worker_path, html_path):
        rel = str(p.relative_to(root))
        rels.append(rel)
        dst = backup_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(p.read_bytes())
    (backup_dir / "manifest.json").write_text(
        json.dumps({"created_at": stamp, "files": rels}, indent=2),
        encoding="utf-8",
    )
    print("Backup created:", backup_dir.relative_to(root))

    try:
        worker_path.write_text(new_worker, encoding="utf-8")
        html_path.write_text(new_html, encoding="utf-8")
    except Exception as exc:
        print("Write failed:", exc, "— rolling back")
        restore_backup(root)
        return 1

    print("\nPatch applied successfully!")
    print("Next step (BOSON_API_KEY is already configured):")
    print("  npx wrangler deploy")
    print(f"(Undo anytime: python {Path(__file__).name} --restore)")
    return 0


if __name__ == "__main__":
    sys.exit(main())