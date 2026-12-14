#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WildTrack:
1. ამატებს მომხმარებლის მიერ მითითებულ უახლეს უფასო მოდელებს (Gemma 4, Muse Ember, Nemotron, GLM და სხვ.)
2. ასწორებს პარამეტრების (Settings) ღილაკის შეცდომას (stopPropagation + closest).
"""

from pathlib import Path

p = Path("index.html")
if not p.is_file():
    raise FileNotFoundError("index.html ვერ მოიძებნა!")

html = p.read_text(encoding="utf-8")

# ================= 1. მოდელების განახლება =================
NEW_MODELS_BLOCK = """        models: [
          { id: 'google/gemma-4-31b-it:free', label: 'Google Gemma 4 31B (ქართული & Vision)', vision: true, reasoning: false },
          { id: 'google/gemma-4-26b-a4b-it:free', label: 'Google Gemma 4 26B MoE (Vision)', vision: true, reasoning: false },
          { id: 'meta/muse-ember-1.1:free', label: 'Meta Muse Ember 1.1 (1M+ Vision)', vision: true, reasoning: false },
          { id: 'nvidia/nemotron-3.5-super-vl:free', label: 'NVIDIA Nemotron 3.5 Super VL (Vision)', vision: true, reasoning: false },
          { id: 'nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free', label: 'NVIDIA Nemotron 3 Nano Omni (Reasoning & Vision)', vision: true, reasoning: true },
          { id: 'nvidia/nemotron-3-ultra-550b-a55b:free', label: 'NVIDIA Nemotron 3 Ultra 550B', vision: false, reasoning: true },
          { id: 'nvidia/nemotron-3.5-lightning:free', label: 'NVIDIA Nemotron 3.5 Lightning (1M)', vision: false, reasoning: false },
          { id: 'z-ai/glm-5.3:free', label: 'Z.ai GLM-5.3 (1M+ Reasoning)', vision: false, reasoning: true },
          { id: 'liquid/lfm-3-1.7b:free', label: 'Liquid LFM-3 1.7B (Compact)', vision: false, reasoning: false },
          { id: 'recursive/flint-latest:free', label: 'Recursive Flint Latest (Tools)', vision: false, reasoning: false },
          { id: 'scaledown/toolcall:free', label: 'ScaleDown ToolCall', vision: false, reasoning: false }
        ]"""

marker = "openrouter: {"
start = html.find(marker)
if start != -1:
    models_idx = html.find("models: [", start)
    models_end = html.find("]", models_idx) + 1
    html = html[:models_idx] + NEW_MODELS_BLOCK + html[models_end:]
    print("+ OpenRouter-ის მოდელების სია განახლდა.")

# პირველ მოდელად დავაყენოთ google/gemma-4-31b-it:free
html = html.replace(
    "AI_PROVIDERS.openrouter.models[0].id",
    "'google/gemma-4-31b-it:free'",
    1
)

# ================= 2. Settings ღილაკის გასწორება =================

# ა) HTML ღილაკზე და პანელზე event.stopPropagation()
html = html.replace(
    'onclick="toggleSettingsPanel()"',
    'onclick="toggleSettingsPanel(event)"'
)
html = html.replace(
    'id="settingsPanel" class="glass settings-panel hidden"',
    'id="settingsPanel" class="glass settings-panel hidden" onclick="event.stopPropagation()"'
)

# ბ) JS ფუნქციაში stopPropagation-ის ჩამატება
old_toggle_fn = """    function toggleSettingsPanel() {
      const panel = document.getElementById('settingsPanel');
      panel.classList.toggle('hidden');"""

new_toggle_fn = """    function toggleSettingsPanel(e) {
      if (e && e.stopPropagation) e.stopPropagation();
      const panel = document.getElementById('settingsPanel');
      if (!panel) return;
      panel.classList.toggle('hidden');"""

if old_toggle_fn in html:
    html = html.replace(old_toggle_fn, new_toggle_fn, 1)

# გ) დოკუმენტის click listener-ის გასწორება closest-ით
old_doc_click = """    // Settings panel click outside
    document.addEventListener('click', e => {
      const btn = document.getElementById('settingsBtn');
      const panel = document.getElementById('settingsPanel');
      if (panel && !panel.classList.contains('hidden') && !panel.contains(e.target) && !btn.contains(e.target)) {
        panel.classList.add('hidden');
      }
    });"""

new_doc_click = """    // Settings panel click outside
    document.addEventListener('click', e => {
      const panel = document.getElementById('settingsPanel');
      if (panel && !panel.classList.contains('hidden')) {
        if (e.target && (e.target.closest && (e.target.closest('#settingsPanel') || e.target.closest('#settingsBtn')))) {
          return;
        }
        panel.classList.add('hidden');
      }
    });"""

if old_doc_click in html:
    html = html.replace(old_doc_click, new_doc_click, 1)

# დ) AI Settings ღილაკის ანალოგიური გასწორება
html = html.replace(
    'onclick="toggleAiSettings()"',
    'onclick="toggleAiSettings(event)"'
)
html = html.replace(
    'id="aiSettingsPanel" class="glass settings-panel hidden"',
    'id="aiSettingsPanel" class="glass settings-panel hidden" onclick="event.stopPropagation()"'
)

p.write_text(html, encoding="utf-8")
print("+ Settings ღილაკის ჩაკეტვის პრობლემა გასწორდა!")