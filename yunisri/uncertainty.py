# -*- coding: utf-8 -*-
"""
uncertainty.py -- flag the positions a table decode is NOT sure about.

The corrector must never touch the ~98-99% the table gets right; it may only act
where the table itself is uncertain. This module produces that mask from the
FINISHED logical Unicode text -- it does not thread byte-provenance through the
reorder (which would mean changing the verified table code). Instead it marks:

  * length sites -- a dependent-vowel sign the table is known to under-resolve
                    for length (confusions.py); the candidate set is both
                    lengths, the current reading included, so a correct table
                    output simply wins the rerank and is kept.
  * open sites   -- a U+FFFD (unmapped byte): the true letter is unknown.

Each Site carries the absolute character index, its kind, the current reading
and the candidate set. The reranker consumes these; everything unmarked is
frozen.
"""

from dataclasses import dataclass
from . import confusions as _conf

REPLACEMENT = _conf.REPLACEMENT


@dataclass
class Site:
    index: int          # absolute position in the text
    kind: str           # 'length' | 'open'
    current: str        # the character currently there
    candidates: tuple   # allowed readings (current included for 'length')


def mask(text, script):
    """Return the list of uncertain Sites in `text` for the given script."""
    cand = _conf.length_candidates(script)
    sites = []
    for i, ch in enumerate(text):
        if ch == REPLACEMENT:
            sites.append(Site(i, "open", ch, ()))
        elif ch in cand:
            sites.append(Site(i, "length", ch, cand[ch]))
    return sites


def word_bounds(text, index):
    """[start, end) of the whitespace-delimited token containing `index`.

    The reranker scores whole candidate words in sentence context, so it needs
    the token span around each site rather than the lone character.
    """
    n = len(text)
    start = index
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    end = index
    while end < n and not text[end].isspace():
        end += 1
    return start, end


def uncertainty_fraction(text, script):
    """Share of characters that fall in a confusion class -- a quick gauge of
    how much work the corrector faces on a given decode."""
    if not text:
        return 0.0
    return len(mask(text, script)) / len(text)
