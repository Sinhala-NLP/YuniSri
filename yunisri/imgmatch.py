# -*- coding: utf-8 -*-
"""
imgmatch.py -- build-tolerant glyph recovery by rendered-shape matching.

The outline-signature matching in fix_pdf_unicode recovers a glyph only when the
embedded subset's outline is (near) identical to a reference font's. That fails
when the embedded font is a *different build* of the same typeface -- notably the
bold Arial Unicode MS faces in Sri-Lankan Hansard mastheads, for which no
byte-identical reference exists. Those glyphs are also often whole *aksharas*
(consonant + vowel sign rendered as one ligature glyph), which don't correspond
to any single Unicode codepoint in a reference cmap.

This module resolves such glyphs by what they LOOK like instead of how their
outline is built: it shapes candidate aksharas in a reference font (via
HarfBuzz), renders each to a normalised bitmap, renders the unresolved embedded
glyph the same way, and matches by intersection-over-union. A ligature glyph
matches the rendered akshara whose Unicode string it draws (e.g. ளு -> "ள" +
"ு"). Matching is build-tolerant because it compares shapes, not control points.

Used only as a fallback for glyphs the exact path left unresolved, and only when
accepted above an IoU threshold with a clear margin over the next candidate, so
look-alikes are not forced. Heavy, optional deps (freetype-py, uharfbuzz,
Pillow, numpy); import lazily and degrade gracefully if any are missing.
"""

_BOX = 40            # normalised bitmap side
_ACCEPT = 0.60       # minimum IoU to fill an unresolved glyph
_OVERRIDE = 0.72     # higher bar to overturn an existing (wrong) resolution
_MARGIN = 0.08       # best must beat 2nd-best by this much
# "Rescue" mode for a font build_map recovered almost nothing (no usable reference
# -- e.g. a PScript5/Distiller subset whose outlines match no bundled build). There
# image matching is the ONLY signal and every glyph is a hole, so a best-IoU guess
# against the document's own shapes beats leaving garbage: the margin is dropped
# (Sinhala has many near-identical letters that otherwise collapse it) and a
# slightly higher accept floor compensates.
_RESCUE_COVERAGE = 0.50   # build_map resolved < this fraction of used -> rescue
_RESCUE_ACCEPT = 0.62     # accept floor in rescue mode (no margin)

# Tamil building blocks for candidate aksharas.
_TA_CONS = [chr(c) for c in range(0x0B95, 0x0BBA)]          # க..ஹ
_TA_SIGNS = ["", "\u0bbe", "\u0bbf", "\u0bc0", "\u0bc1", "\u0bc2",
             "\u0bc6", "\u0bc7", "\u0bc8", "\u0bca", "\u0bcb", "\u0bcc",
             "\u0bcd"]                                       # +vowel signs, +pulli
_TA_INDEP = [chr(c) for c in range(0x0B85, 0x0B95)] + ["\u0b83"]
# Signs too dot-like to render as a standalone candidate (they collide with
# punctuation after crop+centre): Tamil pulli and the aa-matra (≈ ர).
_TA_SKIP_SOLO = {"\u0bbe", "\u0bcd"}

# Sinhala building blocks for candidate aksharas.
_SI_CONS = [chr(c) for c in range(0x0D9A, 0x0DC7)]          # ක..ෆ
_SI_SIGNS = ["", "\u0dca",                                  # +al-lakuna (hal/virama)
             "\u0dcf", "\u0dd0", "\u0dd1", "\u0dd2", "\u0dd3", "\u0dd4",
             "\u0dd6", "\u0dd8", "\u0dd9", "\u0dda", "\u0ddb", "\u0ddc",
             "\u0ddd", "\u0dde", "\u0ddf", "\u0df2", "\u0df3"]
_SI_INDEP = [chr(c) for c in range(0x0D85, 0x0D97)]
# Nothing Sinhala is excluded from solo rendering: the al-lakuna (U+0DCA) is a
# distinct hook, not a bare dot, so it does not collide with punctuation.
_SI_SKIP_SOLO = set()
# Sinhala conjuncts (touching forms). A font stores each as a single ligature glyph
# that no cons+sign akshara covers, so without these they stay holes. The two
# systematic ones are rakaransaya (්‍ර) and yansaya (්‍ය), appended to any base;
# plus a handful of frequent touching conjuncts (C1 virama ZWJ C2).
_SI_RAKAR = "\u0dca\u200d\u0dbb"      # ්‍ර
_SI_YANSA = "\u0dca\u200d\u0dba"      # ්‍ය
_SI_CONJ_SUFFIXES = [_SI_RAKAR, _SI_YANSA]
_SI_TOUCH = ["\u0d9a\u0dca\u200d\u0dc2",  # ක්‍ෂ
             "\u0db1\u0dca\u200d\u0daf",  # න්‍ද
             "\u0dab\u0dca\u200d\u0da9",  # ණ්‍ඩ
             "\u0db8\u0dca\u200d\u0db6",  # ම්‍බ
             "\u0daf\u0dca\u200d\u0db0",  # ද්‍ධ
             "\u0dad\u0dca\u200d\u0dae",  # ත්‍ථ
             "\u0db1\u0dca\u200d\u0db0",  # න්‍ධ
             "\u0d9c\u0dca\u200d\u0db0",  # ග්‍ධ
             "\u0dc3\u0dca\u200d\u0dad",  # ස්‍ත
             "\u0dad\u0dca\u200d\u0dc0"]  # ත්‍ව


def _available():
    try:
        import freetype, uharfbuzz, numpy, PIL  # noqa: F401
        return True
    except Exception:
        return False


def _norm(arr):
    import numpy as np
    from PIL import Image
    a = np.asarray(arr, dtype=np.uint8)
    ys, xs = np.where(a > 40)
    if len(xs) == 0:
        return None
    a = a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = a.shape
    s = _BOX / max(h, w)
    nw, nh = max(1, round(w * s)), max(1, round(h * s))
    im = Image.fromarray(a).resize((nw, nh), Image.BILINEAR)
    out = np.zeros((_BOX, _BOX), np.uint8)
    y0, x0 = (_BOX - nh) // 2, (_BOX - nw) // 2
    out[y0:y0 + nh, x0:x0 + nw] = np.asarray(im)
    return out > 80


def _emb_bitmap(ft_face, gid):
    import numpy as np
    import freetype
    try:
        ft_face.load_glyph(gid, freetype.FT_LOAD_RENDER)
    except Exception:
        return None
    b = ft_face.glyph.bitmap
    if b.rows == 0 or b.width == 0:
        return None
    return _norm(np.array(b.buffer, dtype=np.uint8).reshape(b.rows, b.width))


def _iou(a, b):
    import numpy as np
    if a is None or b is None:
        return 0.0
    inter = np.logical_and(a, b).sum()
    union = np.logical_or(a, b).sum()
    return float(inter) / float(union) if union else 0.0


class _RefCandidates:
    """Shaped+rendered candidate aksharas for one reference font path."""

    def __init__(self, path, px=72):
        import freetype, uharfbuzz as hb
        self.path = path
        self._ft = freetype.Face(path)
        self._ft.set_pixel_sizes(0, px)
        self._upm = self._ft.units_per_EM or 1000
        self._px = px
        blob = hb.Blob.from_file_path(path)
        self._hbfont = hb.Font(hb.Face(blob))
        self._cmap = set(self._ft.get_chars and
                         [c for c, _ in self._ft.get_chars()] or [])
        self.bitmaps = []     # list of (unicode_str, normalised_bitmap)
        self._build_script(_TA_CONS, _TA_SIGNS, _TA_INDEP, _TA_SKIP_SOLO)
        self._build_script(_SI_CONS, _SI_SIGNS, _SI_INDEP, _SI_SKIP_SOLO,
                           conj_suffixes=_SI_CONJ_SUFFIXES, conj_full=_SI_TOUCH)

    def _shape_render(self, text):
        import numpy as np
        import uharfbuzz as hb
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(self._hbfont, buf)
        infos, pos = buf.glyph_infos, buf.glyph_positions
        if any(i.codepoint == 0 for i in infos):     # .notdef -> unsupported
            return None
        sc = self._px / self._upm
        W, H = self._px * 4, self._px * 3
        canvas = np.zeros((H, W), np.float32)
        penx, peny = self._px * 1.0, self._px * 1.8
        import freetype
        for info, p in zip(infos, pos):
            self._ft.load_glyph(info.codepoint, freetype.FT_LOAD_RENDER)
            bmp = self._ft.glyph.bitmap
            bw, bh = bmp.width, bmp.rows
            if bw and bh:
                arr = np.array(bmp.buffer, dtype=np.float32).reshape(bh, bw)
                x = int(round(penx + self._ft.glyph.bitmap_left + p.x_offset * sc))
                y = int(round(peny - self._ft.glyph.bitmap_top - p.y_offset * sc))
                x0, y0 = max(x, 0), max(y, 0)
                x1, y1 = min(x + bw, W), min(y + bh, H)
                if x1 > x0 and y1 > y0:
                    sub = arr[y0 - y:y1 - y, x0 - x:x1 - x]
                    canvas[y0:y1, x0:x1] = np.maximum(canvas[y0:y1, x0:x1], sub)
            penx += p.x_advance * sc
            peny -= p.y_advance * sc
        return _norm(canvas)

    def _add(self, text):
        if not text:
            return
        bm = self._shape_render(text)
        if bm is not None:
            self.bitmaps.append((text, bm))

    def _render_single(self, cp):
        """Render ONE glyph (by codepoint, no shaping) for a standalone sign.
        Parallels _emb_bitmap so a lone matra glyph can be matched directly."""
        import numpy as np
        import freetype
        try:
            self._ft.load_char(cp, freetype.FT_LOAD_RENDER)
        except Exception:
            return None
        b = self._ft.glyph.bitmap
        if b.rows == 0 or b.width == 0:
            return None
        return _norm(np.array(b.buffer, dtype=np.uint8).reshape(b.rows, b.width))

    def _build_script(self, cons, signs, indep, skip_solo,
                      conj_suffixes=(), conj_full=()):
        """Shape+render cons*sign aksharas, independent vowels, standalone signs,
        and (optionally) conjunct ligatures for one script. Only builds what the
        reference font's cmap carries, so a Tamil-only font contributes nothing for
        Sinhala and vice versa."""
        if not any(ord(c) in self._cmap for c in cons):
            return
        for c in cons:
            if ord(c) not in self._cmap:
                continue
            for s in signs:
                self._add(c + s)
            # conjunct forms built on this base (rakaransaya/yansaya); bare and with
            # the common vowel signs, since the ligature often carries the vowel too
            for suf in conj_suffixes:
                self._add(c + suf)
                for s in ("\u0dcf", "\u0dd2", "\u0dd3", "\u0dd9", "\u0dda"):
                    self._add(c + suf + s)
        for full in conj_full:
            self._add(full)
        for v in indep:
            if ord(v) in self._cmap:
                self._add(v)
        # Standalone signs: some fonts store a matra as its own glyph (e.g. a
        # positional ි variant, or a lone virama) that no cons+sign akshara covers,
        # so a lone sign glyph would otherwise stay a hole. Render each by itself,
        # skipping the ones too dot-like to tell apart from punctuation (skip_solo).
        for s in signs:
            if len(s) != 1 or s in skip_solo or ord(s) not in self._cmap:
                continue
            bm = self._render_single(ord(s))
            if bm is not None:
                self.bitmaps.append((s, bm))


def _load_refs(paths, verbose=False):
    cands = []
    for p in paths:
        try:
            rc = _RefCandidates(p)
            if rc.bitmaps:
                cands.append(rc)
        except Exception as e:
            if verbose:
                print(f"  imgmatch: skipped reference {p}: {e!r}")
    return cands


def image_fill_map(pdf, fmap, ref_paths, objkey, used_cids, iter_fonts,
                   is_type0, verbose=False):
    """Fill unresolved glyphs in `fmap` by rendered-shape matching.

    Parameters are passed in from fix_pdf_unicode to avoid a circular import:
      objkey(fontobj)->key, used_cids: {basefont:set}, iter_fonts()->(base,obj),
      is_type0(obj)->bool.
    Returns the number of glyphs newly filled.
    """
    if not _available():
        if verbose:
            print("  imgmatch: freetype-py / uharfbuzz / numpy / Pillow not "
                  "installed; skipping image matching.")
        return 0
    import io
    import freetype
    cands = _load_refs(ref_paths, verbose=verbose)
    if not cands:
        return 0
    filled = 0
    for base, fobj in iter_fonts():
        if not is_type0(fobj):
            continue
        key = objkey(fobj)
        cur = fmap.get(key, {})
        # Only touch fonts we're already recovering as Indic (Tamil or Sinhala) --
        # never risk mapping a Latin/Times glyph onto an akshara. Candidates exist
        # for both scripts, and the margin check keeps a glyph of one script from
        # matching the other.
        if not any("\u0b80" <= ch <= "\u0bff" or "\u0d80" <= ch <= "\u0dff"
                   for v in cur.values() for ch in v):
            continue
        used = used_cids.get(base, set())
        if not used:
            continue
        try:
            df = fobj["/DescendantFonts"][0]["/FontDescriptor"]
            data = bytes((df.get("/FontFile2") or df.get("/FontFile3")).read_bytes())
            ft = freetype.Face(io.BytesIO(data))
            ft.set_pixel_sizes(0, 72)
        except Exception:
            continue
        # Check every used glyph; rendered-shape matching is discriminative enough
        # (IoU ~1 for the true akshara, <0.5 for others, confirmed by the margin)
        # to resolve holes the exact-outline path left blank -- whole-akshara
        # ligatures and lone matras a byte-identical reference can't reach.
        # Adaptive confidence (see _RESCUE_* above): relax only when build_map
        # barely recovered this font, so well-recovered fonts keep the strict margin
        # that protects their few hole-fills from look-alike errors.
        resolved = sum(1 for c in used
                       if cur.get(c, "").strip()
                       and not any("\ue000" <= ch <= "\uf8ff" for ch in cur.get(c, "")))
        rescue = resolved < _RESCUE_COVERAGE * len(used)
        margin_req = 0.0 if rescue else _MARGIN
        accept_req = _RESCUE_ACCEPT if rescue else _ACCEPT
        got = ext = 0
        for cid in used:
            bm = _emb_bitmap(ft, cid)
            if bm is None:
                continue
            # Best IoU per DISTINCT resolved text. The margin must separate the
            # winner from a DIFFERENT letter, not from a duplicate rendering of the
            # same letter (the bundled refs include several fonts, and the same
            # akshara in two of them would otherwise collapse the margin to ~0 and
            # wrongly reject a confident match).
            by_text = {}
            for rc in cands:
                for text, rbm in rc.bitmaps:
                    v = _iou(bm, rbm)
                    if v > by_text.get(text, 0.0):
                        by_text[text] = v
            if not by_text:
                continue
            ranked = sorted(by_text.items(), key=lambda kv: kv[1], reverse=True)
            best_t, best_v = ranked[0]
            second_v = ranked[1][1] if len(ranked) > 1 else 0.0
            if (best_v - second_v) < margin_req:
                continue
            existing = cur.get(cid, "")
            # A Private-Use char is the font's own unmapped glyph leaking through
            # (e.g. a bold masthead ligature with no ToUnicode) -- an unrecovered
            # glyph, so treat it like a hole and fill at the normal threshold.
            is_pua = any("\ue000" <= c <= "\uf8ff" for c in existing)
            is_hole = is_pua or not existing.strip()
            # Image matching FILLS unresolved glyphs -- holes build_map left blank and
            # PUA leaks (a bold masthead ligature with no ToUnicode). This is where
            # rendered-shape matching adds information no byte-identical reference can
            # (whole aksharas, lone matras).
            if is_hole and best_v >= accept_req:
                fmap.setdefault(key, {})[cid] = best_t
                got += 1
            # It also COMPLETES a base consonant to its full akshara when the embedded
            # glyph is a ligature build_map resolved to just its base (the மூ ligature
            # read as ம, dropping the ூ). This is the only override allowed, and it is
            # safe because best_t must EXTEND existing (same leading text + more): it
            # only appends signs to an already-correct base, so it can never swap one
            # letter for another (the au right-part எ -> ள, a confusable Sinhala sign)
            # or disturb a confirmed single glyph or a curated hand-fix.
            elif (not is_hole and best_v >= _OVERRIDE and len(best_t) > len(existing)
                  and best_t.startswith(existing)):
                fmap.setdefault(key, {})[cid] = best_t
                ext += 1
        if (got or ext) and verbose:
            print(f"  imgmatch: {_fontname(base)} +{got} filled, {ext} completed "
                  f"by rendered-shape match")
        filled += got + ext
    return filled


def _fontname(base):
    b = str(base)
    return b.split("+")[-1] if "+" in b else b.lstrip("/")