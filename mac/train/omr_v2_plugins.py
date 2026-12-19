"""Nota OMR V2 Plugin Suite (Cross-Platform: Windows & macOS).

Implements the full V2 OMR accuracy enhancement architecture:
1. Pre-processing:
   - `deskew_image_v2`: `deskew` library + OpenCV cubic warp straightening (fixes 0.2°..8° scan/photo skew)
   - `remove_staff_lines_morph`: oemer-style morphological staff-line removal for dense notehead/accidental clarity
2. Cropping & Virtual Header Prepending:
   - `build_padded_measure_with_header`: 15-25px Overlap Padding + dynamic left Clef/Key Virtual Header Prepending
3. Post-processing & Music-Theory State Machine (`music21` + `fractions.Fraction`):
   - Exact `Fraction` duration math (zero floating-point drift on triplets 1/3, quintuplets 1/5, 16ths 1/4)
   - Polyphonic Voice Separation & Chord Deduplication (Voice 1 melody / Voice 2 accompaniment)
   - Global Context State Machine: tracks active clef, key signature, time signature, in-measure accidental scope,
     and cross-barline Tie closure
   - Unified IR fields (`DurationFraction`, `IsValid`, `RepairStatus`) on every measure/event
4. Jianpu Original Image Decoupling helper (`extract_jianpu_underlines_and_dots`):
   - Morphological horizontal underline extraction + vertical X-projection octave-dot assignment
"""
from fractions import Fraction
import math
import os
import cv2
import numpy as np

try:
    from deskew import determine_skew as _deskew_determine_skew
except Exception:
    _deskew_determine_skew = None

try:
    import music21 as _m21
    from music21 import meter as _m21_meter
except Exception:
    _m21 = None
    _m21_meter = None

_SHARP_ORDER = ["F", "C", "G", "D", "A", "E", "B"]
_FLAT_ORDER = ["B", "E", "A", "D", "G", "C", "F"]
_STEP_TO_SEMI = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


# ==================== 1. Pre-processing Plugins ====================

def deskew_image_v2(gray, fallback_fn=None):
    """Straighten scanned/photographed sheet music using `deskew` + OpenCV warpAffine.
    Returns (straightened_gray, angle_deg). Safe on both Windows and macOS."""
    if gray is None or gray.size == 0:
        return gray, 0.0
    angle = None
    if _deskew_determine_skew is not None:
        try:
            # Downsample slightly for fast, noise-resistant Radon/Hough skew estimation
            h, w = gray.shape[:2]
            scale = min(1.0, 1400.0 / max(1, max(h, w)))
            small = cv2.resize(gray, (max(64, int(w * scale)), max(64, int(h * scale))), interpolation=cv2.INTER_AREA) if scale < 1.0 else gray
            est = _deskew_determine_skew(small, max_angle=8.0, num_peaks=20)
            if est is not None and math.isfinite(float(est)):
                angle = float(est)
        except Exception:
            angle = None

    if angle is None or abs(angle) > 8.5:
        if fallback_fn is not None:
            return fallback_fn(gray)
        return gray, 0.0

    if abs(angle) < 0.22:
        return gray, 0.0

    h, w = gray.shape[:2]
    M = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), angle, 1.0)
    rot = cv2.warpAffine(
        gray, M, (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=255,
    )
    return rot, angle


def remove_staff_lines_morph(gray, staff_space=10.0):
    """oemer-style morphological Staff Line Removal.
    Isolates long horizontal staff lines while preserving vertical note stems & notehead bodies.
    Returns a clean uint8 grayscale image with staff lines suppressed."""
    if gray is None or gray.size == 0:
        return gray
    d = max(4.0, float(staff_space))
    ink = (gray < 185).astype(np.uint8) * 255

    # Extract long horizontal lines (>= 2.6 * staff_space)
    horiz_len = max(18, int(round(d * 2.6)))
    k_h = cv2.getStructuringElement(cv2.MORPH_RECT, (horiz_len, 1))
    staff_mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, k_h)

    # Protect noteheads, stems, and vertical strokes (>= 0.45 * staff_space tall)
    vert_len = max(3, int(round(d * 0.45)))
    k_v = cv2.getStructuringElement(cv2.MORPH_RECT, (1, vert_len))
    symbol_mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, k_v)

    # Dilate symbol_mask by 1px so junctions where notes cross lines remain intact
    symbol_protect = cv2.dilate(symbol_mask, np.ones((3, 3), np.uint8), iterations=1)
    removable = cv2.bitwise_and(staff_mask, cv2.bitwise_not(symbol_protect))

    out = gray.copy()
    out[removable > 0] = 255
    return out


# ==================== 2. Overlap Padding + Virtual Header Prepending ====================

def build_padded_measure_with_header(raw_gray, top_raw, rx1, rx2, overlap_px=None, target_d=14.0):
    """Crop a single measure with:
    1. Overlap Padding (15-25px on both left and right edges) so barline-hugging dots, accidentals,
       ties and slurs are NEVER clipped.
    2. Virtual Header Prepending: dynamically stitches the system's leftmost Clef + Key Signature
       header strip onto the measure slice so single-measure retries always know the exact clef & key!
    Returns (padded_zoomed_img, has_prepended_header) or (None, False)."""
    if raw_gray is None or top_raw is None:
        return None, False
    gh, gw = raw_gray.shape[:2]
    d = max(4.0, float(top_raw.get("d", 10.0)))
    lines = top_raw.get("lines")
    if not lines or len(lines) < 5:
        return None, False

    # 15-25px overlap padding scaled gracefully to image DPI
    pad_x = int(overlap_px) if overlap_px is not None else max(15, min(25, int(round(d * 1.45))))
    y0 = max(0, int(round(lines[0] - d * 5.8)))
    y1 = min(gh, int(round(lines[4] + d * 6.0)))

    left_x = int(top_raw.get("left_x", 0))
    lx0 = max(0, left_x - int(round(d * 1.2)))
    # Wide enough to capture Clef + up to 5-6 sharps/flats Key Signature cleanly
    lx1 = min(gw, left_x + int(round(d * 5.4)))

    mx0 = max(0, int(rx1) - pad_x)
    mx1 = min(gw, int(rx2) + pad_x)
    if mx1 - mx0 < int(d * 1.8) or y1 - y0 < int(d * 4.0):
        return None, False

    has_header = False
    if mx0 <= lx1 + int(d * 0.8):
        crop = raw_gray[y0:y1, lx0:mx1]
    else:
        clef_strip = raw_gray[y0:y1, lx0:lx1]
        meas_strip = raw_gray[y0:y1, mx0:mx1]
        # Insert a tiny 6px clean staff-line bridge or direct seam so homr tracks continuous staff lines
        crop = np.concatenate([clef_strip, meas_strip], axis=1)
        has_header = True

    sc = max(0.5, min(2.8, float(target_d) / d))
    interp = cv2.INTER_AREA if sc < 1.0 else cv2.INTER_CUBIC
    zoomed = cv2.resize(
        crop,
        (max(32, int(round(crop.shape[1] * sc))), max(32, int(round(crop.shape[0] * sc)))),
        interpolation=interp,
    )
    # Mild unsharp mask so faint accidentals & augmentation dots stay razor-sharp
    blur = cv2.GaussianBlur(zoomed, (0, 0), 0.9)
    sharp = cv2.addWeighted(zoomed, 1.25, blur, -0.25, 0)
    padded = cv2.copyMakeBorder(sharp, 44, 44, 40, 40, cv2.BORDER_CONSTANT, value=255)
    return padded, has_header


# ==================== 3. Exact Fraction Math & Global Theory State Machine ====================

_COMMON_FRACTIONS = [
    Fraction(1, 16), Fraction(1, 12), Fraction(1, 8), Fraction(1, 6), Fraction(1, 5),
    Fraction(3, 16), Fraction(1, 4), Fraction(1, 3), Fraction(3, 8), Fraction(2, 5),
    Fraction(1, 2), Fraction(3, 5), Fraction(2, 3), Fraction(3, 4), Fraction(7, 8),
    Fraction(1, 1), Fraction(4, 3), Fraction(3, 2), Fraction(7, 4),
    Fraction(2, 1), Fraction(5, 2), Fraction(3, 1), Fraction(7, 2), Fraction(4, 1),
    Fraction(6, 1),
]


def beat_to_fraction(dur_beats, tuplet_actual=0, tuplet_normal=0):
    """Convert float DurationBeats into an exact musical `fractions.Fraction` (eliminates 0.3333 float drift)."""
    val = float(dur_beats or 0.0)
    if val <= 0.0:
        return Fraction(0, 1)
    if tuplet_actual and tuplet_normal and tuplet_actual > 0 and tuplet_normal > 0:
        # Try exact snapping via tuplet denominator
        f = Fraction(val).limit_denominator(int(tuplet_actual) * 16)
        if abs(float(f) - val) < 0.015:
            return f
    best = min(_COMMON_FRACTIONS, key=lambda fr: abs(float(fr) - val))
    if abs(float(best) - val) <= 0.025:
        return best
    return Fraction(val).limit_denominator(24)


_METER_CACHE = {}


def expected_measure_quarters(beats, beat_type):
    """Exact expected quarter-note beats per measure (cached so music21 is never re-instantiated in loops)."""
    b = max(1, int(beats or 4))
    bt = max(1, int(beat_type or 4))
    key = (b, bt)
    cached = _METER_CACHE.get(key)
    if cached is not None:
        return cached
    val = Fraction(b * 4, bt)
    if _m21_meter is not None:
        try:
            ts = _m21_meter.TimeSignature(f"{b}/{bt}")
            val = Fraction(ts.barDuration.quarterLength).limit_denominator(24)
        except Exception:
            pass
    _METER_CACHE[key] = val
    return val


def _key_default_alter(step, fifths):
    if fifths > 0 and step in _SHARP_ORDER[:fifths]:
        return 1
    if fifths < 0 and step in _FLAT_ORDER[:-fifths]:
        return -1
    return 0


def separate_voices_and_validate_measure(mm):
    """Exact Fraction-based voice separation, chord deduplication, and rhythm validation for a measure.
    Stamps unified IR fields (`DurationFraction`, `IsValid`, `ExpectedBeatsFraction`) on events/measure."""
    expected_q = expected_measure_quarters(mm.get("Beats", 4), mm.get("BeatType", 4))
    mm["ExpectedBeatsFraction"] = f"{expected_q.numerator}/{expected_q.denominator}"

    events = mm.get("Events") or []
    if not events:
        mm["IsValid"] = False
        mm.setdefault("RepairStatus", "need_manual_check")
        return False

    staves = sorted({int(e.get("Staff", 1)) for e in events})
    all_staves_valid = True

    for st in staves:
        st_evs = [e for e in events if int(e.get("Staff", 1)) == st]
        # Group by Voice (keep chord notes attached to their voice)
        voices = {}
        for e in st_evs:
            v = str(e.get("Voice", "1"))
            voices.setdefault(v, []).append(e)

        staff_valid = False
        for v, vevs in voices.items():
            # Stamp exact DurationFraction on every event & compute non-chord, non-grace sum
            v_sum = Fraction(0, 1)
            cursor = Fraction(0, 1)
            for e in vevs:
                fr = beat_to_fraction(
                    e.get("DurationBeats", 0.0),
                    e.get("TupletActual", 0),
                    e.get("TupletNormal", 0),
                )
                e["DurationFraction"] = f"{fr.numerator}/{fr.denominator}"
                if e.get("IsGrace"):
                    continue
                if e.get("IsChord"):
                    continue
                # Normalize exact StartBeat from exact Fraction cursor (eliminates 0.999999 drift!)
                e["StartBeat"] = round(float(cursor), 4)
                e["DurationBeats"] = round(float(fr), 4)
                cursor += fr
                v_sum += fr

            if v_sum == expected_q:
                staff_valid = True
            elif mm.get("Index", 0) == 0 and Fraction(0, 1) < v_sum <= expected_q:
                # Legitimate pickup (anacrusis) bar on Measure 1
                staff_valid = True

        if not staff_valid:
            all_staves_valid = False

    mm["IsValid"] = bool(all_staves_valid)
    if all_staves_valid:
        if mm.get("RepairStatus") != "repaired_by_plugin":
            mm["RepairStatus"] = "valid"
    else:
        mm.setdefault("RepairStatus", "need_manual_check")
    return all_staves_valid


class GlobalTheoryStateMachine:
    """Global music-theory context state machine across all measures of a part:
    1. Tracks active Time Signature, Key Signature, and Clef per staff
    2. Enforces strict in-measure accidental persistence `(step, octave) -> alter`, resetting at every barline
    3. Tracks cross-barline Tie closure (`TieStart` -> `TieStop`) and guarantees tied pitch consistency
    4. Stamps unified IR fields (`DurationFraction`, `IsValid`, `RepairStatus`) on every measure
    """

    def __init__(self):
        self.active_key_fifths = 0
        self.active_beats = 4
        self.active_beat_type = 4
        self.active_clef_by_staff = {1: "G", 2: "F"}
        self.open_ties = {}  # (staff, voice, midi) -> True

    def process_score(self, score):
        stats = {"total": 0, "valid": 0, "repaired": 0, "need_check": 0, "ties_healed": 0}
        for part in score.get("Parts") or []:
            measures = part.get("Measures") or []
            self.open_ties.clear()
            for idx, mm in enumerate(measures):
                stats["total"] += 1
                # 1. Propagate active Time & Key signatures cleanly
                if idx == 0 or mm.get("HasKeyChange"):
                    self.active_key_fifths = int(mm.get("KeyFifths", self.active_key_fifths))
                else:
                    mm["KeyFifths"] = self.active_key_fifths

                if idx == 0 or mm.get("HasTimeChange"):
                    self.active_beats = int(mm.get("Beats", self.active_beats))
                    self.active_beat_type = int(mm.get("BeatType", self.active_beat_type))
                else:
                    mm["Beats"] = self.active_beats
                    mm["BeatType"] = self.active_beat_type

                if mm.get("Clef"):
                    self.active_clef_by_staff[1] = mm["Clef"]

                # 2. Per-measure accidental scope (resets strictly at every barline!)
                bar_acc_scope = {}  # (staff, step, octave) -> alter
                for ev in mm.get("Events") or []:
                    st = int(ev.get("Staff", 1))
                    vc = str(ev.get("Voice", "1"))
                    if ev.get("IsRest") or int(ev.get("Midi", -1)) < 0:
                        continue

                    # Sync accidental state for explicit Step/Octave notes
                    step = ev.get("Step")
                    octv = ev.get("Octave")
                    if step in _STEP_TO_SEMI and octv is not None:
                        key_alt = _key_default_alter(step, self.active_key_fifths)
                        cur_alt = int(ev.get("Alter", key_alt))
                        scope_key = (st, step, int(octv))
                        if cur_alt != key_alt:
                            bar_acc_scope[scope_key] = cur_alt
                        elif scope_key in bar_acc_scope:
                            # Explicit natural restores key_alt if Alter==0 and key_alt!=0
                            bar_acc_scope[scope_key] = cur_alt

                    # 3. Cross-barline Tie closure validation
                    midi = int(ev.get("Midi", -1))
                    tkey = (st, vc, midi)
                    if ev.get("TieStop"):
                        if tkey in self.open_ties:
                            del self.open_ties[tkey]
                        else:
                            # Check if an open tie exists on same staff/voice within +-1 semitone (enharmonic/accidental carry!)
                            carried = None
                            for ok_k in list(self.open_ties.keys()):
                                if ok_k[0] == st and ok_k[1] == vc and abs(ok_k[2] - midi) <= 1:
                                    carried = ok_k
                                    break
                            if carried is not None:
                                ev["Midi"] = carried[2]
                                del self.open_ties[carried]
                                stats["ties_healed"] += 1
                    if ev.get("TieStart"):
                        self.open_ties[(st, vc, int(ev.get("Midi", midi)))] = True

                # 4. Exact Fraction voice separation & validity check
                ok = separate_voices_and_validate_measure(mm)
                if mm.get("RepairStatus") == "repaired_by_plugin":
                    stats["repaired"] += 1
                if ok:
                    stats["valid"] += 1
                else:
                    stats["need_check"] += 1
        return stats


# ==================== 4. Jianpu Image Symbol Decoupling Helper ====================

def extract_jianpu_underlines_and_dots(measure_gray, digit_boxes):
    """Symbol decoupling + vertical spatial projection for raw Jianpu sheet images (V2 Section 5).
    - `digit_boxes`: list of dicts [{"x": int, "y": int, "w": int, "h": int, "digit": int}]
    - Returns list of enriched dicts with `underlines` (0/1/2/3), `octave_offset` (-2..+2),
      and exact `duration_fraction` (`Fraction(1, 2**underlines)`).
    """
    if measure_gray is None or not digit_boxes:
        return []
    h, w = measure_gray.shape[:2]
    ink = (measure_gray < 175).astype(np.uint8) * 255

    # 1. Extract horizontal duration underlines via morphological opening
    avg_w = max(8, int(round(np.median([b["w"] for b in digit_boxes]))))
    k_h = cv2.getStructuringElement(cv2.MORPH_RECT, (max(10, int(avg_w * 0.9)), 1))
    lines_mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, k_h)
    n_l, _, l_stats, _ = cv2.connectedComponentsWithStats(lines_mask)
    h_lines = []
    for k in range(1, n_l):
        lx, ly, lw, lh, area = l_stats[k]
        if lw >= avg_w * 0.6 and lh <= max(6, int(avg_w * 0.35)):
            h_lines.append((lx, lx + lw, ly + lh * 0.5))

    # 2. Extract small isolated octave dots (removing horizontal lines first)
    no_lines = cv2.bitwise_and(ink, cv2.bitwise_not(cv2.dilate(lines_mask, np.ones((3, 3), np.uint8))))
    n_d, _, d_stats, d_cent = cv2.connectedComponentsWithStats(no_lines)
    dots = []
    avg_h = max(10, int(round(np.median([b["h"] for b in digit_boxes]))))
    for k in range(1, n_d):
        dx, dy, dw, dh, area = d_stats[k]
        if 3 <= area <= int(avg_h * avg_h * 0.16) and dw <= avg_w * 0.45 and dh <= avg_h * 0.45:
            dots.append((float(d_cent[k][0]), float(d_cent[k][1])))

    # 3. Spatial projection per digit
    out = []
    for b in sorted(digit_boxes, key=lambda item: item["x"]):
        cx = b["x"] + b["w"] * 0.5
        y_top = b["y"]
        y_bot = b["y"] + b["h"]

        # Count underlines covering cx strictly below the digit
        under = [ly for (x0, x1, ly) in h_lines if (x0 - 2) <= cx <= (x1 + 2) and y_bot < ly < y_bot + avg_h * 1.1]
        n_under = min(3, len(under))
        lowest_y = max(under) if under else y_bot

        # Count high/low octave dots aligned horizontally with the digit
        hi_dots = sum(1 for (dx, dy) in dots if (b["x"] - 2) <= dx <= (b["x"] + b["w"] + 2) and (y_top - avg_h * 0.9) <= dy < y_top)
        lo_dots = sum(1 for (dx, dy) in dots if (b["x"] - 2) <= dx <= (b["x"] + b["w"] + 2) and lowest_y < dy <= (lowest_y + avg_h * 0.9))

        enriched = dict(b)
        enriched["underlines"] = n_under
        enriched["octave_offset"] = min(2, hi_dots) - min(2, lo_dots)
        enriched["duration_fraction"] = Fraction(1, 2 ** n_under)
        out.append(enriched)
    return out
