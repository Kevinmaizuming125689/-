"""Synthetic OMR training data: MusicXML -> Verovio SVG -> (degraded image, per-pixel symbol labels).

Labels are produced by re-colouring every SVG element by symbol class (SMuFL glyph code / group class)
and rasterising with anti-aliasing disabled, so each pixel carries the class id in the red channel.
Everything is normalised to a staff-space of NORM_SS pixels so one network handles any scan resolution.
"""
import copy, glob, hashlib, io, os, random, re, sys, time, warnings
import xml.etree.ElementTree as ET
import numpy as np
import cv2
import pymupdf
try:
    import verovio
    verovio.enableLog(verovio.LOG_OFF)
except ImportError:
    verovio = None
try:
    from svgtools import flatten_svg
except ImportError:
    flatten_svg = None

warnings.filterwarnings("ignore")
pymupdf.TOOLS.set_aa_level(0)
pymupdf.TOOLS.mupdf_display_errors(False)

HERE = os.path.dirname(os.path.abspath(__file__))
NORM_SS = 10.0
PATCH = 128

CLASSES = [
    "bg", "staffline", "barline", "stem", "beam", "flag8", "flag16", "flag32",
    "nh_filled", "nh_half", "nh_whole", "ledger", "sharp", "flat", "natural", "dsharp",
    "dot", "repeat_dot", "rest_whole", "rest_half", "rest_quarter", "rest_8", "rest_16", "rest_32",
    "clef_G", "clef_F", "clef_C",
    "digit0", "digit1", "digit2", "digit3", "digit4", "digit5", "digit6", "digit7", "digit8", "digit9",
    "time_common", "slur_tie", "staccato", "accent", "tenuto", "marcato", "fermata", "tremolo",
    "bow_down", "bow_up",
    "dyn_p", "dyn_pp", "dyn_ppp", "dyn_mp", "dyn_mf", "dyn_f", "dyn_ff", "dyn_fff", "dyn_sf", "dyn_fp",
    "hairpin", "text", "ornament", "tuplet_digit",
]
CID = {n: i for i, n in enumerate(CLASSES)}
NCLS = len(CLASSES)


def build_glyph_map():
    g = {}
    def put(codes, name):
        for c in codes:
            g[c] = CID[name]
    put(["E0A4", "E0A5", "E0A6", "E0A7", "E0A8", "E0A9", "E0AA", "E0AB"], "nh_filled")
    put(["E0A3"], "nh_half")
    put(["E0A2", "E0A0", "E0A1"], "nh_whole")
    put(["E260"], "flat"); put(["E261"], "natural"); put(["E262"], "sharp"); put(["E263"], "dsharp")
    put(["E1E7"], "dot"); put(["E044", "E043"], "repeat_dot")
    put(["E4E3"], "rest_whole"); put(["E4E4"], "rest_half"); put(["E4E5"], "rest_quarter")
    put(["E4E6"], "rest_8"); put(["E4E7"], "rest_16"); put(["E4E8", "E4E9", "E4EA"], "rest_32")
    put(["E050", "E052", "E053", "E07A"], "clef_G"); put(["E062", "E064", "E065", "E07C"], "clef_F")
    put(["E05C", "E05D", "E05E", "E07B"], "clef_C")
    for d in range(10):
        put(["E08%d" % d], "digit%d" % d)
    put(["E08A", "E08B"], "time_common")
    put(["E240", "E241"], "flag8"); put(["E242", "E243"], "flag16")
    put(["E244", "E245", "E246", "E247", "E248", "E249"], "flag32")
    put(["E4A2", "E4A3", "E4A6", "E4A7"], "staccato"); put(["E4A0", "E4A1"], "accent")
    put(["E4A4", "E4A5"], "tenuto"); put(["E4AC", "E4AD", "E4AE", "E4AF"], "marcato")
    put(["E4C0", "E4C1", "E4C2", "E4C3", "E4C4", "E4C5", "E4C6", "E4C7", "E4CE", "E4CF"], "fermata")
    put(["E220", "E221", "E222", "E223", "E224", "E225"], "tremolo")
    put(["E610", "E611"], "bow_down"); put(["E612", "E613"], "bow_up")
    put(["E520"], "dyn_p"); put(["E52B"], "dyn_pp"); put(["E52A"], "dyn_ppp"); put(["E52C"], "dyn_mp")
    put(["E52D"], "dyn_mf"); put(["E522"], "dyn_f"); put(["E52F"], "dyn_ff"); put(["E530"], "dyn_fff")
    put(["E524", "E536", "E537", "E538", "E539", "E53A"], "dyn_sf"); put(["E535", "E534"], "dyn_fp")
    for c in range(0xE560, 0xE5FF):
        put(["%04X" % c], "ornament")
    for d in range(10):
        put(["E88%d" % d], "tuplet_digit")
    return g


GLYPH = build_glyph_map()
GROUP = {
    "stem": CID["stem"], "beam": CID["beam"], "fTrem": CID["beam"], "ledgerLines": CID["ledger"],
    "barLine": CID["barline"], "slur": CID["slur_tie"], "tie": CID["slur_tie"], "hairpin": CID["hairpin"],
    "bTrem": CID["tremolo"], "dots": CID["dot"],
    "trill": CID["ornament"], "mordent": CID["ornament"], "turn": CID["ornament"],
    "note": 0, "chord": 0, "layer": 0, "measure": 0, "system": 0, "tuplet": 0, "tupletBracket": 0,
    "staff": CID["staffline"],
}
SVGNS = "http://www.w3.org/2000/svg"
XLNS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVGNS)
ET.register_namespace("xlink", XLNS)
HREF = "{%s}href" % XLNS
SHAPES = {"path", "polyline", "polygon", "line", "rect", "ellipse", "circle"}


def colorize(root, mode):
    """mode 'img': plain black rendering; mode 'label': flat class colours."""
    def walk(el, stack):
        tag = el.tag.split("}")[-1]
        cls = (el.get("class") or "").split()
        st = stack + cls
        if tag == "defs":
            return
        if tag == "use":
            code = (el.get(HREF) or "")[1:5]
            lab = GLYPH.get(code, 0)
            if mode == "label":
                el.set("fill", "#%02x0000" % lab)
            return
        if tag == "text":
            if mode == "label":
                el.set("fill", "#%02x0000" % CID["text"])
            return
        if tag in SHAPES:
            lab = 0
            for c in reversed(st):
                if c in GROUP:
                    lab = GROUP[c]
                    break
            col = "#%02x0000" % lab if mode == "label" else "#000000"
            has_sw = el.get("stroke-width") is not None
            if tag == "polyline":
                el.set("fill", "none")
            if has_sw:
                el.set("stroke", col)
            if tag in ("polygon", "rect", "ellipse", "circle") or (tag == "path" and (el.get("d") or "").count("C") > 0):
                el.set("fill", col)
            elif tag == "path":
                el.set("fill", "none") if has_sw else el.set("fill", col)
            elif tag == "polyline":
                pass
            return
        for ch in list(el):
            walk(ch, st)
    walk(root, [])


def staff_space_units(svg_inner):
    """staff spacing in final SVG pixels (before zoom) measured from the first staff group."""
    m = re.search(r'class="staff"[^>]*>\s*((?:<path d="M[\d.]+ [\d.]+ L[\d.]+ [\d.]+" stroke-width="[\d.]+" />\s*){2})', svg_inner)
    if not m:
        return None
    ys = [float(v) for v in re.findall(r'd="M[\d.]+ ([\d.]+) L', m.group(1))]
    if len(ys) < 2:
        return None
    return abs(ys[1] - ys[0])


FONTS = ["Leipzig", "Bravura", "Gootville", "Leland", "Petaluma"]
FONT_P = [0.25, 0.30, 0.15, 0.20, 0.10]


def make_options(rng):
    pw = rng.randint(1800, 2400)
    ph = int(pw * rng.choice([1.414, 1.414, 1.3, 1.6]))
    opts = {
        "pageWidth": pw, "pageHeight": ph, "scale": rng.randint(80, 125), "adjustPageHeight": False,
        "font": rng.choices(FONTS, FONT_P)[0], "svgViewBox": True,
        "staffLineWidth": round(rng.uniform(0.10, 0.22), 3),
        "stemWidth": round(rng.uniform(0.16, 0.32), 3),
        "barLineWidth": round(rng.uniform(0.10, 0.22), 3),
        "ledgerLineThickness": round(rng.uniform(0.2, 0.35), 3),
        "slurEndpointThickness": round(rng.uniform(0.08, 0.2), 3),
        "pageMarginLeft": rng.randint(40, 200), "pageMarginRight": rng.randint(40, 200),
        "pageMarginTop": rng.randint(40, 200), "pageMarginBottom": rng.randint(40, 200),
        "spacingStaff": rng.randint(6, 12), "spacingSystem": rng.randint(4, 14),
        "spacingLinear": round(rng.uniform(0.2, 0.3), 3), "spacingNonLinear": round(rng.uniform(0.5, 0.7), 3),
        "justifyVertically": rng.random() < 0.3,
        "header": rng.choice(["auto", "none"]), "footer": "none",
    }
    if rng.random() < 0.4:
        opts["noJustification"] = False
    return opts


def degrade(img, rng):
    """simulate scan/photo/export artefacts on a float grayscale [0,255] image."""
    h, w = img.shape
    if rng.random() < 0.55:
        s = rng.uniform(0.3, 1.0)
        img = cv2.GaussianBlur(img, (0, 0), s)
    if rng.random() < 0.5:
        contrast = rng.uniform(0.65, 1.0)
        bright = rng.uniform(0, 70)
        img = 255 - (255 - img) * contrast
        img = img * (1 - bright / 255.0) + bright if rng.random() < 0.5 else img
    if rng.random() < 0.45:
        n = np.random.default_rng(rng.randint(0, 1 << 30)).normal(0, rng.uniform(2, 14), img.shape)
        img = img + n
    if rng.random() < 0.2:  # uneven paper / shadow gradient
        gx = np.linspace(0, rng.uniform(10, 60), w)[None, :]
        gy = np.linspace(0, rng.uniform(0, 40), h)[:, None]
        img = img - gx - gy
    if rng.random() < 0.15:  # light coloured watermark text blobs
        for _ in range(rng.randint(1, 4)):
            x, y = rng.randint(0, w - 1), rng.randint(0, h - 1)
            cv2.putText(img, rng.choice(["SAMPLE", "piano", "www.score.com", "360"]), (x, y),
                        cv2.FONT_HERSHEY_SIMPLEX, rng.uniform(1.0, 3.5), int(rng.randint(185, 225)), rng.randint(2, 6))
    img = np.clip(img, 0, 255).astype(np.uint8)
    if rng.random() < 0.6:
        q = rng.randint(35, 95)
        ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
        img = cv2.imdecode(enc, cv2.IMREAD_GRAYSCALE)
    return img


def raster(svg_bytes, zoom):
    d = pymupdf.open(stream=svg_bytes, filetype="svg")
    p = d[0]
    pix = p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY if False else pymupdf.csRGB, alpha=False)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return a


def render_page(tk, page, out_w, rng, aug=True):
    """returns normalised (img uint8 HxW, label uint8 HxW) or None."""
    svg = flatten_svg(tk.renderToSVG(page), float(out_w))
    try:
        root = ET.fromstring(svg)
    except ET.ParseError:
        return None
    ss_units = staff_space_units(svg)
    if not ss_units:
        # ss in inner coordinates; flatten scaled them by out_w/inner
        return None
    m = re.search(r'transform="scale\(([\d.]+)\)"', svg)
    sc = float(m.group(1)) if m else 1.0
    ss_px = ss_units * sc  # staff-space in raster px at zoom 1
    if ss_px < 1:
        return None
    r_img = copy.deepcopy(root)
    colorize(root, "label")
    colorize(r_img, "img")
    zoom_n = NORM_SS / ss_px
    s0 = rng.uniform(6.5, 16.0) if aug else NORM_SS
    zoom_i = s0 / ss_px
    lab_rgb = raster(ET.tostring(root), zoom_n)
    img_rgb = raster(ET.tostring(r_img), zoom_i)
    lab = lab_rgb[:, :, 0].copy()
    img = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    if aug:
        # tiny rotation applied identically on the final-resolution grids
        img = degrade(img, rng).astype(np.float32)
    img = cv2.resize(img, (lab.shape[1], lab.shape[0]), interpolation=cv2.INTER_AREA if img.shape[1] > lab.shape[1] else cv2.INTER_CUBIC)
    img = np.clip(img, 0, 255).astype(np.uint8)
    if aug and rng.random() < 0.5:
        ang = rng.uniform(-1.3, 1.3)
        H, W = lab.shape
        M = cv2.getRotationMatrix2D((W / 2, H / 2), ang, 1.0)
        img = cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_LINEAR, borderValue=255)
        lab = cv2.warpAffine(lab, M, (W, H), flags=cv2.INTER_NEAREST, borderValue=0)
    return img, lab


def sample_patches(img, lab, k, rng):
    H, W = lab.shape
    if H < PATCH or W < PATCH:
        return []
    ink = lab > 1  # symbols excluding bg/staffline
    staff = lab > 0
    ys, xs = np.nonzero(staff)
    if len(ys) < 2000:
        return []
    present = [c for c in range(2, NCLS) if (lab == c).any()]
    out = []
    for i in range(k):
        if present and rng.random() < 0.6:
            c = rng.choice(present)
            yy, xx = np.nonzero(lab == c)
            j = rng.randrange(len(yy))
            cy, cx = int(yy[j]), int(xx[j])
        else:
            j = rng.randrange(len(ys))
            cy, cx = int(ys[j]), int(xs[j])
        y0 = min(max(0, cy - rng.randint(20, PATCH - 20)), H - PATCH)
        x0 = min(max(0, cx - rng.randint(20, PATCH - 20)), W - PATCH)
        out.append((img[y0:y0 + PATCH, x0:x0 + PATCH], lab[y0:y0 + PATCH, x0:x0 + PATCH]))
    return out


def is_val(name):
    return int(hashlib.md5(name.encode()).hexdigest(), 16) % 100 < 4


def worker(args):
    files, wid, ppp, outdir, seed = args
    rng = random.Random(seed)
    tk = verovio.toolkit()
    X, Y = [], []
    n_pages = 0
    t0 = time.time()
    valdir = os.path.join(outdir, "val_pages")
    os.makedirs(valdir, exist_ok=True)
    for fi, f in enumerate(files):
        name = os.path.basename(f)
        val = is_val(name)
        try:
            opts = make_options(rng)
            tk.setOptions(opts)
            if not tk.loadFile(f):
                continue
            npg = tk.getPageCount()
            if npg == 0:
                continue
            pages = list(range(1, npg + 1))
            rng.shuffle(pages)
            take = pages[: (1 if val else rng.choice([1, 2, 2, 3]))]
            for pg in take:
                res = render_page(tk, pg, opts["pageWidth"], rng, aug=not val)
                if res is None:
                    continue
                img, lab = res
                n_pages += 1
                if val:
                    base = os.path.join(valdir, "%s_p%d" % (os.path.splitext(name)[0], pg))
                    cv2.imwrite(base + ".png", img)
                    cv2.imwrite(base + "_lab.png", lab)
                    with open(base + ".txt", "w") as fh:
                        fh.write("%s %d\n" % (f, pg))
                    # also keep patches from val pages in a separate list
                else:
                    for a, b in sample_patches(img, lab, ppp, rng):
                        X.append(a)
                        Y.append(b)
        except Exception as e:  # noqa
            print("worker", wid, "error on", name, repr(e)[:120], flush=True)
        if fi % 10 == 0:
            print("w%d %d/%d files, %d pages, %d patches, %.0fs" % (wid, fi, len(files), n_pages, len(X), time.time() - t0), flush=True)
            if len(X) and fi % 50 == 0:
                np.savez(os.path.join(outdir, "shard_w%d.npz" % wid), X=np.array(X, dtype=np.uint8), Y=np.array(Y, dtype=np.uint8))
    np.savez(os.path.join(outdir, "shard_w%d.npz" % wid), X=np.array(X, dtype=np.uint8) if X else np.zeros((0, PATCH, PATCH), np.uint8),
             Y=np.array(Y, dtype=np.uint8) if Y else np.zeros((0, PATCH, PATCH), np.uint8))
    return len(X), n_pages


if __name__ == "__main__":
    import multiprocessing as mp
    outdir = os.path.join(HERE, "data")
    os.makedirs(outdir, exist_ok=True)
    nproc = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    ppp = int(sys.argv[2]) if len(sys.argv) > 2 else 16
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    seed0 = int(sys.argv[4]) if len(sys.argv) > 4 else 1
    files = sorted(glob.glob(os.path.join(HERE, "corpus", "*.mxl")))
    random.Random(seed0).shuffle(files)
    if limit:
        files = files[:limit]
    chunks = [files[i::nproc] for i in range(nproc)]
    with mp.Pool(nproc) as pool:
        res = pool.map(worker, [(chunks[i], i + seed0 * 10, ppp, outdir, seed0 * 1000 + i) for i in range(nproc)])
    print("done", res)
