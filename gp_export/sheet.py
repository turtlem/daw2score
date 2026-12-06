"""One-page song sheet (PDF) from a score: any Guitar Pro file, so every song with a score has one,
including scores received from the band. Structure = the score's section markers in playing order
(repeats expanded), chords = the chord names written in the score (the track with the most), else
detected from its notes (harmony.label on per-beat pitch classes, bass tracks for the root), lyrics
given ("[Section]" lines place each part, see onepager). Drawn by onepager.write.

    sheet.write(score_path, out_pdf, title=None, lyrics=None, lang="en")
"""
import os, re, sys
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

QN = 960  # alphaTab ticks per quarter note
PICKUP = QN      # ticks: a lyric line starting up to one beat before a bar is placed in that bar's section
MIN_SECTION = 8  # bars: shorter proposed sections cut choruses into their 4-bar phrases (the reference song: 10 sections, as real)


def _pitch(t, n):
    tun = t["tuning"]
    return tun[len(tun) - n["s"]] + n["f"] + (t.get("capo") or 0)


def _kind(t):
    name = t.get("name") or ""
    if t.get("percussion"):
        return "drums"
    if 32 <= (t.get("program") or 0) <= 39 or re.search(r"bass|basse", name, re.I):
        return "bass"
    if 52 <= (t.get("program") or 0) <= 54 or re.search(r"voc|voix|chant|voice|sing", name, re.I):
        return "vocal"
    return "harmony"


def _beats(sc, t):
    """(absolute played tick, beat) of a track, in playing order."""
    for m in sc.timeline:
        for v in t["bars"][m["bar"]] if m["bar"] < len(t["bars"]) else ():
            for bt in v:
                yield m["start"] + bt["pos"], bt


def _chroma(sc, t, nb):
    """Per-beat pitch classes of a track (each note for the part of the beat it sounds), each beat scaled
    by the track's activity -> (12 x nb, activity nb)."""
    c = np.zeros((12, nb))
    for tick, bt in _beats(sc, t):
        if bt.get("rest") or not bt.get("notes") or not t["tuning"]:
            continue
        b0, b1 = tick / QN, (tick + max(bt["len"], QN // 4)) / QN
        for n in bt["notes"]:
            if n.get("x"):
                continue
            pc = _pitch(t, n) % 12
            for b in range(int(b0), min(nb, int(np.ceil(b1)))):
                c[pc, b] += min(b1, b + 1) - max(b0, b)
    act = c.sum(axis=0)
    act = (act / (np.percentile(act[act > 0], 90) + 1e-9)).clip(0, 1) if (act > 0).any() else act
    return c / (c.max(axis=0, keepdims=True) + 1e-9) * act[None], act


def propose(sc):
    """Sections for a score without markers (sections.segment): per played bar, each track's note
    density and the pitch classes it plays."""
    import sections as sec_mod
    tl = sc.timeline
    rows, act = [], []
    pcs = np.zeros((12, len(tl)))
    for t in sc.tracks:
        dens = np.zeros(len(tl))
        for k, m in enumerate(tl):
            for v in t["bars"][m["bar"]] if m["bar"] < len(t["bars"]) else ():
                for bt in v:
                    if bt.get("rest") or not bt.get("notes"):
                        continue
                    dens[k] += len(bt["notes"])
                    if not t.get("percussion") and t["tuning"]:
                        for n in bt["notes"]:
                            pcs[_pitch(t, n) % 12, k] += 1
        if dens.any():
            rows.append(np.log1p(dens))
            act.append((dens / (np.percentile(dens[dens > 0], 90) + 1e-9)).clip(0, 1))
    if not rows:
        return {}
    pcs = pcs / (pcs.max(axis=0, keepdims=True) + 1e-9)
    F = np.vstack(rows + [pcs])
    return sec_mod.segment(F, np.array(act), min_len=MIN_SECTION)


def inputs(sc):
    """-> (measures, chord per beat, {bar: section}, origin, chords named in the score) for onepager.write."""
    tl = sc.timeline
    measures = [{"qn": m["start"] / QN, "len": (m["end"] - m["start"]) / QN, "num": sc.bars[m["bar"]]["num"],
                 "den": sc.bars[m["bar"]]["den"]} for m in tl]
    sections = {k + 1: sc.bars[m["bar"]]["section"] for k, m in enumerate(tl) if sc.bars[m["bar"]].get("section")}
    marked = bool(sections)
    nb = int(np.ceil(tl[-1]["end"] / QN)) if tl else 0
    named = []
    for t in sc.tracks:
        if t.get("percussion"):
            continue
        ev = [(tick, bt["chord"]) for tick, bt in _beats(sc, t) if bt.get("chord")]
        if len(ev) > len(named):
            named = ev
    if not sections and len(tl) >= 3 * 4:
        sections = propose(sc)
    if len(named) >= 2:
        labels, k = [], 0
        for b in range(nb):
            while k < len(named) and named[k][0] <= b * QN + QN // 2:
                k += 1
            labels.append(named[k - 1][1].strip() if k else "N")
        return measures, labels, sections, ("score" if marked else "proposed automatically"), True
    import harmony
    G, B, bass_on = np.zeros((12, nb)), np.zeros((12, nb)), np.zeros(nb)
    for t in sc.tracks:
        kind = _kind(t)
        if kind in ("drums", "vocal"):
            continue
        c, act = _chroma(sc, t, nb)
        if kind == "bass":
            B = np.maximum(B, c / (c.max(axis=0, keepdims=True) + 1e-9))
            bass_on = np.maximum(bass_on, act)
        else:
            G += c
    if not G.any():
        G = B.copy()  # only a bass: its notes are the harmony
    return measures, harmony.label(G, B, bass_on), sections, "score notes", False


def write(score_path, out, title=None, lyrics=None, lang="en", canvas=None, timed=None):
    """Writes the one-page sheet of a score to `out` (.pdf), or into `canvas` (book()). timed = lyrics
    placed on the score ([[tick, line], ...], lyrics.place): each line goes to the section where it is
    sung. Returns `out`."""
    import onepager
    from score import Score
    sc = Score(score_path)
    measures, labels, sections, origin, named = inputs(sc)
    if not measures:
        raise ValueError("the score has no bars")
    bpm = float(sc.sync[0][2])
    m0 = measures[0]
    info = {"tempo": bpm, "ts_num": m0["num"], "ts_den": m0["den"]}
    bar_lyrics = None
    if timed:
        import bisect
        starts = [m["start"] for m in sc.timeline]
        bar_lyrics = {}
        for tick, line in timed:
            k = bisect.bisect_right(starts, tick + PICKUP) - 1  # a line sung just before a bar belongs to it
            if 0 <= k < len(starts):
                bar_lyrics.setdefault(k, []).append(line)
    onepager.write(out, title or sc.title, info, measures, labels, sections, lyrics, bpm=round(bpm, 1), lang=lang,
                   origin=origin, canvas=canvas, bar_lyrics=bar_lyrics)
    print(f"sheet: {len(measures)} bars, {len(sections)} sections, chords "
          f"{'named in the score' if named else 'detected from the notes'}")
    return out


def book(songs, out, title="Riffdesk", lang="en"):
    """One PDF with the sheet of every song, in order (a rehearsal binder): songs = [(score path, title,
    lyrics)]. Songs whose sheet fails are skipped and reported. Returns (out, [(title, error)])."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as rl_canvas
    c = rl_canvas.Canvas(out, pagesize=A4)
    c.setTitle(title)
    c.setCreator("Riffdesk")
    c.showOutline()
    failed = []
    for song in songs:
        score, name, lyrics = song[:3]
        try:
            write(score, None, title=name, lyrics=lyrics, lang=lang, canvas=c, timed=song[3] if len(song) > 3 else None)
        except Exception as e:  # noqa: BLE001 - one bad score must not stop the binder
            failed.append((name, str(e)))
    c.save()
    return out, failed


if __name__ == "__main__":
    write(sys.argv[1], sys.argv[2], lyrics=open(sys.argv[3], encoding="utf-8").read() if len(sys.argv) > 3 else None)
