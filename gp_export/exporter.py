"""The whole export as one function, shared by export_gp.py (command line) and gui.py (window).

    exporter.export(project_path, ["Song.gp", "Song.musicxml"], sel=[3, 7], groups=[("Chant", [12, 13])],
                    roles={7: "bass"}, tempo="auto", sections={3: "Intro"}, backing=[20, 21])

Tracks are 0-based indices of project.load(project_path).tracks. Errors raise SystemExit with a
message (as the command line always did).
"""
import os, re, shutil, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import json
import numpy as np
import project, transcribe, build_gp, drums_audio, harmony, drummap

OUT_EXT = (".gp", ".gp5") + build_gp.XML_EXT + (".pdf",)
ROLES = ("drums", "bass", "gtr_heavy", "gtr_clean", "gtr_solo", "chords", "vocal", "keys")


def is_audio_drum_folder(trs, t, roles=None):
    """A folder track of drum mics (audio only), named drum/batterie or given the drums role; or the drum
    stem of a separated song."""
    if t.get("stem") == "drums":
        return True
    if not t["is_folder"]:
        return False
    if (roles or {}).get(t["index"]) != "drums" and not re.search(r"drum|batterie", t["name"], re.I):
        return False
    kids = build_gp.expand_selection(trs, [t["index"]])
    return not any(i.get("src_type") == "MIDI" for k in kids for i in k["items"])


def song_grid(proj_path, cache, bpm=None):
    """Tempo and bar lines of a finished song (4/4 played to a steady beat): beat phase from the beat
    tracking, downbeat = the beat with the most kicks and crashes and the fewest snares (works for a
    backbeat and for half-time); the song
    is then delayed (project.song_grid_path, applied by project.load) so that this downbeat falls on a
    bar line. Returns the BPM."""
    import tempo as tempo_mod
    try:
        d = tempo_mod.detect(proj_path)
        tempo_mod.report(d)
    except SystemExit:
        if bpm is None:
            raise
        d = None  # too short for the beat tracking: beat phase from the drum hits below
    if bpm is None:
        b = d["bpm"]
        bpm = float(round(b)) if abs(b - round(b)) < 0.15 else round(b, 1)
    period = 60.0 / bpm
    P = project.load(proj_path)
    old = P.info.get("song_shift", 0.0)
    drums = next((t["index"] for t in P.tracks if t.get("stem") == "drums"), None)
    phase = d["offset"] % period if d else 0.0
    if drums is not None:
        notes = json.load(open(drums_audio.run(proj_path, cache, drums), encoding="utf-8"))["notes"]
        if d is None and notes:  # circular mean of the hits on the beat period
            a = np.array([n["start"] for n in notes]) / period * 2 * np.pi
            phase = float(np.angle(np.exp(1j * a).mean()) / (2 * np.pi) * period) % period
        hits = {g: np.array([n["start"] for n in notes if n["pitch"] in ps])
                for g, ps in (("kick", (35, 36)), ("snare", (37, 38, 40)), ("crash", (49, 57, 55, 52)))}

        def score(phi):  # hits on the first beat of the bar: kicks and crashes yes, snares no
            def on_one(ts):
                b = (ts - phi) / period
                ok = np.abs(b - np.round(b)) < 0.2
                return int((np.round(b[ok]).astype(int) % 4 == 0).sum())
            return on_one(hits["kick"]) - on_one(hits["snare"]) + 3 * on_one(hits["crash"])
        phase = max((phase + k * period for k in range(4)), key=score)
    bar = 4 * period
    shift = round((old + (-phase) % bar) % bar, 4)
    with open(project.song_grid_path(proj_path), "w", encoding="utf-8") as f:
        json.dump({"bpm": bpm, "shift": shift}, f)
    project._load.cache_clear()
    print(f"song grid: {bpm:g} BPM, first downbeat at {(phase - old) % bar:.3f} s of the song, delayed by {shift:.3f} s")
    return bpm


def detect_tempo(proj_path):
    import tempo
    d = tempo.detect(proj_path)
    tempo.report(d)
    b = d["bpm"]
    return float(round(b)) if abs(b - round(b)) < 0.15 else round(b, 1)


def export(proj_path, outs, sel=(), groups=(), chord_specs=(), harmony_idxs=None, tempo=None,
           sections=None, clean_bass=False, drum_map=None, cache=None, roles=None, backing=None,
           backing_name=None, force=False, rhythm=True, lyrics=None, lang="en"):
    """outs: output paths (.gp, .gp5, .musicxml, .mxl). sel: track indices (folders expanded; an
    audio drum folder goes to drums_audio). groups: [(name, [indices])] written as one track.
    chord_specs: [(name, [indices])] written as strummed chords; the chords are detected from
    harmony_idxs (default: the chord tracks) + the bass tracks. tempo: None (project), BPM or "auto".
    sections: {bar: name} replacing the project markers. roles: {index: kind} (see ROLES).
    backing: track indices mixed into the Guitar Pro 8 audio track of each .gp output.
    rhythm: make the transcribed parts' rhythm consistent (drums, repeated bars; rhythm.py).
    A .pdf output is a one-page song sheet (onepager.py): it always detects the chords (from
    harmony_idxs, else the chord tracks, else every exported track but drums, vocals and bass) and
    takes the structure from `sections`, else the project markers, else sections.propose; lyrics =
    its text ("[Section]" lines place each part), lang = "en" / "fr" for its labels."""
    outs = list(outs)
    roles = dict(roles or {})
    if not outs:
        sys.exit("no output file")
    for o in outs:
        if not o.lower().endswith(OUT_EXT):
            sys.exit(f"unknown output format {o!r}: use .gp, .gp5, .musicxml, .mxl or .pdf")
        if os.path.exists(o) and not force:
            sys.exit(f"{o} already exists (use --force to overwrite)")
    P = project.load(proj_path)
    trs = P.tracks
    cache = cache or os.path.join(P.dir, "gp_export_cache")
    if project.is_song(proj_path):  # a finished song: tempo + bar lines from its drums
        tempo = song_grid(proj_path, cache, None if tempo in (None, "auto") else float(tempo))
        P = project.load(proj_path)
        trs = P.tracks
    elif tempo == "auto":
        tempo = detect_tempo(proj_path)
        print(f"using --tempo {tempo:g}")
    elif tempo is not None:
        tempo = float(tempo)
    elif os.path.isdir(proj_path) and not P.info.get("tempo_source"):
        print("WARNING: stems folder without a MIDI file: tempo 120 assumed (use --tempo BPM or --tempo auto)")

    for i, k in roles.items():
        if k == "drums" and not trs[i]["is_folder"] and trs[i].get("stem") != "drums" and \
                not any(it.get("src_type") == "MIDI" for it in trs[i]["items"]):
            print(f"WARNING: role drums ignored for the audio track {trs[i]['name']!r}: only MIDI tracks and "
                  "folders of drum mics can be written as drums")
    sel_tracks, drum_groups, drum_folders = [], [], []
    for i in sel:
        if is_audio_drum_folder(trs, trs[i], roles):
            drum_groups.append((trs[i]["name"], [i]))
        else:
            sel_tracks.append(i)
    groups = drum_groups + list(groups)  # drums first, as in the command-line order
    for _, idxs in groups:
        drum_folders += [i for i in idxs if is_audio_drum_folder(trs, trs[i], roles)]

    sheets = [o for o in outs if o.lower().endswith(".pdf")]
    scores = [o for o in outs if o not in sheets]
    audio = []
    group_tracks = [trs[i] for _, idxs in groups for i in idxs if i not in drum_folders]
    for t in build_gp.expand_selection(trs, sel_tracks) + group_tracks:
        its = t["items"]
        if not any(i.get("src_type") == "MIDI" and not i["mute"] for i in its) and any(i.get("file") for i in its):
            audio.append(t["index"])
    if audio and scores:
        print("transcribing audio tracks:", audio, flush=True)
        transcribe.run(proj_path, cache, audio, roles={i: k for i, k in roles.items() if k != "drums"})
    for i in drum_folders if scores else ():
        drums_audio.run(proj_path, cache, i)

    bpm = tempo or P.info["tempo"]
    chord_tracks, labels = [], None
    exported = [t["index"] for t in build_gp.expand_selection(trs, sel_tracks)] + [i for _, ix in groups for i in ix]
    if chord_specs or clean_bass or sheets:
        bass = [i for i in exported if roles.get(i) == "bass"
                or (i not in roles and re.search(r"bass|basse", trs[i]["name"], re.I))]
        chord_idxs = [i for _, ix in chord_specs for i in ix]
        harm = list(harmony_idxs) if harmony_idxs else chord_idxs
        if not harm and sheets:
            harm = sheet_sources(trs, exported, drum_folders, roles, bass)
            if not harm:
                sys.exit("the one-pager needs chords: export at least one guitar, keys or other harmony track "
                         "(or tick one in the Chords column)")
        if harm:
            print("detecting chords from", [trs[i]["name"] for i in harm], "+ bass", [trs[i]["name"] for i in bass], flush=True)
            labels, _ = harmony.detect(proj_path, harm, bass, bpm, chord_idxs)
            prog = []
            for k in range(0, len(labels), 4):
                bar = " ".join(dict.fromkeys(labels[k:k + 4]))
                prog.append(f"{k // 4 + 1}:{bar}")
            print("chords per bar:", " | ".join(prog))
        bars = None
        if rhythm:
            info = dict(P.info)
            if tempo:
                info["tempo"], info["tempo_points"] = float(tempo), []
            end_s = max((i["position"] + i["length"] for t in trs for i in t["items"]), default=0.0)
            bars = [(m["s0"], m["s1"]) for m in build_gp.build_measures(info, end_s * info["tempo"] / 60.0 + 1)]
        anchors = drum_slots(P, cache, exported, drum_folders, roles, bpm) if rhythm else set()
        for name, ix in chord_specs:
            ons = harmony.strums(proj_path, ix, bpm, build_gp.SLOTS_PER_QN, bars=bars, anchors=anchors)
            chord_tracks.append((name, harmony.chord_events(labels, build_gp.SLOTS_PER_QN, ons)))

    if sheets:
        write_sheets(sheets, P, proj_path, exported, tempo, sections, labels, lyrics, lang)
    if not scores:
        return {"outputs": outs, "bpm": bpm}
    gp7 = [o for o in scores if o.lower().endswith(".gp")]
    tmp = {o: os.path.splitext(o)[0] + ".tmp.gp5" for o in gp7}
    build_gp.run(proj_path, cache, [tmp.get(o, o) for o in scores], sel_tracks, drum_map=drum_map, tempo=tempo,
                 sections=sections, groups=groups, chord_tracks=chord_tracks, chord_labels=labels,
                 clean_bass=clean_bass, roles={i: k for i, k in roles.items() if k != "chords"},
                 gp7_outs=list(tmp.values()), rhythm_fix=rhythm)
    try:
        for o in gp7:
            to_gp7(tmp[o], o)
    finally:
        for t in tmp.values():
            if os.path.exists(t):
                os.remove(t)
    if backing and gp7:
        import add_backing
        for o in gp7:
            add_backing.add(o, proj_path, list(backing), name=backing_name, out=o, replace=True)
    return {"outputs": outs, "bpm": bpm}


def sheet_sources(trs, exported, drum_folders, roles, bass):
    """Default chord sources of a one-pager: the exported tracks that are neither drums, vocals nor
    bass (and have audio or MIDI)."""
    out = []
    for i in exported:
        t = trs[i]
        if i in drum_folders or i in bass or not t["items"] or t["is_folder"]:
            continue
        if any(i in build_gp.expand_selection(trs, [f]) and i != f for f in drum_folders):
            continue  # a mic of an audio drum folder
        kind = roles.get(i)
        if kind is None:
            kind = "drums" if (any(it.get("src_type") == "MIDI" for it in t["items"]) and drummap.is_drum_track(t)) \
                else transcribe.guess_kind(t["name"])
        if kind not in ("drums", "vocal", "bass"):
            out.append(i)
    return out


def sheet_sections(P, measures, tempo, sections, exported, proj_path):
    """{bar: name} for a one-pager: the given sections, else the project markers (each on the bar it
    falls in), else a proposal from sections.propose."""
    if sections:
        return dict(sections), "sections given"
    bpm = tempo or P.info["tempo"]
    starts = [m["qn"] for m in measures]
    out = {}
    for t, name in P.info.get("markers") or []:
        qn = t * bpm / 60.0
        k = min(range(len(starts)), key=lambda k: abs(starts[k] - qn)) if starts else 0
        if abs(starts[k] - qn) > measures[k]["len"] / 2 and starts[k] > qn and k > 0:
            k -= 1
        out.setdefault(k + 1, name)
    if out:
        return out, "project markers"
    import sections as S
    print("no sections nor markers: proposing a structure (sections.propose)", flush=True)
    return S.propose(proj_path, exported, tempo), "proposed automatically"


def write_sheets(paths, P, proj_path, exported, tempo, sections, labels, lyrics, lang):
    import onepager
    info = dict(P.info)
    if tempo:
        info["tempo"], info["tempo_points"] = float(tempo), []
    end_s = max((i["position"] + i["length"] for t in P.tracks for i in t["items"]), default=0.0)
    measures = build_gp.build_measures(info, max(len(labels or []), end_s * info["tempo"] / 60.0))
    while measures and measures[-1]["qn"] >= len(labels or []):  # no bars after the music
        measures.pop()
    secs, origin = sheet_sections(P, measures, tempo, sections, exported, proj_path)
    print(f"one-pager structure: {origin}")
    for p in paths:
        onepager.write(p, P.name, info, measures, labels or [], secs, lyrics, bpm=info["tempo"], lang=lang,
                       origin=origin)


def drum_slots(P, cache, exported, drum_folders, roles, bpm):
    """16th-note slots of the drum hits of the export (audio drum folders from their cache, MIDI drum
    tracks from the project), used to place ambiguous strums."""
    S = build_gp.SLOTS_PER_QN
    out = set()
    for i in drum_folders:
        try:
            notes = json.load(open(os.path.join(cache, f"{i}.json"), encoding="utf-8"))["notes"]
        except (OSError, ValueError, KeyError):
            continue
        out |= {round(n["start"] * bpm / 60.0 * S) for n in notes}
    for i in exported:
        t = P.tracks[i]
        if any(it.get("src_type") == "MIDI" for it in t["items"]) and                 (roles.get(i) == "drums" or (i not in roles and drummap.is_drum_track(t))):
            out |= {round(n["start"] * S) for n in build_gp.midi_notes(t["items"], bpm)}
    return out


def run_node(script, *args):
    """Run one of the alphaTab scripts of gp_export/gp7 with Node.js (bundled, else the PATH one)."""
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gp7")
    bundled = os.path.join(here, "node.exe" if os.name == "nt" else "node")  # shipped by the installer / .app
    node = bundled if os.path.exists(bundled) else shutil.which("node")
    if not node:
        sys.exit("reading and writing .gp needs Node.js (https://nodejs.org)")

    def run(cmd):
        r = subprocess.run(cmd, cwd=here, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.stdout.strip():
            print(r.stdout.strip())
        if r.returncode:
            sys.exit(f"{os.path.basename(cmd[0])} failed:\n{r.stderr.strip()}")
    if not os.path.isdir(os.path.join(here, "node_modules", "@coderline", "alphatab")):
        print("installing alphaTab (npm ci, first use only)...", flush=True)
        run([shutil.which("npm") or "npm", "ci", "--no-audit", "--no-fund"])
    run([node, os.path.join(here, script)] + [os.path.abspath(a) for a in args])


def to_gp7(src, dst):
    """GP5 -> Guitar Pro 7/8 .gp through alphaTab (Node.js, gp_export/gp7)."""
    run_node("gp5togp.mjs", src, dst)
    import gpif
    sc = gpif.Score(dst)  # re-read to make sure the file is well-formed
    print(f"written {dst} (Guitar Pro 7/8): {len(sc.root.find('Tracks').findall('Track'))} tracks")
