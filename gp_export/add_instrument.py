"""Add an instrument to an existing Guitar Pro 7/8 score (.gp): a bass or a guitar line transcribed from a
track of the song's multitrack, from a stem separated from the song's audio, or from any audio file
(a DI, a bounce...), placed on the score's own bars through the song's sync.

usage (song = a Riffdesk library song): add_instrument.add(song, kind, source, name)
  source = {"track": index} (multitrack audio track) | {"stem": True} | {"file": path, "offset": None|s}

Time bases: a multitrack track is in project time (= score time when the score was written from that
project, else matched on the song's recording with add_backing.match_offset); a stem is in the song's
audio time; an audio file is in its own time, matched on the song's audio (its stem of the same
instrument when separated) by cross-correlation, else assumed to start with it. Audio time -> score
through the song's sync (lyrics.to_ticks). In repeated sections only the first pass is written (the
score has one set of bars for all passes).

The track is added at the end of the score: Track element (alphaTab-style, like our exports), one Bar +
Voice per master bar, MasterTrack/Tracks, and the binary PartConfiguration/LayoutConfiguration (one
more track in the full score view, plus its own view) so Guitar Pro shows it. The original file is
kept as <name>.before-<kind>.gp.
"""
import bisect, hashlib, json, os, shutil, sys
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpif
from lxml import etree

KINDS = {
    "bass": dict(name="Bass", set_name="Electric Bass", type="electricBass", icon=5, program=33,
                 tunings=([28, 33, 38, 43], [23, 28, 33, 38, 43]), label="Bass Standard Tuning",
                 instrument="Bass", clef="F4", profile="bass", stem="bass", lo=23, hi=67),
    "guitar": dict(name="Guitar", set_name="Electric Guitar", type="electricGuitar", icon=4, program=29,
                   tunings=([40, 45, 50, 55, 59, 64],), label="Guitar Standard Tuning",
                   instrument="Guitar", clef="G2", profile="gtr_solo", stem="guitar", lo=40, hi=88),
}
TICKS_PER_SLOT = 240  # alphaTab ticks (960 per quarter) in a 16th

TRACK = """<Track id="{id}"><Name><![CDATA[{name}]]></Name><ShortName><![CDATA[{short}]]></ShortName>\
<Color>{color}</Color><SystemsDefautLayout>3</SystemsDefautLayout><SystemsLayout/><AutoBrush/><PalmMute>0</PalmMute>\
<PlayingStyle>StringedPick</PlayingStyle><UseOneChannelPerString/><IconId>{icon}</IconId><InstrumentSet>\
<Name>{set_name}</Name><Type>{type}</Type><LineCount>5</LineCount><Elements><Element><Name>Pitched</Name>\
<Type>pitched</Type><SoundbankName/><Articulations><Articulation><Name/><StaffLine>0</StaffLine>\
<Noteheads>noteheadBlack noteheadHalf noteheadWhole</Noteheads><TechniquePlacement>outside</TechniquePlacement>\
<TechniqueSymbol/><InputMidiNumbers/><OutputRSESound/><OutputMidiNumber>0</OutputMidiNumber></Articulation>\
</Articulations></Element></Elements></InstrumentSet><Transpose><Chromatic>0</Chromatic><Octave>-1</Octave>\
</Transpose><RSE><ChannelStrip version="E56"><Parameters>0.5 0.5 0.5 0.5 0.5 0.5 0.5 0.5 0.5 1 0.5 0.5 0.8125 \
0.5 0.5 0.5</Parameters></ChannelStrip></RSE><ForcedSound>-1</ForcedSound><MidiConnection><Port>{port}</Port>\
<PrimaryChannel>{ch1}</PrimaryChannel><SecondaryChannel>{ch2}</SecondaryChannel>\
<ForeOneChannelPerString>false</ForeOneChannelPerString></MidiConnection><PlaybackState>Default</PlaybackState>\
<AudioEngineState>MIDI</AudioEngineState><Lyrics dispatched="true"/><Staves><Staff><Properties>\
<Property name="CapoFret"><Fret>0</Fret></Property><Property name="FretCount"><Fret>24</Fret></Property>\
<Property name="Tuning"><Pitches>{pitches}</Pitches><Label><![CDATA[{label}]]></Label><LabelVisible>true\
</LabelVisible><Flat/><Instrument>{instrument}</Instrument></Property><Property name="PartialCapoFret"><Fret>0\
</Fret></Property><Property name="PartialCapoStringFlags"><Bitset>{bitset}</Bitset></Property>\
<Property name="TuningFlat"><Enable/></Property><Property name="DiagramCollection"><Items/></Property>\
<Property name="DiagramWorkingSet"><Items/></Property></Properties></Staff></Staves><Sounds><Sound>\
<Name><![CDATA[{sound}]]></Name><Label><![CDATA[{sound}]]></Label><Path><![CDATA[Midi/{program}]]></Path>\
<Role><![CDATA[Factory]]></Role><MIDI><LSB>0</LSB><MSB>0</MSB><Program>{program}</Program></MIDI></Sound>\
</Sounds><Automations><Automation><Type>Sound</Type><Linear>false</Linear><Bar>0</Bar><Position>0</Position>\
<Visible>true</Visible><Value><![CDATA[Midi/{program};{sound};Factory]]></Value></Automation></Automations>\
</Track>"""


# ------------------------------------------------------------------ writing the track in the .gp

def _free_channels(tracks):
    used = set()
    for t in tracks:
        mc = t.find("MidiConnection")
        if mc is not None:
            port = mc.findtext("Port") or "0"
            for tag in ("PrimaryChannel", "SecondaryChannel"):
                if mc.findtext(tag) is not None:
                    used.add((port, mc.findtext(tag).strip()))
    for port in ("0", "1", "2", "3"):
        for c in range(0, 16, 2):
            if 9 in (c, c + 1):
                continue
            if (port, str(c)) not in used and (port, str(c + 1)) not in used:
                return port, c, c + 1
    return "0", 0, 1


def _part_views(data):
    """PartConfiguration -> ([(multirest byte, group flag bytes)], tail bytes) or None if unreadable."""
    try:
        n, pos, views = int.from_bytes(data[:4], "big"), 4, []
        for _ in range(n):
            cnt = int.from_bytes(data[pos + 1:pos + 5], "big")
            if cnt > 64 or pos + 5 + cnt > len(data):
                return None
            views.append((data[pos], data[pos + 5:pos + 5 + cnt]))
            pos += 5 + cnt
        return views, data[pos:]
    except (IndexError, ValueError):
        return None


def remove_tracks(sc, drop):
    """Removes tracks (indices) from a gpif.Score in memory: Track elements (ids renumbered), their bar in
    every master bar, then orphan Bars/Voices/Beats/Notes/Rhythms."""
    r = sc.root
    tracks_el = r.find("Tracks")
    for i in sorted(set(drop), reverse=True):
        tracks_el.remove(sc.tracks[i])
    sc.tracks = tracks_el.findall("Track")
    for j, t in enumerate(sc.tracks):
        t.set("id", str(j))
    r.find("MasterTrack/Tracks").text = " ".join(str(j) for j in range(len(sc.tracks)))
    for mb in sc.masterbars:
        ids = mb.findtext("Bars").split()
        mb.find("Bars").text = " ".join(b for i, b in enumerate(ids) if i not in drop)
    used_bars = {b for mb in sc.masterbars for b in mb.findtext("Bars").split()}
    for bid in list(sc.bars):
        if bid not in used_bars:
            r.find("Bars").remove(sc.bars.pop(bid))
    used_voices = {v for b in sc.bars.values() for v in (b.findtext("Voices") or "").split() if v != "-1"}
    for vid in list(sc.voices):
        if vid not in used_voices:
            r.find("Voices").remove(sc.voices.pop(vid))
    sc._prune()


def _configs(entries, n_tracks, flags, dropped=()):
    """PartConfiguration and LayoutConfiguration for one more track, written the way alphaTab does (full
    score view + one view per track): Guitar Pro 8 refuses a file whose own view files (ScoreViews/*.gpsv,
    which insert_track drops) do not know every track, and rebuilds them from these. The notation/tab
    choice of the existing tracks is kept."""
    old_part = entries.get("Content/PartConfiguration")
    parsed = _part_views(old_part) if old_part else None
    full = parsed[0][0][1] if parsed and parsed[0] else b""
    n_before = n_tracks + len(set(dropped))
    full = bytes(f for i, f in enumerate((full + bytes([3] * n_before))[:n_before]) if i not in dropped)
    full = full + bytes([flags])
    multirest = parsed[0][0][0] if parsed and parsed[0] else 0
    views = [(multirest, full)] + [(0, bytes([f])) for f in full]
    part = len(views).to_bytes(4, "big") + b"".join(
        bytes([mr]) + len(g).to_bytes(4, "big") + g for mr, g in views) + (1).to_bytes(4, "big")
    old_lay = entries.get("Content/LayoutConfiguration")
    head = old_lay[:6] if old_lay and len(old_lay) >= 6 else (1).to_bytes(4, "big") + b"\x00\x00"
    lay = head + b"\xff" * sum(len(g) for _, g in views) + (1).to_bytes(4, "big")
    return part, lay


def _view_file(name):
    """Guitar Pro 8's per-view layout files (rebuilt by Guitar Pro when missing)."""
    return (name.startswith("Content/ScoreViews/") and not name.endswith("/")) or \
        (name.startswith("Content/Stylesheets/scoreview") and name.endswith(".gpss"))


def fret_line(notes, tuning):
    """Monophonic line on `tuning` (GPIF order, lowest string first): sets string/fret, staying near the
    current position, open strings welcome, the 5th/low string only when needed."""
    pos, extra_low = 3.0, len(tuning) == 5
    for n in notes:
        while n["pitch"] < tuning[0]:
            n["pitch"] += 12
        while n["pitch"] > tuning[-1] + 22:
            n["pitch"] -= 12
        best = None
        for s, open_p in enumerate(tuning):
            f = n["pitch"] - open_p
            if not 0 <= f <= 24:
                continue
            cost = abs(f - pos) * 0.5 + f * 0.1 - (0.5 if f == 0 else 0)
            if extra_low and s == 0 and n["pitch"] >= tuning[1]:
                cost += 3
            if best is None or cost < best[0]:
                best = (cost, s, f)
        _, n["string"], n["fret"] = best
        if n["fret"] > 0:
            pos = 0.7 * pos + 0.3 * n["fret"]


def track_names(score_path):
    return [t.findtext("Name").strip() for t in gpif.Score(score_path).tracks]


def insert_track(score_path, notes, kind, name=None, out=None, replace=False):
    """Writes `notes` [{s, e, pitch}] (16th slots from the start of the score, written bars) as a new track
    at the end of the .gp; replace = the tracks already named `name` are removed first. Returns (out path,
    track index)."""
    k = KINDS[kind]
    sc = gpif.Score(score_path)
    r = sc.root
    if r.find("Tracks") is None or not sc.masterbars:
        raise ValueError("unexpected score layout")
    name = name or k["name"]
    dropped = [i for i, t in enumerate(sc.tracks) if t.findtext("Name").strip() == name] if replace else []
    if dropped:
        remove_tracks(sc, dropped)
    low = min((n["pitch"] for n in notes), default=99)
    tuning = k["tunings"][1] if len(k["tunings"]) > 1 and low < k["tunings"][0][0] - 2 else k["tunings"][0]
    ti = len(sc.tracks)
    port, ch1, ch2 = _free_channels(sc.tracks)
    xml = TRACK.format(id=ti, name=name, short=name[:12], color="0 120 215", icon=k["icon"], set_name=k["set_name"],
                       type=k["type"], port=port, ch1=ch1, ch2=ch2, pitches=" ".join(map(str, tuning)),
                       label=k["label"] if tuning == k["tunings"][0] else "5-string Bass", instrument=k["instrument"],
                       bitset="0" * len(tuning), sound=f"Track_{ti + 1}_Initial", program=k["program"])
    parser = etree.XMLParser(strip_cdata=False)
    r.find("Tracks").append(etree.fromstring(xml, parser))
    mt = r.find("MasterTrack/Tracks")
    mt.text = ((mt.text or "").strip() + f" {ti}").strip()

    def next_id(table):
        return max([int(i) for i in table] + [-1]) + 1
    rhythms = r.find("Rhythms")
    rid = str(next_id(sc.rhythms))
    rh = etree.SubElement(rhythms, "Rhythm", id=rid)
    etree.SubElement(rh, "NoteValue").text = "Whole"
    beat_id = str(next_id(sc.beats))
    b = etree.SubElement(r.find("Beats"), "Beat", id=beat_id)
    etree.SubElement(b, "Dynamic").text = "MF"
    etree.SubElement(b, "Rhythm", ref=rid)
    bar_id, voice_id = next_id(sc.bars), next_id(sc.voices)
    for i, mb in enumerate(sc.masterbars):
        bel = etree.SubElement(r.find("Bars"), "Bar", id=str(bar_id + i))
        etree.SubElement(bel, "Clef").text = k["clef"]
        etree.SubElement(bel, "Voices").text = f"{voice_id + i} -1 -1 -1"
        v = etree.SubElement(r.find("Voices"), "Voice", id=str(voice_id + i))
        etree.SubElement(v, "Beats").text = beat_id
        bars = mb.find("Bars")
        bars.text = ((bars.text or "").strip() + f" {bar_id + i}").strip()
    # reload the tables, then the usual writer fills the bars (ties across bar lines, note values)
    sc.masterbars = r.find("MasterBars").findall("MasterBar")
    sc.bars = {e.get("id"): e for e in r.find("Bars").findall("Bar")}
    sc.voices = {e.get("id"): e for e in r.find("Voices").findall("Voice")}
    sc.beats = {e.get("id"): e for e in r.find("Beats").findall("Beat")}
    sc.rhythms = {e.get("id"): e for e in r.find("Rhythms").findall("Rhythm")}
    sc.tracks = r.find("Tracks").findall("Track")
    fret_line(notes, tuning)
    sc.rewrite_track(ti, [dict(n, dynamic="MF") for n in notes])
    entries = {i.filename: d for i, d in sc.entries}
    part, lay = _configs(entries, ti, 3, dropped)  # 3 = standard notation + tab
    names = {i.filename for i, _ in sc.entries}
    sc.entries = [(i, part if i.filename == "Content/PartConfiguration" else
                   lay if i.filename == "Content/LayoutConfiguration" else d) for i, d in sc.entries
                  if not _view_file(i.filename)]
    import zipfile
    for fn, data in (("Content/PartConfiguration", part), ("Content/LayoutConfiguration", lay)):
        if fn not in names:
            sc.entries.append((zipfile.ZipInfo(fn), data))
    out = out or score_path
    tmp = out + ".tmp"
    sc.save(tmp)
    check = gpif.Score(tmp)  # read back: the new track must fill every bar exactly
    got, warn = check.read_track(ti)
    bad = [w for w in warn if "voice length" in w]
    if bad or len(check.tracks) != ti + 1:
        os.remove(tmp)
        raise ValueError("the written track does not read back correctly: " + "; ".join(bad[:3]))
    os.replace(tmp, out)
    return out, ti


# ------------------------------------------------------------------ notes from the audio

def _cache_dir():
    import separate
    d = os.path.join(separate.app_dir(), "transcriptions")
    os.makedirs(d, exist_ok=True)
    return d


def load_mono(path, sr):
    """One file, or several (a list: parts of the same instrument recorded on several tracks, all starting
    at the same time 0, e.g. one file per take/section of a multitrack export) summed."""
    import soundfile as sf
    import transcribe
    ys = []
    for p in (path if isinstance(path, (list, tuple)) else [path]):
        x, r = sf.read(p, dtype="float32", always_2d=True)
        ys.append(transcribe.resample(x.mean(axis=1), r, sr).astype(np.float32))
    n = max(len(y) for y in ys)
    return sum(np.pad(y, (0, n - len(y))) for y in ys).astype(np.float32)


def _names(path):
    return " + ".join(os.path.basename(p) for p in (path if isinstance(path, (list, tuple)) else [path]))


def transcribe_file(path, kind, log=print):
    """basic-pitch on an audio file (or several summed) with the instrument's profile -> notes [{start, end,
    pitch, amp}] in the files' time (cached per file contents + settings)."""
    import transcribe
    p = transcribe.profile("", KINDS[kind]["profile"])
    paths = list(path) if isinstance(path, (list, tuple)) else [path]
    ids = "|".join(f"{os.path.abspath(x)}|{os.stat(x).st_size}|{int(os.stat(x).st_mtime)}" for x in sorted(paths))
    key = hashlib.sha1(f"{ids}|{sorted(p.items())}".encode()).hexdigest()[:16]
    jpath = os.path.join(_cache_dir(), key + ".json")
    if os.path.exists(jpath):
        log(f"{_names(path)}: transcription cached")
        return json.load(open(jpath, encoding="utf-8"))["notes"]
    log(f"transcribing {_names(path)} as {p['kind']}...")
    import soundfile as sf
    wav = os.path.join(_cache_dir(), key + ".wav")
    buf = load_mono(paths, transcribe.SR)
    peak = float(np.abs(buf).max())
    sf.write(wav, buf / peak if peak > 1 else buf, transcribe.SR, subtype="PCM_16")
    from basic_pitch.inference import predict, Model
    from basic_pitch import ICASSP_2022_MODEL_PATH
    try:
        _, _, events = predict(wav, Model(ICASSP_2022_MODEL_PATH), onset_threshold=p["onset"],
                               frame_threshold=p["frame"], minimum_note_length=p["min_len"],
                               minimum_frequency=p["fmin"], maximum_frequency=p["fmax"], melodia_trick=True)
    finally:
        os.remove(wav)
    notes = sorted(({"start": float(s), "end": float(e), "pitch": int(pi), "amp": float(a)}
                    for s, e, pi, a, *_ in events), key=lambda n: (n["start"], n["pitch"]))
    json.dump({"path": paths, "profile": p, "notes": notes}, open(jpath, "w", encoding="utf-8"))
    log(f"{len(notes)} notes")
    return notes


def file_offset(path, ref, log=print):
    """Where the file's time 0 falls in `ref` (the song's audio or its stem): audio time = file time +
    offset, or None when they do not match."""
    import add_backing
    m = load_mono(path, add_backing.SR)
    y = load_mono(ref, add_backing.SR)
    off, why = add_backing.match_signals(m, y)
    if off is None:
        log(f"the file does not match the song's audio ({why})")
    return off


def octave_fix(notes, buf, sr_t0, lo):
    """basic-pitch often reports a bass an octave up: moved down when the lower octave really sounds
    (odd harmonics, clean_bass.Spectra). notes in the buffer's time; sr_t0 = buffer start time."""
    import clean_bass
    spec, moved = clean_bass.Spectra(buf, sr_t0, 1.0), 0
    for n in notes:
        for _ in range(2):
            if n["pitch"] - 12 >= lo and spec.ratio({"s": n["start"], "e": n["end"]}, n["pitch"]) > clean_bass.OCT_RATIO:
                n["pitch"] -= 12
                moved += 1
            else:
                break
    return moved


def onsets(buf, t0):
    import librosa, transcribe
    return [t0 + float(t) for t in librosa.onset.onset_detect(y=buf, sr=transcribe.SR, units="time",
                                                               backtrack=False)]


# ------------------------------------------------------------------ placing on the score

class Placer:
    """Seconds (project or audio time) of the song -> written 16th slots of its score, first pass of
    repeated bars only."""

    def __init__(self, s, base):
        from score import Score
        self.s, self.base = s, base
        self.sc = Score(s["score"])
        self.g = gpif.Score(s["score"])
        if len(self.g.masterbars) != len(self.sc.bars):
            raise ValueError("the score's bars could not be matched")
        self.starts = [m["start"] for m in self.sc.timeline]
        self.first = {}
        for k, m in enumerate(self.sc.timeline):
            self.first.setdefault(m["bar"], k)

    def ticks(self, times):
        if self.base == "project":  # score written from the project: its own tempo map (not the backing's)
            tm, tick, sec, bpm = [], 0, 0.0, None
            for m in self.sc.timeline:
                for t, b in m["tempo"]:
                    if bpm is not None:
                        sec += (t - tick) / 960 * 60.0 / bpm
                    tick, bpm = t, b
                    tm.append((sec, tick, bpm))
            secs = [x[0] for x in tm]

            def one(t):
                i = max(0, bisect.bisect_right(secs, t) - 1)
                s0, t0, b = tm[i]
                return t0 + (t - s0) * b / 60.0 * 960
            return [None if t is None else one(t) for t in times]
        import lyrics
        return lyrics.to_ticks(self.s, self.base, times)

    def slot(self, tk, need_first=True):
        """played tick -> (written slot, played bar index) or None (outside, or a repeat when need_first)."""
        k = bisect.bisect_right(self.starts, tk) - 1
        if k < 0 or tk >= self.sc.timeline[-1]["end"]:
            return None
        m = self.sc.timeline[k]
        if need_first and self.first[m["bar"]] != k:
            return None
        return self.g.bar_slots[m["bar"]][0] + int(round((tk - m["start"]) / TICKS_PER_SLOT)), k

    def place(self, notes):
        """notes [{start, end, pitch, amp}] -> [{s, e, pitch, vel}] (ends clipped where the next played bar
        is not the next written one)."""
        ts = self.ticks([n["start"] for n in notes])
        te = self.ticks([n["end"] for n in notes])
        out = []
        for n, a, b in zip(notes, ts, te):
            if a is None or b is None:
                continue
            p = self.slot(a)
            if not p:
                continue
            s, k = p
            m = self.sc.timeline[k]
            bar_end = self.g.bar_slots[m["bar"]][1]
            nxt = self.sc.timeline[k + 1] if k + 1 < len(self.sc.timeline) else None
            limit = (self.g.bar_slots[nxt["bar"]][1] if nxt and nxt["bar"] == m["bar"] + 1 else bar_end)
            e = min(s + max(1, int(round((b - a) / TICKS_PER_SLOT))), limit)
            if s < bar_end and e > s:
                out.append({"s": s, "e": e, "pitch": n["pitch"], "vel": n.get("amp", 0.5)})
        return out

    def fit(self, placed):
        """How well placed notes agree with the score's other tracks: share of notes starting where another
        track has a note of the same pitch class (1) or just a note / drum hit (0.5)."""
        if not placed:
            return 0.0
        if not hasattr(self, "_marks"):
            self._marks = {}
            for t in self.sc.tracks:
                for bi, bar in enumerate(t["bars"]):
                    b0 = self.g.bar_slots[bi][0]
                    for v in bar:
                        for b in v:
                            if b["notes"] and not b["notes"][0].get("tie"):
                                sl = b0 + int(round(b["pos"] / TICKS_PER_SLOT))
                                pcs = self._marks.setdefault(sl, set())
                                if not t["percussion"]:
                                    pcs.update(n["p"] % 12 for n in b["notes"])
        tot = 0.0
        for n in placed:
            pcs = self._marks.get(n["s"])
            tot += 0 if pcs is None else 1.0 if n["pitch"] % 12 in pcs else 0.5
        return tot / len(placed)

    def onset_slots(self, times):
        out = set()
        for t in self.ticks(times):
            p = self.slot(t, need_first=False) if t is not None else None
            if p:
                out.add(p[0])
        return out


def clean_line(notes, kind, reattacks):
    """One note per 16th, in range, no overlaps; bass: bass_fix (leaps, parasites, fragments merged unless
    re-attacked); guitar: the loudest note of each 16th, same-pitch fragments merged unless re-attacked."""
    k = KINDS[kind]
    if not notes:
        return []
    if kind == "bass":
        import bass_fix
        qn = [{"start": n["s"] / 4, "end": n["e"] / 4, "pitch": n["pitch"], "vel": n["vel"]} for n in notes]
        fixed, stats = bass_fix.fix(qn, None, 0.0, 120.0, 4, kicks=reattacks)
        print(f"bass cleanup: {len(notes)} -> {len(fixed)} notes {stats}", flush=True)
        line = [{"s": int(round(n["start"] * 4)), "e": int(round(n["end"] * 4)), "pitch": n["pitch"]} for n in fixed]
    else:
        by = {}
        for n in notes:
            if n["s"] not in by or n["vel"] > by[n["s"]]["vel"]:
                by[n["s"]] = dict(n)
        line = []
        for s in sorted(by):
            n = by[s]
            while n["pitch"] < k["lo"]:
                n["pitch"] += 12
            while n["pitch"] > k["hi"]:
                n["pitch"] -= 12
            p = line[-1] if line else None
            if p and p["e"] >= n["s"] and p["pitch"] == n["pitch"] and n["s"] not in reattacks:
                p["e"] = max(p["e"], n["e"])
                continue
            line.append({"s": n["s"], "e": n["e"], "pitch": n["pitch"]})
    line.sort(key=lambda n: n["s"])
    for a, b in zip(line, line[1:]):
        a["e"] = min(a["e"], b["s"])
    return [n for n in line if n["e"] > n["s"]]


# ------------------------------------------------------------------ the whole thing

def sources(s):
    """What the song can take an instrument from: {"tracks": [(index, name)], "stem": bool}."""
    from library import status
    st = status(s)
    tracks = []
    if st["project"]:
        import project
        try:
            tracks = [(t["index"], t["name"]) for t in project.load(s["project"]).tracks
                      if not t.get("is_folder") and any(i.get("file") and i.get("src_type") != "MIDI"
                                                         for i in t["items"])]
        except Exception as e:  # noqa: BLE001 - a project that cannot be read: the other sources remain
            print(f"multitrack not readable: {e}", flush=True)
    return {"tracks": tracks, "stem": st["audio"]}


def add(s, kind, source, name=None, log=print, replace=False):
    """Transcribes the source and adds it to the song's .gp score as a new track (replace = instead of the
    tracks with the same name). source["file"] may be a list of files (summed). Returns a summary."""
    import align, library, separate, transcribe
    st = library.status(s)
    if not st["score"] or not s["score"].lower().endswith(".gp"):
        raise ValueError("adding an instrument needs a Guitar Pro 7/8 score (.gp): open the score in Guitar Pro "
                         "and save it as .gp first")
    k = KINDS[kind]

    synced = []

    def need_sync():
        """The sync is always redone first (an old one may come from an earlier version of the score or of
        the sync), except for a score generated from this audio (its grid is exact)."""
        if not st["audio"]:
            raise ValueError("the song needs its audio to place this instrument")
        if synced or (s.get("made_from") == "audio" and os.path.exists(_grid(s))):
            return
        if s.get("made_from") == "project":  # exact sync from the multitrack (library.master_audio): kept
            from score import Score       # while it still matches the score's bars
            pts = align.load(s["score"], s["audio"])
            if pts and len(pts) == len(Score(s["score"]).timeline):
                return
        log("syncing the score to the audio first...")
        if not separate.cached(s["audio"]):
            library.separate_song(s)
        library.sync(s)
        synced.append(True)

    if "track" in source:
        import project
        P = project.load(s["project"])
        t = next(t for t in P.tracks if t["index"] == source["track"])
        cache = os.path.join(P.dir, "gp_export_cache")
        transcribe.run(s["project"], cache, [t["index"]], roles={t["index"]: k["profile"]}, log=log)
        notes = json.load(open(os.path.join(cache, f'{t["index"]}.json'), encoding="utf-8"))["notes"]
        buf, t0 = transcribe.render(P.dir, t["items"])
        what = f"multitrack track {t['name']!r}"
        # project time = score time for a score written from this project (exact, unless bars were added or
        # removed in Guitar Pro since); through the song's recording and its sync otherwise (follows the
        # score as it is now). Both possible: the one agreeing best with the score's other tracks.
        cands = [("project", 0.0)] if s.get("made_from") == "project" else []
        if st["audio"]:
            import add_backing
            log("matching the multitrack with the song's recording...")
            off, why = add_backing.match_offset(s["project"], s["audio"])
            if off is not None:
                need_sync()
                cands.append(("audio", off))
            elif not cands:
                raise ValueError(f"cannot place the multitrack on this score: {why}")
        elif not cands:
            raise ValueError("this score was not written from the multitrack and the song has no audio to match "
                             "them: add the song's audio first")
    else:
        need_sync()
        if source.get("stem"):
            if not separate.cached(s["audio"]):
                log("separating the instruments...")
                library.separate_song(s)
            path = separate.cached(s["audio"])[k["stem"]]
            shift, what = 0.0, f"the separated {k['stem']} of the song"
        else:
            path = source["file"]
            shift = source.get("offset")
            if shift is None:
                stems = separate.cached(s["audio"]) or {}
                ref = stems.get(k["stem"]) or s["audio"]
                log(f"matching {_names(path)} with the song's audio...")
                shift = file_offset(path, ref, log)
                if shift is None:
                    log("assuming the file starts with the song's audio (offset 0)")
                    shift = 0.0
                else:
                    log(f"offset {shift:+.3f}s")
            what = _names(path)
        notes = transcribe_file(path, kind, log)
        buf, t0 = load_mono(path, transcribe.SR), 0.0
        cands = [("audio", shift)]

    if kind == "bass" and buf is not None:
        log(f"octave check: {octave_fix(notes, buf, t0, k['lo'])} notes moved down")
    ons = onsets(buf, t0) if buf is not None else []
    best = None
    for base, shift in cands:
        pl = Placer(s, base)
        placed = pl.place([dict(n, start=n["start"] + shift, end=n["end"] + shift) for n in notes])
        fit = pl.fit(placed)
        if len(cands) > 1:
            log(f"placed {'with the score tempo' if base == 'project' else 'through the audio sync'}: "
                f"{fit:.0%} agreement with the other tracks")
        if best is None or fit > best[0] + 0.02:  # the project tempo (first, exact) unless clearly worse
            best = (fit, pl, placed, shift)
    _, pl, placed, shift = best
    line = clean_line(placed, kind, pl.onset_slots([t + shift for t in ons]))
    if not line:
        raise ValueError(f"no {kind} notes found in {what} over the score's bars")
    bars_with = {next(i for i, (b0, b1) in enumerate(pl.g.bar_slots) if b0 <= n["s"] < b1) for n in line}
    sparse = len(bars_with) < 0.4 * len(pl.g.bar_slots)
    if sparse:
        log(f"WARNING: {what} only plays in {len(bars_with)} of the {len(pl.g.bar_slots)} bars: if the "
            "instrument was recorded on several tracks/files, choose them all (they are mixed)")
    backup = os.path.splitext(s["score"])[0] + f".before-{kind}.gp"
    if not os.path.exists(backup):
        shutil.copy2(s["score"], backup)
    _, ti = insert_track(s["score"], line, kind, name, replace=replace)
    msg = (f"{len(line)} notes from {what} added as the track {name or k['name']!r} (track {ti + 1}); "
           f"original kept as {os.path.basename(backup)}")
    log(msg)
    return {"msg": msg, "notes": len(line), "bars": len(bars_with), "of": len(pl.g.bar_slots), "sparse": sparse}


def _grid(s):
    import project
    return project.song_grid_path(s["audio"]) if s.get("audio") else ""
