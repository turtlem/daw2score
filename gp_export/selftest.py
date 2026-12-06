"""End-to-end check of an installation: builds a tiny stems folder (MIDI drums + a synthetic bass
recording) and exports it to .gp and .musicxml, which exercises basic-pitch, librosa, alphaTab and Node;
then the player side: reads the .gp back (alphaTab dump), separates the audio (Demucs ONNX) and syncs
the score on it.

    Riffdesk.exe --selftest REPORT.txt         (installed build; the exit code is 0 when everything works)
    uv run python gp_export/selftest.py
"""
import os, sys, tempfile, time, traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

MODULES = ("project", "exporter", "transcribe", "build_gp", "musicxml", "sections", "tempo", "harmony",
           "drums_audio", "add_backing", "clean_bass", "bass_fix", "gpif", "dawproject", "drummap", "rhythm", "onepager",
           "appinfo", "separate", "score", "align", "merge", "player", "library", "cloud", "account", "sheet", "lyrics", "updates", "theme", "gpedit", "stretch", "syncedit")


def make_stems(d, bpm=120):
    import numpy as np, soundfile as sf, mido
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr += [mido.MetaMessage("track_name", name="Drums"), mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm)),
           mido.MetaMessage("time_signature", numerator=4, denominator=4)]
    for beat in range(16):  # 4 bars: kick on 1/3, snare on 2/4, hats on 8ths
        tr.append(mido.Message("note_on", channel=9, note=36 if beat % 2 == 0 else 38, velocity=100, time=0))
        tr.append(mido.Message("note_on", channel=9, note=42, velocity=80, time=0))
        tr.append(mido.Message("note_off", channel=9, note=36 if beat % 2 == 0 else 38, velocity=0, time=240))
        tr.append(mido.Message("note_off", channel=9, note=42, velocity=0, time=0))
        tr.append(mido.Message("note_on", channel=9, note=42, velocity=70, time=0))
        tr.append(mido.Message("note_off", channel=9, note=42, velocity=0, time=240))
    mid.save(os.path.join(d, "Drums.mid"))
    sr, spb = 44100, 60.0 / bpm
    out = np.zeros(int(sr * spb * 16) + sr, np.float32)
    for k, f in enumerate([55.0, 55.0, 73.42, 82.41] * 4):  # A1 A1 D2 E2, one note per beat
        t = np.arange(int(sr * spb * 0.9)) / sr
        note = sum(np.sin(2 * np.pi * f * h * t) / h for h in (1, 2, 3)) * np.exp(-3 * t)
        a = int(k * spb * sr)
        out[a:a + len(note)] += 0.3 * note.astype(np.float32)
    sf.write(os.path.join(d, "Bass.wav"), out, sr)


def make_mix(stems, d, bpm=120):
    """The song as a recording: the bass + noise-burst drums where the MIDI drums play (kick/snare on
    beats, hats on 8ths)."""
    import numpy as np, soundfile as sf
    bass, sr = sf.read(os.path.join(stems, "Bass.wav"), dtype="float32")
    rng = np.random.default_rng(0)
    out = bass.copy()
    spb = 60.0 / bpm
    for k in range(32):
        a = int(k * spb / 2 * sr)
        n = int(0.08 * sr)
        hit = rng.standard_normal(n).astype(np.float32) * np.exp(-np.arange(n) / (0.012 * sr))
        out[a:a + n] += (0.5 if k % 2 == 0 else 0.15) * hit[:len(out) - a]
    p = os.path.join(d, "Song mix.wav")
    sf.write(p, np.clip(out, -1, 1), sr)
    return p


def play_check(say, gp, wav, d):
    """Player side on the exported song: score dump, separation of the bass recording, sync."""
    import numpy as np, separate, align, merge
    from score import Score
    t0 = time.time()
    sc = Score(gp)
    if len(sc.bars) < 4 or not sc.timeline:
        raise RuntimeError(f"{gp}: {len(sc.bars)} bars read back")
    merge.merge(sc)
    say(f"ok   score read back: {len(sc.tracks)} tracks, {len(sc.bars)} bars ({time.time() - t0:.1f}s)")
    if not separate.model_path():
        raise RuntimeError("separation model missing (gp_export/models)")
    t0 = time.time()
    st = separate.stems(wav)  # cached next to the mix, reused by the song export below
    lv = {k: float(np.sqrt(np.mean(separate.load_audio(p) ** 2))) for k, p in st.items()}
    if max(lv, key=lv.get) != "bass":
        raise RuntimeError(f"separation: loudest stem {max(lv, key=lv.get)}, expected bass ({lv})")
    say(f"ok   separation into {len(st)} stems ({time.time() - t0:.1f}s)")
    t0 = time.time()
    pts = align.align(sc, {"mix": wav}, progress=lambda m: None)
    pts = align.refine(sc, pts, align._onsets({"mix": wav}))
    sc.set_alignment(pts)
    drift = max(abs(t - sc.tempo_sec(sc.timeline[k]["start"])) for k, t in pts)
    if drift > 0.2:  # the synthetic song is exactly at its tempo from time 0
        raise RuntimeError(f"sync: bar starts off by up to {drift:.2f}s: {pts}")
    say(f"ok   sync on the audio, max bar error {drift * 1000:.0f} ms ({time.time() - t0:.1f}s)")
    # the audio song -> score chain: separated stems, tempo + bar lines from the drums, drum stem hits
    import exporter, project
    t0 = time.time()
    out = os.path.join(d, "Song from audio.gp")
    trs = project.load(wav).tracks
    idx = {t.get("stem"): t["index"] for t in trs}
    exporter.export(wav, [out], groups=[("Drums", [idx["drums"]]), ("Bass", [idx["bass"]])], tempo=120,  # 10 s: too short to detect
                    force=True)
    sc = Score(out)
    bpm = sc.sync[0][2]
    drums = sum(len(bt["notes"]) for t in sc.tracks if t.get("percussion") for bar in t["bars"] for v in bar for bt in v)
    if abs(bpm - 120) > 1 or len(sc.tracks) != 2 or drums < 10:
        raise RuntimeError(f"song export: {bpm} BPM, {len(sc.tracks)} tracks, {drums} drum notes")
    say(f"ok   score from the audio song: {bpm:g} BPM, {drums} drum notes ({time.time() - t0:.1f}s)")
    import sheet
    pdf = sheet.write(out, os.path.join(d, "sheet.pdf"), lyrics="[A]\nla la la")
    if os.path.getsize(pdf) < 2000:
        raise RuntimeError("song sheet")
    say("ok   song sheet from the score (.pdf)")
    import lyrics, faster_whisper, ctranslate2  # noqa: F401 - bundled for the lyrics recognition
    rec = [{"words": [["Hello", 1.0, 1.2], ["dark", 1.3, 1.5], ["ness", 1.5, 1.6], ["my", 2.0, 2.1],
                      ["old", 2.2, 2.3], ["friend", 2.4, 2.6], ["I've", 4.0, 4.1], ["come", 4.2, 4.4]]}]
    st = lyrics.align_text(lyrics.text_lines("[A]\nHello darkness my old friend\nI've come to talk"), rec)
    if st != [1.0, 4.0]:
        raise RuntimeError(f"lyrics alignment {st}")
    say(f"ok   lyrics: typed text aligned on recognized words (CTranslate2 {ctranslate2.__version__})")
    import stretch  # practice: 75 % speed, 2 semitones up on a 440 Hz tone
    sr = 44100
    tone = (0.3 * np.sin(2 * np.pi * 440 * np.arange(sr * 2) / sr) * 32767).astype(np.int16)
    s = stretch.Stretcher([np.stack([tone, tone], 1)], sr, 0.75, 2)
    y = np.concatenate([s.hop()[1] for _ in range(400) if not s.done()])
    seg = y[sr // 2:sr // 2 + 16384, 0]
    f = np.argmax(np.abs(np.fft.rfft(seg * np.hanning(len(seg))))) * sr / len(seg)
    if abs(len(y) / sr - 2 / 0.75) > 0.15 or abs(f - 493.9) > 4:
        raise RuntimeError(f"speed/transpose: {len(y) / sr:.2f}s, {f:.0f} Hz")
    say(f"ok   practice speed 75 % + 2 semitones ({f:.0f} Hz, {len(y) / sr:.2f}s)")
    import library
    lib = library.Library(os.path.join(d, "library.json"))
    pid = lib.new_playlist("Test")
    sid = lib.add_path(wav, pid)
    lib.update(sid, score=out)
    lib.save()
    lib = library.Library(os.path.join(d, "library.json"))
    st = library.status(lib.songs[sid])
    if lib.songs_of(pid) != [sid] or not (st["audio"] and st["score"] and st["stems"]):
        raise RuntimeError(f"library: {lib.songs_of(pid)} {st}")
    say("ok   library: song with audio + score in a playlist, saved and read back")
    import align as align_mod
    align_mod.save(out, wav, pts)
    pkg = library.export_playlist(lib, pid, os.path.join(d, "Test.riffdesk"), stems=True, progress=lambda m: None)
    mem = library.Library(os.path.join(d, "member.json"))
    pid2, _ = library.import_playlist(mem, pkg, os.path.join(d, "member"), progress=lambda m: None)
    s2 = mem.songs[mem.songs_of(pid2)[0]]
    st = library.status(s2)
    if not all(st[k] for k in ("audio", "score", "stems", "synced")) or not align_mod.load(s2["score"], s2["audio"]):
        raise RuntimeError(f"shared playlist read back: {st}")
    say(f"ok   shared playlist (.riffdesk, {os.path.getsize(pkg) / 1e6:.1f} MB) opened with score, audio, stems, sync")
    import cloud  # band sync: no server here, only the local side (what a playlist holds, its change detection)
    d1 = cloud.digest(mem, mem.playlist(pid2))
    mem.playlist(pid2)["name"] += " 2"
    d2 = cloud.digest(mem, mem.playlist(pid2))
    if d1 == d2 or d2 != cloud.digest(mem, mem.playlist(pid2)):
        raise RuntimeError("cloud digest")
    say("ok   band playlist change detection")


def run(report=None):
    lines, ok = [], True

    def say(s):
        lines.append(s)
        print(s, flush=True)
    from version import __version__
    say(f"Riffdesk {__version__} self-test, python {sys.version.split()[0]}, frozen={getattr(sys, 'frozen', False)}")
    for m in MODULES:
        try:
            __import__(m)
            say(f"ok   import {m}")
        except Exception:  # noqa: BLE001
            ok = False
            say(f"FAIL import {m}\n{traceback.format_exc()}")
    if ok:
        try:
            import exporter, project
            with tempfile.TemporaryDirectory() as d:
                stems = os.path.join(d, "Song")
                os.makedirs(stems)
                make_stems(stems)
                P = project.load(stems)
                idx = {t["name"]: t["index"] for t in P.tracks}
                outs = [os.path.join(d, "Song.gp"), os.path.join(d, "Song.musicxml")]
                t0 = time.time()
                exporter.export(stems, outs, groups=[("Drums", [idx["Drums"]]), ("Bass", [idx["Bass"]])],
                                roles={idx["Bass"]: "bass"}, backing=[idx["Bass"]])  # + MP3 audio track
                for o in outs:
                    if not os.path.getsize(o):
                        raise RuntimeError(f"{o} is empty")
                say(f"ok   export .gp (with audio track) + .musicxml ({time.time() - t0:.1f}s)")
                import onepager  # the song has no harmony track: render a sheet from given chords (reportlab)
                pdf = os.path.join(d, "Song.pdf")
                onepager.write(pdf, "Song", P.info, [{"qn": 4 * k, "len": 4, "num": 4, "den": 4} for k in range(8)],
                               ["G"] * 8 + ["C"] * 8 + ["D"] * 16, {1: "Verse", 5: "Chorus"}, "[Chorus]\nla la",
                               lang="fr")
                if not open(pdf, "rb").read(5) == b"%PDF-":
                    raise RuntimeError(f"{pdf} is not a PDF")
                say("ok   one-pager .pdf")
                play_check(say, outs[0], make_mix(stems, d), d)
        except BaseException:  # noqa: BLE001 - SystemExit included
            ok = False
            say(f"FAIL export\n{traceback.format_exc()}")
    say("SELFTEST OK" if ok else "SELFTEST FAILED")
    if report:
        with open(report, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    return ok


if __name__ == "__main__":
    sys.exit(0 if run(sys.argv[1] if len(sys.argv) > 1 else None) else 1)
