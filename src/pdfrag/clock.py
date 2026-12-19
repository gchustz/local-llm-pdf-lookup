"""Analog clock and watch face localization and geometric hand-angle reading.

Why labeled-grid localization + geometry:
1. Raw VLM bounding-box coordinates (box_2d) shift vertically with vision-token budget
   (e.g. --image-max-tokens 840 vs 560). Overlaying a visible 5x5 grid (A1..E5) makes
   coarse localization invariant to token budget, aspect ratio, and GPU backend.
2. Vision models frequently swap hands or emit canonical times (10:10, 4:10, 2:20) even
   on a tight crop. Snapping onto the circular dial via 8-octant radial rim completeness,
   confirming the cropped circle is a real clock/watch, measuring continuous radial hand
   strokes from the pivot, checking mechanical hour-minute consistency, and requiring
   horizontal-mirror and inset-crop agreement yields exact readings on clean dials and
   cleanly withholds ("not certain") whenever hands are ambiguous, overlapping, or unclear.
"""
import base64
import io
import math
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

CLOCK_GRID_SCHEMA = {
    "type": "object",
    "properties": {
        "has_clock": {"type": "boolean"},
        "cells": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
    },
    "required": ["has_clock", "cells"],
    "additionalProperties": False,
}

CLOCK_GRID_ASK = (
    "This picture has a 5x5 grid overlaid on it with cells labelled A1 to E5 (rows A-E from top to bottom, columns 1-5 from left to right). "
    "Check whether the picture shows a real analog clock face or watch face (such as a wall clock, wristwatch or pocket watch). "
    "A street-map symbol or icon, a 24-hour infographic ring, a sun, a cart wheel, a brass valve or tap, a single-needle gauge, a digital display, or text mentioning a clock is NOT an analog clock face: return has_clock=false and cells=[]. "
    "If there IS a real analog clock or watch face, return has_clock=true and ONLY the 1 grid cell containing the centre of the clock/watch face (or at most 2 adjacent cells if the clock face itself sits across a grid line; never include the surrounding room or panel)."
)

CLOCK_CONFIRM_SCHEMA = {
    "type": "object",
    "properties": {
        "has_clock": {"type": "boolean"},
    },
    "required": ["has_clock"],
    "additionalProperties": False,
}

CLOCK_CONFIRM_ASK = (
    "Is this close-up a real analog clock or watch face (a wall clock, wristwatch or pocket watch with hour ticks or numerals)? "
    "A sun, cart wheel, brass valve or tap, single-needle pressure gauge, street-map symbol, 24-hour infographic ring, face or decorative circle is NOT a clock: return has_clock=false. "
    "Otherwise return has_clock=true."
)


def _draw_grid(png_bytes):
    """Overlay a crisp high-contrast 5x5 grid labelled A1..E5 onto PNG bytes."""
    im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    w, h = im.size
    dr = ImageDraw.Draw(im)
    lw = max(2, min(w, h) // 350)
    for k in range(1, 5):
        x = int(round(w * k / 5))
        y = int(round(h * k / 5))
        dr.line([(x, 0), (x, h)], fill=(255, 255, 255), width=lw + 2)
        dr.line([(x, 0), (x, h)], fill=(220, 30, 180), width=lw)
        dr.line([(0, y), (w, y)], fill=(255, 255, 255), width=lw + 2)
        dr.line([(0, y), (w, y)], fill=(220, 30, 180), width=lw)
    for r, rl in enumerate("ABCDE"):
        for c in range(5):
            lbl = f"{rl}{c + 1}"
            x0 = int(round(w * c / 5)) + 6
            y0 = int(round(h * r / 5)) + 6
            dr.rectangle([x0 - 2, y0 - 2, x0 + 30, y0 + 18], fill=(255, 255, 255))
            dr.text((x0 + 2, y0 + 2), lbl, fill=(180, 0, 140))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _parse_cells(cells):
    out = []
    for s in cells or []:
        m = re.fullmatch(r"\s*([A-Ea-e])\s*([1-5])\s*", str(s))
        if m:
            out.append((ord(m.group(1).upper()) - ord("A"), int(m.group(2)) - 1))
    return out


def _dial_score_grid(gx, gy, cys, cxs, rs, ca, sa):
    """Vectorized radial edge alignment score over a grid of (cy, cx, r) candidates."""
    nh, nw = gx.shape
    best = (-1.0, nw / 2.0, nh / 2.0, min(nw, nh) * 0.34)
    for r in rs:
        dx = np.round(r * ca).astype(np.int32)
        dy = np.round(r * sa).astype(np.int32)
        vcx = cxs[(cxs + int(dx.min()) >= 1) & (cxs + int(dx.max()) < nw - 1)]
        vcy = cys[(cys + int(dy.min()) >= 1) & (cys + int(dy.max()) < nh - 1)]
        if len(vcx) == 0 or len(vcy) == 0:
            continue
        xs = np.round(vcx[None, :, None]).astype(np.int32) + dx[None, None, :]
        ys = np.round(vcy[:, None, None]).astype(np.int32) + dy[None, None, :]
        rad_dot = gx[ys, xs] * ca[None, None, :] + gy[ys, xs] * sa[None, None, :]
        pos = np.maximum(rad_dot, 0.0).mean(axis=2)
        neg = np.maximum(-rad_dot, 0.0).mean(axis=2)
        scores = np.maximum(pos, neg) - 0.35 * np.minimum(pos, neg)
        idx = int(np.argmax(scores))
        iy, ix = divmod(idx, len(vcx))
        sc = float(scores[iy, ix])
        if sc > best[0]:
            best = (sc, float(vcx[ix]), float(vcy[iy]), float(r))
    return best


def _octant_dial_best(gx, gy, cys, cxs, rs, ca, sa):
    """Find best complete-360-degree circular rim (requiring 7 of 8 octants to agree in radial gradient polarity)."""
    nh, nw = gx.shape
    best = (-1.0, nw / 2.0, nh / 2.0, min(nw, nh) * 0.20)
    for r in rs:
        dx = np.round(r * ca).astype(np.int32)
        dy = np.round(r * sa).astype(np.int32)
        vcx = cxs[(cxs + int(dx.min()) >= 1) & (cxs + int(dx.max()) < nw - 1)]
        vcy = cys[(cys + int(dy.min()) >= 1) & (cys + int(dy.max()) < nh - 1)]
        if len(vcx) == 0 or len(vcy) == 0:
            continue
        xs = np.round(vcx[None, :, None]).astype(np.int32) + dx[None, None, :]
        ys = np.round(vcy[:, None, None]).astype(np.int32) + dy[None, None, :]
        rad_dot = gx[ys, xs] * ca[None, None, :] + gy[ys, xs] * sa[None, None, :]
        ny, nx = len(vcy), len(vcx)
        octs = rad_dot.reshape(ny, nx, 8, 8)
        pos_oct = np.maximum(octs, 0.0).mean(axis=3)
        neg_oct = np.maximum(-octs, 0.0).mean(axis=3)
        pos_sc = np.sort(pos_oct, axis=2)[:, :, 1] + 0.3 * pos_oct.mean(axis=2) - 0.35 * neg_oct.mean(axis=2)
        neg_sc = np.sort(neg_oct, axis=2)[:, :, 1] + 0.3 * neg_oct.mean(axis=2) - 0.35 * pos_oct.mean(axis=2)
        scores = np.maximum(pos_sc, neg_sc)
        idx = int(np.argmax(scores))
        iy, ix = divmod(idx, nx)
        sc = float(scores[iy, ix])
        if sc > best[0]:
            best = (sc, float(vcx[ix]), float(vcy[iy]), float(r))
    return best


def _snap_dial_crop(cell_png):
    """Locate the strongest complete circular dial inside a coarse grid cell crop and return a tight 1.48x square PNG."""
    try:
        im = Image.open(io.BytesIO(cell_png)).convert("RGB")
    except Exception:
        return None
    gray = np.asarray(im.convert("L"), dtype=np.uint8)
    h, w = gray.shape
    side = min(h, w)
    if side < 30:
        return None
    scale = 260.0 / side
    nw, nh = max(64, int(round(w * scale))), max(64, int(round(h * scale)))
    sm = Image.fromarray(gray).resize((nw, nh), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(radius=1.0))
    g_sm = np.asarray(sm, dtype=np.float32)
    gx, gy = np.zeros_like(g_sm), np.zeros_like(g_sm)
    gx[:, 1:-1] = g_sm[:, 2:] - g_sm[:, :-2]
    gy[1:-1, :] = g_sm[2:, :] - g_sm[:-2, :]
    angs = np.linspace(0.0, 2.0 * math.pi, 64, endpoint=False, dtype=np.float32)
    ca, sa = np.cos(angs), np.sin(angs)
    smin = min(nw, nh)
    sc, bcx, bcy, br = _octant_dial_best(
        gx, gy,
        np.linspace(nh * 0.10, nh * 0.90, 35, dtype=np.float32),
        np.linspace(nw * 0.10, nw * 0.90, 35, dtype=np.float32),
        np.linspace(smin * 0.05, smin * 0.47, 28, dtype=np.float32),
        ca, sa,
    )
    if sc < 20.0:
        return None
    fsc, cx, cy, r = _octant_dial_best(
        gx, gy,
        np.linspace(max(2.0, bcy - 5.0), min(nh - 3.0, bcy + 5.0), 11, dtype=np.float32),
        np.linspace(max(2.0, bcx - 5.0), min(nw - 3.0, bcx + 5.0), 11, dtype=np.float32),
        np.linspace(max(smin * 0.04, br - 4.0), br + 4.0, 9, dtype=np.float32),
        ca, sa,
    )
    if fsc < 28.0:
        return None
    cx_o, cy_o, r_o = cx * (w / nw), cy * (h / nh), r * (w / nw)
    half = r_o * 1.48
    x0, y0 = max(0, int(round(cx_o - half))), max(0, int(round(cy_o - half)))
    x1, y1 = min(w, int(round(cx_o + half))), min(h, int(round(cy_o + half)))
    if x1 - x0 < 24 or y1 - y0 < 24:
        return None
    buf = io.BytesIO()
    im.crop((x0, y0, x1, y1)).save(buf, "PNG")
    return buf.getvalue()


def _find_dial(gray):
    """Locate circular clock dial (cx, cy, R) on a normalized 200px grid using radial rim gradients."""
    h, w = gray.shape
    side = min(h, w)
    if side < 20:
        return None
    scale = 200.0 / side
    nw, nh = max(64, int(round(w * scale))), max(64, int(round(h * scale)))
    im = Image.fromarray(gray).resize((nw, nh), Image.Resampling.BILINEAR)
    g = np.asarray(im, dtype=np.float32)
    g_sm = np.asarray(im.filter(ImageFilter.GaussianBlur(radius=1.2)), dtype=np.float32)

    gx = np.zeros_like(g_sm)
    gy = np.zeros_like(g_sm)
    gx[:, 1:-1] = g_sm[:, 2:] - g_sm[:, :-2]
    gy[1:-1, :] = g_sm[2:, :] - g_sm[:-2, :]

    angs = np.linspace(0.0, 2.0 * math.pi, 72, endpoint=False, dtype=np.float32)
    ca, sa = np.cos(angs), np.sin(angs)
    smin = min(nw, nh)

    best = _dial_score_grid(
        gx, gy,
        np.linspace(nh * 0.34, nh * 0.66, 17, dtype=np.float32),
        np.linspace(nw * 0.34, nw * 0.66, 17, dtype=np.float32),
        np.linspace(smin * 0.20, smin * 0.44, 13, dtype=np.float32),
        ca, sa,
    )
    _, bcx, bcy, br = best
    fine_rs = np.linspace(max(smin * 0.16, br - 6.0), br + 6.0, 13, dtype=np.float32)
    best = _dial_score_grid(
        gx, gy,
        np.linspace(bcy - 6.0, bcy + 6.0, 13, dtype=np.float32),
        np.linspace(bcx - 6.0, bcx + 6.0, 13, dtype=np.float32),
        fine_rs,
        ca, sa,
    )
    return g, g_sm, best[1], best[2], best[3], best[0]


def _read_single(gray):
    """Extract (hour, minute) from a single grayscale numpy array, or None if ambiguous/unreadable."""
    found = _find_dial(gray)
    if found is None:
        return None
    g, g_sm, cx, cy, R, rim_score = found
    nh, nw = g.shape
    if rim_score < 12.0:
        return None

    yy, xx = np.ogrid[:nh, :nw]
    dist = np.hypot(xx - cx, yy - cy)
    ann = (dist >= 0.20 * R) & (dist <= 0.62 * R)
    if int(ann.sum()) < 50:
        return None
    bg_vals = g_sm[ann]
    bg_med = float(np.median(bg_vals))
    mad = float(np.median(np.abs(bg_vals - bg_med))) + 1.0

    inner = dist <= 0.45 * R
    dark_diff = np.maximum(0.0, bg_med - g_sm)
    light_diff = np.maximum(0.0, g_sm - bg_med)
    thr = max(24.0, 4.5 * mad)
    dark_cnt = int((dark_diff[inner] > thr).sum())
    light_cnt = int((light_diff[inner] > thr).sum())
    if max(dark_cnt, light_cnt) < 8:
        return None
    diff = dark_diff if dark_cnt >= light_cnt else light_diff

    hub_mask = (dist <= 0.16 * R) & (diff > thr)
    if int(hub_mask.sum()) >= 3:
        hy, hx = np.where(hub_mask)
        wgt = diff[hy, hx]
        pcx = float(np.sum(hx * wgt) / np.sum(wgt))
        pcy = float(np.sum(hy * wgt) / np.sum(wgt))
        if math.hypot(pcx - cx, pcy - cy) <= 0.14 * R:
            cx, cy = pcx, pcy

    if float((diff[ann] > thr).mean()) > 0.38:
        return None

    r_steps = np.linspace(0.14 * R, 0.78 * R, 65, dtype=np.float32)
    degs = np.arange(360, dtype=np.float32)
    rads = np.deg2rad(degs)
    dx, dy = np.sin(rads), -np.cos(rads)
    xs = np.clip(np.round(cx + dx[:, None] * r_steps[None, :]).astype(np.int32), 0, nw - 1)
    ys = np.clip(np.round(cy + dy[:, None] * r_steps[None, :]).astype(np.int32), 0, nh - 1)
    on_grid = diff[ys, xs] > thr

    ray_len = np.zeros(360, dtype=np.float32)
    for deg in range(360):
        gap, last_on = 0, -1
        for i, flag in enumerate(on_grid[deg]):
            if flag:
                last_on = i
                gap = 0
            else:
                gap += 1
                if gap > 2:
                    break
        if last_on >= 4:
            ray_len[deg] = r_steps[last_on] / R

    pad_len = np.concatenate([ray_len[-3:], ray_len, ray_len[:3]])
    sm_len = np.convolve(pad_len, np.ones(3, dtype=np.float32) / 3.0, mode="valid")[2:-2]
    active = sm_len >= 0.28
    if not active.any() or active.all():
        return None

    start0 = int(np.argmin(active))
    rot = np.roll(active, -start0)
    rot_len = np.roll(ray_len, -start0)

    peaks = []
    i = 0
    while i < 360:
        if not rot[i]:
            i += 1
            continue
        j = i
        while j < 360 and rot[j]:
            j += 1
        seg_len = rot_len[i:j]
        mx = float(seg_len.max())
        w70 = int((seg_len >= mx * 0.70).sum())
        w_lin = 2.0 * (0.70 * mx) * math.sin(math.radians(min(w70, 179) / 2.0))
        top = np.where(seg_len >= mx * 0.90)[0]
        ang = (start0 + i + float(np.mean(top))) % 360.0
        peaks.append((ang, mx, w70, w_lin))
        i = j

    if any(mx >= 0.35 and (w_lin > 0.32 or w70 > 48) for _, mx, w70, w_lin in peaks):
        return None
    real_peaks = [(ang, mx) for ang, mx, w70, w_lin in peaks if mx >= 0.32 and w_lin <= 0.26 and w70 <= 40]
    if len(real_peaks) != 2:
        return None

    (ang_s, len_s), (ang_l, len_l) = sorted(real_peaks, key=lambda p: p[1])
    if len_l / max(len_s, 1e-6) < 1.12:
        return None

    minute = int(round((ang_l / 6.0) % 60.0)) % 60
    h_cont = (ang_s / 30.0) % 12.0
    best_h, best_err = 0, 99.0
    for h_cand in range(12):
        expected = (h_cand + minute / 60.0) % 12.0
        err = abs(h_cont - expected)
        err = min(err, 12.0 - err)
        if err < best_err:
            best_err = err
            best_h = h_cand
    if best_err > 0.45:
        return None
    return (best_h or 12, minute)


def read_clock_geom(png_bytes):
    """Read an analog clock crop as 'H:MM', or None when not certain.

    Requires agreement across the original crop, its horizontal mirror (exact mirrored time
    within +-2 min), and a 6% inset crop (within +-3 min).
    """
    try:
        gray = np.asarray(Image.open(io.BytesIO(png_bytes)).convert("L"), dtype=np.uint8)
    except Exception:
        return None
    r1 = _read_single(gray)
    if r1 is None:
        return None
    r2 = _read_single(gray[:, ::-1])
    if r2 is None:
        return None
    t1 = ((r1[0] % 12) * 60 + r1[1]) % 720
    t2 = ((r2[0] % 12) * 60 + r2[1]) % 720
    t1_mir = (720 - t1) % 720
    if min((t2 - t1_mir) % 720, (t1_mir - t2) % 720) > 2:
        return None
    h, w = gray.shape
    dh, dw = max(2, int(h * 0.06)), max(2, int(w * 0.06))
    if h - 2 * dh < 24 or w - 2 * dw < 24:
        return None
    r3 = _read_single(gray[dh:h - dh, dw:w - dw])
    if r3 is None:
        return None
    t3 = ((r3[0] % 12) * 60 + r3[1]) % 720
    if min((t3 - t1) % 720, (t1 - t3) % 720) > 3:
        return None
    return f"{r1[0]}:{r1[1]:02d}"


def read_picture_clock(reader, page_idx, coords, chat, page_w, page_h, check=None):
    """Locate via 5x5 labeled grid, snap dial, confirm, and geometrically read an analog clock.

    Returns:
      - '' on model/reader error (caller leaves first-pass text untouched)
      - 'NO CLOCK' when no real analog clock/watch face is present
      - 'H:MM' when confirmed and geometrically verified
      - 'not certain' when a real clock/watch is present but its time cannot be read for certain
    """
    try:
        tight_png, _ = reader.crop(page_idx, coords, False, 1800)
        grid_png = _draw_grid(tight_png)
    except Exception:
        return ""
    try:
        loc = chat.ask([{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(grid_png).decode()}},
                {"type": "text", "text": CLOCK_GRID_ASK},
            ],
        }], schema=CLOCK_GRID_SCHEMA, max_tokens=60, check=check)
    except Exception:
        return ""
    if not isinstance(loc, dict) or "has_clock" not in loc:
        return ""
    if not loc["has_clock"]:
        return "NO CLOCK"
    rc_list = _parse_cells(loc.get("cells"))
    if not rc_list:
        return "not certain"

    r0, r1 = min(r for r, _ in rc_list), max(r for r, _ in rc_list) + 1
    c0, c1 = min(c for _, c in rc_list), max(c for _, c in rc_list) + 1
    bw, bh = coords[2] - coords[0], coords[3] - coords[1]
    px, py = bw / 5.0 * 0.30, bh / 5.0 * 0.30
    cbox = [
        max(0.0, coords[0] + c0 * bw / 5.0 - px),
        max(0.0, coords[1] + r0 * bh / 5.0 - py),
        min(page_w, coords[0] + c1 * bw / 5.0 + px),
        min(page_h, coords[1] + r1 * bh / 5.0 + py),
    ]
    if cbox[2] <= cbox[0] or cbox[3] <= cbox[1]:
        return "not certain"
    try:
        cell_png, _ = reader.crop(page_idx, cbox, False, 1000)
    except Exception:
        return "not certain"

    snapped = _snap_dial_crop(cell_png)
    confirm_png = snapped or cell_png
    try:
        conf = chat.ask([{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(confirm_png).decode()}},
                {"type": "text", "text": CLOCK_CONFIRM_ASK},
            ],
        }], schema=CLOCK_CONFIRM_SCHEMA, max_tokens=40, check=check)
    except Exception:
        return "not certain"
    if not isinstance(conf, dict) or not conf.get("has_clock"):
        return "NO CLOCK"

    return (read_clock_geom(snapped) if snapped else None) or "not certain"
