"""Editing a song's score in Guitar Pro: the saved file is the reference for the song.

- open_in_guitar_pro(path): Guitar Pro 8/7 when installed (else the app associated with the file).
- reconcile(song): after the file changed (any save: Guitar Pro, or our own writes), what the song takes
  from it. Chords and sections are read from the score anyway (song sheet, player); here:
  * lyrics = the beat texts of the lyrics track (lyrics.write_gp writes them there; edited, moved,
    added or deleted in Guitar Pro): song["lyrics_lines"] re-read with their new ticks. When the lines'
    wording changed, the song's typed text becomes those lines (the score wins over an older typed text);
  * sync: when the number of played bars changed, a saved sync (align) no longer matches: dropped (sync
    again). A score with an embedded audio track keeps its own sync points (edited in Guitar Pro too).
  The score's sha is recorded (score_sha, score_bars) so a change is seen once, even while Riffdesk was
  closed (LibraryWindow checks every song on opening).
"""
import glob, os, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

GP_EXTS = (".gp", ".gpx", ".gp5", ".gp4", ".gp3")


def guitar_pro_exe():
    """Path of an installed Guitar Pro (newest first), else None."""
    if os.name == "nt":
        roots = [os.environ.get(k) for k in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        for ver, exe in (("8", "GuitarPro.exe"), ("7", "GuitarPro7.exe"), ("7", "GuitarPro.exe")):
            for r in filter(None, roots):
                for p in glob.glob(os.path.join(r, "*", f"Guitar Pro {ver}", exe)):
                    return p
    elif sys.platform == "darwin":
        for name in ("Guitar Pro 8.app", "Guitar Pro 7.app"):
            for d in ("/Applications", os.path.expanduser("~/Applications")):
                if os.path.isdir(os.path.join(d, name)):
                    return os.path.join(d, name)
    return None


def open_in_guitar_pro(path):
    """Opens `path` in Guitar Pro (or the default app for the file). Returns the app's name."""
    exe = guitar_pro_exe()
    path = os.path.normpath(os.path.abspath(path))
    if exe and sys.platform == "darwin":
        subprocess.Popen(["open", "-a", exe, path])
    elif exe:
        # Guitar Pro's own file association is `GuitarPro.exe --open "%1"`: a bare path only starts the app
        subprocess.Popen([exe, "--open", path], close_fds=True)
    elif os.name == "nt":
        os.startfile(path)  # noqa: S606 - the app associated with .gp
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
    return os.path.splitext(os.path.basename(exe))[0] if exe else None


def score_lines(sc, track=None):
    """[[played tick, text]] of the beat texts of the lyrics track (first pass of each bar)."""
    import lyrics
    ti = lyrics.lyrics_track(sc) if track is None else track
    t = sc.tracks[ti]
    out, seen = [], set()
    for m in sc.timeline:
        b = m["bar"]
        if b in seen or b >= len(t["bars"]):
            continue
        seen.add(b)
        for v in t["bars"][b][:1]:
            for bt in v:
                if bt.get("text"):
                    out.append([int(m["start"] + bt["pos"]), bt["text"]])
    return out


def baseline(s):
    """Fields recording the score as it is now (before opening it in Guitar Pro)."""
    import cloud
    from score import Score
    return {"score_sha": cloud.sha256(s["score"]), "score_bars": len(Score(s["score"]).timeline)}


def reconcile(s):
    """-> (field updates for the song, messages as (French, English)) when its score changed since last seen, else (None, [])."""
    import cloud
    from score import Score
    p = s.get("score")
    if not p or not os.path.exists(p):
        return None, []
    sha = cloud.sha256(p)
    if sha == s.get("score_sha"):
        return None, []
    if not s.get("score_sha"):  # first time this score is seen: only remember it
        return {"score_sha": sha}, []
    sc = Score(p)
    up = {"score_sha": sha, "score_bars": len(sc.timeline)}
    msgs = []
    import lyrics
    ti = lyrics.lyrics_track(sc)
    vocal = bool(lyrics.VOCAL.search(sc.tracks[ti].get("name") or ""))
    old = s.get("lyrics_lines") or []
    if vocal or old:
        lines = score_lines(sc, ti)
        up.update(lyrics_lines=lines, lyrics_sha=sha)
        if [x for _, x in lines] != [x for _, x in old]:
            if lines:
                up["lyrics"] = "\n".join(x for _, x in lines)
            msgs.append((f"paroles reprises de la partition : {len(lines)} lignes",
                         f"lyrics taken from the score: {len(lines)} lines"))
        elif lines and [t for t, _ in lines] != [t for t, _ in old]:
            msgs.append(("paroles déplacées dans la partition : nouvelles places gardées",
                         "lyrics moved in the score: new places kept"))
    if s.get("score_bars") and s["score_bars"] != up["score_bars"] and s.get("audio") and os.path.exists(s["audio"]):
        import align
        from library import has_backing
        sp = align.sync_path(p, s["audio"])
        if not has_backing(p) and os.path.exists(sp):
            os.remove(sp)
            msgs.append((f"la partition a maintenant {up['score_bars']} mesures au lieu de {s['score_bars']} : "
                         "recale-la sur l'audio", f"the score now has {up['score_bars']} bars instead of "
                         f"{s['score_bars']}: sync it to the audio again"))
    return up, msgs
