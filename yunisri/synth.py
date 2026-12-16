# -*- coding: utf-8 -*-
"""
synth.py -- synthetic residual-error generator for the ML corrector.

The deterministic table turns the broken PDF bytes into mostly-correct logical
Unicode; what remains is a small, characteristic residue (see confusions.py).
This module manufactures that residue on demand: given CLEAN Sinhala/Tamil text
it returns text carrying the table's residual error profile, so that

    (noisy, clean)

pairs can be produced in unlimited quantity from monolingual corpora -- no
hand-labelling. The noise distribution is matched to the table's real failures
(dependent-vowel length flips and U+FFFD dropouts), not generic noise, which is
what makes a model trained or evaluated on it transfer to the real output.

Use it two ways:
  * evaluation  -- corrupt held-out clean text, run the corrector, measure how
                   much of the known-correct original it restores.
  * training    -- emit pairs to fine-tune a seq2seq denoiser or to tune the
                   reranker's priors.
"""

import random
from . import confusions as _conf


def corrupt(text, script, *, length_rate=0.30, drop_rate=0.02, rng=None):
    """Clean logical Unicode -> text with the table's residual error profile.

    length_rate  probability each length-confusable vowel sign is flipped to its
                 other length (the table's dominant residual error).
    drop_rate    probability each in-script base character is replaced by U+FFFD
                 (an unmapped-byte dropout, as seen in proper nouns).
    """
    rng = rng or random
    cand = _conf.length_candidates(script)
    out = []
    for ch in text:
        if ch in cand and rng.random() < length_rate:
            short, long = cand[ch]
            out.append(long if ch == short else short)   # flip length
        elif _conf.in_script(ch, script) and ch not in cand and rng.random() < drop_rate:
            out.append(_conf.REPLACEMENT)                 # dropout
        else:
            out.append(ch)
    return "".join(out)


def make_pairs(corpus, script, *, n=None, rng=None, **rates):
    """Yield (noisy, clean) pairs from an iterable of clean strings.

    `corpus` may be a list of lines or any iterable of clean strings; `n` caps
    the count. Extra keyword args pass through to corrupt() as rates.
    """
    rng = rng or random.Random(0)
    made = 0
    for clean in corpus:
        clean = clean.strip()
        if not clean:
            continue
        noisy = corrupt(clean, script, rng=rng, **rates)
        if noisy != clean:          # keep only pairs that actually differ
            yield noisy, clean
            made += 1
            if n and made >= n:
                return


def error_rate(noisy, clean):
    """Character-level disagreement between two equal-length-ish strings, for
    quick sanity reporting (not an alignment-aware metric)."""
    if not clean:
        return 0.0
    diffs = sum(1 for a, b in zip(noisy, clean) if a != b) + abs(len(noisy) - len(clean))
    return diffs / len(clean)
