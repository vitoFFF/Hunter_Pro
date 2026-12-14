"""
WildTrack — Georgia Protected Areas layer builder.

Source: OpenStreetMap (Overpass API), ODbL. Relation-based protected areas only.
Output: assets/protected-areas.geojson, ready for the PWA layer.

Design notes
------------
* Relations in Georgia proper only. Several OSM protected areas straddle the
  border or sit in neighbouring countries and overlap the country bbox, so we
  test that the feature's centroid falls inside the Georgia border polygon.
* Rings: member ways are stitched into closed rings. The largest ring becomes the
  Polygon exterior; smaller rings that are a meaningful fraction of it are kept
  as holes. Everything else (unclosed slivers) is dropped.
* Rings are FORCED closed before simplification so a tolerance can never produce
  an unclosed ring, and simplification tolerance scales with feature size so
  small natural monuments keep their shape while big parks get a cheap shell.
"""
import json, math, sys, os
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, 'pa_geom.json')
GEO_BORDER = os.path.join(HERE, 'geo_border.geojson')
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, 'protected-areas.geojson')
OUT_DIR = os.path.abspath(os.path.dirname(OUT)) if os.path.dirname(OUT) else '.'

EARTH_R = 6378137.0


def haversine(a, b):
    p1, p2 = math.radians(a[1]), math.radians(b[1])
    dp, dl = p2 - p1, math.radians(b[0] - a[0])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(min(1.0, math.sqrt(h)))


def _shoelace_m2(ring):
    if len(ring) < 4:
        return 0.0
    s = 0.0
    for i in range(len(ring) - 1):
        x1, y1 = math.radians(ring[i][0]), math.radians(ring[i][1])
        x2, y2 = math.radians(ring[i + 1][0]), math.radians(ring[i + 1][1])
        s += (x2 - x1) * (2 + math.sin(y1) + math.sin(y2))
    return s * EARTH_R * EARTH_R / 2.0


def ring_area_m2(ring):
    return abs(_shoelace_m2(ring))


def signed_area_m2(ring):
    return _shoelace_m2(ring)


def point_line_dist_m(pt, a, b):
    ax, ay = math.radians(a[0]), math.radians(a[1])
    bx, by = math.radians(b[0]), math.radians(b[1])
    px, py = math.radians(pt[0]), math.radians(pt[1])
    dx, dy = bx - ax, by - ay
    seg = dx * dx + dy * dy
    if seg == 0:
        return haversine(pt, a)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg))
    return haversine(pt, [math.degrees(ax + t * dx), math.degrees(ay + t * dy)])


def close_ring(ring):
    """Guarantee a closed ring; never returns fewer than 4 points."""
    if len(ring) < 3:
        return None
    if ring[0] != ring[-1]:
        ring = ring + [ring[0]]
    return ring if len(ring) >= 4 else None


def rdp(ring, tol):
    """Douglas-Peucker on a closed ring, preserving the first/last point."""
    n = len(ring)
    if n < 5:
        return ring
    keep = [False] * n
    keep[0] = keep[n - 1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        dmax, idx = 0.0, -1
        for k in range(i + 1, j):
            d = point_line_dist_m(ring[k], ring[i], ring[j])
            if d > dmax:
                dmax, idx = d, k
        if dmax > tol and idx >= 0:
            keep[idx] = True
            stack.append((i, idx))
            stack.append((idx, j))
    out = [p for p, k in zip(ring, keep) if k]
    # never collapse a ring below the 4 points a Polygon needs
    if len(out) < 4 and n >= 4:
        step = n / 4.0
        out = [ring[int(i * step) % n] for i in range(4)]
    return out


def stitch(ways):
    """Join member ways end-to-end into closed rings."""
    segs = [list(w) for w in ways if len(w) >= 2]
    rings = []
    while segs:
        cur = segs.pop(0)
        changed = True
        while changed:
            changed = False
            for i, other in enumerate(segs):
                if other[0] == cur[-1]:
                    cur = cur + other[1:]; segs.pop(i); changed = True; break
                if other[-1] == cur[0]:
                    cur = other[:-1] + cur; segs.pop(i); changed = True; break
                if other[-1] == cur[-1]:
                    cur = cur + list(reversed(other))[1:]; segs.pop(i); changed = True; break
                if other[0] == cur[0]:
                    cur = list(reversed(other))[:-1] + cur; segs.pop(i); changed = True; break
        r = close_ring(cur)
        if r:
            rings.append(r)
    return rings


def point_in_ring(pt, ring):
    """Ray casting; ring is [ [lon, lat], ... ] closed."""
    x, y = pt
    inside = False
    n = len(ring)
    for i in range(n - 1):
        x1, y1 = ring[i]
        x2, y2 = ring[i + 1]
        if (y1 > y) != (y2 > y):
            xint = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xint:
                inside = not inside
    return inside


def in_breakaway(lon, lat):
    """
    Envelope for the parts of Georgia its OSM country relation does not cover
    (Abkhazia, and the former South Ossetian AO). Kept deliberately tight:
    a loose box here wrongly pulls in Russian protected areas just north of the
    Caucasus ridge, so the envelope must sit inside the real border.
    """
    abkhazia = 41.40 <= lat <= 43.60 and 39.95 <= lon <= 41.60
    south_ossetia = 42.20 <= lat <= 42.75 and 43.85 <= lon <= 44.30
    return abkhazia or south_ossetia


def load_geo_border():
    """Georgia country outline as a single outer ring, or None."""
    if not os.path.exists(GEO_BORDER):
        return None
    d = json.load(open(GEO_BORDER, encoding='utf-8'))
    feats = d.get('features') or ([d] if d.get('type') == 'Feature' else [])
    for f in feats:
        g = f.get('geometry') or {}
        if g.get('type') != 'Polygon':
            continue
        # coordinates may be [outer, hole, ...] or [[outer]] depending on source
        coords = g['coordinates']
        rings = coords if isinstance(coords[0][0][0], (int, float)) else [coords]
        rings = [r for r in rings if len(r) >= 4]
        if not rings:
            continue
        rings.sort(key=lambda r: ring_area_m2(r), reverse=True)
        return rings[0]
    return None


def classify(tags):
    name = tags.get('name') or tags.get('name:ka') or ''
    name_en = tags.get('name:en') or ''
    pc = (tags.get('protect_class') or '').strip().lower()
    pt = (tags.get('protection_title') or '').strip().lower()

    if 'national park' in pt:
        return 'national_park', 'II'
    if 'strict nature reserve' in pt:
        return 'reserve', 'Ia'
    if 'protected landscape' in pt:
        return 'protected_landscape', 'V'
    if 'natural monument' in pt or 'ბუნების ძეგლი' in name:
        return 'natural_monument', 'III'
    if 'managed reserve' in pt:
        return 'managed_reserve', 'IV'

    if 'ეროვნული პარკი' in name or 'დაცული ტერიტორიები' in name:
        return 'national_park', 'II'
    if 'სახელმწიფო ნაკრძალი' in name or 'ნაკრძალი' in name or 'заповедник' in name.lower() or 'аҳәырԥсарра' in name:
        return 'reserve', 'Ia'
    if 'დაცული ლანდშაფტი' in name:
        return 'protected_landscape', 'V'
    if 'ბუნების ძეგლი' in name:
        return 'natural_monument', 'III'
    if 'აღკვეთილი' in name:
        return 'managed_reserve', 'IV'

    if pc in ('1', '1a'):
        return 'reserve', 'Ia'
    if pc == '2':
        return 'national_park', 'II'
    if pc == '3':
        return 'natural_monument', 'III'
    if pc == '4':
        return 'managed_reserve', 'IV'
    if pc == '5':
        return 'protected_landscape', 'V'
    if pc == '6':
        return 'multiple_use', 'VI'
    return 'other', ''


def build():
    d = json.load(open(SRC, encoding='utf-8'))
    els = [e for e in d['elements'] if e['type'] == 'relation']
    border = load_geo_border()
    if border:
        print('georgia border ring loaded:', len(border), 'pts,',
              round(ring_area_m2(border) / 1e10, 2), 'Mha')

    features, stats, skipped, non_geo = [], defaultdict(int), [], []
    t_features = {'full': [], 'low': [], 'min': []}

    for e in els:
        tags = e.get('tags', {})
        name = tags.get('name') or tags.get('name:ka')
        if not name:
            skipped.append((e['id'], 'no name')); continue

        ways = [[ [p['lon'], p['lat']] for p in m['geometry']]
                for m in e.get('members', []) if m.get('geometry')]
        ways = [w for w in ways if w]
        if not ways:
            skipped.append((e['id'], name, 'no geometry')); continue

        rings = stitch(ways)
        if not rings:
            skipped.append((e['id'], name, 'no closed ring')); continue
        rings.sort(key=lambda r: ring_area_m2(r), reverse=True)
        main = rings[0]
        main_area = ring_area_m2(main)

        # centroid of the main ring
        lats = [p[1] for p in main]
        lons = [p[0] for p in main]
        cx = sum(lons) / len(lons)
        cy = sum(lats) / len(lats)

        if border and not point_in_ring((cx, cy), border):
            # Georgia's OSM country outline stops short of Abkhazia and the
            # former South Ossetian AO. Those areas are Georgian territory, so
            # keep them but flag them instead of silently dropping them.
            if not in_breakaway(cx, cy):
                non_geo.append((e['id'], name))
                continue
            disputed = True
        else:
            disputed = False

        # holes = interior rings big enough to matter
        holes = [r for r in rings[1:] if ring_area_m2(r) >= main_area * 0.35]

        # winding: outer CCW
        if signed_area_m2(main) < 0:
            main = list(reversed(main))
        hole_rings = []
        for h in holes:
            hole_rings.append(list(reversed(h)) if signed_area_m2(h) > 0 else h)

        size = math.sqrt(max(main_area, 1.0))

        def simp(r, tol):
            out = rdp(r, tol)
            out = close_ring(out)
            return out

        cat, iucn = classify(tags)
        stats[cat] += 1

        # LOD tiers. Tolerance is in METERS (point_line_dist_m returns meters).
        # Each tier keeps at least 4 points per ring so a Polygon is never
        # reduced to a sliver.
        #   full  -> zoom >= 15 (field use, near-exact boundary)
        #   low   -> zoom 10-14 (regional view)
        #   min   -> zoom < 10  (country overview, cheapest to draw)
        tiers = [
            ('full', max(8.0,    min(200.0,  size * 0.00004))),
            ('low',  max(60.0,   min(1500.0, size * 0.00020))),
            ('min',  max(250.0,  min(6000.0, size * 0.00080))),
        ]

        for tier_name, tol in tiers:
            out_rings = [simp(main, tol)] + [simp(h, tol) for h in hole_rings]
            out_rings = [r for r in out_rings if r and len(r) >= 4]
            if not out_rings:
                continue
            t_features[tier_name].append({
                'type': 'Feature',
                'geometry': {'type': 'Polygon', 'coordinates': out_rings},
                'properties': {
                    'id': 'osm-rel-' + str(e['id']),
                    'osm_id': e['id'],
                    'name': name,
                    'name_en': tags.get('name:en') or '',
                    'category': cat,
                    'iucn': iucn,
                    'operator': tags.get('operator:en') or tags.get('operator') or '',
                    'area_ha': round(main_area / 10000.0, 1),
                    'centroid': [round(cx, 6), round(cy, 6)],
                    'source': 'OpenStreetMap contributors, ODbL',
                    'hunting_status': 'prohibited' if cat in ('reserve', 'national_park', 'protected_landscape') else 'restricted',
                    'disputed_territory': bool(disputed),
                },
            })

    print('features:', len(t_features['full']))
    for k in sorted(stats):
        print('  ', k, stats[k])
    print('skipped:', skipped)
    print('outside georgia (dropped):', non_geo)

    # Write one file per LOD tier into OUT_DIR.
    written = []
    for tier in ('full', 'low', 'min'):
        fc = {
            'type': 'FeatureCollection',
            'name': 'Georgia Protected Areas',
            'source': 'OpenStreetMap (Overpass API), ODbL',
            'lod': tier,
            'count': len(t_features[tier]),
            'features': t_features[tier],
        }
        path = os.path.join(OUT_DIR, 'protected-areas' + ('' if tier == 'full' else '.' + tier) + '.geojson')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(fc, f, ensure_ascii=False, separators=(',', ':'))
        written.append((tier, len(t_features[tier]), os.path.getsize(path)))

    for tier, n, sz in written:
        print(f'  {tier:<5} {n:>3} feats  {sz / 1024:.0f} KB  -> {os.path.join(OUT_DIR, "protected-areas" + ("" if tier == "full" else "." + tier) + ".geojson")}')


if __name__ == '__main__':
    build()
