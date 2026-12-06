"""Song lyrics placed in time: recognized from the vocals and/or a typed text aligned on them.

- Recognition: faster-whisper (Whisper "small", int8 on the CPU), downloaded once from Hugging Face into
  <APP_DIR>/models/whisper on first use (only the model is downloaded; the audio never leaves the computer).
  Vocals = the lead vocal tracks of the song's multitrack (cleanest), else the separated vocals stem of
  its audio. Results cached in <APP_DIR>/lyrics/<key>.json.
- Typed text (optional, the song's "lyrics"): its lines are aligned on the recognized words
  (difflib on normalized words), so the typed wording wins and the audio only gives the timing; lines
  without a match are interpolated between their neighbours. "[Section]" tag lines are ignored here.
- Placement: each line -> an absolute played tick of the song's score (alphaTab ticks, 960 per quarter):
  multitrack time through the score's tempo (a score written from that project starts at project time 0),
  audio time through the saved sync (align.load) or the song grid of a score generated from the audio.
- Outputs: song["lyrics_lines"] = [[tick, text], ...] for the one-page sheet (each line in its section)
  and write_gp(): each line as the beat text (GPIF FreeText) of the beat where it starts, on the vocal
  track (else the first pitched track).
"""
import difflib, glob, hashlib, json, os, re, sys, unicodedata

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import appinfo

MODEL = "small"
SR = 16000
QN = 960
VOCAL = re.compile(r"voc|vx|voix|chant|lead|sing|voice", re.I)
BACKING = re.compile(r"back|ch(oe|œ)ur|chor|bv|harmo|double|dbl", re.I)


# ---------------------------------------------------------------- recognition

def model_dir():
    return os.path.join(appinfo.APP_DIR, "models", "whisper")


def model_ready():
    return bool(glob.glob(os.path.join(model_dir(), "**", "model.bin"), recursive=True))


def recognize(y, language=None):
    """Mono 16 kHz float32 -> [{"start", "end", "text", "words": [[word, start, end], ...]}]."""
    from faster_whisper import WhisperModel
    if not model_ready():
        print("downloading the lyrics recognition model (once, about 460 MB)...", flush=True)
    m = WhisperModel(MODEL, device="cpu", compute_type="int8", download_root=model_dir())
    print("recognizing the lyrics...", flush=True)
    segs, info = m.transcribe(y.astype(np.float32), word_timestamps=True, vad_filter=True, beam_size=5,
                              language=language)
    out = []
    for s in segs:
        words = [[w.word.strip(), round(w.start, 3), round(w.end, 3)] for w in (s.words or []) if w.word.strip()]
        out.append({"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip(), "words": words})
    print(f"lyrics: language {info.language} ({info.language_probability:.0%}), {len(out)} lines", flush=True)
    return out


def vocal_tracks(P):
    """Lead vocal tracks of a project (audio), else every vocal-looking one."""
    voc = [t for t in P.tracks if not t["is_folder"] and VOCAL.search(t["name"]) and
           any(i.get("file") and not i["mute"] for i in t["items"])]
    lead = [t for t in voc if not BACKING.search(t["name"])]
    return lead or voc


def _sha(parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:24]


def recognized(s, use_project, progress=print):
    """(recognized lines, time base "project" | "audio") for a song, cached."""
    import soxr
    if use_project:
        import add_backing, project
        P = project.load(s["project"])
        trs = vocal_tracks(P)
        if not trs:
            raise ValueError("no vocal track found in the multitrack (track names with voc, vx, voix, chant…)")
        key = _sha(["project", os.path.abspath(s["project"]), os.path.getmtime(s["project"]),
                    [t["name"] for t in trs], MODEL])
        src = ", ".join(t["name"] for t in trs)
    else:
        import cloud
        key = _sha(["audio", cloud.sha256(s["audio"]), MODEL])
        src = "vocals separated from " + os.path.basename(s["audio"])
    cache = os.path.join(appinfo.APP_DIR, "lyrics", key + ".json")
    try:
        return json.load(open(cache, encoding="utf-8"))["lines"], "project" if use_project else "audio"
    except (OSError, ValueError, KeyError):
        pass
    progress(f"vocals: {src}")
    if use_project:
        end = max(i["position"] + i["length"] for t in trs for i in t["items"])
        x, _ = add_backing.render_stereo(P.dir, trs, end)
        y = soxr.resample(x.mean(1), add_backing.SR, SR)
    else:
        import separate
        import soundfile as sf
        st = separate.stems(s["audio"])
        x, sr = sf.read(st["vocals"], dtype="float32", always_2d=True)
        y = soxr.resample(x.mean(1), sr, SR)
    y = y / (np.abs(y).max() + 1e-9) * 0.9
    lines = recognize(y)
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    json.dump({"source": src, "lines": lines}, open(cache, "w", encoding="utf-8"), ensure_ascii=False)
    return lines, "project" if use_project else "audio"


# ---------------------------------------------------------------- typed text on the recognized words

def _norm(w):
    w = unicodedata.normalize("NFKD", w.lower())
    return re.sub(r"[^a-z0-9']+", "", "".join(c for c in w if not unicodedata.combining(c)))


def text_lines(text):
    """The sung lines of a typed text: tags like [Chorus] and empty lines dropped."""
    return [l.strip() for l in (text or "").splitlines() if l.strip() and not re.fullmatch(r"\[.*\]", l.strip())]


def align_text(lines, rec):
    """Start time of each typed line from the recognized words (None when nothing places it)."""
    words = [(n, w[1]) for seg in rec for w in seg["words"] if (n := _norm(w[0]))]
    toks, owner = [], []
    for k, line in enumerate(lines):
        for w in line.split():
            if n := _norm(w):
                toks.append(n)
                owner.append(k)
    sm = difflib.SequenceMatcher(None, toks, [w for w, _ in words], autojunk=False)
    at = {}
    for a, b, size in sm.get_matching_blocks():
        for i in range(size):
            at.setdefault(a + i, words[b + i][1])
    starts = [None] * len(lines)
    first_tok = {}
    for i, k in enumerate(owner):
        first_tok.setdefault(k, i)
        if i in at and starts[k] is None:
            # the line starts at its first matched word, moved back by the words before it
            starts[k] = at[i]
    known = [k for k in range(len(lines)) if starts[k] is not None]
    for k in range(len(lines)):  # interpolate the lines that matched nothing
        if starts[k] is None:
            prev = max((j for j in known if j < k), default=None)
            nxt = min((j for j in known if j > k), default=None)
            if prev is not None and nxt is not None:
                starts[k] = starts[prev] + (starts[nxt] - starts[prev]) * (k - prev) / (nxt - prev)
    for k in range(1, len(lines)):  # keep the order
        if starts[k] is not None and starts[k - 1] is not None and starts[k] < starts[k - 1]:
            starts[k] = starts[k - 1]
    return starts


# ---------------------------------------------------------------- time -> score ticks

def to_ticks(s, base, times):
    """Seconds (project or audio time) -> absolute played ticks of the song's score (None if unknown)."""
    from score import Score
    sc = Score(s["score"])
    if base == "project":
        bpm = float(sc.sync[0][2]) if not sc.has_backing else _score_bpm(sc)
        return [None if t is None else t * bpm / 60.0 * QN for t in times]
    import align, project
    pts = align.load(s["score"], s["audio"])
    if pts:
        sc.set_alignment(pts)
        return [None if t is None else sc.tick(t) for t in times]
    grid = project.song_grid_path(s["audio"])
    if os.path.exists(grid):  # a score generated from this audio: score time = audio time + shift
        g = json.load(open(grid, encoding="utf-8"))
        return [None if t is None else (t + g.get("shift", 0.0)) * g["bpm"] / 60.0 * QN for t in times]
    raise ValueError("the score is not synced to the audio yet: sync it first")


def _score_bpm(sc):
    """Tempo of a score whose sync points come from its audio track (constant tempo between them)."""
    (t0, s0, _), (t1, s1, _) = sc.sync[0], sc.sync[-1]
    return (t1 - t0) / QN * 60.0 / (s1 - s0) if s1 > s0 else float(sc.sync[0][2])


def place(s, progress=print):
    """Timed lyrics of a song on its score: [[tick, text], ...]. Uses the typed text when there is one
    (aligned on the recognized words), else the recognized lines."""
    from library import status
    st = status(s)
    if not st["score"]:
        raise ValueError("the song has no score")
    use_project = st["project"] and s.get("made_from") == "project"
    if not use_project and not st["audio"]:
        raise ValueError("the lyrics need the song's audio or its multitrack")
    rec, base = recognized(s, use_project, progress)
    typed = text_lines(s.get("lyrics"))
    if typed:
        times, texts = align_text(typed, rec), typed
        progress(f"typed lyrics: {sum(t is not None for t in times)}/{len(typed)} lines placed on the audio")
    else:
        times, texts = [seg["start"] for seg in rec], [seg["text"] for seg in rec]
    ticks = to_ticks(s, base, times)
    return [[round(t), x] for t, x in zip(ticks, texts) if t is not None and t >= 0]


def recognized_text(lines):
    return "\n".join(seg["text"] for seg in lines)


# ---------------------------------------------------------------- Guitar Pro (.gp) beat texts

FREETEXT_BEFORE = ("GraceNotes", "Ottavia", "Legato", "TransposedPitchStemOrientation",
                   "UserTransposedPitchStemOrientation", "ConcertPitchStemOrientation", "Slashed", "DeadSlapped",
                   "Notes", "Golpe", "Wah", "Timer", "Lyrics", "XProperties", "Properties")


def lyrics_track(sc):
    """Index of the track that carries the lyrics: a vocal track, else the first pitched one."""
    for i, t in enumerate(sc.tracks):
        if not t.get("percussion") and VOCAL.search(t.get("name") or ""):
            return i
    return next((i for i, t in enumerate(sc.tracks) if not t.get("percussion")), 0)


def write_gp(score_path, lines, previous=()):
    """Writes the timed lines as beat texts of a .gp (GP7/8), replacing the texts in `previous` (the lines
    written last time). Returns (track name, lines written)."""
    import copy
    import gpif
    from lxml import etree
    from score import Score
    sc = Score(score_path)
    ti = lyrics_track(sc)
    track = sc.tracks[ti]
    starts = [m["start"] for m in sc.timeline]
    import bisect
    spots = {}  # (master bar, beat index) -> [texts]
    for tick, text in lines:
        k = bisect.bisect_right(starts, tick) - 1
        if k < 0 or tick >= sc.timeline[-1]["end"]:
            continue
        b = sc.timeline[k]["bar"]
        rel = tick - starts[k]
        voices = track["bars"][b] if b < len(track["bars"]) else []
        if not voices:
            continue
        j = max([n for n, bt in enumerate(voices[0]) if bt["pos"] <= rel + 1] or [0])
        spots.setdefault((b, j), []).append(text)
    g = gpif.Score(score_path)
    prev = set(previous)
    refs = {}  # how many places use each bar / voice / beat id (GP8 shares identical elements)
    for mb in g.masterbars:
        for bid in mb.findtext("Bars").split():
            refs[("bar", bid)] = refs.get(("bar", bid), 0) + 1
    for bar in g.bars.values():
        for vid in bar.findtext("Voices").split():
            refs[("voice", vid)] = refs.get(("voice", vid), 0) + 1
    for v in g.voices.values():
        for bid in (v.findtext("Beats") or "").split():
            refs[("beat", bid)] = refs.get(("beat", bid), 0) + 1

    def own(kind, table, container, eid):
        """A copy of element eid used only here when it is shared."""
        if refs.get((kind, eid), 0) <= 1:
            return eid, table[eid]
        refs[(kind, eid)] -= 1
        new = str(max(int(x) for x in table) + 1)
        el = copy.deepcopy(table[eid])
        el.set("id", new)
        g.root.find(container).append(el)
        table[new] = el
        refs[(kind, new)] = 1
        if kind == "bar":
            for vid in el.findtext("Voices").split():
                refs[("voice", vid)] = refs.get(("voice", vid), 0) + 1
        if kind == "voice":
            for b in (el.findtext("Beats") or "").split():
                refs[("beat", b)] = refs.get(("beat", b), 0) + 1
        return new, el

    def set_text(beat, text):
        old = beat.find("FreeText")
        if old is not None:
            if old.text not in prev and text is None:
                return  # a text of the score's own: kept
            beat.remove(old)
        if text is None:
            return
        ft = etree.Element("FreeText")
        ft.text = etree.CDATA(text)
        after = next((beat.find(t) for t in FREETEXT_BEFORE if beat.find(t) is not None), None)
        if after is not None:
            after.addprevious(ft)
        else:
            beat.append(ft)

    # remove last time's lines
    if prev:
        for beat in g.beats.values():
            ft = beat.find("FreeText")
            if ft is not None and ft.text in prev:
                beat.remove(ft)
    written = 0
    for (b, j), texts in sorted(spots.items()):
        mb = g.masterbars[b]
        bar_ids = mb.findtext("Bars").split()
        bar_id, bar = own("bar", g.bars, "Bars", bar_ids[ti])
        if bar_id != bar_ids[ti]:
            bar_ids[ti] = bar_id
            mb.find("Bars").text = " ".join(bar_ids)
        vids = bar.findtext("Voices").split()
        vi = next((n for n, v in enumerate(vids) if v != "-1"), None)
        if vi is None:
            continue
        vid, voice = own("voice", g.voices, "Voices", vids[vi])
        if vid != vids[vi]:
            vids[vi] = vid
            bar.find("Voices").text = " ".join(vids)
        beat_ids = (voice.findtext("Beats") or "").split()
        if j >= len(beat_ids):
            continue
        bid, beat = own("beat", g.beats, "Beats", beat_ids[j])
        if bid != beat_ids[j]:
            beat_ids[j] = bid
            voice.find("Beats").text = " ".join(beat_ids)
        set_text(beat, " / ".join(texts))
        written += len(texts)
    tmp = os.path.splitext(score_path)[0] + ".tmp-lyrics.gp"
    try:
        g.save(tmp)
        gpif.Score(tmp)  # reads back
        os.replace(tmp, score_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return track.get("name"), written
