# -*- coding: utf-8 -*-
"""
tamil.py  --  recover Unicode from the *Tamil* 2006 GDI/MSTT subset fonts.

Same font technology as gdi.py (Windows-GDI Type1 MSTT subsets, custom high-byte
encoding, no ToUnicode) but a different script, so a different byte->Unicode
table and a Tamil-specific reorder. Tamil legacy layout stores the pre-base
vowel signs (ெ ே ை) to the LEFT of their consonant, so they must be moved back
after the consonant, and the pulli (்) marks are explicit.

STATUS: wired into fix_pdf behind the same replacement-ratio validity gate as
the Sinhala path, so a Tamil face is only rewritten where it decodes as clean
Tamil and is otherwise left as cipher (never mangled). Coverage: masthead,
speaker/name attributions and body prose read well (~90% of the body face);
remaining gaps are a handful of consonant+u ligatures and the o/au pre-base
compositions, which fill in iteratively from more ground truth.
"""

SCRIPT = "tamil"            # which confusion profile / corrector this table uses

# pre-base vowel signs (visual: written before the consonant, move after it)
_PRE = {
    "\u0bc6",   # ெ  e
    "\u0bc7",   # ே  ee
    "\u0bc8",   # ை  ai
}

# byte -> Tamil piece(s), in visual order. Confirmed from the masthead headers
# "(ஹன்சாட்)", "அதிகார அறிக்கை", "தொகுதி 163 - இல. 12".
TAB = {
    163: "\u0b85",              # அ
    200: "\u0bbf",              # ி  (i-sign)
    165: "\u0b87",              # இ
    177: "\u0b9a",              # ச
    175: "\u0b95",              # க
    180: "\u0b9f",              # ட
    188: "\u0bb0",              # ர
    189: "\u0bb1",              # ற
    182: "\u0ba4",              # த
    196: "\u0bb9",              # ஹ
    198: "\u0bcd",              # ்  pulli
    199: "\u0bbe",              # ா  aa
    206: "\u0bc8",              # ை  ai  (pre-base)
    129: "\u0ba9\u0bcd",        # ன்  (ன + pulli)
    185: "\u0baa",              # ப
    183: "\u0ba8",              # ந
    187: "\u0baf",              # ய
    193: "\u0bb5",              # வ
    191: "\u0bb3",              # ள
    186: "\u0bae",              # ம
    190: "\u0bb2",              # ல
    184: "\u0ba9",              # ன
    181: "\u0ba3",              # ண
    176: "\u0bc1",              # ு  (u-sign)
    221: "\u0bb0",              # ர  (variant)
    208: "\u0b95\u0bc1",        # கு
    222: "\u0bb1\u0bc1",        # று  (e.g. மற்றும்)
    224: "\u0bb3\u0bc1",        # ளு  (e.g. பாராளுமன்)
}

def decode_bytes(bs):
    return "".join(TAB.get(b, chr(b) if b < 128 else "\ufffd") for b in bs)

_TA_CONS = "\u0b95-\u0bb9"
def reorder(t):
    import re
    # move a pre-base sign to after its (single) following consonant
    for pre in _PRE:
        t = re.sub(pre + "([" + _TA_CONS + "])", r"\1" + pre, t)
    return t

def transliterate(bs):
    return reorder(decode_bytes(bs))

def coverage(bs):
    high = [b for b in bs if b >= 128]
    if not high:
        return 1.0
    return sum(1 for b in high if b in TAB) / len(high)