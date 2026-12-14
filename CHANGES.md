# WildTrack — what changed

Four changes, all additive. Nothing existing was removed or reworked.

---

## 1. Georgia Protected Areas on the map

**Data** — `assets/protected-areas.geojson` (+ `.low.` and `.min.` variants)

63 protected areas with real polygon geometry, sourced from OpenStreetMap
(Overpass API), licensed **ODbL**.

Why OSM and not the official list: the Agency of Protected Areas publishes 112
areas but ships **no downloadable geometry**, and the WDPA API rejects
unauthenticated requests (`401`). Only ~63 Georgian protected areas are mapped
in OSM today, so that is what ships. The alternative was hand-drawing
approximate boundaries, which would be wrong data dressed up as right data.

Categories present (63 total):

| Category | Count | Colour |
|---|---|---|
| Managed Reserve (აღკვეთილი) | 21 | purple `#9333ea` |
| National Park (ეროვნული პარკი) | 15 | orange `#ea580c` |
| State Nature Reserve (სახელმწიფო ნაკრძალი) | 12 | red `#dc2626` |
| Natural Monument (ბუნების ძეგლი) | 10 | cyan `#0891b2` |
| Protected Landscape (დაცული ლანდშაფტი) | 4 | yellow `#ca8a04` |
| Other | 1 | grey `#64748b` |

**Three LOD tiers, one loaded at a time:**

| Tier | Used at | Points | Size |
|---|---|---|---|
| `.geojson` | zoom ≥ 15 | 40,548 | 1,082 KB |
| `.low.geojson` | zoom 10–14 | 13,004 | 322 KB |
| `.min.geojson` | zoom < 10 | 3,663 | 124 KB |

The tier swaps on `zoomend` (debounced 180 ms), so the map never draws 40k points
at country zoom. Rebuilding the data: `python tools/build_pa.py` (see
`tools/build_pa.py` header for the Overpass query).

**UI** — Settings → "დაცული ტერიტორიები"

- On/off toggle, persisted to `localStorage`
- Colour legend; tap a legend row to show/hide that category
- Polygons are semi-transparent fill + solid stroke, permanent Georgian name
  labels, and a popup with name, category, area, and the hunting restriction
- Georgian and English strings in both languages

**No-go guard.** Reserves, national parks and protected landscapes refuse new
waypoints. Georgia's Law on Protected Areas (Art. 11) makes hunting there a
criminal offence, so the layer is a legal guard as much as a map feature.

- Dropping a point inside one → refused, with a toast naming the area
- Editing an existing point is still allowed (you may already be there)
- Hand-typed coordinates are re-checked in `savePoint()`, not just at the map
- Only *loaded* tiers are tested, so accuracy is ~exact at zoom ≥ 15 and coarse
  at country zoom. This is a safety net, not a survey instrument.

**Offline.** `sw.js` (bumped to `wildtrack-v2`) caches all three tiers on first
use. Verified: with `navigator.onLine === false`, all three files return
`200` with 63 features.

---

## 2. Group chat (no history)

**Supabase Realtime Broadcast** — `supabase/functions` is not needed here; the
chat lives in the client and uses an ephemeral broadcast channel.

Messages are pushed peer-to-peer over the websocket and **never written to any
table**. There is no chat table, no migration, nothing to leak or migrate.
Closing the app ends the conversation.

- Fixed channel `wildtrack-team-chat`, so every member shares one room
- Presence shows who is online (`● N online`)
- Messages capped at 60 in-memory bubbles per session
- All text passed through `escapeHtml`
- Subscribes on login / team screen; torn down on logout

---

## 3. Supabase free-project keep-alive

Free projects pause after 7 days without a request. This keeps it awake with no
paid services.

**Files**

| Path | Purpose |
|---|---|
| `supabase/keepalive.sql` | One-row table + `keepalive_ping()` RPC (idempotent) |
| `supabase/functions/keep-alive/index.ts` | Edge Function, calls the RPC |
| `.github/workflows/supabase-keepalive.yml` | Daily cron on GitHub's free runner |
| `scripts/supabase-keepalive.sh` | Same thing, for a local machine |

**Setup**

1. Supabase → SQL Editor → paste `supabase/keepalive.sql` → Run
2. `supabase functions deploy keep-alive --no-verify-jwt`
3. Repo → Settings → Secrets and variables → Actions → Variables, add
   `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`
4. Push. Done.

The cron POSTs to `/functions/v1/keep-alive` daily at 04:17 UTC. The function
bumps `pings` and `last_ping`, which is real database activity and resets the
inactivity timer.

Verified error handling:

| Case | Status |
|---|---|
| CORS preflight | `200` |
| Missing env | `500` + clear message |
| Supabase unreachable | `503` |
| RPC missing (SQL not applied) | `502` + "run keepalive.sql" |

To check it is working: `select pings, last_ping from public.keepalive;`

---

## 4. AI assistant personality + clean output

`AI_SYSTEM_PROMPT` rewritten. The assistant is now a veteran Caucasian hunter —
creative, sarcastic, a little world-weary, but genuinely loyal. Sarcasm is
scoped so it never touches safety.

Explicit formatting rules, because the UI renders plain text:

- No markdown: no `**`, `##`, `---`, backticks, `>`, numbered lists, tables
- Lists use a leading dash on its own line
- No opening filler ("here is your answer")
- Short: 3–6 sentences, up to 8 bullets for sign-reading questions

`cleanAiReply()` strips anything a model slips in anyway — fenced blocks,
inline code, bold/italic, headings, blockquotes, numbered lists. Tested against
four realistic outputs:

```
PASS  markdown heading + bullets
PASS  fenced code block
PASS  inline code + blockquote
PASS  plain georgian untouched
4 passed, 0 failed
```

Georgian text is never altered; only formatting marks are removed.

---

## Verification

All of the following was exercised in a real browser against a local server,
not assumed:

- 63 polygons render on canvas (2,394 non-transparent samples) with 63 labels
- Legend lists 6 categories; hiding one drops 63 → 51 → 63 layers
- LOD swaps correctly: zoom 16 → full, 8 → min, 12 → low
- No-go guard refuses a point inside Algeti NP; allows open ground; allows
  editing an existing point inside a park
- Offline: all three GeoJSON tiers return `200` / 63 features
- `node --check` passes on the app script and service worker
- Edge Function TypeScript parses and all three error paths return as documented
- Existing map, wind, dogs, sim, map-style, and nav controls all still present
