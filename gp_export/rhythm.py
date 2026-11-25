"""Rhythmic consistency of transcribed (audio) parts before they are put on the 16th-note grid.

Audio onsets are imprecise (human playing + basic-pitch / onset detection): on a recorded song a quarter to a
third of the transcribed onsets lie more than a quarter of a 16th away from the grid, so plain
rounding sends them to one side or the other at random, and the same riff comes out written
differently from one bar to the next. Conservative rules, each moving an onset by at most one slot
and never adding or removing a note:

1. anchor(): an ambiguous onset (far from both neighbouring slots) goes to the side where the drums
   hit, since the band plays together and drum onsets are the most precise ones;
2. repeat(): each bar is compared with the bars of the same track that look like it (same length,
   onsets matching within one slot for >= SIMILAR of them, wherever they are in the song). An onset
   that almost none of those bars have (support < RARE) moves to a neighbouring slot that most of
   them have (support >= COMMON), unless the note was clearly on the other side of its slot;
3. legato(): a short gap between a note's end and the next onset is filled, so that one rhythm is
   not written with a different rest pattern in every bar because note ends jitter.

Positions are continuous slot numbers (16th = 1), so this serves notes and strums alike.
"""
import bisect, collections

AMBIGUOUS = 0.25   # |position - nearest slot| above this (in slots) = could belong to either side
SIMILAR = 0.8      # share of onsets of two bars matching within one slot to count as the same pattern
MIN_SIMILAR = 2    # similar bars needed to vote
RARE = 0.34
COMMON = 0.6
CLEAR = 0.15       # a note this far beyond its slot, away from the candidate slot, is not moved
GAP = 2            # legato: gaps up to this many slots (and not longer than the note) are filled


def anchor(xs, anchors):
    """-> (slots, moved): rounded positions, ambiguous ones sent to the side with a drum hit."""
    anchors = set(anchors)
    slots, moved = [], 0
    for x in xs:
        r = round(x)
        if anchors and abs(x - r) > AMBIGUOUS:
            lo = int(x // 1)
            hi = lo + 1
            if (lo in anchors) != (hi in anchors):
                c = lo if lo in anchors else hi
                moved += c != r
                r = c
        slots.append(r)
    return slots, moved


def repeat(xs, slots, bars, groups=None):
    """Repetition rule on `slots` (modified in place; xs = the continuous positions, or the slots
    themselves when there are none). groups: one key per position (e.g. drum piece), each its own
    pattern. -> number of onsets moved."""
    groups = groups or [0] * len(slots)
    moved = 0
    for g in set(groups):
        moved += _repeat(xs, slots, [k for k in range(len(slots)) if groups[k] == g], bars)
    return moved


def align(xs, bars, anchors=(), groups=None):
    """anchor() then repeat(). -> (slots, {"anchored": n, "repeated": n})."""
    slots, a = anchor(xs, anchors)
    r = repeat(xs, slots, bars, groups)
    return slots, {"anchored": a, "repeated": r}


def similarity(a, b):
    """Share of the onsets of two bars that have a match within one slot in the other bar."""
    if not a or not b:
        return 0.0
    m = sum(1 for s in a if s in b or s - 1 in b or s + 1 in b) + \
        sum(1 for s in b if s in a or s - 1 in a or s + 1 in a)
    return m / (len(a) + len(b))


def bar_index(bars):
    starts = [b[0] for b in bars]

    def f(s):
        k = bisect.bisect_right(starts, s) - 1
        return k if 0 <= k < len(bars) and s < bars[k][1] else None
    return f


def _repeat(xs, slots, idx, bars):
    bar_of = bar_index(bars)
    members = collections.defaultdict(list)  # bar -> [k]
    for k in idx:
        b = bar_of(slots[k])
        if b is not None:
            members[b].append(k)
    pattern = {b: frozenset(slots[k] - bars[b][0] for k in ks) for b, ks in members.items()}
    moves = []
    for b, ks in members.items():  # votes use the patterns as they were, so the order does not matter
        mine = pattern[b]
        if len(mine) < 2:
            continue
        length = bars[b][1] - bars[b][0]
        similar = [p for o, p in pattern.items() if o != b and bars[o][1] - bars[o][0] == length
                   and len(p) >= 2 and similarity(mine, p) >= SIMILAR]
        if len(similar) < MIN_SIMILAR:
            continue
        support = collections.Counter(s for p in similar for s in p)
        n = len(similar)
        taken = set(mine)
        for k in ks:
            s = slots[k] - bars[b][0]
            if support[s] / n >= RARE:
                continue
            for d in sorted((-1, 1), key=lambda d: -support[s + d]):
                t = s + d
                if 0 <= t < length and t not in taken and support[t] / n >= COMMON \
                        and (xs[k] - slots[k]) * d > -CLEAR:
                    if not any(slots[j] - bars[b][0] == s for j in ks if j != k):
                        taken.discard(s)
                    taken.add(t)
                    moves.append((k, d))
                    break
    for k, d in moves:
        slots[k] += d
    return len(moves)


def conform(slots, bars, keep=0.5):
    """Strumming patterns: each bar's onset set becomes the majority pattern of the bars like it
    (itself included; onsets present in >= `keep` of them), so a rhythm guitar part keeps one
    strumming per riff. Unlike repeat() this adds and removes onsets: only for strums, where an
    onset carries no pitch of its own. -> (new sorted slots, onsets added, onsets removed)."""
    bar_of = bar_index(bars)
    pattern = collections.defaultdict(set)
    for s in set(slots):
        b = bar_of(s)
        if b is not None:
            pattern[b].add(s - bars[b][0])
    out, added, removed = set(s for s in slots if bar_of(s) is None), 0, 0
    for b, mine in pattern.items():
        length = bars[b][1] - bars[b][0]
        similar = [p for o, p in pattern.items() if o != b and bars[o][1] - bars[o][0] == length
                   and len(p) >= 2 and similarity(mine, p) >= SIMILAR]
        if len(mine) < 2 or len(similar) < MIN_SIMILAR:
            new = mine
        else:
            group = similar + [mine]
            support = collections.Counter(s for p in group for s in p)
            new = {s for s, c in support.items() if c / len(group) >= keep} or mine
        added += len(new - mine)
        removed += len(mine - new)
        out |= {bars[b][0] + s for s in new}
    return sorted(out), added, removed


def legato(starts, ends):
    """starts/ends in slots (lists, ends modified in place): fill gaps of up to GAP slots before the
    next onset when the gap is not longer than the note. -> number of notes lengthened."""
    nxt_of = sorted(set(starts))
    n = 0
    for k, s in enumerate(starts):
        j = bisect.bisect_right(nxt_of, s)
        if j >= len(nxt_of):
            continue
        nxt = nxt_of[j]
        gap = nxt - ends[k]
        if 0 < gap <= GAP and gap <= ends[k] - s:
            ends[k] = nxt
            n += 1
    return n


def consistency(slots_by_bar):
    """Mean, over bars with >= 2 onsets, of the best exact Jaccard similarity with another bar:
    1 = every bar's rhythm repeats exactly somewhere in the song. For before/after reports."""
    pats = [frozenset(p) for p in slots_by_bar if len(p) >= 2]
    if len(pats) < 2:
        return None
    best = []
    for i, p in enumerate(pats):
        best.append(max(len(p & q) / len(p | q) for j, q in enumerate(pats) if j != i))
    return sum(best) / len(best)
