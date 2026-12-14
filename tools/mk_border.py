"""Extract the Georgia country outline (relation 28699) as a GeoJSON Polygon."""
import json, math, os

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, 'border_raw.json')
OUT = os.path.join(HERE, 'geo_border.geojson')
EARTH_R = 6378137.0


def area_m2(ring):
    if len(ring) < 4:
        return 0.0
    s = 0.0
    for i in range(len(ring) - 1):
        x1, y1 = math.radians(ring[i][0]), math.radians(ring[i][1])
        x2, y2 = math.radians(ring[i + 1][0]), math.radians(ring[i + 1][1])
        s += (x2 - x1) * (2 + math.sin(y1) + math.sin(y2))
    return abs(s * EARTH_R * EARTH_R / 2.0)


def stitch(ways):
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
        if len(cur) >= 4:
            if cur[0] != cur[-1]:
                cur = cur + [cur[0]]
            if len(cur) >= 4:
                rings.append(cur)
    return rings


d = json.load(open(SRC, encoding='utf-8'))
e = [x for x in d['elements'] if x['type'] == 'relation'][0]
ways = [[[p['lon'], p['lat']] for p in m['geometry']] for m in e['members'] if m.get('geometry')]
rings = stitch(ways)
rings.sort(key=area_m2, reverse=True)
print('rings:', len(rings), 'largest area (Mha):', round(area_m2(rings[0]) / 1e10, 2))

fc = {
    'type': 'FeatureCollection',
    'features': [{
        'type': 'Feature',
        'properties': {'id': 28699, 'name': 'Georgia'},
        'geometry': {'type': 'Polygon', 'coordinates': [rings[0]]},
    }],
}
json.dump(fc, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
print('wrote', OUT)
