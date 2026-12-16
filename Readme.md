[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![PyPI version](https://img.shields.io/pypi/v/yunisri?color=%236ecfbd&label=pypi%20package&style=flat-square)](https://pypi.org/project/yunisri/)
[![Downloads](https://pepy.tech/badge/yunisri)](https://pepy.tech/project/yunisri)

# YuniSri

Make broken-encoding Sri-Lankan (Sinhala / Tamil) PDFs (e.g. Hansard) **copy-paste-able
without changing how the pages look**.

Many Sri-Lankan government PDFs embed subsetted legacy fonts whose text layer is
unusable: the glyphs draw correctly but the text you copy is garbage, or it comes
out in *visual* order (vowel signs before their consonant) so it can't be
searched. `yunisri` recovers the real, logically-ordered Unicode and rewrites the
PDF's text layer. The glyph-drawing operators and font programs are never
touched, so **the rendered pages stay byte-for-byte identical**.

It auto-detects and handles three different broken-font technologies in a single
pass:

| Mode | Fonts | How it's recovered |
|---|---|---|
| **1 — Type0 / Identity-H** | subsetted Unicode fonts (Iskoola Pota, Arial Unicode MS, Dinamina, Latha …) with a corrupt or visual-order `/ToUnicode` | from the **embedded font itself** — glyph names, `cmap`, `GSUB` decomposition, composite-glyph components, and structural inference of stripped marks; reference fonts (bundled) fill any remaining glyphs by exact outline |
| **2 — legacy FM / DL** | FMAbhaya / FMSamantha / DL-* storing Sinhala as ASCII Latin bytes | transliteration table + reorder |
| **3 — 2006 GDI / MSTT** | old Windows-GDI `MSTT31c…` Type1 subsets with custom high-byte encoding and no `/ToUnicode` | hand-built byte→Unicode tables + reorder, with a per-run coverage guard |

## Install

```bash
pip install yunisri
```

## Usage (Python)

```python
import yunisri

# The one call you need — reference fonts are bundled, no fonts arg required.
yunisri.fix_pdf("hansard.pdf")                 # writes output.pdf
yunisri.fix_pdf("hansard.pdf", "clean.pdf")    # custom output name
```

`fix_pdf(input_pdf, output_pdf="output.pdf")` returns the output path. The
bundled `fixes.json` (per-glyph overrides) and `wordfixes.json` (whole-word
overrides) are applied automatically.

Optional keyword arguments:

| arg | default | meaning |
|---|---|---|
| `fonts_dir` | bundled | override / add reference fonts (dir, list, or file). Pass e.g. `C:\Windows\Fonts` to resolve glyphs the embedded subset can't name by exact outline |
| `fixes` | `"bundled"` | per-glyph overrides: dict, JSON path, `"bundled"`, or `None` |
| `wordfixes` | `"bundled"` | whole-word overrides: dict, JSON path, `"bundled"`, or `None` |
| `legacy_fixes` | `"bundled"` | overrides for the legacy FM/DL path (mode 2) |
| `sinhala_heuristics` | `True` | generic Sinhala split-vowel repair |
| `actualtext` | `True` | inject ActualText (reordering); `False` = rewrite ToUnicode only |
| `min_coverage` | `0.70` | a Type0 font is only rewritten if at least this fraction of its used glyphs was recovered; below it the font is left untouched rather than committed half-recovered (see *Coverage guard* below) |
| `correct` | `False` | optional ML correction layer (see *ML correction* below) |
| `verbose` | `False` | print per-font match statistics and which fonts were skipped |

## Reading the recovered text — use an ActualText-aware extractor

The reordering fix lives in the PDF's
`/ActualText` layer. `/ToUnicode` is a *per-glyph* map and physically cannot
encode vowel reordering (moving a pre-base vowel after its consonant is a
*multi-glyph* operation), so a tool that reads only `/ToUnicode` will still show
visual-order, broken text even though the file is fixed.

Extract with a tool that honours `/ActualText`:

```bash
pdftotext output.pdf output.txt      # poppler — correct, logical order
```

| Honours `/ActualText` (correct) | Ignores `/ActualText` (shows visual order) |
|---|---|
| `pdftotext` / poppler | `pypdf` |
| Adobe Acrobat copy-paste | PyMuPDF (`fitz`) |
| Chrome / most GUI viewer copy-paste | `pdfminer.six`, `pdfplumber` (by default) |

If you extract with pypdf/PyMuPDF and see `ෙදපාර්තෙම්න්තුෙව්` instead of
`දෙපාර්තමේන්තුවේ`, the fix is working, your extractor just isn't reading the
ActualText layer. Switch to `pdftotext`.

## Usage (CLI)

```bash
yunisri fix hansard.pdf                 # -> output.pdf (bundled fonts)
yunisri fix hansard.pdf --out clean.pdf

# advanced / power-user commands
yunisri analyze  hansard.pdf
yunisri buildmap hansard.pdf --fonts /path/to/original/fonts --out map.json
yunisri apply    hansard.pdf --map map.json --out fixed.pdf
yunisri selftest hansard.pdf
yunisri report   hansard.pdf --map map.json      # needs the diagnostics extra
yunisri diagnose hansard.pdf --page 5            # needs the diagnostics extra
```

The `report` and `diagnose` commands render glyph images and need extra deps:

```bash
pip install "yunisri[diagnostics]"
```

## How it works

1. **buildmap** (mode 1) — for every embedded Type0 subset, each glyph's Unicode
   is recovered from the font itself: `uniXXXX` glyph names, the surviving
   `cmap`, reverse-`GSUB` decomposition of conjuncts, **decomposition of
   composite glyphs into their components** (e.g. a precomposed Tamil `ச்` =
   `ச` + `்`), and structural inference of dependent signs the subsetter
   stripped. Reference fonts (bundled) resolve any remaining glyphs by exact
   outline. Empty glyphs that advance the pen become spaces. Reference fonts are
   **optional** — most files self-recover.
2. **apply** — rewrites each font's `/ToUnicode` CMap and wraps every text-show
   in `/Span <</ActualText(...)>> BDC … EMC`, carrying logically-ordered Unicode
   (pre-base vowel signs moved after their consonant, split/two-part vowels
   recomposed). Non-Indic fonts (Times, Calibri, Symbol …) are left untouched so
   English and numbers keep copying correctly.
3. **legacy / GDI passes** (modes 2 & 3) then recover any FM/DL or MSTT simple
   fonts in the same file.

### Coverage guard

A Type0 font is only rewritten when enough of its used glyphs were actually
recovered (`min_coverage`, default `0.70`). A font that comes out only partially
recovered — typically because no reference font is available for its script or
weight — is **left untouched** instead of being committed with recovered letters
interleaved with leftover garbage. Run with `verbose=True` to see which fonts
were skipped, and pass a matching reference via `fonts_dir=` to recover them.

### ML correction (optional)

`correct=True` adds a conservative, constrained language-model pass over the
mode-1 recovery to resolve residual ambiguities (e.g. Sinhala vowel length). It
reranks a **closed** candidate set per uncertain position, so it only ever
re-picks among valid readings and never free-generates into the text. It needs
the encoder models available (GPU recommended) and is slower; the default
`correct=False` path is deterministic and model-free.

```python
yunisri.fix_pdf("hansard.pdf", correct=True)                     # SinBERT + MuRIL
yunisri.fix_pdf("hansard.pdf", correct={"sinhala": my_scorer})   # bring your own
```

## Status & limitations

- **Sinhala** (Iskoola Pota / Dinamina, Type0): recovered well, including
  vowel reordering and split-vowel repair.
- **Tamil** (Arial Unicode MS / Latha, Type0): recovered well in body text,
  including dependent signs via composite-glyph decomposition. **Bold display
  faces** can recover imperfectly when no matching-weight reference font exists
  (Arial Unicode MS ships no bold file) — such a font is either left untouched by
  the coverage guard or recovered partially; raise `min_coverage` to prefer
  leaving it untouched.
- **Legacy FM/DL** (mode 2) and **2006 GDI/MSTT** (mode 3): recovered via
  transliteration tables that grow per confirmed document; new font variants may
  need table extensions.
- Verify recovery by **codepoint**, not by how a terminal renders it — Sinhala
  and Tamil pre-base vowels always *display* to the left of their consonant even
  when stored in correct logical order.