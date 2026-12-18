#!/usr/bin/env python3
#
# KUL_FWT_bundle_report.py
#
# Collects every bundle's screenshots into a single self-contained HTML contact
# sheet for the subject, so reviewing a run means opening one file instead of
# clicking through 22 bundle directories (or paging a stitched PDF that cannot
# be filtered).
#
# KUL_FWT_make_TCKs.sh's screenshot step writes 9 PNGs per bundle -- three
# orientations (axial, coronal, sagittal) x three renderings (3D streamlines
# alone or over anatomy, and a glass-brain projection). This assembles all of
# them, one row per bundle, with the rendering switchable for every bundle at
# once so like can be compared with like down the page.
#
# Progress: KUL_FWT_make_TCKs.sh calls this once before the first bundle, again
# after every bundle's screenshots (--state running), and once at the end
# (--state complete). With --expected it lists every bundle of the run, also
# those not finished yet, with their status (pending, tracking, final bundle
# ready, done, no final bundle) and streamline count. While the state is
# "running" the page reloads itself every 60 s and keeps the selected rendering,
# filter and scroll position, so an open browser tab follows the run.
#
# Images are re-encoded rather than embedded as-is: the source PNGs are 1920x1080
# RGBA and total ~32 MB per subject, which base64s to a page no browser opens
# happily. Downscaled and JPEG'd they come to ~9 MB, which does open, and at
# contact-sheet size the difference is not visible. Encoded images are cached
# (.bundle_report_cache.json next to the report, keyed on path, size and mtime),
# so each rebuild during a run only encodes the new screenshots.
#
# The page is fully self-contained: images are data: URIs and the per-bundle QQ
# spider pages are embedded (iframe srcdoc), so the one file can be copied into
# REPORT/ or sent to someone on its own. It is written to a temporary file and
# renamed into place, so a browser never reads a half-written report.

import argparse
import base64
import datetime
import glob
import io
import json
import os
import re
import tempfile

from PIL import Image

# Contact-sheet size. 800px wide at JPEG q82 measured ~26 KB/image on real
# KUL_FWT renders -- ~9 MB of base64 for a 22-bundle subject.
IMG_MAX_PX = 800
IMG_QUALITY = 82

# Seconds between automatic reloads of the page while the run is going.
REFRESH_S = 60

# The renderings the screenshot step produces, in the order they should
# appear in the switcher. Keys are the filename fragments that identify them;
# note "+anat_3d" must be tested before "_3d" since the former contains the
# latter's suffix pattern once the +anat prefix is stripped.
#
# There is no "tract + anatomy (glass)" variant: scil_viz_bundle_screenshot_mni
# draws its glass brain from the tract density map only (--anat_opacity is not
# used there), so +anat_glass was byte-identical to _glass. Older runs still
# have those files on disk; IGNORED keeps them from being filed under "_glass".
VARIANTS = [
    ("+anat_3d", "tract + anatomy (3D)"),
    ("_3d", "tract only (3D)"),
    ("_glass", "tract only (glass)"),
]
IGNORED = ("+anat_glass",)

VIEWS = ["sagittal", "coronal", "axial"]

CACHE_NAME = ".bundle_report_cache.json"

INK_PRIMARY = "#0b0b0b"
INK_SECONDARY = "#52514e"
INK_MUTED = "#898781"
GRIDLINE = "#e1e0d9"
SURFACE = "#fcfcfb"
SERIES_COLOR = "#2a78d6"
WARN_COLOR = "#b25e09"
BAD_COLOR = "#b3261e"
GOOD_COLOR = "#2e7d32"


def classify(filename):
    """Return (view, variant_key) for a screenshot, or None if it is not one.

    Names look like `sagittal_CST_LT_fin_BT_iFOD2+anat_3d.png`. Variants are
    matched longest-first so `+anat_3d` is not mistaken for `_3d`.
    """
    base = os.path.basename(filename)
    view = next((v for v in VIEWS if base.startswith(v + "_")), None)
    if view is None:
        return None
    stem = base[: -len(".png")]
    if stem.endswith(IGNORED):
        return None
    for key, _ in VARIANTS:
        if stem.endswith(key):
            return view, key
    return None


class ImageCache:
    """Encoded data: URIs, reused across rebuilds while the source is unchanged."""

    def __init__(self, path):
        self.path = path
        self.used = {}
        try:
            with open(path) as fh:
                self.old = json.load(fh)
        except (OSError, ValueError):
            self.old = {}

    def get(self, src):
        st = os.stat(src)
        key = os.path.abspath(src)
        stamp = [st.st_size, int(st.st_mtime_ns)]
        hit = self.old.get(key)
        if hit and hit.get("stamp") == stamp:
            uri = hit["uri"]
        else:
            uri = encode_image(src)
        self.used[key] = {"stamp": stamp, "uri": uri}
        return uri

    def save(self):
        # only what this build used, so screenshots that were deleted drop out
        write_atomic(self.path, json.dumps(self.used))


def encode_image(path, max_px=IMG_MAX_PX):
    """Downscale, flatten and JPEG-encode one screenshot as a data: URI."""
    with Image.open(path) as im:
        # RGBA over a white ground: the renders carry transparency, and JPEG has
        # no alpha -- compositing explicitly avoids the black background that a
        # bare .convert("RGB") would leave behind.
        if im.mode in ("RGBA", "LA"):
            ground = Image.new("RGB", im.size, "white")
            ground.paste(im, mask=im.split()[-1])
            im = ground
        else:
            im = im.convert("RGB")

        im = im.crop(trim_box(im))
        im.thumbnail((max_px, max_px), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=IMG_QUALITY, optimize=True)

    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def trim_box(im):
    """Bounding box of the non-background content (full frame if uniform)."""
    from PIL import ImageChops
    ground = Image.new(im.mode, im.size, im.getpixel((0, 0)))
    box = ImageChops.difference(im, ground).convert("L").point(
        lambda p: 255 if p > 8 else 0).getbbox()
    return box or (0, 0, im.size[0], im.size[1])


def tck_count(path):
    """Streamline count from a .tck header (text up to 'END'), or None."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16384).decode("latin-1")
    except OSError:
        return None
    m = re.search(r"^count:\s*(\d+)", head.split("\nEND", 1)[0], re.M)
    return int(m.group(1)) if m else None


def final_tcks(out_dir, name):
    """The bundle's final tck(s), and the RecoBundles-rejected one if any."""
    fins, failed = [], []
    for f in sorted(glob.glob(os.path.join(out_dir, f"{name}_fin_*.tck"))):
        if f.endswith("_failed.tck"):
            failed.append(f)
        elif not f.endswith("_inMNI.tck"):
            fins.append(f)
    return fins, failed


def bundle_entry(tcks_output_dir, name, subj, ses_str, cache, state):
    out_dir = os.path.join(tcks_output_dir, f"{name}_output")
    entry = {"name": name, "images": {}, "spider": None, "connectivity": None,
             "status": "pending", "count": None, "note": ""}
    if not os.path.isdir(out_dir):
        if state == "complete":
            entry["status"] = "not_run"
        return entry

    for shot in sorted(glob.glob(os.path.join(out_dir, "Screenshots", "*.png"))):
        hit = classify(shot)
        if hit is None:
            continue
        view, variant = hit
        try:
            entry["images"].setdefault(variant, {})[view] = cache.get(shot)
        except OSError:
            continue   # a PNG being written right now; the next rebuild takes it

    fins, failed = final_tcks(out_dir, name)
    if fins:
        entry["count"] = tck_count(fins[0])
    if failed:
        entry["note"] = ("RecoBundles kept no streamlines; this is the bundle "
                         "from before RecoBundles")

    if entry["images"]:
        entry["status"] = "done"
    elif fins:
        if entry["count"] == 0:
            entry["status"] = "empty"
        else:
            entry["status"] = "tracked" if state != "complete" else "no_shots"
    else:
        entry["status"] = "tracking" if state != "complete" else "no_final"

    # The per-bundle QQ spider page (-Q), embedded whole so the report stays
    # self-contained; shown in an iframe (srcdoc) only when the QQ tab is open.
    spider = glob.glob(os.path.join(
        out_dir, "QQ", f"sub-{subj}{ses_str}_spider3d_{name}.html"))
    if spider:
        try:
            with open(spider[0], encoding="utf-8") as fh:
                entry["spider"] = fh.read()
        except OSError:
            pass
    entry["connectivity"] = top_connection(out_dir)
    return entry


def collect_bundles(tcks_output_dir, subj, ses_str, expected, state):
    found = [os.path.basename(d)[: -len("_output")]
             for d in sorted(glob.glob(os.path.join(tcks_output_dir, "*_output")))
             if os.path.isdir(d)]
    names = list(expected) + [n for n in found if n not in expected]
    cache = ImageCache(os.path.join(tcks_output_dir, CACHE_NAME))
    bundles = [bundle_entry(tcks_output_dir, n, subj, ses_str, cache, state)
               for n in names]
    cache.save()
    return bundles


def top_connection(out_dir):
    """One-line 'strongest endpoint pair' summary, for the bundle's caption."""
    hits = sorted(glob.glob(os.path.join(out_dir, "QQ", "*_connectivity_matrix.csv")))
    if not hits:
        return None
    try:
        import numpy as np
        matrix = np.loadtxt(hits[0], delimiter=",", ndmin=2)
    except (OSError, ValueError, ImportError):
        return None
    if matrix.size == 0:
        return None
    folded = np.triu(matrix) + np.tril(matrix, -1).T
    folded[0, :] = 0
    folded[:, 0] = 0
    if folded.max() <= 0:
        return None
    i, j = np.unravel_index(int(folded.argmax()), folded.shape)
    total = folded.sum()
    return {
        "a": int(i), "b": int(j),
        "pct": round(100.0 * folded[i, j] / total, 1),
        "n": int(folded.sum()),
    }


def load_parcel_labels():
    """Index -> parcel name, from the fs_default LUT shipped beside this script."""
    lut = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fs_default.txt")
    labels = {}
    try:
        with open(lut) as fh:
            for line in fh:
                fields = line.split()
                if len(fields) >= 3 and fields[0].isdigit():
                    labels[int(fields[0])] = fields[2]
    except OSError:
        pass
    return labels


def write_atomic(path, text):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp_", suffix=os.path.splitext(path)[1])
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o664)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def script_json(obj):
    # safe inside <script>: no "</script>" or "<!--" can end the block early
    return json.dumps(obj).replace("<", "\\u003c")


TEMPLATE = """<!doctype html>
<html><head><meta charset="utf-8"><title>{title}</title>
<style>
  body {{ margin: 0; font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
        background: {surface}; color: {ink_primary}; }}
  header {{ position: sticky; top: 0; background: {surface};
           border-bottom: 1px solid {gridline}; padding: 12px 20px 10px; z-index: 5; }}
  h1 {{ font-size: 15px; font-weight: 600; margin: 0 0 2px; }}
  #sub {{ font-size: 11px; color: {ink_muted}; }}
  #sub b {{ color: {ink_secondary}; font-weight: 600; }}
  #sub .live {{ color: {series}; }}
  #controls {{ margin-top: 8px; display: flex; gap: 6px; flex-wrap: wrap;
              align-items: center; }}
  button {{ font: inherit; font-size: 11px; padding: 3px 10px; cursor: pointer;
           background: {surface}; color: {ink_secondary};
           border: 1px solid {gridline}; border-radius: 3px; }}
  button.on {{ background: {series}; border-color: {series}; color: #fff; }}
  #filter {{ font: inherit; font-size: 11px; padding: 3px 8px; margin-left: auto;
            border: 1px solid {gridline}; border-radius: 3px; background: {surface};
            color: {ink_primary}; }}
  label.auto {{ font-size: 11px; color: {ink_muted}; }}
  .bundle {{ border-bottom: 1px solid {gridline}; padding: 14px 20px; }}
  .bhead {{ display: flex; align-items: baseline; gap: 10px; margin-bottom: 6px;
           flex-wrap: wrap; }}
  .bname {{ font-size: 13px; font-weight: 600; }}
  .bmeta {{ font-size: 11px; color: {ink_muted}; }}
  .badge {{ font-size: 10px; padding: 1px 6px; border-radius: 8px;
           border: 1px solid currentColor; }}
  .s-done {{ color: {good}; }}
  .s-tracked, .s-tracking {{ color: {series}; }}
  .s-pending {{ color: {ink_muted}; }}
  .s-empty, .s-no_final, .s-not_run {{ color: {bad}; }}
  .s-no_shots {{ color: {warn}; }}
  .note {{ font-size: 11px; color: {warn}; }}
  .views {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px;
           max-width: 1500px; }}
  .view {{ text-align: center; }}
  /* Fixed height + contain: autocrop leaves each orientation a different aspect
     ratio, so free-flowing images made every row ragged and floated the captions
     to different heights. Black ground matches the renders' own background, so
     the letterboxing is invisible rather than a white bar. */
  .view img {{ width: 100%; height: 340px; object-fit: contain; display: block;
              border-radius: 2px; background: #000; }}
  .view span {{ font-size: 10px; color: {ink_muted}; display: block;
               margin-top: 3px; }}
  .missing {{ font-size: 11px; color: {ink_muted}; padding: 6px 0; }}
  .qqtab {{ max-width: 1500px; }}
  .qqtab iframe {{ width: 100%; height: 560px; border: 1px solid {gridline};
                  border-radius: 2px; display: block; }}
  #empty {{ padding: 40px 20px; font-size: 12px; color: {ink_muted}; }}
</style></head>
<body>
<header>
  <h1>{title}</h1>
  <div id="sub"></div>
  <div id="controls">
    <span style="font-size:11px;color:{ink_muted}">rendering:</span>
    <span id="variant-buttons"></span>
    <label class="auto" id="auto-wrap" hidden><input type="checkbox" id="auto" checked> auto-refresh</label>
    <input id="filter" type="search" placeholder="filter bundles, e.g. CST or _LT">
  </div>
</header>
<div id="bundles"></div>
<div id="empty" hidden>no bundle matches that filter</div>
<script>
const BUNDLES = {bundles_json};
const VARIANTS = {variants_json};
const VIEWS = {views_json};
const LABELS = {labels_json};
const STATE = {state_json};
const UPDATED = {updated_json};
const REFRESH_S = {refresh_s};
const STATUS_TEXT = {{
  done: "done", tracked: "final bundle ready, screenshots pending",
  tracking: "tracking", pending: "pending", empty: "final bundle is empty",
  no_shots: "no screenshots", no_final: "no final bundle", not_run: "not run"
}};

// view state lives in the URL hash so it survives the automatic reloads
function readHash() {{
  const h = new URLSearchParams(location.hash.slice(1));
  return {{ v: h.get("v"), q: h.get("q") || "", y: parseInt(h.get("y") || "0", 10),
           auto: h.get("auto") !== "0" }};
}}
function writeHash() {{
  const h = new URLSearchParams();
  h.set("v", variant);
  const q = document.getElementById("filter").value;
  if (q) h.set("q", q);
  h.set("y", String(Math.round(window.scrollY)));
  if (!document.getElementById("auto").checked) h.set("auto", "0");
  history.replaceState(null, "", "#" + h.toString());
}}

const start = readHash();
let variant = VARIANTS.some(x => x[0] === start.v) ? start.v
              : (VARIANTS.length ? VARIANTS[0][0] : "");

function connText(c) {{
  if (!c) return "";
  const a = LABELS[c.a] || ("label " + c.a), b = LABELS[c.b] || ("label " + c.b);
  return "strongest: " + a + " \\u2194 " + b + " (" + c.pct + "% of " + c.n + ")";
}}

function summary() {{
  const n = BUNDLES.length, done = BUNDLES.filter(b => b.status === "done").length;
  const bad = BUNDLES.filter(b => ["empty", "no_final", "not_run"].includes(b.status)).length;
  const sub = document.getElementById("sub");
  let txt = "<b>" + done + " of " + n + "</b> bundles with screenshots";
  if (bad) txt += " &bull; " + bad + " without a usable final bundle";
  txt += " &bull; updated " + UPDATED;
  if (STATE === "running") {{
    txt += " &bull; <span class='live'>run in progress</span>";
  }} else if (STATE === "complete") {{
    txt += " &bull; run complete";
  }}
  sub.innerHTML = txt;
}}

// a bundle can be missing the selected rendering (a failed screenshot pass)
// while still having the others -- say so rather than showing a blank row
function renderScreenshots(sec, b) {{
  const set = b.images[variant];
  if (!set) {{
    if (b.status !== "done") return;   // the status badge already says why
    const note = document.createElement("div");
    note.className = "missing";
    note.textContent = "no renders of this kind for this bundle";
    sec.appendChild(note);
    return;
  }}
  const grid = document.createElement("div");
  grid.className = "views";
  VIEWS.forEach(v => {{
    if (!set[v]) return;
    const cell = document.createElement("div");
    cell.className = "view";
    const img = document.createElement("img");
    img.loading = "lazy";
    img.src = set[v];
    img.alt = b.name + " " + v;
    const cap = document.createElement("span");
    cap.textContent = v;
    cell.appendChild(img); cell.appendChild(cap);
    grid.appendChild(cell);
  }});
  sec.appendChild(grid);
}}

// The QQ tab: the bundle's interactive spider page, embedded whole (srcdoc), so
// drag-to-rotate works as it does standalone and the report needs no other file.
function renderQQ(sec, b) {{
  if (!b.spider) {{
    const note = document.createElement("div");
    note.className = "missing";
    note.textContent = "no QQ data for this bundle yet";
    sec.appendChild(note);
    return;
  }}
  const wrap = document.createElement("div");
  wrap.className = "qqtab";
  const iframe = document.createElement("iframe");
  iframe.srcdoc = b.spider;
  iframe.loading = "lazy";
  wrap.appendChild(iframe);
  sec.appendChild(wrap);
}}

function render() {{
  const host = document.getElementById("bundles");
  const q = document.getElementById("filter").value.trim().toLowerCase();
  host.textContent = "";
  let shown = 0;

  BUNDLES.forEach(b => {{
    if (q && !b.name.toLowerCase().includes(q)) return;
    shown++;
    const sec = document.createElement("div");
    sec.className = "bundle";

    const head = document.createElement("div");
    head.className = "bhead";
    const nm = document.createElement("span");
    nm.className = "bname"; nm.textContent = b.name;
    head.appendChild(nm);
    const badge = document.createElement("span");
    badge.className = "badge s-" + b.status;
    badge.textContent = STATUS_TEXT[b.status] || b.status;
    head.appendChild(badge);
    const meta = document.createElement("span");
    meta.className = "bmeta";
    const bits = [];
    if (b.count !== null && b.count !== undefined) bits.push(b.count + " streamlines");
    const ct = connText(b.connectivity);
    if (ct) bits.push(ct);
    meta.textContent = bits.join(" \\u2022 ");
    head.appendChild(meta);
    if (b.note) {{
      const note = document.createElement("span");
      note.className = "note"; note.textContent = b.note;
      head.appendChild(note);
    }}
    sec.appendChild(head);

    if (variant === "qq") {{
      renderQQ(sec, b);
    }} else {{
      renderScreenshots(sec, b);
    }}
    host.appendChild(sec);
  }});

  document.getElementById("empty").hidden = shown > 0 || BUNDLES.length === 0;
}}

function buildButtons() {{
  const host = document.getElementById("variant-buttons");
  VARIANTS.forEach(([key, label]) => {{
    const btn = document.createElement("button");
    btn.textContent = label;
    btn.className = key === variant ? "on" : "";
    btn.onclick = () => {{
      variant = key;
      host.querySelectorAll("button").forEach(x => x.className = "");
      btn.className = "on";
      render();
      writeHash();
    }};
    host.appendChild(btn);
  }});
}}

const filterBox = document.getElementById("filter");
filterBox.value = start.q;
filterBox.addEventListener("input", () => {{ render(); writeHash(); }});
document.getElementById("auto").checked = start.auto;
document.getElementById("auto").addEventListener("change", writeHash);
summary();
buildButtons();
render();
if (start.y) window.scrollTo(0, start.y);

// Follow the run: reload while it is in progress (paused while the tab is hidden).
if (STATE === "running") {{
  document.getElementById("auto-wrap").hidden = false;
  setInterval(() => {{
    if (document.hidden || !document.getElementById("auto").checked) return;
    writeHash();
    location.reload();
  }}, REFRESH_S * 1000);
}}
</script>
</body></html>
"""


def main():
    parser = argparse.ArgumentParser(
        description="Assemble every bundle's screenshots into one self-contained "
                    "HTML contact sheet for the subject."
    )
    parser.add_argument("tcks_output_dir", type=str,
                        help="sub-<subj><ses_str>_TCKs_output directory.")
    parser.add_argument("subj", type=str)
    parser.add_argument("ses_str", type=str, nargs="?", default="")
    parser.add_argument("-o", "--output", type=str, default=None,
                        help="output .html (default: <tcks_output_dir>/"
                             "sub-<subj><ses_str>_FWT_report.html)")
    parser.add_argument("--expected", type=str, default="",
                        help="comma-separated bundle names of this run, so bundles "
                             "that have not finished yet are listed too")
    parser.add_argument("--state", choices=["running", "complete", "unknown"],
                        default="unknown",
                        help="running: the page reloads itself every %d s; complete: "
                             "unfinished bundles are reported as failed/not run"
                             % REFRESH_S)
    args = parser.parse_args()

    expected = [b for b in (x.strip() for x in args.expected.split(","))
                if b and b != "none"]
    expected = list(dict.fromkeys(expected))

    if not os.path.isdir(args.tcks_output_dir):
        print(f"no such directory: {args.tcks_output_dir}, not writing a report")
        return

    bundles = collect_bundles(args.tcks_output_dir, args.subj, args.ses_str,
                              expected, args.state)
    if not bundles:
        print("no bundles found or expected, not writing a report")
        return

    # keep only the variants that at least one bundle actually has, so the
    # switcher never offers a button that shows nothing anywhere; QQ last, and
    # only if some bundle has its spider page.
    present = {v for b in bundles for v in b["images"]}
    variants = [[k, lab] for k, lab in VARIANTS if k in present]
    if any(b["spider"] for b in bundles):
        variants.append(["qq", "Qualitative and Quantitative"])

    out = args.output or os.path.join(
        args.tcks_output_dir, f"sub-{args.subj}{args.ses_str}_FWT_report.html")

    html = TEMPLATE.format(
        title=f"sub-{args.subj}{args.ses_str} — FWT bundles",
        bundles_json=script_json(bundles),
        variants_json=script_json(variants),
        views_json=script_json(VIEWS),
        labels_json=script_json(load_parcel_labels()),
        state_json=script_json(args.state),
        updated_json=script_json(datetime.datetime.now().strftime("%Y-%m-%d %H:%M")),
        refresh_s=REFRESH_S,
        surface=SURFACE, ink_primary=INK_PRIMARY, ink_secondary=INK_SECONDARY,
        ink_muted=INK_MUTED, gridline=GRIDLINE, series=SERIES_COLOR,
        warn=WARN_COLOR, bad=BAD_COLOR, good=GOOD_COLOR,
    )
    write_atomic(out, html)
    n_done = sum(b["status"] == "done" for b in bundles)
    print(f"wrote {out} ({os.path.getsize(out) / 1048576:.1f} MB, "
          f"{n_done} of {len(bundles)} bundles with screenshots, state {args.state})")


if __name__ == "__main__":
    main()
