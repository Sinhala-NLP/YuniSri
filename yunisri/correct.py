# -*- coding: utf-8 -*-
"""
correct.py -- constrained PLL reranker: the runtime ML correction layer.

Design, kept deliberately conservative because the target is an official record
(Hansard):

  1. The table decode runs first and is authoritative for everything it is sure
     about. correct() only ever acts at the uncertain Sites (uncertainty.py).
  2. At each site the candidate set is CLOSED (both vowel lengths; the current
     reading included). The scorer ranks candidate readings in context and the
     best wins -- so a correct table output is simply re-selected and kept. The
     model cannot emit anything outside the candidate set, so it cannot
     hallucinate a third reading into the record.
  3. Every change is recorded with its candidates and scores, so the correction
     layer is auditable rather than a black box, and it can run in "suggest"
     mode (collect decisions without applying them).

The scorer is pluggable behind ScorerBase. On the cluster you plug in
HFMaskedLMScorer("<SinBERT>") for Sinhala and HFMaskedLMScorer("google/muril-base-cased")
for Tamil; the dependency-free NgramScorer is for local plumbing tests and as a
cheap fallback. Higher score == more fluent, for every scorer.
"""

import math
from dataclasses import dataclass, field
from itertools import product
from . import uncertainty as _unc

# Default encoders for correct=True in fix_pdf. MuRIL covers Tamil; set the
# Sinhala id to your preferred SinBERT checkpoint (verify the exact HF id for
# your environment, or pass your own scorer via correct={"sinhala": ...}).
DEFAULT_SINHALA_MODEL = "NLPC-UOM/SinBERT-large"
DEFAULT_TAMIL_MODEL = "google/muril-base-cased"

# PLL margin used by the fix_pdf correction pass: a candidate only replaces the
# table's reading if it beats it by more than this (log-units). 0.0 = strict
# argmax (ties keep the table). Raise it to be more conservative; tune on
# held-out recovered text.
RERANK_MARGIN = 0.0


# ---------------------------------------------------------------------------
# scorer interface
# ---------------------------------------------------------------------------
class ScorerBase:
    """A fluency scorer. score_batch returns a higher number for more fluent
    text. Implement score_batch; score is a convenience wrapper."""

    def score_batch(self, sentences):
        raise NotImplementedError

    def score(self, sentence):
        return self.score_batch([sentence])[0]


class NgramScorer(ScorerBase):
    """Character n-gram language model with add-k smoothing. No dependencies --
    for local tests and as a lightweight fallback when no neural LM is loaded.
    Call fit() on clean in-script text before scoring."""

    def __init__(self, order=4, k=0.1):
        self.order = order
        self.k = k
        self.counts = {}      # context(str) -> {char: count}
        self.ctx_tot = {}     # context(str) -> total
        self.vocab = set()
        self._bos = "\u0002"
        self._eos = "\u0003"

    def fit(self, corpus):
        o = self.order
        for line in corpus:
            s = self._bos * (o - 1) + line.strip() + self._eos
            if not line.strip():
                continue
            for ch in s:
                self.vocab.add(ch)
            for i in range(o - 1, len(s)):
                ctx = s[i - (o - 1):i]
                ch = s[i]
                d = self.counts.setdefault(ctx, {})
                d[ch] = d.get(ch, 0) + 1
                self.ctx_tot[ctx] = self.ctx_tot.get(ctx, 0) + 1
        self.vocab.add(self._eos)
        return self

    def _logp(self, ctx, ch):
        v = max(len(self.vocab), 1)
        c = self.counts.get(ctx, {}).get(ch, 0)
        tot = self.ctx_tot.get(ctx, 0)
        return math.log((c + self.k) / (tot + self.k * v))

    def score_batch(self, sentences):
        o = self.order
        out = []
        for line in sentences:
            s = self._bos * (o - 1) + line + self._eos
            lp = 0.0
            for i in range(o - 1, len(s)):
                lp += self._logp(s[i - (o - 1):i], s[i])
            out.append(lp)
        return out


class HFMaskedLMScorer(ScorerBase):
    """Pseudo-log-likelihood scorer over a HuggingFace masked LM (Salazar et al.
    2020). Plug in SinBERT for Sinhala and MuRIL for Tamil. Each sentence's PLL
    is the sum over tokens of log P(token | rest), one masked forward pass per
    token, batched per sentence. Heavy -- intended for the GPU cluster, not this
    sandbox; constructed lazily so importing this module never requires torch.
    """

    def __init__(self, model_name, device=None, batch_size=64):
        import torch
        from transformers import AutoTokenizer, AutoModelForMaskedLM
        self._torch = torch
        self.tok = AutoTokenizer.from_pretrained(model_name)
        self.model = AutoModelForMaskedLM.from_pretrained(model_name)
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.model.to(self.device).eval()
        self.batch_size = batch_size

    def score_batch(self, sentences):
        return [self._pll(s) for s in sentences]

    def _pll(self, sentence):
        torch = self._torch
        enc = self.tok(sentence, return_tensors="pt")
        ids = enc["input_ids"][0]
        n = ids.size(0)
        # positions to mask: the real tokens, excluding special tokens at ends
        special = set(self.tok.all_special_ids)
        positions = [i for i in range(n) if int(ids[i]) not in special]
        if not positions:
            return 0.0
        mask_id = self.tok.mask_token_id
        total = 0.0
        with torch.no_grad():
            for start in range(0, len(positions), self.batch_size):
                chunk = positions[start:start + self.batch_size]
                batch = ids.unsqueeze(0).repeat(len(chunk), 1).clone()
                for row, pos in enumerate(chunk):
                    batch[row, pos] = mask_id
                attn = enc["attention_mask"].repeat(len(chunk), 1)
                logits = self.model(input_ids=batch.to(self.device),
                                    attention_mask=attn.to(self.device)).logits
                logp = torch.log_softmax(logits, dim=-1)
                for row, pos in enumerate(chunk):
                    total += float(logp[row, pos, ids[pos]])
        return total


# ---------------------------------------------------------------------------
# the reranker
# ---------------------------------------------------------------------------
@dataclass
class Decision:
    span: tuple                 # (start, end) of the rewritten word in the text
    before: str                 # original word
    after: str                  # chosen word
    changed: bool
    scores: dict = field(default_factory=dict)   # candidate word -> score


@dataclass
class Result:
    text: str                   # corrected (or unchanged, in suggest mode) text
    decisions: list             # all Decisions, applied or merely proposed


def _word_sites(text, sites):
    """Group Sites by the word (token span) that contains them."""
    groups = {}
    for s in sites:
        span = _unc.word_bounds(text, s.index)
        groups.setdefault(span, []).append(s)
    return groups


def correct(line, script, scorer, *,
            apply=True, margin=0.0, max_candidates=16, handle_open=False,
            open_alphabet=None):
    """Correct one line/sentence with the constrained reranker.

    apply         False -> suggest mode: decisions are returned but text is left
                  unchanged.
    margin        a candidate only replaces the current reading if it beats it by
                  more than this many log-units (0.0 = strict argmax, ties keep
                  the table's reading).
    max_candidates  cap on candidate words scored per token (guards the cartesian
                  blow-up when a word has several sites).
    handle_open   if True, U+FFFD sites also get candidates from open_alphabet
                  (a string of in-script letters to try); default False leaves
                  dropouts as-is, the conservative record-safe choice.
    """
    sites = _unc.mask(line, script)
    if not sites:
        return Result(line, [])

    groups = _word_sites(line, sites)
    decisions = []
    # process words right-to-left so earlier indices stay valid as we splice
    edits = []
    for (ws, we), wsites in sorted(groups.items(), reverse=True):
        word = line[ws:we]
        # build per-site option lists (relative to word start)
        slots = []
        for s in wsites:
            rel = s.index - ws
            if s.kind == "length":
                slots.append((rel, list(s.candidates)))
            elif s.kind == "open" and handle_open and open_alphabet:
                slots.append((rel, list(open_alphabet)))
            # open sites with handle_open off contribute no options -> frozen
        if not slots:
            continue
        # cartesian product of candidate readings, capped
        combos = list(product(*[opts for _, opts in slots]))
        if len(combos) > max_candidates:
            combos = combos[:max_candidates]
        cand_words = []
        for combo in combos:
            chars = list(word)
            for (rel, _), ch in zip(slots, combo):
                chars[rel] = ch
            cand_words.append("".join(chars))
        # ensure the current word is among candidates and scored
        if word not in cand_words:
            cand_words.append(word)
        # score each candidate in full sentence context
        sentences = [line[:ws] + cw + line[we:] for cw in cand_words]
        scores = scorer.score_batch(sentences)
        smap = dict(zip(cand_words, scores))
        cur_score = smap[word]
        best_word = max(cand_words, key=lambda w: smap[w])
        changed = best_word != word and (smap[best_word] - cur_score) > margin
        chosen = best_word if changed else word
        decisions.append(Decision((ws, we), word, chosen, changed, smap))
        if changed:
            edits.append((ws, we, chosen))

    text = line
    if apply:
        for ws, we, chosen in edits:       # already right-to-left
            text = text[:ws] + chosen + text[we:]
    decisions.reverse()                    # back to left-to-right for reading
    return Result(text, decisions)


def correct_lines(lines, script, scorer, **kw):
    """Convenience: correct an iterable of lines, returning a list of Results."""
    return [correct(ln, script, scorer, **kw) for ln in lines]


def count_candidates(line, script, *, max_candidates=16,
                     handle_open=False, open_alphabet=None):
    """How many candidate sentences correct() would send to the scorer for this
    line -- the scorer's per-token forward passes dominate runtime, so summing
    this over a document gives an up-front size estimate without loading a model.
    Mirrors the slot/combo logic in correct(); counts the +1 current-word probe."""
    sites = _unc.mask(line, script)
    if not sites:
        return 0
    total = 0
    for (ws, we), wsites in _word_sites(line, sites).items():
        n = 1
        any_slot = False
        for s in wsites:
            if s.kind == "length":
                n *= max(1, len(list(s.candidates))); any_slot = True
            elif s.kind == "open" and handle_open and open_alphabet:
                n *= max(1, len(open_alphabet)); any_slot = True
        if not any_slot:
            continue
        # correct() scores the capped candidate combos; the current reading is
        # normally already one of them (the +1 probe fires only when the cap drops
        # it, which is rare), so the cap is the right estimate.
        total += min(n, max_candidates)
    return total


class ProgressScorer(ScorerBase):
    """Wraps a scorer to report running progress against a total estimate. Used by
    the correction pass so a long CPU run isn't silent (one masked-LM forward pass
    per token means a large document can take hours without a GPU)."""

    def __init__(self, inner, total, label="correction", step=0.05):
        self.inner = inner
        self.total = max(int(total), 1)
        self.label = label
        self.step = step
        self.done = 0
        self._next = step

    def score_batch(self, sentences):
        out = self.inner.score_batch(sentences)
        self.done += len(sentences)
        frac = self.done / self.total
        if frac >= self._next or self.done >= self.total:
            import sys
            pct = min(frac, 1.0) * 100
            print(f"  correction [{self.label}]: {min(self.done, self.total):,}/"
                  f"{self.total:,} sentences (~{pct:.0f}%)",
                  file=sys.stderr, flush=True)
            while self._next <= frac:
                self._next += self.step
        return out


def default_correctors(sinhala_model=None, tamil_model=None, device=None,
                       verbose=False):
    """Build the {script: scorer} map used by fix_pdf(correct=True).

    Loads SinBERT for Sinhala and MuRIL for Tamil (HFMaskedLMScorer). A script
    whose model id is empty is simply omitted, so its text is left to the table.
    Lazy/raises here only when actually constructing a scorer, so importing this
    module never needs torch.
    """
    sinhala_model = sinhala_model if sinhala_model is not None else DEFAULT_SINHALA_MODEL
    tamil_model = tamil_model if tamil_model is not None else DEFAULT_TAMIL_MODEL
    out = {}
    for script, name in (("sinhala", sinhala_model), ("tamil", tamil_model)):
        if not name:
            continue
        if verbose:
            print(f"loading {script} corrector: {name}")
        out[script] = HFMaskedLMScorer(name)
    return out


def resolve_correctors(correct, verbose=False):
    """Normalise the fix_pdf `correct` argument into a {script: scorer} map.

    correct=False/None -> {} (no correction)
    correct=True        -> default_correctors() (loads SinBERT + MuRIL)
    correct=dict        -> used as-is; values may be scorers or model-id strings
                           (strings are loaded as HFMaskedLMScorer).
    """
    if not correct:
        return {}
    if correct is True:
        return default_correctors(verbose=verbose)
    if isinstance(correct, dict):
        out = {}
        for script, val in correct.items():
            if val is None:
                continue
            out[script] = HFMaskedLMScorer(val) if isinstance(val, str) else val
        return out
    raise TypeError("correct must be a bool or a {script: scorer} dict, got %r"
                    % type(correct).__name__)