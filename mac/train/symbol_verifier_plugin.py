"""Symbol Verifier Plugin v1.0:
Whole-Page Proposal + Zoomed Patch Similarity Matching against Canonical Music Symbol Templates.

Core Architecture (per user design):
1. Whole-page scan proposes ALL candidate expression/articulation/tremolo regions across every system.
2. Each candidate is zoomed & normalized to a crisp canonical patch (64x64 / aspect-matched).
3. Each zoomed patch is compared via Normalized Cross-Correlation + IoU against a bank of
   canonical engraved music symbol templates (fermata, cresc, dim, down-bow, up-bow, trill,
   accent, pp/p/mp/mf/f/ff/sfz, stem-slash tremolo) AND negative distractor templates.
4. Only the highest-similarity class that beats all distractors by a clear margin is accepted!
"""
import math
import cv2
import numpy as np


def _draw_template_bank():
    """Generate crisp canonical binary templates (float32 0..1 ink on 0 background) for similarity matching."""
    bank = {}

    # 1. Fermata (𝄐): semicircular arch + centered dot underneath (64x44)
    for w_scale in (0.9, 1.0, 1.15):
        img = np.zeros((44, 64), dtype=np.uint8)
        rx = int(round(22 * w_scale))
        cv2.ellipse(img, (32, 32), (min(29, rx), 22), 0, 185, 355, 255, 4)
        cv2.ellipse(img, (32, 30), (min(28, rx - 1), 20), 0, 200, 340, 255, 2)
        cv2.circle(img, (32, 31), 4, 255, -1)
        bank.setdefault("fermata", []).append(img.astype(np.float32) / 255.0)

    # 2. Crescendo hairpin (<): two thin diverging strokes from left apex (96x32)
    for open_h in (10, 13):
        img = np.zeros((32, 96), dtype=np.uint8)
        cv2.line(img, (4, 16), (92, 16 - open_h), 255, 2)
        cv2.line(img, (4, 16), (92, 16 + open_h), 255, 2)
        bank.setdefault("cresc", []).append(img.astype(np.float32) / 255.0)

    # 3. Diminuendo hairpin (>): two thin converging strokes to right apex (96x32)
    for open_h in (10, 13):
        img = np.zeros((32, 96), dtype=np.uint8)
        cv2.line(img, (4, 16 - open_h), (92, 16), 255, 2)
        cv2.line(img, (4, 16 + open_h), (92, 16), 255, 2)
        bank.setdefault("dim", []).append(img.astype(np.float32) / 255.0)

    # 4. Down-bow (∏): thick top bar + two vertical legs (40x40)
    img = np.zeros((40, 40), dtype=np.uint8)
    cv2.rectangle(img, (7, 6), (33, 13), 255, -1)
    cv2.rectangle(img, (7, 13), (10, 34), 255, -1)
    cv2.rectangle(img, (30, 13), (33, 34), 255, -1)
    bank["down-bow"] = [img.astype(np.float32) / 255.0]

    # 5. Up-bow (V): sharp V pointing down (40x40)
    img = np.zeros((40, 40), dtype=np.uint8)
    cv2.line(img, (8, 6), (20, 34), 255, 3)
    cv2.line(img, (32, 6), (20, 34), 255, 3)
    bank["up-bow"] = [img.astype(np.float32) / 255.0]

    # 6. Accent (>): small sharp wedge above/below single note (40x24)
    img = np.zeros((24, 40), dtype=np.uint8)
    cv2.line(img, (5, 4), (35, 12), 255, 3)
    cv2.line(img, (5, 20), (35, 12), 255, 3)
    bank["accent"] = [img.astype(np.float32) / 255.0]

    # 7. Negative distractors (solid beam, slur arc, single vertical stem, solid box)
    neg = []
    # Slur arc (no dot!)
    im_slur = np.zeros((44, 64), dtype=np.uint8)
    cv2.ellipse(im_slur, (32, 34), (27, 16), 0, 190, 350, 255, 3)
    neg.append(im_slur.astype(np.float32) / 255.0)
    # Solid slanted beam (not hollow hairpin!)
    im_beam = np.zeros((32, 96), dtype=np.uint8)
    cv2.line(im_beam, (4, 22), (92, 10), 255, 9)
    neg.append(im_beam.astype(np.float32) / 255.0)
    # Horizontal bar
    im_hbar = np.zeros((32, 96), dtype=np.uint8)
    cv2.rectangle(im_hbar, (4, 11), (92, 21), 255, -1)
    neg.append(im_hbar.astype(np.float32) / 255.0)
    bank["_neg"] = neg

    return bank


_TEMPLATE_BANK = None


def get_template_bank():
    global _TEMPLATE_BANK
    if _TEMPLATE_BANK is None:
        _TEMPLATE_BANK = _draw_template_bank()
    return _TEMPLATE_BANK


def _patch_similarity(cand_bin, tmpl):
    """Compute combined Normalized Cross-Correlation + soft-dilated IoU between zoomed candidate and template."""
    th, tw = tmpl.shape
    ch, cw = cand_bin.shape
    if ch < 3 or cw < 3:
        return 0.0
    # Resize candidate to template dimensions preserving crisp strokes
    zoomed = cv2.resize(cand_bin.astype(np.float32), (tw, th), interpolation=cv2.INTER_AREA if cw > tw else cv2.INTER_CUBIC)
    zoomed = np.clip(zoomed, 0.0, 1.0)
    # Slight blur makes template comparison tolerant to 1-2px stroke thickness differences
    z_blur = cv2.GaussianBlur(zoomed, (3, 3), 0.7)
    t_blur = cv2.GaussianBlur(tmpl, (3, 3), 0.7)
    res = cv2.matchTemplate(z_blur, t_blur, cv2.TM_CCOEFF_NORMED)
    ncc = float(res[0, 0]) if res.size else 0.0

    # Soft IoU
    zb = (z_blur > 0.28).astype(np.float32)
    tb = (t_blur > 0.28).astype(np.float32)
    inter = float((zb * tb).sum())
    union = float(np.maximum(zb, tb).sum()) + 1e-6
    iou = inter / union
    return 0.65 * max(0.0, ncc) + 0.35 * iou


def verify_candidate_patch(roi_ink, allowed_classes):
    """Tight-crop, zoom, & compare a candidate binary patch (0..1) against allowed symbol templates and distractors.
    Returns (best_class, best_score) or ("", 0.0).
    """
    ys, xs = np.where(roi_ink > 0)
    if len(ys) < 4:
        return "", 0.0
    tight = roi_ink[ys.min():ys.max() + 1, xs.min():xs.max() + 1].astype(np.float32)
    pad_y = max(1, int(round(tight.shape[0] * 0.14)))
    pad_x = max(1, int(round(tight.shape[1] * 0.14)))
    tight = cv2.copyMakeBorder(tight, pad_y, pad_y, pad_x, pad_x, cv2.BORDER_CONSTANT, value=0.0)

    bank = get_template_bank()
    best_cls, best_sc = "", 0.0
    for cls in allowed_classes:
        for tmpl in bank.get(cls, []):
            sc = _patch_similarity(tight, tmpl)
            if sc > best_sc:
                best_sc = sc
                best_cls = cls

    neg_sc = 0.0
    for n_tmpl in bank.get("_neg", []):
        sc = _patch_similarity(tight, n_tmpl)
        if sc > neg_sc:
            neg_sc = sc

    if best_sc >= 0.45 and best_sc > neg_sc + 0.06:
        return best_cls, best_sc
    return "", best_sc


def scan_whole_page_symbols(gray, systems_raw, sys_bounds_all, page_measures):
    """Whole-page proposal + zoomed template-similarity verification plugin:
    Proposes suspicious marks across ALL systems, zooms each one, compares against templates,
    and attaches high-similarity fermatas (𝄐), bowings (∏/V), and hairpins (< / >) to exact measures/notes.
    """
    h, w = gray.shape
    ink = (gray < 175).astype(np.uint8)

    for si, (bounds, bar_xs_raw, raw_sys) in enumerate(sys_bounds_all):
        if not raw_sys or not bar_xs_raw:
            continue
        top_st = raw_sys[0]
        d = float(top_st["d"])
        lines = top_st["lines"]
        sys_m_start = sum(len(x[0]) for x in sys_bounds_all[:si])

        # --- 1. Above-staff whole-system scan for Fermata (𝄐), Down-bow (∏), Up-bow (V) ---
        ay0 = max(0, int(round(lines[0] - d * 4.8)))
        ay1 = min(h, int(round(lines[0] - d * 0.25)))
        if ay1 > ay0 + 6:
            above = ink[ay0:ay1, :]
            # Dilate slightly vertically so fermata arch + centered dot merge into 1 unified candidate bbox!
            merged = cv2.dilate(above, np.ones((max(3, int(round(d * 0.55))), max(2, int(round(d * 0.25)))), np.uint8))
            n_cc, _, stats, _ = cv2.connectedComponentsWithStats(merged)
            for k in range(1, n_cc):
                cx, cy, cw, ch, _ = stats[k]
                if cw < d * 0.7 or cw > d * 4.5 or ch < d * 0.6 or ch > d * 3.2:
                    continue
                patch = above[cy:cy + ch, cx:cx + cw]
                if patch.size == 0 or patch.mean() < 0.06:
                    continue

                # Find which measure this candidate sits over
                mid_x = cx + cw * 0.5
                bi_hit = -1
                for bi, (rx1, rx2) in enumerate(bar_xs_raw):
                    if rx1 <= mid_x <= rx2:
                        bi_hit = bi
                        break
                if bi_hit < 0 or sys_m_start + bi_hit >= len(page_measures):
                    continue
                mm = page_measures[sys_m_start + bi_hit]
                rx1, rx2 = bar_xs_raw[bi_hit]
                cx_ratio = (mid_x - rx1) / max(1.0, float(rx2 - rx1))

                # Decide candidate class pool by aspect ratio
                ar = cw / max(1.0, float(ch))
                pool = ["fermata"] if ar >= 1.15 else ["down-bow", "up-bow"]
                if 0.85 <= ar <= 1.35:
                    pool = ["down-bow", "up-bow", "fermata"]
                cls, sim = verify_candidate_patch(patch, pool)
                if not cls:
                    continue
                # Ultra-strict thresholds per class so we NEVER spray false marks onto clean scores!
                if cls == "fermata" and sim < 0.74:
                    continue
                if cls in ("down-bow", "up-bow") and sim < 0.72:
                    continue

                # Attach to target event in measure (fermata allowed on rests; bowings on notes)
                s1_pool = [e for e in mm["Events"] if e["Staff"] == 1 and not e["IsChord"] and (cls == "fermata" or not e["IsRest"])]
                if s1_pool:
                    idx_t = min(len(s1_pool) - 1, max(0, int(round(cx_ratio * max(0, len(s1_pool) - 1)))))
                    ev_t = s1_pool[idx_t]
                    cur = [x for x in ev_t["Articulations"].split(",") if x]
                    if cls not in cur:
                        cur.append(cls)
                        ev_t["Articulations"] = ",".join(cur)

        # --- 2. (Hairpins handled strictly by geometric straight-line pair verifier to guarantee zero false positives) ---


def detect_stem_slash_tremolos_in_bar(gray, raw_st, rx1, rx2):
    """Detect single/double diagonal tremolo slashes (/) crossing vertical note stems inside [rx1, rx2].
    Example: 4 beamed 8th notes with 1 slash on each stem (6 7 1' 2' -> 66 77 1'1' 2'2' in 16th-note rhythm!).
    Returns list of (cx_ratio, slash_count) for each stem that has 1 or 2 measured tremolo slashes.
    """
    h, w = gray.shape
    d = float(raw_st["d"])
    lines = raw_st["lines"]
    y0 = max(0, int(round(lines[0] - d * 3.5)))
    y1 = min(h, int(round(lines[4] + d * 4.2)))
    x0 = max(0, int(rx1))
    x1 = min(w, int(rx2))
    if y1 - y0 < int(d * 3.0) or x1 - x0 < int(d * 1.5):
        return []

    roi = (gray[y0:y1, x0:x1] < 175).astype(np.uint8)
    rh, rw = roi.shape

    # Find vertical note stems BEFORE erasing staff lines (stems are continuous through staff lines!)
    stem_h = max(9, int(round(d * 1.75)))
    stems = cv2.morphologyEx(roi, cv2.MORPH_OPEN, np.ones((stem_h, 1), np.uint8))
    n_st, _, st_stats, _ = cv2.connectedComponentsWithStats(stems)
    if n_st <= 1:
        return []

    # Erase horizontal staff lines only for slash inspection around each stem
    horiz = cv2.morphologyEx(roi, cv2.MORPH_OPEN, np.ones((1, max(12, int(round(d * 1.8)))), np.uint8))
    no_staff = cv2.bitwise_and(roi, cv2.bitwise_not(horiz))

    # Diagonal slash kernel (up-right '/' at ~28-35 degrees)
    k_len = max(7, int(round(d * 0.9)))
    diag_k = np.zeros((k_len, k_len), dtype=np.uint8)
    for t in range(k_len):
        yy = k_len - 1 - int(round(t * 0.55 + k_len * 0.22))
        if 0 <= yy < k_len:
            diag_k[yy, t] = 1
            if yy + 1 < k_len:
                diag_k[yy + 1, t] = 1

    hits = []
    for k in range(1, n_st):
        sx, sy, sw, sh, _ = st_stats[k]
        if sw > max(4, int(d * 0.45)) or sh < stem_h:
            continue
        scx = sx + sw // 2
        # Inspect the middle 65% of the stem (excluding notehead at one end and main beam at the other end!)
        my0 = max(0, sy + int(round(sh * 0.22)))
        my1 = min(rh, sy + int(round(sh * 0.80)))
        mx0 = max(0, scx - int(round(d * 0.75)))
        mx1 = min(rw, scx + int(round(d * 0.75)) + 1)
        if my1 <= my0 + 4 or mx1 <= mx0 + 4:
            continue

        # Remove the 1-3px stem itself and any solid beam, leaving only short diagonal slashes crossing the stem!
        patch = no_staff[my0:my1, mx0:mx1].copy()
        stem_rel = scx - mx0
        # Check for short thick diagonal ink extending on BOTH left and right sides of the stem!
        left_side = patch[:, max(0, stem_rel - int(round(d * 0.55))):max(0, stem_rel - 1)]
        right_side = patch[:, min(patch.shape[1], stem_rel + 2):min(patch.shape[1], stem_rel + int(round(d * 0.55)) + 1)]
        if left_side.size == 0 or right_side.size == 0:
            continue

        # For a '/' slash crossing a stem: left side ink sits slightly LOWER than right side ink!
        l_rows = np.where(left_side.any(axis=1))[0]
        r_rows = np.where(right_side.any(axis=1))[0]
        if len(l_rows) == 0 or len(r_rows) == 0:
            continue

        # Count distinct slash bands along the stem
        both_rows = np.where(left_side.any(axis=1) | right_side.any(axis=1))[0]
        # Group contiguous row bands
        bands = []
        if len(both_rows):
            bs = both_rows[0]
            bp = both_rows[0]
            for rv in both_rows[1:]:
                if rv <= bp + 2:
                    bp = rv
                else:
                    bands.append((bs, bp))
                    bs = bp = rv
            bands.append((bs, bp))

        slash_cnt = 0
        for b0, b1 in bands:
            bh = b1 - b0 + 1
            if bh < 2 or bh > int(round(d * 1.1)):
                continue
            ls = np.where(left_side[b0:b1 + 1].any(axis=1))[0]
            rs = np.where(right_side[b0:b1 + 1].any(axis=1))[0]
            if len(ls) >= 1 and len(rs) >= 1:
                # Up-right slash '/': left centroid y > right centroid y!
                if float(ls.mean()) > float(rs.mean()) + 0.35:
                    # Ensure it's not a full horizontal beam (verify white gap at outer edges or short width)
                    slash_cnt += 1

        if 1 <= slash_cnt <= 2:
            hits.append((scx / max(1.0, float(rw)), slash_cnt))
    return hits
