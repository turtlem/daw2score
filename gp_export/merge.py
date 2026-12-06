"""Main guitar: the guitar tracks of a score merged into one, bar by bar, for the player.

In each bar the playing guitar tracks are compared: a track that doubles another one (same notes, e.g. a
7-string part and its 6-string adaptation) gives way to the version with the most strings; then the
most soloistic part wins (single notes, high register and frets, bends/vibrato/slides/legato, density),
with a bonus for staying on the previous bar's track. Notes are moved onto the merged tuning (the guitar
track with the most strings) by pitch.
"""
GUITAR_PROGRAMS = range(24, 32)  # GM nylon .. harmonics
GUITAR_WORDS = ("guit", "gtr", "guitare", "guitarra", "lead", "rhythm", "solo")
NOT_GUITAR = ("bass", "basse", "piano", "key", "organ", "synth", "string", "choir", "vocal", "voice", "drum")
STAY = 0.6      # lead-score bonus for the track chosen in the previous bar
SAME = 0.8      # share of the smaller part found in the other: the same part (an adaptation)


def guitar_tracks(sc):
    out = []
    for i, t in enumerate(sc.tracks):
        if t["percussion"] or t.get("virtual") or not t["tuning"]:
            continue
        name = (t["name"] or "").lower()
        prog = t.get("program", -1)
        if any(w in name for w in NOT_GUITAR):
            continue
        if prog in GUITAR_PROGRAMS or (prog < 0 and any(w in name for w in GUITAR_WORDS)):
            if max(t["tuning"]) > 50:  # not a bass with a guitar program
                out.append(i)
    return out


def pitch(t, n):
    tun = t["tuning"]
    return tun[len(tun) - n["s"]] + n["f"] + (t.get("capo") or 0)


def part(t, b):
    """(onset set {(pos, pitch class)}, lead score) of track t in bar b, or None when it does not play."""
    beats = [bt for v in (t["bars"][b] if b < len(t["bars"]) else []) for bt in v
             if bt["notes"] and not bt["rest"]]
    on = [bt for bt in beats if not all(n.get("tie") for n in bt["notes"])]
    notes = [(bt, n) for bt in on for n in bt["notes"] if not n.get("tie")]
    if not notes:
        return None
    keys = {(bt["pos"], pitch(t, n) % 12) for bt, n in notes}  # octave-blind: adaptations match
    mono = sum(len(bt["notes"]) == 1 for bt in on) / len(on)
    p = sum(pitch(t, n) for _, n in notes) / len(notes)
    fret = sum(n["f"] for _, n in notes) / len(notes)
    tech = sum(bool(n.get("b") or n.get("v") or bt.get("vib") or n.get("sl") or n.get("hp")) for bt, n in notes) / len(notes)
    dens = len(on) / max(1, sum(bt["len"] for bt in beats) / 960)
    return keys, mono + (p - 50) / 10 + fret / 8 + 2 * tech + 0.2 * min(dens, 4)


def restring(notes, src, dst):
    """Notes of track src (dicts with s/f) on the strings of track dst, by pitch, one note per string."""
    tun = dst["tuning"]
    used, out = set(), []
    for n in sorted(notes, key=lambda n: -pitch(src, n)):
        p = pitch(src, n)
        opts = [(abs(p - tun[len(tun) - s] - n["f"]) > 0, p - tun[len(tun) - s], s)
                for s in range(1, len(tun) + 1) if s not in used and p - tun[len(tun) - s] >= 0]
        if not opts:
            continue  # below the lowest string
        # same fret on a string tuned the same first, else the lowest fret
        _, f, s = min(opts, key=lambda o: (o[0], o[1]))
        used.add(s)
        m = dict(n)
        m["s"], m["f"] = s, f
        out.append(m)
    return out


def merge(sc, lang="fr"):
    """Append the merged main-guitar track to sc.tracks (flag virtual, per-bar source in "src") and return
    its index, or None when the score has fewer than two guitar tracks."""
    gs = guitar_tracks(sc)
    if len(gs) < 2:
        return None
    dst = sc.tracks[max(gs, key=lambda i: (len(sc.tracks[i]["tuning"]), -i))]
    bars, src, prev = [], [], None
    for b in range(len(sc.bars)):
        parts = {i: part(sc.tracks[i], b) for i in gs}
        parts = {i: p for i, p in parts.items() if p}
        for i in list(parts):  # doubled parts: keep the version with the most strings
            for j in list(parts):
                if i != j and i in parts and j in parts:
                    a, c = parts[i][0], parts[j][0]
                    if len(a & c) / max(1, min(len(a), len(c))) >= SAME:  # one contained in the other
                        ni, nj = len(sc.tracks[i]["tuning"]), len(sc.tracks[j]["tuning"])
                        del parts[j if (ni, -i) > (nj, -j) else i]
        if not parts:
            bars.append([])
            src.append(None)
            continue
        k = max(parts, key=lambda i: parts[i][1] + (STAY if i == prev else 0))
        t = sc.tracks[k]
        voices = []
        for v in t["bars"][b]:
            voices.append([dict(bt, notes=restring(bt["notes"], t, dst) if t is not dst else bt["notes"])
                           for bt in v])
        bars.append(voices)
        src.append(k)
        prev = k
    sc.tracks.append({"name": "Guitare principale" if lang == "fr" else "Main guitar", "percussion": False,
                      "program": dst.get("program", 29), "tuning": list(dst["tuning"]), "capo": 0,
                      "bars": bars, "src": src, "virtual": True})
    return len(sc.tracks) - 1
