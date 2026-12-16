# -*- coding: utf-8 -*-
"""
confusions.py -- the residual error classes of the GDI/MSTT table recovery.

Single source of truth shared by the synthetic-noise generator (synth.py) and
the uncertainty mask (uncertainty.py). These are NOT the byte-corruption of the
source PDF (that is deterministic and handled by the table); they are the
*residual* mistakes the finished table still makes, which the ML corrector is
meant to resolve:

  * length  -- the table under-resolves dependent-vowel LENGTH (it emits the
               short sign where the long one was meant, and vice versa). Each
               entry is (short, long); both are the candidate set at such a
               position.
  * open    -- U+FFFD, a byte with no table entry. Open class: the true letter
               is unknown, so the corrector may only propose, never assert.

Everything else the table gets right and the corrector must leave untouched.
"""

REPLACEMENT = "�"

# (short, long) dependent-vowel pairs the table confuses.
SINHALA_LENGTH = [
    ("ෙ", "ේ"),   # ෙ  e   <-> ේ  ee
    ("ො", "ෝ"),   # ො  o   <-> ෝ  oo
    ("ි", "ී"),   # ි  i   <-> ී  ii
    ("ු", "ූ"),   # ු  u   <-> ූ  uu
]

TAMIL_LENGTH = [
    ("ெ", "ே"),   # ெ  e   <-> ே  ee
    ("ொ", "ோ"),   # ொ  o   <-> ோ  oo
    ("ு", "ூ"),   # ு  u   <-> ூ  uu
]

# Unicode block ranges, for "is this char in-script" tests.
SINHALA_RANGE = ("඀", "෿")
TAMIL_RANGE   = ("஀", "௿")

_PROFILES = {
    "sinhala": {"length": SINHALA_LENGTH, "range": SINHALA_RANGE},
    "tamil":   {"length": TAMIL_LENGTH,   "range": TAMIL_RANGE},
}


def profile(script):
    """Return the confusion profile for 'sinhala' or 'tamil'."""
    try:
        return _PROFILES[script]
    except KeyError:
        raise ValueError("script must be 'sinhala' or 'tamil', got %r" % script)


def length_candidates(script):
    """char -> the full candidate set (both lengths) for every length-confusable
    sign in this script. Used by both the mask and the generator."""
    out = {}
    for short, long in profile(script)["length"]:
        both = (short, long)
        out[short] = both
        out[long] = both
    return out


def in_script(ch, script):
    lo, hi = profile(script)["range"]
    return lo <= ch <= hi
