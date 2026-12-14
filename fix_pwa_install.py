#!/usr/bin/env python3
"""
WildTrack PWA Installability Fixer (Android Chrome / WebAPK + iOS):
1. Verifies icon-512.png is a real PNG (normalizes to 512x512 if needed) and generates icon-192.png.
2. Updates manifest.json with required 192x192 + 512x512 icons (separate any & maskable),
   root paths ('/'), and display: 'standalone'.
3. Updates index.html <head> (removes crossorigin="use-credentials", adds explicit <link rel="icon">,
   captures beforeinstallprompt early) and improves promptInstallApp() feedback.
4. Adds './icon-192.png' to sw.js PRECACHE and bumps cache to 'wildtrack-v4'.
5. Serves /manifest.json with Content-Type: application/manifest+json in Worker.

Usage:
  python fix_pwa_install.py --dry-run   # Diagnose & preview without writing
  python fix_pwa_install.py             # Backup + apply + verify
  python fix_pwa_install.py --restore   # Undo from latest backup
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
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

PNG_SIG = b"\x89PNG\r\n\x1a\n"


# ==============================================================================
# PURE-PYTHON PNG INSPECTOR & RESIZER (uses Pillow if available, zlib fallback)
# ==============================================================================

def inspect_png_header(path: Path) -> tuple[str, int, int]:
    data = path.read_bytes()
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg", 0, 0
    if not data.startswith(PNG_SIG) or len(data) < 24:
        return "unknown", 0, 0
    if data[12:16] != b"IHDR":
        return "unknown", 0, 0
    w, h = struct.unpack(">II", data[16:24])
    return "png", w, h


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _decode_png_rgba(png_bytes: bytes) -> tuple[int, int, bytearray]:
    if not png_bytes.startswith(PNG_SIG):
        raise RuntimeError("Not a valid PNG file")

    pos = 8
    w = h = bit_depth = color_type = interlace = None
    plte = b""
    trns = b""
    idat_parts = []

    while pos + 8 <= len(png_bytes):
        length, ctype = struct.unpack(">I4s", png_bytes[pos : pos + 8])
        pos += 8
        chunk_data = png_bytes[pos : pos + length]
        pos += length + 4  # skip CRC

        if ctype == b"IHDR":
            w, h, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", chunk_data)
        elif ctype == b"PLTE":
            plte = chunk_data
        elif ctype == b"tRNS":
            trns = chunk_data
        elif ctype == b"IDAT":
            idat_parts.append(chunk_data)
        elif ctype == b"IEND":
            break

    if w is None or h is None:
        raise RuntimeError("Missing IHDR chunk")
    if bit_depth != 8 or interlace != 0:
        raise RuntimeError(f"Unsupported PNG bit_depth={bit_depth}, interlace={interlace} (install Pillow to convert)")
    if color_type not in (0, 2, 3, 4, 6):
        raise RuntimeError(f"Unsupported PNG color_type={color_type}")

    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    raw = zlib.decompress(b"".join(idat_parts))
    stride = w * bpp
    expected = (stride + 1) * h
    if len(raw) < expected:
        raise RuntimeError("Corrupt PNG IDAT length")

    unfiltered = bytearray(w * h * bpp)
    idx = 0
    for y in range(h):
        ftype = raw[idx]
        idx += 1
        row_off = y * stride
        prev_off = (y - 1) * stride
        for x in range(stride):
            val = raw[idx]
            idx += 1
            left = unfiltered[row_off + x - bpp] if x >= bpp else 0
            up = unfiltered[prev_off + x] if y > 0 else 0
            up_left = unfiltered[prev_off + x - bpp] if (y > 0 and x >= bpp) else 0
            if ftype == 0:
                out = val
            elif ftype == 1:
                out = (val + left) & 0xFF
            elif ftype == 2:
                out = (val + up) & 0xFF
            elif ftype == 3:
                out = (val + ((left + up) >> 1)) & 0xFF
            elif ftype == 4:
                out = (val + _paeth(left, up, up_left)) & 0xFF
            else:
                raise RuntimeError(f"Unknown PNG filter type {ftype}")
            unfiltered[row_off + x] = out

    rgba = bytearray(w * h * 4)
    if color_type == 6:
        rgba[:] = unfiltered
    elif color_type == 2:
        si = di = 0
        for _ in range(w * h):
            rgba[di] = unfiltered[si]
            rgba[di + 1] = unfiltered[si + 1]
            rgba[di + 2] = unfiltered[si + 2]
            rgba[di + 3] = 255
            si += 3
            di += 4
    elif color_type == 0:
        si = di = 0
        for _ in range(w * h):
            g = unfiltered[si]
            rgba[di] = rgba[di + 1] = rgba[di + 2] = g
            rgba[di + 3] = 255
            si += 1
            di += 4
    elif color_type == 4:
        si = di = 0
        for _ in range(w * h):
            g = unfiltered[si]
            rgba[di] = rgba[di + 1] = rgba[di + 2] = g
            rgba[di + 3] = unfiltered[si + 1]
            si += 2
            di += 4
    elif color_type == 3:
        di = 0
        for px in unfiltered:
            pi = px * 3
            rgba[di] = plte[pi] if pi + 2 < len(plte) else 0
            rgba[di + 1] = plte[pi + 1] if pi + 2 < len(plte) else 0
            rgba[di + 2] = plte[pi + 2] if pi + 2 < len(plte) else 0
            rgba[di + 3] = trns[px] if px < len(trns) else 255
            di += 4

    return w, h, rgba


def _resize_rgba_box(src_w: int, src_h: int, rgba: bytearray, dst_w: int, dst_h: int) -> bytearray:
    out = bytearray(dst_w * dst_h * 4)
    scale_x = src_w / dst_w
    scale_y = src_h / dst_h

    for dy in range(dst_h):
        y0 = int(dy * scale_y)
        y1 = max(y0 + 1, min(src_h, int((dy + 1) * scale_y + 0.999)))
        for dx in range(dst_w):
            x0 = int(dx * scale_x)
            x1 = max(x0 + 1, min(src_w, int((dx + 1) * scale_x + 0.999)))
            r_sum = g_sum = b_sum = a_sum = cnt = 0
            for sy in range(y0, y1):
                row_base = sy * src_w * 4
                for sx in range(x0, x1):
                    p = row_base + sx * 4
                    a = rgba[p + 3]
                    r_sum += rgba[p] * a
                    g_sum += rgba[p + 1] * a
                    b_sum += rgba[p + 2] * a
                    a_sum += a
                    cnt += 1
            di = (dy * dst_w + dx) * 4
            if a_sum > 0:
                out[di] = min(255, r_sum // a_sum)
                out[di + 1] = min(255, g_sum // a_sum)
                out[di + 2] = min(255, b_sum // a_sum)
                out[di + 3] = min(255, a_sum // cnt)
            else:
                out[di] = out[di + 1] = out[di + 2] = out[di + 3] = 0
    return out


def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def _encode_png_rgba(w: int, h: int, rgba: bytearray) -> bytes:
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    stride = w * 4
    raw_lines = bytearray((stride + 1) * h)
    for y in range(h):
        dst_off = y * (stride + 1)
        raw_lines[dst_off] = 0
        src_off = y * stride
        raw_lines[dst_off + 1 : dst_off + 1 + stride] = rgba[src_off : src_off + stride]
    compressed = zlib.compress(bytes(raw_lines), 6)
    return PNG_SIG + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", compressed) + _png_chunk(b"IEND", b"")


def build_resized_png_bytes(src_path: Path, target_size: int) -> bytes:
    try:
        from PIL import Image  # type: ignore
        import io
        with Image.open(src_path) as im:
            resized = im.convert("RGBA").resize((target_size, target_size), Image.LANCZOS)
            buf = io.BytesIO()
            resized.save(buf, format="PNG", optimize=True)
            return buf.getvalue()
    except ImportError:
        w, h, rgba = _decode_png_rgba(src_path.read_bytes())
        if w == target_size and h == target_size:
            return src_path.read_bytes()
        resized = _resize_rgba_box(w, h, rgba, target_size, target_size)
        return _encode_png_rgba(target_size, target_size, resized)


# ==============================================================================
# FILE DISCOVERY & PATCHING
# ==============================================================================

def detect_nl(raw: str) -> str:
    return "\r\n" if "\r\n" in raw else "\n"


def norm_nl(raw: str) -> str:
    return raw.replace("\r\n", "\n")


def rest_nl(text: str, nl: str) -> str:
    return text.replace("\n", nl) if nl != "\n" else text


def iter_project_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".wildtrack_backup")
        ]
        for fn in filenames:
            yield Path(dirpath) / fn


def discover_targets(root: Path):
    workers, sws, htmls, manifests = [], [], [], []
    for p in iter_project_files(root):
        suf = p.suffix.lower()
        if suf not in (".js", ".mjs", ".html", ".htm", ".json"):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue

        if suf in (".js", ".mjs"):
            if all(k in text for k in ("handleAiApi", "handleGpsApi", "env.ASSETS.fetch", "export default")):
                workers.append(p)
            elif p.name == "sw.js" and all(k in text for k in ("PA_ASSETS", "PRECACHE")):
                sws.append(p)
        elif suf in (".html", ".htm"):
            if all(k in text for k in ("AI_SYSTEM_PROMPT", "promptInstallApp", "navigator.serviceWorker.register")):
                htmls.append(p)
        elif p.name == "manifest.json":
            if '"WildTrack"' in text and '"icons"' in text:
                manifests.append(p)

    return workers, sws, htmls, manifests


def patch_manifest(raw: str) -> tuple[str, str]:
    nl = detect_nl(raw)
    data = json.loads(raw)

    new_icons = [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ]

    if (
        data.get("start_url") == "/"
        and data.get("scope") == "/"
        and data.get("id") == "/"
        and data.get("display") == "standalone"
        and data.get("icons") == new_icons
    ):
        return raw, "already_patched"

    data["start_url"] = "/"
    data["scope"] = "/"
    data["id"] = "/"
    data["display"] = "standalone"
    data["display_override"] = ["standalone", "fullscreen", "minimal-ui"]
    data["prefer_related_applications"] = False
    data["icons"] = new_icons

    out = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    return rest_nl(out, nl), "updated"


NEW_HEAD_LINKS = (
    '<link rel="manifest" href="/manifest.json">\n'
    '<link rel="icon" type="image/png" sizes="192x192" href="/icon-192.png">\n'
    '<link rel="icon" type="image/png" sizes="512x512" href="/icon-512.png">\n'
    '<link rel="apple-touch-icon" href="/icon-512.png">\n'
    '<link rel="apple-touch-icon" sizes="512x512" href="/icon-512.png">\n'
    '<script>\n'
    '  window.__wtInstallPrompt = null;\n'
    '  window.addEventListener(\'beforeinstallprompt\', function (e) {\n'
    '    e.preventDefault();\n'
    '    window.__wtInstallPrompt = e;\n'
    '  });\n'
    '</script>'
)

NEW_PWA_INSTALL_JS = r'''    // ===================== PWA INSTALL =====================
    let deferredInstallPrompt = window.__wtInstallPrompt || null;

    function isStandalonePwa() {
      return (
        window.matchMedia('(display-mode: standalone)').matches ||
        window.matchMedia('(display-mode: fullscreen)').matches ||
        window.matchMedia('(display-mode: minimal-ui)').matches ||
        window.navigator.standalone === true
      );
    }

    window.addEventListener('beforeinstallprompt', (e) => {
      e.preventDefault();
      deferredInstallPrompt = e;
      window.__wtInstallPrompt = e;
      const btn = document.getElementById('installAppBtn');
      if (btn) {
        btn.style.opacity = '1';
        btn.disabled = false;
      }
    });

    window.addEventListener('appinstalled', () => {
      deferredInstallPrompt = null;
      window.__wtInstallPrompt = null;
      toast(t('installSuccess'));
    });

    async function promptInstallApp() {
      if (isStandalonePwa()) {
        toast(currentLang === 'ka' ? 'აპლიკაცია უკვე დაყენებულია' : 'App already installed');
        return;
      }

      const promptEvt = deferredInstallPrompt || window.__wtInstallPrompt;
      if (promptEvt) {
        try {
          promptEvt.prompt();
          const { outcome } = await promptEvt.userChoice;
          if (outcome === 'accepted') toast(t('installSuccess'));
          else toast(currentLang === 'ka' ? 'ინსტალაცია გაუქმდა' : 'Install dismissed');
        } catch (err) {
          console.warn('install prompt', err);
        }
        deferredInstallPrompt = null;
        window.__wtInstallPrompt = null;
        return;
      }

      const isIos = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
        (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
      if (isIos) {
        toast(t('installIosHint') || (currentLang === 'ka'
          ? 'Safari: გაზიარება → დაამატე მთავარ ეკრანზე'
          : 'Safari: Share → Add to Home Screen'));
        return;
      }

      toast(currentLang === 'ka'
        ? 'გახსენით ჩვეულებრივ Chrome ჩანართში (არა ინკოგნიტო/მესენჯერში) → ⋮ → დაყენება (Install)'
        : 'Open in standard Chrome tab (not Incognito/in-app) → ⋮ → Install app', 4000);
    }

'''


def patch_html(raw: str) -> tuple[str, str]:
    nl = detect_nl(raw)
    src = norm_nl(raw)

    if (
        '<link rel="manifest" href="/manifest.json">' in src
        and 'href="/icon-192.png"' in src
        and "window.__wtInstallPrompt" in src
    ):
        return raw, "already_patched"

    # Region 1: <head> manifest + icon links
    head_re = re.compile(
        r'<link rel="manifest"[^>]*>\s*'
        r'<link rel="apple-touch-icon"[^>]*>\s*'
        r'<link rel="apple-touch-icon" sizes="512x512"[^>]*>'
    )
    m_head = head_re.search(src)
    if not m_head:
        raise RuntimeError("Could not locate manifest/apple-touch-icon block in <head>")

    # Region 2: PWA INSTALL JS section
    p_start_marker = "    // ===================== PWA INSTALL ====================="
    p_end_marker = "    // ===================== AI HUNTER ASSISTANT ====================="
    if src.count(p_start_marker) != 1 or src.count(p_end_marker) != 1:
        raise RuntimeError("Could not uniquely locate PWA INSTALL / AI HUNTER ASSISTANT markers")
    p_start = src.index(p_start_marker)
    p_end = src.index(p_end_marker)
    if not (m_head.end() < p_start < p_end):
        raise RuntimeError("Unexpected section order in index.html")

    s0 = src[: m_head.start()]
    s1 = src[m_head.end() : p_start]
    s2 = src[p_end:]

    patched = s0 + NEW_HEAD_LINKS + s1 + NEW_PWA_INSTALL_JS + s2
    if not (patched.startswith(s0) and s1 in patched and patched.endswith(s2)):
        raise RuntimeError("HTML untouched slice invariant failed")

    return rest_nl(patched, nl), "updated"


def patch_sw(raw: str) -> tuple[str, str]:
    nl = detect_nl(raw)
    src = norm_nl(raw)

    if "const CACHE = 'wildtrack-v4'" in src and "'./icon-192.png'" in src:
        return raw, "already_patched"

    patched = re.sub(r"const CACHE = 'wildtrack-v\d+';", "const CACHE = 'wildtrack-v4';", src, count=1)
    if "const CACHE = 'wildtrack-v4'" not in patched:
        raise RuntimeError("Could not bump CACHE in sw.js")

    if "'./icon-192.png'" not in patched:
        if "'./icon-512.png'" not in patched:
            raise RuntimeError("Could not find './icon-512.png' in sw.js PRECACHE")
        patched = patched.replace("'./icon-512.png'", "'./icon-192.png',\n  './icon-512.png'", 1)

    return rest_nl(patched, nl), "updated"


def patch_worker(raw: str) -> tuple[str, str]:
    nl = detect_nl(raw)
    src = norm_nl(raw)

    if "application/manifest+json" in src:
        return raw, "already_patched"

    target = "nextHeaders.set('Cache-Control', 'no-cache, max-age=0, must-revalidate');"
    if src.count(target) != 1:
        raise RuntimeError(f"Expected 1 '{target}' in Worker, found {src.count(target)}")

    replacement = (
        target + "\n"
        "      if (p === '/manifest.json') {\n"
        "        nextHeaders.set('Content-Type', 'application/manifest+json; charset=utf-8');\n"
        "      }"
    )
    patched = src.replace(target, replacement, 1)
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


def restore_backup(root: Path) -> int:
    backups = sorted(
        [p for p in root.iterdir() if p.is_dir() and p.name.startswith(".wildtrack_backup_pwa_")],
        reverse=True,
    )
    if not backups:
        print("ERROR: No .wildtrack_backup_pwa_* folder found")
        return 1
    latest = backups[0]
    manifest = json.loads((latest / "manifest.json").read_text(encoding="utf-8"))
    for rel in manifest["files"]:
        src = latest / rel
        dst = root / rel
        if src.exists():
            dst.write_bytes(src.read_bytes())
            print("Restored:", rel)
    for rel in manifest.get("created", []):
        p = root / rel
        if p.exists():
            p.unlink()
            print("Removed created:", rel)
    print("Rollback complete from:", latest.name)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Fix WildTrack Android Chrome PWA installability")
    parser.add_argument("--dry-run", action="store_true", help="Diagnose and preview without writing")
    parser.add_argument("--restore", action="store_true", help="Restore from latest backup")
    parser.add_argument("--root", default=".", help="Project root folder")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    if args.restore:
        return restore_backup(root)

    workers, sws, htmls, manifests = discover_targets(root)
    if len(workers) != 1 or len(sws) != 1 or len(htmls) != 1 or len(manifests) != 1:
        print("ERROR: Could not uniquely detect all 4 files; aborting safely.")
        print("  Worker  :", [str(p.relative_to(root)) for p in workers])
        print("  sw.js   :", [str(p.relative_to(root)) for p in sws])
        print("  HTML    :", [str(p.relative_to(root)) for p in htmls])
        print("  Manifest:", [str(p.relative_to(root)) for p in manifests])
        return 1

    worker_path, sw_path, html_path, manifest_path = workers[0], sws[0], htmls[0], manifests[0]
    asset_dir = html_path.parent
    icon512_path = asset_dir / "icon-512.png"
    icon192_path = asset_dir / "icon-192.png"

    print("Detected files:")
    print("  Worker  :", worker_path.relative_to(root))
    print("  sw.js   :", sw_path.relative_to(root))
    print("  HTML    :", html_path.relative_to(root))
    print("  Manifest:", manifest_path.relative_to(root))

    # --- Inspect icon-512.png ---
    if not icon512_path.exists():
        print(f"\nERROR: '{icon512_path.relative_to(root)}' does NOT exist!")
        print("Chrome Android will NEVER allow PWA install if the icon file is missing.")
        return 1

    kind, iw, ih = inspect_png_header(icon512_path)
    print(f"  icon-512.png: format={kind}, dimensions={iw}x{ih}")
    if kind != "png":
        print(f"\nERROR: '{icon512_path.relative_to(root)}' is NOT a valid PNG (detected: {kind}).")
        print("Even if renamed to .png, Chrome rejects non-PNG files. Please export a real PNG first.")
        return 1

    new_icon192_bytes = build_resized_png_bytes(icon512_path, 192)
    new_icon512_bytes = build_resized_png_bytes(icon512_path, 512) if (iw != 512 or ih != 512) else None

    # Verify generated PNG headers
    if not new_icon192_bytes.startswith(PNG_SIG):
        raise RuntimeError("Generated icon-192.png invalid")
    gw, gh = struct.unpack(">II", new_icon192_bytes[16:24])
    assert (gw, gh) == (192, 192)
    print(f"  icon-192.png: ready ({gw}x{gh}, {len(new_icon192_bytes)} bytes)")
    if new_icon512_bytes:
        print(f"  icon-512.png: will normalize from {iw}x{ih} -> 512x512")

    new_manifest, st_m = patch_manifest(manifest_path.read_text(encoding="utf-8"))
    new_html, st_h = patch_html(html_path.read_text(encoding="utf-8"))
    new_sw, st_s = patch_sw(sw_path.read_text(encoding="utf-8"))
    new_worker, st_w = patch_worker(worker_path.read_text(encoding="utf-8"))

    # Syntax checks
    node_syntax_check(new_worker, "Worker", as_module=True)
    node_syntax_check(new_sw, "sw.js", as_module=False)
    scripts = re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", new_html, flags=re.I)
    main_script = [s for s in scripts if "AI_SYSTEM_PROMPT" in s]
    if len(main_script) != 1:
        raise RuntimeError("Could not extract main <script> for syntax check")
    node_syntax_check(main_script[0], "index.html <script>", as_module=False)

    print(f"Patch status: Manifest={st_m}, HTML={st_h}, SW={st_s}, Worker={st_w}")
    print("Syntax & PNG checks: PASSED")

    if args.dry_run:
        print("\n[DRY RUN] No files modified. Run without --dry-run to apply.")
        return 0

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = root / f".wildtrack_backup_pwa_{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=False)

    files_to_backup = [worker_path, sw_path, html_path, manifest_path]
    if new_icon512_bytes is not None:
        files_to_backup.append(icon512_path)
    if icon192_path.exists():
        files_to_backup.append(icon192_path)

    rels = []
    for p in files_to_backup:
        rel = str(p.relative_to(root))
        rels.append(rel)
        dst = backup_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(p.read_bytes())

    created_rels = []
    if not icon192_path.exists():
        created_rels.append(str(icon192_path.relative_to(root)))

    (backup_dir / "manifest.json").write_text(
        json.dumps({"created_at": stamp, "files": rels, "created": created_rels}, indent=2),
        encoding="utf-8",
    )
    print("Backup created:", backup_dir.relative_to(root))

    try:
        icon192_path.write_bytes(new_icon192_bytes)
        if new_icon512_bytes is not None:
            icon512_path.write_bytes(new_icon512_bytes)
        manifest_path.write_text(new_manifest, encoding="utf-8")
        html_path.write_text(new_html, encoding="utf-8")
        sw_path.write_text(new_sw, encoding="utf-8")
        worker_path.write_text(new_worker, encoding="utf-8")
    except Exception as exc:
        print("Write failed:", exc, "— rolling back")
        restore_backup(root)
        return 1

    print("\nPWA install fix applied!")
    print("Next steps:")
    print("  1. npx wrangler deploy")
    print("  2. Test on Android Chrome (standard tab, NOT Incognito / Messenger in-app browser).")
    return 0


if __name__ == "__main__":
    sys.exit(main())