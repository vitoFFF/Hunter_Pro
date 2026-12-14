# Protected Areas data pipeline

Rebuilds `assets/protected-areas.geojson` (and the `.low.` / `.min.` LOD
variants) from OpenStreetMap. Run this only when refreshing the data — the
committed GeoJSON is what the app actually loads.

## Why OSM

The Agency of Protected Areas lists 112 protected areas but publishes **no
downloadable geometry**. The WDPA API rejects unauthenticated requests (401).
Only ~63 Georgian protected areas are mapped in OSM today, so that is what
ships — rather than hand-drawn approximations.

## Steps

```bash
# 1. Fetch relation geometry from Overpass (~15 MB, allow time)
curl -s --max-time 280 \
  -H "User-Agent: WildTrack-PWA/1.0 (data refresh)" \
  -o pa_geom.json \
  "https://overpass-api.de/api/interpreter" \
  --data-urlencode "data@tools/overpass-protected-areas.sql"

# 2. Fetch Georgia's country outline, used to drop foreign areas that
#    merely overlap the bbox (~730 KB)
curl -s --max-time 240 \
  -H "User-Agent: WildTrack-PWA/1.0 (data refresh)" \
  -o border_raw.json \
  "https://overpass-api.de/api/interpreter" \
  --data-urlencode "data@tools/overpass-georgia-border.sql"

# 3. Turn the border relation into a GeoJSON Polygon
python tools/mk_border.py

# 4. Build the three LOD tiers into assets/
python tools/build_pa.py assets/protected-areas.geojson
```

`build_pa.py` reads `pa_geom.json` and `geo_border.geojson` from its own
directory by default — adjust `SRC` / `GEO_BORDER` at the top if you put them
elsewhere.

## What the builder does

- Stitches OSM member ways into closed rings (largest ring = polygon exterior,
  smaller meaningful rings = holes)
- Drops any area whose centroid falls outside the Georgia border polygon
  (several Russian / Armenian / Turkish protected areas overlap the bbox)
- Keeps Abkhazia and the former South Ossetian AO — they are Georgian
  territory that the country relation does not cover — flagged as
  `disputed_territory: true`
- Classifies each area from `protect_class`, `protection_title`, and Georgian /
  Russian / Abkhazian name patterns
- Simplifies at three tolerances (in metres), never reducing a ring below the
  4 points a Polygon requires
- Forces every ring closed, so no tolerance can produce an invalid polygon

## Licensing

ODbL. Attribution is written into every feature as
`source: "OpenStreetMap contributors, ODbL"`.
