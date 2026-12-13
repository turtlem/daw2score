"""Embed a mix of REAPER tracks (e.g. stems) as the Guitar Pro 8 audio track ("backing track") of a .gp file.

usage: add_backing.py <score.gp> <project.rpp> <rpp track name> [...] [--out OUT.gp] [--replace]

GP8 supports a single audio track per file, so the named tracks are summed into one stereo 44.1 kHz
MP3 rendered from project time 0 (= start of bar 1), stored as Content/Assets/backing-track.mp3.
Sync points are written at the first and last bar (constant tempo; the audio is already aligned).
GPIF structure follows alphaTab's GpifWriter (BackingTrack after MasterTrack, Assets after MasterBars).
Without --out the input is overwritten after writing <name>.before-backing.gp.
"""
import argparse, io, os, shutil, sys, tempfile, zipfile
import numpy as np
import soundfile as sf
from lxml import etree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpif, project

SR = 44100  # GP sync frame offsets are always in 44.1 kHz frames
ASSET = "Content/Assets/backing-track.mp3"
CHANNEL_STRIP = "0.500000 0.500000 0.500000 0.500000 0.500000 0.500000 0.500000 0.500000 0.500000 " \
                "0.000000 0.500000 0.500000 0.800000 0.500000 0.500000 0.500000"


def render_stereo(proj_dir, tracks, end_s):
    out = np.zeros((int(end_s * SR) + 1, 2), dtype=np.float32)
    cache = {}
    for t in tracks:
        for it in t["items"]:
            if it["mute"] or not it.get("file"):
                continue
            path = it["file"] if os.path.isabs(it["file"]) else os.path.join(proj_dir, it["file"])
            if path not in cache:
                x, sr = sf.read(path, dtype="float32", always_2d=True)
                if x.shape[1] == 1:
                    x = np.repeat(x, 2, axis=1)
                x = x[:, :2]
                if sr != SR:
                    import soxr
                    x = soxr.resample(x, sr, SR).astype(np.float32)
                cache[path] = x
            src = cache[path]
            n = int(it["length"] * SR)
            idx = int(it["soffs"] * SR) + (np.arange(n) * (it["playrate"] or 1.0)).astype(np.int64)
            if it["loop"]:
                idx %= len(src)
            ok = idx < len(src)
            o = int(it["position"] * SR)
            n_fit = max(0, min(n, len(out) - o))
            seg = np.zeros((n, 2), dtype=np.float32)
            seg[ok] = src[idx[ok]]
            out[o:o + n_fit] += seg[:n_fit]
    peak = float(np.abs(out).max())
    if peak > 0.99:
        out *= 0.99 / peak
    return out, peak


def el(parent, tag, text=None, cdata=False, **attrs):
    e = etree.SubElement(parent, tag, **attrs)
    if text is not None:
        e.text = etree.CDATA(text) if cdata else text
    return e


def sync_point(parent, bar, frame, tempo, visible):
    a = el(parent, "Automation")
    el(a, "Type", "SyncPoint"); el(a, "Linear", "false"); el(a, "Bar", str(bar))
    el(a, "Position", "0"); el(a, "Visible", "true" if visible else "false")
    v = el(a, "Value")
    el(v, "BarIndex", str(bar)); el(v, "BarOccurrence", "0")
    el(v, "ModifiedTempo", f"{tempo:g}"); el(v, "OriginalTempo", f"{tempo:g}")
    el(v, "FrameOffset", str(frame))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("score"); ap.add_argument("project"); ap.add_argument("tracks", nargs="+")
    ap.add_argument("--name", help="audio track name shown in Guitar Pro")
    ap.add_argument("--out"); ap.add_argument("--replace", action="store_true")
    a = ap.parse_args()
    add(a.score, a.project, a.tracks, name=a.name, out=a.out, replace=a.replace)


def project_mix(P):
    """Mono 44.1 kHz render of every audio track of a loaded project (MIDI tracks are silent)."""
    trs = [t for t in P.tracks if any(i.get("file") and not i["mute"] for i in t["items"])]
    if not trs:
        return None
    end = max(i["position"] + i["length"] for t in trs for i in t["items"] if not i["mute"])
    mix, _ = render_stereo(P.dir, trs, end)
    return mix.mean(1)


def match_offset(proj_path, audio_path, max_lag=120.0, windows=8, win=10.0):
    """Where the project's time 0 falls in a recording of the same song (its master): offset in seconds,
    audio time = project time + offset. Coarse cross-correlation of the whole project mix at 2 kHz, then
    sample-accurate on `windows` windows of `win` s; they must agree within MAX_SPREAD (else the master
    is another edit or runs at another speed: None is returned with the reason)."""
    import soxr
    from scipy.signal import fftconvolve
    from separate import load_audio
    P = project.load(proj_path)
    m = project_mix(P)
    if m is None:
        return None, "no audio track in the project"
    y = load_audio(audio_path)
    y = y.mean(0) if y.ndim == 2 else y
    import separate
    if separate.SR != SR:
        y = soxr.resample(y, separate.SR, SR)
    return match_signals(m.astype(np.float32), y.astype(np.float32), max_lag, windows, win)


def match_signals(m, y, max_lag=120.0, windows=8, win=10.0):
    """Where `m` (mono 44.1 kHz) starts in `y` (same): offset in seconds (y time = m time + offset), or
    (None, reason). See match_offset."""
    import soxr
    from scipy.signal import fftconvolve
    R = 2000
    a, b = soxr.resample(m, SR, R), soxr.resample(y, SR, R)
    c = fftconvolve(b, a[::-1], mode="full")
    lags = (np.arange(len(c)) - (len(a) - 1)) / R
    c[np.abs(lags) > max_lag] = 0
    coarse = lags[int(np.argmax(c))]
    o = int(round(coarse * SR))
    lo, hi = max(0, -o), min(len(m), len(y) - o)  # project samples that exist in the audio
    found = []
    for k in range(windows):
        s0 = lo + int((hi - lo - win * SR) * (k + 0.5) / windows)
        A = m[s0:s0 + int(win * SR)]
        if s0 < lo or len(A) < win * SR or A @ A < 1e-6:
            continue
        best = (-1.0, 0)
        for d in range(-int(0.03 * SR), int(0.03 * SR) + 1, 4):  # +-30 ms, refined below
            B = y[s0 + o + d:s0 + o + d + len(A)]
            if s0 + o + d >= 0 and len(B) == len(A):
                v = float(A @ B) / float(np.sqrt((A @ A) * (B @ B)) + 1e-12)
                best = max(best, (v, d))
        for d in range(best[1] - 4, best[1] + 5):
            B = y[s0 + o + d:s0 + o + d + len(A)]
            if s0 + o + d >= 0 and len(B) == len(A):
                v = float(A @ B) / float(np.sqrt((A @ A) * (B @ B)) + 1e-12)
                best = max(best, (v, d))
        if best[0] >= MIN_CORR:
            found.append(((o + best[1]) / SR, best[0]))
    if len(found) < 2:
        return None, f"the recording does not match the project mix ({len(found)} matching windows)"
    offs = np.array([f[0] for f in found])
    med = float(np.median(offs))
    good = offs[np.abs(offs - med) <= AGREE]
    if len(good) < max(2, (len(found) + 1) // 2):  # most windows must give the same offset
        return None, (f"the offset changes along the song ({(offs.max() - offs.min()) * 1000:.0f} ms): another "
                      "edit or speed")
    off = float(np.mean(good))
    print(f"master offset {off:+.3f}s (project time 0 -> audio {off:.3f}s), {len(good)}/{windows} windows agree "
          f"within {(good.max() - good.min()) * 1000:.1f} ms, correlation {np.median([f[1] for f in found]):.2f}")
    return off, None


MIN_CORR = 0.08  # normalized correlation of a 10 s window of the project mix with the master
AGREE = 0.005    # s, windows within this of the median give the offset


def add(score, proj_path, track_refs, name=None, out=None, replace=False, audio_file=None, offset=0.0):
    """Embed the mix of track_refs (track names or 0-based indices) as the audio track of score; or, with
    audio_file, that recording (e.g. the master), whose time `offset` is the project's time 0."""
    sc = gpif.Score(score)
    r = sc.root
    if r.find("BackingTrack") is not None and not replace:
        sys.exit("this score already has an audio track (use --replace)")

    P = project.load(proj_path)
    info = P.info
    bpm = info["tempo"]
    # the score's own tempo wins (export_gp.py --tempo may differ from the project's)
    for auto in r.iter("Automation"):
        if auto.findtext("Type") == "Tempo" and auto.findtext("Bar") in ("0", None):
            score_bpm = float(auto.findtext("Value").split()[0])
            if abs(score_bpm - bpm) > 1e-6:
                print(f"using the score tempo {score_bpm:g} BPM (project: {bpm:g})")
            bpm = score_bpm
            break
    sps = 60.0 / bpm / 4  # seconds per 16th slot
    if audio_file:
        from separate import load_audio
        import separate
        audio = load_audio(audio_file)
        audio = (audio if audio.ndim == 2 else np.stack([audio, audio])).T.astype(np.float32)
        if separate.SR != SR:
            import soxr
            audio = soxr.resample(audio, separate.SR, SR).astype(np.float32)
        if offset < 0:  # the recording starts after bar 1: silence before it
            audio = np.concatenate([np.zeros((int(round(-offset * SR)), 2), np.float32), audio])
            offset = 0.0
        peak = float(np.abs(audio).max())
        name = name or os.path.splitext(os.path.basename(audio_file))[0]
    else:
        by_name = {t["name"]: t for t in P.tracks}
        missing = [n for n in track_refs if not isinstance(n, int) and n not in by_name]
        if missing:
            sys.exit(f"tracks not found in project: {missing}")
        tracks = [P.tracks[n] if isinstance(n, int) else by_name[n] for n in track_refs]
        end_s = max([sc.bar_slots[-1][1] * sps] + [i["position"] + i["length"] for t in tracks
                                                    for i in t["items"] if not i["mute"]])
        audio, peak = render_stereo(P.dir, tracks, end_s)
        name = name or " + ".join(t["name"] for t in tracks)

    with tempfile.TemporaryDirectory() as td:
        mp3 = os.path.join(td, "mix.mp3")
        sf.write(mp3, audio, SR, format="MP3", subtype="MPEG_LAYER_III", compression_level=0.2)
        mp3_bytes = open(mp3, "rb").read()

    # --- GPIF edits
    for tag in ("BackingTrack", "Assets"):
        old = r.find(tag)
        if old is not None:
            r.remove(old)
    for auto in r.findall("MasterTrack/Automations/Automation"):
        if auto.findtext("Type") == "SyncPoint":
            auto.getparent().remove(auto)

    bt = etree.Element("BackingTrack")
    el(bt, "IconId", "21"); el(bt, "Color", "0 0 0")
    el(bt, "Name", name, cdata=True); el(bt, "ShortName", name[:12], cdata=True)
    el(bt, "PlaybackState", "Default"); el(bt, "Enabled", "true"); el(bt, "Source", "Local")
    el(bt, "AssetId", "0")
    cs = el(bt, "ChannelStrip")
    el(cs, "Parameters", CHANNEL_STRIP); el(cs, "YouTubeVideoUrl", ""); el(cs, "Filter", "6")
    el(cs, "FramesPerPixel", "400")
    el(bt, "FramePadding", "0"); el(bt, "Semitones", "0"); el(bt, "Cents", "0")
    r.find("MasterTrack").addnext(bt)

    assets = etree.Element("Assets")
    el(el(assets, "Asset", id="0"), "EmbeddedFilePath", ASSET, cdata=True)
    r.find("MasterBars").addnext(assets)

    autos = r.find("MasterTrack/Automations")
    if autos is None:
        autos = el(r.find("MasterTrack"), "Automations")
    last = len(sc.masterbars) - 1
    f0 = int(round(offset * SR))
    sync_point(autos, 0, f0, bpm, True)
    sync_point(autos, last, f0 + int(round(sc.bar_slots[last][0] * sps * SR)), bpm, False)

    # --- write zip (asset stored uncompressed, other entries untouched)
    if not out:
        out = score
        base, ext = os.path.splitext(score)
        backup = base + ".before-backing" + ext
        if os.path.exists(backup):
            sys.exit(f"backup {backup} already exists; move it away or pass --out")
        shutil.copy2(score, backup)
        print("backup:", backup)
    data = etree.tostring(r, xml_declaration=True, encoding="utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for info_, d in sc.entries:
            if info_.filename == ASSET:
                continue
            z.writestr(info_, data if info_.filename == gpif.GPIF else d)
        z.writestr(zipfile.ZipInfo(ASSET), mp3_bytes)
    open(out, "wb").write(buf.getvalue())

    # --- verify
    chk = gpif.Score(out)
    with zipfile.ZipFile(out) as z:
        dec, dsr = sf.read(io.BytesIO(z.read(ASSET)))
    print(f"audio track {name!r}: {len(audio) / SR:.1f}s rendered (peak {peak:.2f}), mp3 {len(mp3_bytes) / 1e6:.1f} MB, "
          f"decodes to {len(dec) / dsr:.1f}s @ {dsr} Hz")
    print(f"sync points: bar 1 @ {offset:.3f}s, bar {last + 1} @ {offset + sc.bar_slots[last][0] * sps:.3f}s | "
          f"score still has {len(chk.masterbars)} bars, {len(chk.tracks)} tracks")
    print("written:", out)


if __name__ == "__main__":
    main()
