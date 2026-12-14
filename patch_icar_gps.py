#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WildTrack: ამატებს რეალური ICAR GPS საყელურების სინქრონიზაციას (/api/gps -> dogs)
და საყელურის SN ID-ის ველს dogModal-ში. სხვა კოდსა და ლოგიკას არ ეხება.
"""

import shutil
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def patch():
    index_path = Path("index.html")
    if not index_path.is_file():
        raise FileNotFoundError("index.html ამ საქაღალდეში ვერ მოიძებნა!")

    html = index_path.read_text(encoding="utf-8")
    if "ICAR_GPS_POLL_MS" in html:
        print("= index.html უკვე განახლებულია ICAR GPS ინტეგრაციით.")
        return

    # 1. Settings პანელში "რეალური GPS (ICAR)" გადამრთველი
    sim_row = """                <div class="settings-row mt-1.5" onclick="toggleDogSim()">
                  <div class="settings-row-label">
                    <i data-lucide="radio" class="w-4 h-4"></i>
                    <span data-i18n="simMode">სიმულაციური რეჟიმი</span>
                  </div>
                  <div id="simToggle" class="settings-toggle" role="switch" aria-checked="false">
                    <div class="settings-toggle-knob"></div>
                  </div>
                </div>"""
    real_row = sim_row + """
                <div class="settings-row mt-1.5" onclick="toggleRealGps()">
                  <div class="settings-row-label">
                    <i data-lucide="satellite" class="w-4 h-4"></i>
                    <span data-i18n="realGpsMode">რეალური GPS (ICAR)</span>
                  </div>
                  <div id="realGpsToggle" class="settings-toggle" role="switch" aria-checked="false">
                    <div class="settings-toggle-knob"></div>
                  </div>
                </div>"""
    if sim_row not in html:
        raise RuntimeError("Settings-ში simToggle ვერ მოიძებნა!")
    html = html.replace(sim_row, real_row, 1)

    # 2. dogsScreen-ში "ICAR" სინქრონიზაციის ღილაკი დამატების გვერდით
    add_dog_btn = """          <button class="btn green !min-h-[36px] text-xs px-3" onclick="openAddDogModal()">
            <i data-lucide="plus" class="w-3.5 h-3.5"></i>
            <span data-i18n="addDog">დამატება</span>
          </button>"""
    add_dog_group = """          <div class="flex items-center gap-1.5">
            <button class="btn dark !min-h-[36px] text-xs px-2.5" onclick="syncIcarDogsNow()" title="ICAR GPS სინქრონიზაცია">
              <i data-lucide="satellite" class="w-3.5 h-3.5 text-emerald-400"></i>
              <span data-i18n="syncIcarBtn">ICAR</span>
            </button>
            <button class="btn green !min-h-[36px] text-xs px-3" onclick="openAddDogModal()">
              <i data-lucide="plus" class="w-3.5 h-3.5"></i>
              <span data-i18n="addDog">დამატება</span>
            </button>
          </div>"""
    if add_dog_btn not in html:
        raise RuntimeError("dogsScreen-ში openAddDogModal ღილაკი ვერ მოიძებნა!")
    html = html.replace(add_dog_btn, add_dog_group, 1)

    # 3. dogModal-ში საყელურის რეალური SN ID ველი
    collar_color_block = """        <div>
          <label class="text-slate-400 font-bold block mb-1" data-i18n="collarColor">საყურის ფერი</label>"""
    collar_id_block = """        <div>
          <label class="text-slate-400 font-bold block mb-1" data-i18n="collarIdLabel">საყელურის ID (GPS SN)</label>
          <input id="newDogCollarId" class="input" placeholder="მაგ. 89062164431" autocomplete="off">
        </div>
""" + collar_color_block
    if collar_color_block not in html:
        raise RuntimeError("dogModal-ში collarColor ველი ვერ მოიძებნა!")
    html = html.replace(collar_color_block, collar_id_block, 1)

    # 4. STORAGE + i18n გასაღებები
    old_storage = "      paCategories: 'wildtrack_pa_categories'\n    };"
    new_storage = "      paCategories: 'wildtrack_pa_categories',\n      realGps: 'wildtrack_real_gps'\n    };"
    if old_storage not in html:
        raise RuntimeError("STORAGE ბლოკი ვერ მოიძებნა!")
    html = html.replace(old_storage, new_storage, 1)

    html = html.replace(
        "simMode: 'სიმულაციური რეჟიმი',",
        "simMode: 'სიმულაციური რეჟიმი',\n        realGpsMode: 'რეალური GPS (ICAR)',\n        realGpsOn: 'რეალური GPS ჩართულია',\n        realGpsOff: 'რეალური GPS გამორთულია',\n        collarIdLabel: 'საყელურის ID (GPS SN)',\n        syncIcarBtn: 'ICAR',",
        1,
    )
    html = html.replace(
        "simMode: 'Simulation Mode',",
        "simMode: 'Simulation Mode',\n        realGpsMode: 'Real GPS (ICAR)',\n        realGpsOn: 'Real GPS enabled',\n        realGpsOff: 'Real GPS paused',\n        collarIdLabel: 'Collar ID (GPS SN)',\n        syncIcarBtn: 'ICAR',",
        1,
    )

    # 5. ოფლაინ სტატუსი და მარკერის ვიზუალი
    old_status_fn = """    function getDogStatusBadge(state) {
      if (state === 'pointing') return `<span class="text-red-400 font-black">${t('statusPoint')}</span>`;
      if (state === 'barking') return `<span class="text-amber-400 font-black">${t('statusBark')}</span>`;
      if (state === 'running') return `<span class="text-emerald-400 font-bold">${t('statusRun')}</span>`;
      return `<span class="text-slate-400 font-bold">${t('statusRest')}</span>`;
    }"""
    new_status_fn = """    function getDogStatusBadge(state) {
      if (state === 'pointing') return `<span class="text-red-400 font-black">${t('statusPoint')}</span>`;
      if (state === 'barking') return `<span class="text-amber-400 font-black">${t('statusBark')}</span>`;
      if (state === 'running') return `<span class="text-emerald-400 font-bold">${t('statusRun')}</span>`;
      if (state === 'offline') return `<span class="text-slate-500 font-bold">${currentLang === 'ka' ? '⚫ ოფლაინ' : '⚫ OFFLINE'}</span>`;
      return `<span class="text-slate-400 font-bold">${t('statusRest')}</span>`;
    }"""
    if old_status_fn not in html:
        raise RuntimeError("getDogStatusBadge ვერ მოიძებნა!")
    html = html.replace(old_status_fn, new_status_fn, 1)

    old_marker_div = '<div class="dog-marker-container" style="color:${dog.color}">'
    new_marker_div = '<div class="dog-marker-container" style="color:${dog.color};opacity:${dog.state === \'offline\' ? 0.55 : 1}">'
    if old_marker_div in html:
        html = html.replace(old_marker_div, new_marker_div, 1)

    # 6. toggleSettingsPanel-ში გადამრთველის განახლება
    old_set_panel = "        updateDogSimButtonUI();"
    new_set_panel = "        updateDogSimButtonUI();\n        updateRealGpsButtonUI();"
    if old_set_panel in html:
        html = html.replace(old_set_panel, new_set_panel, 1)

    # 7. openAddDogModal / openEditDogModal / saveNewDog collarId ველით
    html = html.replace(
        "document.getElementById('newDogColor').value = '#f59e0b';",
        "document.getElementById('newDogColor').value = '#f59e0b';\n      const cidEl = document.getElementById('newDogCollarId');\n      if (cidEl) cidEl.value = '';",
        1,
    )
    html = html.replace(
        "document.getElementById('newDogColor').value = dog.color || '#f59e0b';",
        "document.getElementById('newDogColor').value = dog.color || '#f59e0b';\n      const cidEl = document.getElementById('newDogCollarId');\n      if (cidEl) cidEl.value = dog.collarId || '';",
        1,
    )
    html = html.replace(
        "const color = document.getElementById('newDogColor').value;\n      const typeEl = document.getElementById('newDogType');",
        "const color = document.getElementById('newDogColor').value;\n      const collarIdInput = (document.getElementById('newDogCollarId')?.value || '').trim();\n      const typeEl = document.getElementById('newDogType');",
        1,
    )
    html = html.replace(
        "dog.color = color;\n        dog.type = unitType;",
        "dog.color = color;\n        if (collarIdInput) dog.collarId = collarIdInput;\n        dog.type = unitType;",
        1,
    )
    html = html.replace(
        "collarId: `CH-0${(dogs.length + 1)} • ID:${Math.floor(10 + Math.random() * 89)}`,",
        "collarId: collarIdInput || `CH-0${(dogs.length + 1)} • ID:${Math.floor(10 + Math.random() * 89)}`,",
        1,
    )

    # 8. toggleDogSim-ში რეალური GPS-ის გათიშვა, როცა სიმულაცია ირთვება
    old_toggle_sim = """    function toggleDogSim() {
      if (dogSimRunning) {
        stopDogSim();
        toast(t('simOff'));
      } else {
        startDogSim();
        toast(t('simOn'));
      }
    }"""
    new_toggle_sim = """    function toggleDogSim() {
      if (dogSimRunning) {
        stopDogSim();
        toast(t('simOff'));
      } else {
        if (realGpsEnabled) stopRealGpsPolling(false);
        startDogSim();
        toast(t('simOn'));
      }
    }"""
    if old_toggle_sim not in html:
        raise RuntimeError("toggleDogSim ვერ მოიძებნა!")
    html = html.replace(old_toggle_sim, new_toggle_sim, 1)

    # 9. რეალური ICAR GPS ძრავის ჩამატება updateDogSimButtonUI-ის შემდეგ
    icar_engine_js = """
    // ===================== REAL GPS TRACKER SYNC (ICAR via /api/gps) =====================
    const ICAR_GPS_POLL_MS = 10000;
    const ICAR_COLORS = ['#f59e0b', '#38bdf8', '#a855f7', '#10b981', '#ef4444', '#eab308'];
    let realGpsEnabled = localStorage.getItem(STORAGE.realGps) === 'true';
    let realGpsTimer = null;
    let realGpsFetching = false;

    function updateRealGpsButtonUI() {
      const el = document.getElementById('realGpsToggle');
      if (el) {
        el.classList.toggle('on', realGpsEnabled);
        el.setAttribute('aria-checked', realGpsEnabled ? 'true' : 'false');
      }
    }

    function matchDogForIcarDevice(dev) {
      const sn = String(dev.sn || '');
      const icarId = String(dev.icarId || '');
      return dogs.find((d) => {
        const cid = String(d.collarId || '');
        if (sn && (cid === sn || cid.includes(sn))) return true;
        if (icarId && (String(d.icarId || '') === icarId || cid.includes(icarId))) return true;
        if (dev.name && d.name && d.name.trim() === dev.name.trim()) return true;
        return false;
      });
    }

    function dogsAreOnlyDefaultDemo() {
      return dogs.length > 0 && dogs.every((d) => /^dog_[123]$/.test(String(d.id)));
    }

    async function fetchRealIcarDogs(importMissing = false) {
      if (realGpsFetching || !navigator.onLine) return;
      if (!sb || !isMember()) return;
      realGpsFetching = true;
      try {
        const { data: sessData } = await sb.auth.getSession();
        const token = sessData?.session?.access_token;
        if (!token) return;

        const res = await fetch('/api/gps', {
          method: 'POST',
          cache: 'no-store',
          headers: { Authorization: 'Bearer ' + token }
        });
        if (!res.ok) {
          const errJson = await res.json().catch(() => ({}));
          throw new Error(errJson.error || ('HTTP ' + res.status));
        }
        const payload = await res.json();
        const list = Array.isArray(payload.devices) ? payload.devices : [];
        if (!list.length) return;

        // თუ მხოლოდ საწყისი დემო ძაღლებია, ავტომატურად ჩავანაცვლოთ რეალურებით
        const shouldReplaceDemo = dogsAreOnlyDefaultDemo();
        if (shouldReplaceDemo) {
          dogMarkers.forEach((m) => m.remove());
          dogMarkers.clear();
          dogTrails.forEach((tr) => tr.remove());
          dogTrails.clear();
          dogs = [];
          importMissing = true;
        }

        let changed = false;
        list.forEach((dev, idx) => {
          let dog = matchDogForIcarDevice(dev);
          if (!dog && (importMissing || dogs.length === 0)) {
            dog = {
              id: 'icar_' + dev.sn,
              icarId: dev.icarId,
              name: dev.name,
              breed: dev.modelName || 'IK122T',
              color: ICAR_COLORS[dogs.length % ICAR_COLORS.length],
              type: 'dog',
              collarId: dev.sn,
              battery: dev.battery != null ? dev.battery : 100,
              speed: dev.speed || 0,
              state: dev.state || 'resting',
              barkRate: 0,
              bearing: dev.bearing || 0,
              totalDistance: dev.distanceKm || 0,
              lat: dev.lat,
              lng: dev.lng,
              trail: [[dev.lat, dev.lng]]
            };
            dogs.push(dog);
            changed = true;
            return;
          }
          if (!dog) return;

          const prevLat = dog.lat, prevLng = dog.lng;
          dog.icarId = dev.icarId;
          if (dev.battery != null) dog.battery = dev.battery;
          dog.speed = dev.speed || 0;
          dog.bearing = dev.bearing || 0;
          dog.totalDistance = dev.distanceKm || dog.totalDistance;
          dog.state = dev.state || 'resting';
          dog.lat = dev.lat;
          dog.lng = dev.lng;

          if (!dog.trail) dog.trail = [];
          const movedM = (Number.isFinite(prevLat) && Number.isFinite(prevLng))
            ? haversineMeters(prevLat, prevLng, dev.lat, dev.lng)
            : 999;
          if (dog.trail.length === 0 || movedM >= 3) {
            dog.trail.push([dev.lat, dev.lng]);
            if (dog.trail.length > 80) dog.trail.shift();
          }
          changed = true;
        });

        if (changed) {
          persistStorage();
          refreshDogUI();
          if (followedDogId) {
            const fd = dogs.find((x) => x.id === followedDogId);
            if (fd && map) map.panTo([fd.lat, fd.lng], { animate: true });
          }
        }
      } catch (err) {
        console.warn('ICAR sync error:', err);
        if (importMissing) {
          toast((currentLang === 'ka' ? 'ICAR შეცდომა: ' : 'ICAR error: ') + (err.message || err), 3500);
        }
      } finally {
        realGpsFetching = false;
      }
    }

    function startRealGpsPolling(importMissing = false) {
      if (dogSimRunning) stopDogSim();
      realGpsEnabled = true;
      localStorage.setItem(STORAGE.realGps, 'true');
      updateRealGpsButtonUI();
      if (realGpsTimer) clearInterval(realGpsTimer);
      fetchRealIcarDogs(importMissing);
      realGpsTimer = setInterval(() => {
        if (!document.hidden && realGpsEnabled) fetchRealIcarDogs(false);
      }, ICAR_GPS_POLL_MS);
    }

    function stopRealGpsPolling(saveState = true) {
      if (realGpsTimer) clearInterval(realGpsTimer);
      realGpsTimer = null;
      realGpsEnabled = false;
      if (saveState) localStorage.setItem(STORAGE.realGps, 'false');
      updateRealGpsButtonUI();
    }

    function toggleRealGps() {
      if (realGpsEnabled) {
        stopRealGpsPolling(true);
        toast(t('realGpsOff'));
      } else {
        startRealGpsPolling(true);
        toast(t('realGpsOn'));
      }
    }

    async function syncIcarDogsNow() {
      toast(currentLang === 'ka' ? 'ICAR საყელურები იტვირთება...' : 'Syncing ICAR collars...');
      await fetchRealIcarDogs(true);
      if (!realGpsEnabled) startRealGpsPolling(false);
    }

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && realGpsEnabled) fetchRealIcarDogs(false);
    });
"""

    sim_btn_ui_end = """      if (el) {
        el.classList.toggle('on', dogSimRunning);
        el.setAttribute('aria-checked', dogSimRunning ? 'true' : 'false');
      }
    }"""
    if sim_btn_ui_end not in html:
        raise RuntimeError("updateDogSimButtonUI ვერ მოიძებნა!")
    html = html.replace(sim_btn_ui_end, sim_btn_ui_end + "\n" + icar_engine_js, 1)

    # 10. authLogout / onAuthSuccess / boot-ში რეალური GPS-ის ჩართვა
    html = html.replace(
        "    async function authLogout() {\n      teardownChat();",
        "    async function authLogout() {\n      if (typeof stopRealGpsPolling === 'function') stopRealGpsPolling(false);\n      teardownChat();",
        1,
    )
    html = html.replace(
        "      await reloadDogsFromCloud();\n      initChat();",
        "      await reloadDogsFromCloud();\n      if (realGpsEnabled) startRealGpsPolling(false);\n      initChat();",
        1,
    )
    html = html.replace(
        "      updateDogSimButtonUI();\n      applyDogsVisibility();",
        "      updateDogSimButtonUI();\n      updateRealGpsButtonUI();\n      applyDogsVisibility();",
        1,
    )

    bak = Path("index.html.before_icar.bak")
    if not bak.exists():
        shutil.copy2(index_path, bak)
        print(f"+ შეიქმნა სარეზერვო ასლი: {bak.name}")

    index_path.write_text(html, encoding="utf-8")
    print("+ index.html წარმატებით განახლდა რეალური ICAR GPS-ის მხარდაჭერით!")


if __name__ == "__main__":
    patch()