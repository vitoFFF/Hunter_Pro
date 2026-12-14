#!/usr/bin/env python3
"""
WildTrack Stage 1 AI patcher (index.html ONLY):
1. Adds 1-tap quick question chips above the AI chat input (ka/en aware).
2. Fixes AI_SYSTEM_PROMPT + getAiFieldContext() so telemetry (wind, elevation,
   nearest protected area distance, dog states) is used invisibly & naturally
   without awkward meta phrases on greetings.
3. Leaves Worker, sw.js, and ALL other app screens/logic byte-identical.

Usage:
  python apply_stage1_ai.py --dry-run   # Preview only
  python apply_stage1_ai.py             # Backup + apply + verify
  python apply_stage1_ai.py --restore   # Roll back from latest Stage 1 backup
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

STAGE1_CSS = r'''    /* AI Quick Question Chips */
    .ai-chips-bar {
      display: flex;
      gap: 6px;
      overflow-x: auto;
      padding: 2px 0 8px;
      scrollbar-width: none;
      flex-shrink: 0;
    }
    .ai-chips-bar::-webkit-scrollbar { display: none; }
    .ai-chip {
      flex: none;
      border: 1px solid var(--card-border);
      background: var(--metric-bg);
      color: var(--text);
      border-radius: 999px;
      padding: 6px 11px;
      font-size: 11px;
      font-weight: 700;
      white-space: nowrap;
      cursor: pointer;
      transition: border-color 0.15s, background 0.15s, transform 0.1s;
    }
    .ai-chip:active {
      transform: scale(0.95);
      border-color: var(--emerald);
      background: rgba(16, 185, 129, 0.14);
    }
'''

STAGE1_CHIPS_HTML = '        <div id="aiQuickChips" class="ai-chips-bar" aria-label="Quick prompts"></div>\n'

STAGE1_AI_JS = r'''    // ===================== AI HUNTER ASSISTANT =====================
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

    const AI_QUICK_PROMPTS = {
      ka: [
        { label: '🌬️ ქარით მიდგომა', prompt: 'მიმდინარე ქარის მიხედვით, საიდან და როგორ ჯობს ნადირზე მიპარვა?' },
        { label: '🛡️ დაცული ზონა?', prompt: 'შეამოწმე ჩემი ახლანდელი პოზიცია დაცული ტერიტორიების მხრივ — უსაფრთხო მანძილზე ვარ?' },
        { label: '🐕 ძაღლები', prompt: 'შეაფასე ჩემი ძაღლების ახლანდელი მდგომარეობა და მოძრაობა — რა ნიშანია?' },
        { label: '🌦️ ამინდი და აქტივობა', prompt: 'დღევანდელი ამინდის, ტემპერატურისა და ქარის პირობებში ნადირის როგორი აქტივობაა მოსალოდნელი?' },
        { label: '🐾 კვალის ფოტო', prompt: 'კვალის გადაღებას ვაპირებ: რა მანძილიდან და რა დეტალები ჩანდეს ფოტოზე ზუსტი ამოცნობისთვის?' }
      ],
      en: [
        { label: '🌬️ Wind approach', prompt: 'Based on the current wind, what is the best approach angle?' },
        { label: '🛡️ Protected area?', prompt: 'Check my current proximity to protected areas — am I at a safe distance?' },
        { label: '🐕 Dogs status', prompt: 'Assess my dogs current states and movement — what does it indicate?' },
        { label: '🌦️ Weather impact', prompt: 'Given current weather and wind, what game activity should I expect?' },
        { label: '🐾 Track photo tips', prompt: 'How should I photograph an animal track so you can identify it accurately?' }
      ]
    };

    let aiMessages = [];
    let aiPendingImageData = null;

    function renderAiQuickChips() {
      const bar = document.getElementById('aiQuickChips');
      if (!bar) return;
      const list = (typeof currentLang !== 'undefined' && currentLang !== 'ka')
        ? AI_QUICK_PROMPTS.en
        : AI_QUICK_PROMPTS.ka;
      bar.innerHTML = '';
      list.forEach((item) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'ai-chip';
        btn.textContent = item.label;
        btn.addEventListener('click', () => askAiQuick(item.prompt));
        bar.appendChild(btn);
      });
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

      renderAiQuickChips();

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
      renderAiQuickChips();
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


def detect_nl(raw: str) -> str:
    return "\r\n" if "\r\n" in raw else "\n"


def norm_nl(raw: str) -> str:
    return raw.replace("\r\n", "\n")


def rest_nl(text: str, nl: str) -> str:
    return text.replace("\n", nl) if nl != "\n" else text


def find_html_targets(root: Path) -> list[Path]:
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".wildtrack_backup_")
        ]
        for fn in filenames:
            p = Path(dirpath) / fn
            if p.suffix.lower() not in (".html", ".htm"):
                continue
            try:
                txt = p.read_text(encoding="utf-8")
            except Exception:
                continue
            if all(k in txt for k in ("AI_SYSTEM_PROMPT", "async function sendAiMessage", 'id="aiScreen"')):
                found.append(p)
    return found


def patch_stage1_html(raw: str) -> tuple[str, str]:
    nl = detect_nl(raw)
    src = norm_nl(raw)

    if 'id="aiQuickChips"' in src and "function askAiQuick(" in src:
        return raw, "already_patched"

    if "const AI_MODEL_ID = 'qwen/qwen3.8-27b'" not in src:
        raise RuntimeError(
            "Expected Groq/Qwen 3.8 27B update in index.html first (AI_MODEL_ID not found). Aborting safely."
        )

    # 1) CSS insert before closing </style> inside <head>
    head_end = src.find("</head>")
    if head_end == -1:
        raise RuntimeError("Could not find </head>")
    style_end = src.rfind("</style>", 0, head_end)
    if style_end == -1:
        raise RuntimeError("Could not find </style> inside <head>")

    # 2) Quick chips bar right above AI input row inside #aiScreen
    ai_sec_start = src.find('<section id="aiScreen" class="screen">')
    if ai_sec_start == -1 or src.count('<section id="aiScreen" class="screen">') != 1:
        raise RuntimeError("Could not uniquely find #aiScreen")
    ai_sec_end = src.find("</section>", ai_sec_start)
    input_row_marker = '        <div class="flex gap-2 shrink-0 items-end">'
    input_row_idx = src.find(input_row_marker, ai_sec_start, ai_sec_end)
    if input_row_idx == -1:
        raise RuntimeError("Could not find AI input bar inside #aiScreen")

    # 3) AI JS section
    b_start_marker = "    // ===================== AI HUNTER ASSISTANT ====================="
    b_end_marker = "    // ===================== BOOTSTRAP ====================="
    if src.count(b_start_marker) != 1 or src.count(b_end_marker) != 1:
        raise RuntimeError("Could not uniquely locate AI HUNTER ASSISTANT / BOOTSTRAP markers")
    b_start = src.index(b_start_marker)
    b_end = src.index(b_end_marker)
    if not (style_end < input_row_idx < b_start < b_end):
        raise RuntimeError("Unexpected document section ordering")

    s0 = src[:style_end]
    s1 = src[style_end:input_row_idx]
    s2 = src[input_row_idx:b_start]
    s3 = src[b_end:]

    patched = s0 + STAGE1_CSS + s1 + STAGE1_CHIPS_HTML + s2 + STAGE1_AI_JS + s3

    if not (patched.startswith(s0) and s1 in patched and s2 in patched and patched.endswith(s3)):
        raise RuntimeError("Untouched slice verification failed")

    return rest_nl(patched, nl), "updated"


def node_syntax_check(html_txt: str) -> None:
    node = shutil.which("node")
    if not node:
        return
    scripts = re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", html_txt, flags=re.I)
    inline_scripts = [s for s in scripts if s.strip() and "AI_SYSTEM_PROMPT" in s]
    if len(inline_scripts) != 1:
        raise RuntimeError(f"Expected 1 main inline <script>, found {len(inline_scripts)}")
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(inline_scripts[0])
        tmp_path = tf.name
    try:
        res = subprocess.run([node, "--check", tmp_path], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError("Node syntax check failed:\n" + res.stderr.strip())
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def restore_backup(root: Path) -> int:
    backups = sorted(
        [p for p in root.iterdir() if p.is_dir() and p.name.startswith(".wildtrack_backup_stage1_")],
        reverse=True,
    )
    if not backups:
        print("ERROR: No .wildtrack_backup_stage1_* folder found")
        return 1
    latest = backups[0]
    manifest = json.loads((latest / "manifest.json").read_text(encoding="utf-8"))
    for rel in manifest["files"]:
        (root / rel).write_bytes((latest / rel).read_bytes())
        print("Restored:", rel)
    print("Rollback complete from:", latest.name)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply Stage 1 AI improvements to WildTrack index.html")
    parser.add_argument("--dry-run", action="store_true", help="Inspect and verify without writing files")
    parser.add_argument("--restore", action="store_true", help="Restore index.html from latest Stage 1 backup")
    parser.add_argument("--root", default=".", help="Project root folder")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    if args.restore:
        return restore_backup(root)

    targets = find_html_targets(root)
    if len(targets) != 1:
        print(f"ERROR: Expected 1 WildTrack HTML file, found {len(targets)}: {targets}")
        return 1

    html_path = targets[0]
    print("Target:", html_path.relative_to(root))

    orig = html_path.read_text(encoding="utf-8")
    patched, status = patch_stage1_html(orig)
    node_syntax_check(patched)

    assert 'id="aiQuickChips"' in patched
    assert "function renderAiQuickChips()" in patched
    assert "function askAiQuick(" in patched
    assert "initProtectedAreas" in patched
    assert "handlePositionUpdate" in patched

    print("Status:", status)
    print("Syntax & invariant checks: PASSED" + (" (with node --check)" if shutil.which("node") else ""))

    if status == "already_patched":
        print("Nothing to change.")
        return 0

    if args.dry_run:
        print("\n[DRY RUN] No files were modified. Run without --dry-run to apply.")
        return 0

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = root / f".wildtrack_backup_stage1_{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    rel = str(html_path.relative_to(root))
    dst = backup_dir / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(html_path.read_bytes())
    (backup_dir / "manifest.json").write_text(
        json.dumps({"created_at": stamp, "files": [rel]}, indent=2),
        encoding="utf-8",
    )
    print("Backup created:", backup_dir.relative_to(root))

    try:
        html_path.write_text(patched, encoding="utf-8")
    except Exception as exc:
        print("Write failed:", exc, "— rolling back")
        restore_backup(root)
        return 1

    print("\nStage 1 applied successfully!")
    print("Next step (connected phones will pull this automatically via Network-First SW):")
    print("  npx wrangler deploy")
    print(f"(Undo anytime: python {Path(__file__).name} --restore)")
    return 0


if __name__ == "__main__":
    sys.exit(main())