"""Song library and playlists: every song gathers its audio (mp3, flac, wav...), its DAW project or stems
folder (to write the score from) and its score (Guitar Pro), with what is done for it (instruments
separated, score synced on the audio). Playlists are ordered lists of songs (a song can be in several).

A playlist is shared as one .riffdesk file (export_playlist / import_playlist): a zip with, for every
song, its score, its audio (MP3 by default) and its sync, optionally its separated stems; no projects.

Stored in <APP_DIR>/library.json:
    {"songs": {id: {title, artist, audio, project, score, made_from, added}},
     "playlists": [{id, name, songs: [id...]}]}

The window (LibraryWindow) is opened from the home page; it drives the score writer (gui.Main) for a
song with a project, the audio -> score export (`generate`) for a song with only its audio, the sync
(`sync`) and the player.
"""
import html
import datetime, json, os, re, sys, uuid, zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import appinfo

AUDIO_EXT = (".mp3", ".flac", ".wav", ".ogg", ".aif", ".aiff", ".m4a")
SCORE_EXT = (".gp", ".gpx", ".gp5", ".gp4", ".gp3")
PROJECT_EXT = (".rpp", ".dawproject")
FIELDS = ("audio", "project", "score")


def library_path():
    return os.path.join(appinfo.APP_DIR, "library.json")


def kind_of(path):
    """'audio', 'score' or 'project' (a stems folder is a project), else None."""
    if os.path.isdir(path):
        return "project"
    low = path.lower()
    if low.endswith(AUDIO_EXT):
        return "audio"
    if low.endswith(SCORE_EXT):
        return "score"
    if low.endswith(PROJECT_EXT):
        return "project"
    return None


def guess_title(path):
    """Song title from a file or folder name: no extension, no leading track number ("04 - "), no
    trailing "24bits"-like tags."""
    name = os.path.basename(os.path.normpath(path))
    if os.path.isfile(path):
        name = os.path.splitext(name)[0]
    name = re.sub(r"^\s*\d{1,3}\s*[-._)]\s*", "", name)
    name = re.sub(r"[\s_-]+\(?\d+\s*bits?\)?\s*$", "", name, flags=re.I)
    return name.strip(" -_") or os.path.basename(path)


class Library:
    def __init__(self, path=None):
        self.path = path or library_path()
        try:
            d = json.load(open(self.path, encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        self.songs = d.get("songs", {})
        self.playlists = d.get("playlists", [])

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"songs": self.songs, "playlists": self.playlists}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    # songs
    def add_song(self, title="", **paths):
        sid = uuid.uuid4().hex[:12]
        self.songs[sid] = {"title": title, "artist": "", "audio": None, "project": None, "score": None,
                           "made_from": None, "added": datetime.date.today().isoformat()}
        self.update(sid, **paths)
        return sid

    def add_path(self, path, playlist=None):
        """A new song from a file or folder (its kind decides the field), or the existing song that
        already holds it. Added to `playlist` (an id) if given."""
        path = os.path.abspath(path)
        kind = kind_of(path)
        if not kind:
            return None
        sid = next((k for k, s in self.songs.items() if s.get(kind) and os.path.normcase(s[kind]) ==
                    os.path.normcase(path)), None)
        if sid is None:
            sid = self.add_song(guess_title(path), **{kind: path})
        if playlist:
            self.add_to(playlist, sid)
        return sid

    def update(self, sid, **fields):
        s = self.songs[sid]
        for k, v in fields.items():
            s[k] = os.path.abspath(v) if v and k in FIELDS else v
        if not s.get("title"):
            src = next((s[k] for k in ("audio", "score", "project") if s.get(k)), None)
            s["title"] = guess_title(src) if src else "?"

    def remove_song(self, sid):
        self.songs.pop(sid, None)
        for p in self.playlists:
            p["songs"] = [x for x in p["songs"] if x != sid]

    # playlists
    def playlist(self, pid):
        return next((p for p in self.playlists if p["id"] == pid), None)

    def new_playlist(self, name):
        pid = uuid.uuid4().hex[:12]
        self.playlists.append({"id": pid, "name": name, "songs": []})
        return pid

    def delete_playlist(self, pid):
        self.playlists = [p for p in self.playlists if p["id"] != pid]

    def add_to(self, pid, sid):
        p = self.playlist(pid)
        if p is not None and sid not in p["songs"]:
            p["songs"].append(sid)

    def remove_from(self, pid, sid):
        p = self.playlist(pid)
        if p is not None:
            p["songs"] = [x for x in p["songs"] if x != sid]

    def move(self, pid, sid, step):
        p = self.playlist(pid)
        if p is None or sid not in p["songs"]:
            return
        i = p["songs"].index(sid)
        j = max(0, min(len(p["songs"]) - 1, i + step))
        p["songs"].insert(j, p["songs"].pop(i))

    def move_to(self, pid, sid, index):
        """Moves a song of a playlist so that it lands before the song now at `index` (len = at the end)."""
        p = self.playlist(pid)
        if p is None or sid not in p["songs"]:
            return
        order = [x for x in p["songs"] if x in self.songs]  # rows as shown (songs_of)
        index = max(0, min(len(order), index))
        before = order[index] if index < len(order) else None
        if before == sid:
            return
        p["songs"].remove(sid)
        p["songs"].insert(p["songs"].index(before) if before else len(p["songs"]), sid)

    def songs_of(self, pid=None):
        """Song ids of a playlist (in order), or of the whole library (by title)."""
        if pid:
            p = self.playlist(pid)
            return [x for x in (p["songs"] if p else []) if x in self.songs]
        return sorted(self.songs, key=lambda k: (self.songs[k].get("title") or "").lower())


def exists(p):
    return bool(p) and os.path.exists(p)


def has_backing(score):
    """A Guitar Pro 8 file with an embedded audio track (plays in sync by itself)."""
    if not exists(score) or not score.lower().endswith((".gp", ".gpx")):
        return False
    try:
        with zipfile.ZipFile(score) as z:
            return any(n.startswith("Content/Assets/") for n in z.namelist())
    except (OSError, zipfile.BadZipFile):
        return False


def status(s):
    """What is there and what is done for a song: {audio, project, score, stems, synced} booleans."""
    import separate, align
    st = {k: exists(s.get(k)) for k in FIELDS}
    st["stems"] = st["audio"] and separate.cached(s["audio"]) is not None
    st["synced"] = st["score"] and (has_backing(s["score"]) or
                                    (st["audio"] and os.path.exists(align.sync_path(s["score"], s["audio"]))))
    return st


def sheet_path_for(s):
    """The song sheet PDF: next to the score, "<score name> - sheet.pdf" (the writer's own .pdf keeps its name)."""
    import gui
    return os.path.splitext(s["score"])[0] + " - " + gui.T("fiche", "sheet") + ".pdf"


def make_sheet(s, out=None, placed=None):
    """One-page sheet of the song (structure, chords, its lyrics) from its score. placed = auto_place(s)
    result (lyrics just placed from the audio). Returns the PDF path."""
    import gui, sheet
    out = out or sheet_path_for(s)
    return sheet.write(s["score"], out, title=s.get("title"), lyrics=s.get("lyrics") or None, lang=gui.LANG,
                       timed=placed["lines"] if placed else timed_lyrics(s))


def auto_place(s):
    """Typed lyrics not placed on this version of the score yet: placed from the audio (the recognition is
    cached, so only the first time is slow), without writing in the score. -> place_lyrics result to store
    (lyrics_lines/lyrics_sha), or None (nothing to do, or it failed: the sheet then spreads the lyrics)."""
    if not (s.get("lyrics") or "").strip() or timed_lyrics(s):
        return None
    st = status(s)
    if not st["score"] or not (st["audio"] or (st["project"] and s.get("made_from") == "project")):
        return None
    try:
        print(f"placing the lyrics of {s.get('title')!r} from the audio...", flush=True)
        return place_lyrics(s, write_score=False)
    except Exception as e:  # noqa: BLE001 - the sheet still comes out, lyrics spread over the sections
        print(f"lyrics not placed from the audio: {e}", flush=True)
        return None


def song_by_score(lib, path):
    """Id of the library song whose score is `path`, else None."""
    if not path:
        return None
    key = os.path.normcase(os.path.abspath(path))
    return next((sid for sid, s in lib.songs.items() if s.get("score") and
                 os.path.normcase(os.path.abspath(s["score"])) == key), None)


def _err():
    import theme
    return theme.color("err")


def timed_lyrics(s):
    """The song's lyrics placed on its score ([[tick, line]]), when they were placed on this very score."""
    import cloud
    if s.get("lyrics_lines") and exists(s.get("score")) and s.get("lyrics_sha") == cloud.sha256(s["score"]):
        return s["lyrics_lines"]
    return None


def place_lyrics(s, write_score=True):
    """Lyrics from the audio: recognized on the vocals, or the typed text aligned on them; placed on the
    score and (for a .gp) written in it as beat texts. -> {lines, text, track, sha}."""
    import cloud, lyrics
    lines = lyrics.place(s)
    if not lines:
        raise ValueError("no lyrics recognized")
    track = None
    if write_score and s["score"].lower().endswith(".gp"):
        prev = [t for _, t in s.get("lyrics_lines") or []]
        track, n = lyrics.write_gp(s["score"], lines, previous=prev)
        print(f"lyrics written in the score: {n} lines on the track {track!r}", flush=True)
    text = s.get("lyrics") or "\n".join(t for _, t in lines)
    return {"lines": lines, "text": text, "track": track, "sha": cloud.sha256(s["score"])}


def score_path_for(s):
    """Where a score generated from the song's audio goes: next to the audio, named after the song,
    without overwriting a file that is not the song's own score."""
    d = os.path.dirname(s["audio"])
    base = re.sub(r'[<>:"/\\|?*]+', "_", s.get("title") or guess_title(s["audio"])).strip() or "score"
    p = os.path.join(d, base + ".gp")
    k = 2
    while os.path.exists(p) and (not s.get("score") or os.path.normcase(p) != os.path.normcase(s["score"])):
        p = os.path.join(d, f"{base} ({k}).gp")
        k += 1
    return p


def generate(s, out=None):
    """Score from the song's audio alone (separated; project.load does it when needed): drums, cleaned
    bass, the guitar as a chord tab (chords heard on the guitar, piano and other stems) and the original
    mix as the audio track, tempo and bar lines from the drums. Returns the .gp path."""
    import exporter, project
    out = out or score_path_for(s)
    trs = project.load(s["audio"]).tracks
    idx = {t.get("stem"): t["index"] for t in trs}
    exporter.export(s["audio"], [out], groups=[("Drums", [idx["drums"]]), ("Bass", [idx["bass"]])],
                    chord_specs=[("Guitar", [idx["guitar"]])],
                    harmony_idxs=[idx[k] for k in ("guitar", "piano", "other") if k in idx],
                    roles={idx["guitar"]: "chords"}, backing=[idx["mix"]], clean_bass=True, force=True)
    return out


def master_audio(s):
    """A score written from the song's multitrack + the song's own recording (its master): the recording
    becomes the score's audio track at the exact offset found by cross-correlation with the project mix,
    and the bar times are saved as the score's sync on it (no DTW). Falls back to sync() when the
    recording does not match the project (another edit, another speed). Returns how it was synced."""
    import add_backing, align
    from score import Score
    print("matching the recording with the multitrack...", flush=True)
    off, why = add_backing.match_offset(s["project"], s["audio"])
    if off is None:
        print(f"{why}: automatic sync instead", flush=True)
        sync(s)
        return "dtw"
    score = s["score"]
    if score.lower().endswith(".gp"):  # GP7/8: the recording goes inside as the audio track
        tmp = os.path.splitext(score)[0] + ".tmp-master.gp"
        try:
            add_backing.add(score, s["project"], [], out=tmp, replace=True, audio_file=s["audio"], offset=off)
            os.replace(tmp, score)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    sc = Score(score)
    pad = 0.0 if not score.lower().endswith(".gp") else min(off, 0.0)  # embedded audio padded before bar 1
    base = 0.0 if score.lower().endswith(".gp") else off               # tempo map: project time
    pts = [[k, round(sc.sec(m["start"]) + pad + base, 4)] for k, m in enumerate(sc.timeline)]
    align.save(score, s["audio"], pts)
    print(f"score synced on {os.path.basename(s['audio'])}: bar 1 at {pts[0][1]:.3f}s", flush=True)
    return "offset"


def sync(s):
    """Sync the song's score on its audio (bar by bar, on the stems when separated); saved for the player."""
    import align, separate
    from score import Score
    sc = Score(s["score"])
    stems = separate.cached(s["audio"]) or {"mix": s["audio"]}
    print("analysing the audio...", flush=True)
    pts = align.align(sc, stems, progress=lambda m: None)
    print("fine-tuning on the attacks...", flush=True)
    ons = align._onsets(stems)
    pts = align.refine(sc, pts, ons)
    pts = align.straighten(sc, pts, ons, log=lambda m: print(m, flush=True))
    return align.save(s["score"], s["audio"], pts)


def separate_song(s):
    import separate

    def progress(done, total):
        if done * 10 // total != (done - 1) * 10 // total:
            print(f"  {done * 100 // total} %", flush=True)
    return separate.stems(s["audio"], progress=progress)


# ---------------------------------------------------------------- sharing a playlist

PKG_EXT = ".riffdesk"
PKG_FORMAT = "riffdesk-playlist"


def _safe(name):
    return re.sub(r'[<>:"/\\|?*]+', "_", name).strip(" .") or "song"


def export_playlist(lib, pid, out, mp3=True, stems=False, progress=print):
    """The playlist as one .riffdesk file: manifest.json + songs/<nn - title>/{score, audio, stems/}.
    The sync (bar times in seconds) goes in the manifest; it stays valid for the MP3 (libsndfile keeps the
    timing: no encoder delay). Songs without score or audio are exported with what they have."""
    import align, separate, shutil, tempfile
    import soundfile as sf
    p = lib.playlist(pid)
    songs = []
    tmp = tempfile.mkdtemp(prefix="riffdesk-")
    try:
        with zipfile.ZipFile(out + ".part", "w", zipfile.ZIP_DEFLATED) as z:
            for n, sid in enumerate(lib.songs_of(pid), 1):
                s = lib.songs[sid]
                st = status(s)
                short = _safe(s.get("title") or "?")[:40].strip(" .")  # Windows paths stay short
                folder = f"songs/{n:02d} - {short}"
                e = {"title": s.get("title"), "artist": s.get("artist"), "made_from": s.get("made_from"),
                     "lyrics": s.get("lyrics") or None, "lyrics_lines": timed_lyrics(s),
                     "loops": s.get("loops") or None}
                progress(f"[{n}] {s.get('title')}")
                if st["score"]:
                    e["score"] = f"{folder}/{short}{os.path.splitext(s['score'])[1].lower()}"
                    z.write(s["score"], e["score"], zipfile.ZIP_STORED if s["score"].lower().endswith(".gp") else
                            zipfile.ZIP_DEFLATED)
                if st["audio"]:
                    src = s["audio"]
                    base = short
                    if mp3 and not src.lower().endswith(".mp3"):
                        progress("  audio -> mp3")
                        y = separate.load_audio(src)
                        conv = os.path.join(tmp, base + ".mp3")
                        sf.write(conv, y.T, separate.SR, format="MP3")
                        src = conv
                    e["audio"] = f"{folder}/{base}{os.path.splitext(src)[1].lower()}"
                    z.write(src, e["audio"], zipfile.ZIP_STORED)
                    if st["score"]:
                        bars = align.load(s["score"], s["audio"])
                        if bars:
                            e["sync"] = bars
                    if stems and st["stems"]:
                        progress("  stems")
                        files = separate.cached(s["audio"])
                        e["stems"] = {}
                        for k, f in files.items():
                            e["stems"][k] = f"{folder}/stems/{os.path.basename(f)}"
                            z.write(f, e["stems"][k], zipfile.ZIP_STORED)
                songs.append(e)
            z.writestr("manifest.json", json.dumps({
                "format": PKG_FORMAT, "version": 1, "id": pid, "name": p["name"], "app": appinfo.NAME,
                "exported": datetime.datetime.now().isoformat(timespec="seconds"), "songs": songs},
                ensure_ascii=False, indent=1))
        os.replace(out + ".part", out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if os.path.exists(out + ".part"):
            os.remove(out + ".part")
    return out


def default_import_dir():
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    return os.path.join(docs if os.path.isdir(docs) else os.path.expanduser("~"), "Riffdesk")


def read_manifest(pkg):
    with zipfile.ZipFile(pkg) as z:
        m = json.loads(z.read("manifest.json").decode("utf-8"))
    if m.get("format") != PKG_FORMAT:
        raise SystemExit(f"{pkg}: not a {appinfo.NAME} playlist")
    if m.get("version", 1) > 1:
        raise SystemExit(f"{pkg}: made by a newer version of {appinfo.NAME}: update the application")
    return m


def import_playlist(lib, pkg, dest=None, progress=print):
    """Extracts a .riffdesk file into <dest>/<playlist name>/ and adds its songs and playlist to the
    library (the sync of every song is restored for the player, stems go to the separation cache).
    Opening a newer export of the same playlist updates it: same playlist, songs matched by title."""
    import align, separate
    m = read_manifest(pkg)
    root = os.path.join(dest or default_import_dir(), _safe(m["name"])[:40].strip(" ."))
    p = next((x for x in lib.playlists if x.get("source") == m["id"]), None)
    if p is None:
        pid = lib.new_playlist(m["name"])
        p = lib.playlist(pid)
        p["source"] = m["id"]
    old = {lib.songs[x]["title"]: x for x in p["songs"] if x in lib.songs}
    p["name"], p["songs"] = m["name"], []
    with zipfile.ZipFile(pkg) as z:
        names = set(z.namelist())

        def extract(member):
            if member not in names or ".." in member.replace("\\", "/").split("/"):
                return None
            target = os.path.normpath(os.path.join(root, *member.split("/")[1:]))  # drop "songs/"
            if not os.path.normcase(target).startswith(os.path.normcase(os.path.normpath(root))):
                return None
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(member) as src, open(target, "wb") as dst:
                while True:
                    b = src.read(1 << 20)
                    if not b:
                        break
                    dst.write(b)
            return target

        for n, e in enumerate(m["songs"], 1):
            progress(f"[{n}] {e.get('title')}")
            score = extract(e["score"]) if e.get("score") else None
            audio = extract(e["audio"]) if e.get("audio") else None
            sid = old.get(e.get("title"))
            fields = dict(title=e.get("title") or "?", artist=e.get("artist") or "", score=score, audio=audio,
                          made_from=e.get("made_from"), lyrics=e.get("lyrics") or "")
            if e.get("loops"):
                fields["loops"] = e["loops"]
            if score and e.get("lyrics_lines"):
                import cloud
                fields.update(lyrics_lines=e["lyrics_lines"], lyrics_sha=cloud.sha256(score))
            if sid:
                lib.update(sid, **fields)
            else:
                sid = lib.add_song(**fields)
            p["songs"].append(sid)
            if audio and e.get("stems"):
                d = separate.cache_dir(audio)
                files = {}
                for k, member in e["stems"].items():
                    f = extract(member)
                    if f:
                        os.makedirs(d, exist_ok=True)
                        os.replace(f, os.path.join(d, os.path.basename(f)))
                        files[k] = os.path.basename(f)
                with open(os.path.join(d, "stems.json"), "w", encoding="utf-8") as f:
                    json.dump({"stems": files}, f)
                try:
                    os.rmdir(os.path.join(os.path.dirname(audio), "stems"))
                except OSError:
                    pass
            if score and audio and e.get("sync"):
                align.save(score, audio, e["sync"])
    lib.save()
    return p["id"], root


# ---------------------------------------------------------------- window

from PySide6.QtCore import Qt, QTimer, Signal  # noqa: E402
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog,  # noqa: E402
                               QLabel, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QToolBar,
                               QVBoxLayout, QWidget, QGroupBox, QGridLayout, QMenu, QApplication, QComboBox)


def T(fr, en):
    import gui
    return gui.T(fr, en)


ALL = "__all__"


SONG_MIME = "application/x-riffdesk-song"


class SongTable(QTableWidget):
    """Songs of the current playlist; files dropped on a row are associated with that song, elsewhere
    they become new songs. In a playlist (reorder = True) rows are dragged to change the order."""
    dropped = Signal(list, object)   # paths, song id under the drop (or None)
    reordered = Signal(str, int)     # song id, row it goes before (rowCount = at the end)

    def __init__(self):
        super().__init__(0, 7)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)
        self.reorder = False
        self._press = None   # (position, song id) of a press that may start a drag
        self._line = None    # row the dragged song would go before (drop indicator)

    def mousePressEvent(self, e):
        super().mousePressEvent(e)
        it = self.itemAt(e.position().toPoint())
        self._press = (e.position().toPoint(), self.item(it.row(), 0).data(Qt.UserRole)) \
            if it and self.reorder and e.button() == Qt.LeftButton else None

    def mouseMoveEvent(self, e):
        if self._press and e.buttons() & Qt.LeftButton and \
                (e.position().toPoint() - self._press[0]).manhattanLength() >= QApplication.startDragDistance():
            from PySide6.QtCore import QMimeData
            from PySide6.QtGui import QDrag
            md = QMimeData()
            md.setData(SONG_MIME, self._press[1].encode())
            drag = QDrag(self)
            drag.setMimeData(md)
            self._press = None
            drag.exec(Qt.MoveAction)
            self._line = None
            self.viewport().update()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._press = None
        super().mouseReleaseEvent(e)

    def target_row(self, pos):
        """Row a song dropped at pos goes before: upper half of a row = before it, lower half = after."""
        r = self.rowAt(pos.y())
        if r < 0:
            return self.rowCount() if pos.y() > 0 else 0
        rect = self.visualRect(self.model().index(r, 0))
        return r + (1 if pos.y() > rect.center().y() else 0)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() or e.mimeData().hasFormat(SONG_MIME):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasFormat(SONG_MIME):
            self._line = self.target_row(e.position().toPoint())
            self.viewport().update()
            e.acceptProposedAction()
        elif e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self._line = None
        self.viewport().update()

    def dropEvent(self, e):
        if e.mimeData().hasFormat(SONG_MIME):
            sid = bytes(e.mimeData().data(SONG_MIME)).decode()
            row = self.target_row(e.position().toPoint())
            self._line = None
            self.viewport().update()
            e.acceptProposedAction()
            self.reordered.emit(sid, row)
            return
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.toLocalFile()]
        it = self.itemAt(e.position().toPoint())
        sid = self.item(it.row(), 0).data(Qt.UserRole) if it else None
        self.dropped.emit(paths, sid)
        e.acceptProposedAction()

    def paintEvent(self, e):
        super().paintEvent(e)
        if self._line is None:
            return
        from PySide6.QtGui import QColor, QPainter, QPen
        import theme
        if self._line < self.rowCount():
            y = self.visualRect(self.model().index(self._line, 0)).top()
        else:
            y = self.visualRect(self.model().index(self.rowCount() - 1, 0)).bottom() if self.rowCount() else 0
        p = QPainter(self.viewport())
        p.setPen(QPen(QColor(theme.C["accent"]), 2))
        p.drawLine(0, y, self.viewport().width(), y)
        p.end()

    def keyPressEvent(self, e):
        if self.reorder and e.modifiers() & Qt.ControlModifier and e.key() in (Qt.Key_Up, Qt.Key_Down):
            r = self.currentRow()
            if r >= 0:
                sid = self.item(r, 0).data(Qt.UserRole)
                self.reordered.emit(sid, r - 1 if e.key() == Qt.Key_Up else r + 2)
            return
        super().keyPressEvent(e)


class LibraryWindow(QMainWindow):
    def __init__(self, lib=None):
        super().__init__()
        self.lib = lib or Library()
        self.job = None
        self.setWindowTitle(T("Playlists", "Playlists") + " - " + appinfo.NAME)
        self.resize(1180, 720)
        self.setAcceptDrops(True)

        tb = QToolBar()
        tb.setMovable(False)
        self.addToolBar(tb)
        self.home_action = tb.addAction("⌂")
        self.home_action.setToolTip(T("Accueil", "Home"))
        tb.addSeparator()
        tb.addAction(T("Nouvelle playlist", "New playlist"), self.new_playlist)
        tb.addAction(T("Ajouter des chansons…", "Add songs…"), self.add_files)
        tb.addAction(T("Ajouter un dossier de stems…", "Add a stems folder…"), self.add_folder)
        tb.addAction(T("Nouvelle chanson vide", "New empty song"), self.new_song)
        tb.addSeparator()
        self.export_action = tb.addAction("⇪ " + T("Partager la playlist…", "Share the playlist…"), self.export)
        self.export_action.setToolTip(T("Un fichier .riffdesk avec les partitions, l'audio et le calage de chaque "
                                        "chanson, à envoyer aux membres du groupe",
                                        "One .riffdesk file with every song's score, audio and sync, to send to the "
                                        "band members"))
        tb.addAction("⇩ " + T("Ouvrir une playlist…", "Open a playlist…"), self.import_dialog)
        self.book_action = tb.addAction("🖨 " + T("Fiches de la playlist…", "Playlist sheets…"), self.playlist_sheets)
        self.book_action.setToolTip(T("Un PDF avec la fiche de chaque morceau, dans l'ordre de la playlist, à imprimer "
                                      "ou envoyer au groupe", "One PDF with every song's sheet, in playlist order, to "
                                      "print or send to the band"))
        tb.addSeparator()
        self.publish_action = tb.addAction("☁ " + T("Partager avec le groupe…", "Share with the band…"), self.publish)
        self.publish_action.setToolTip(T("Met la playlist en ligne pour ton groupe : chaque membre la reçoit avec "
                                         "Synchroniser (partitions, MP3, calage)", "Puts the playlist online for your "
                                         "band: every member gets it with Sync (scores, MP3, sync)"))
        tb.addAction("⟳ " + T("Synchroniser", "Sync"), lambda: self.cloud_sync())
        self.account_action = tb.addAction("👤 " + T("Compte", "Account"), self.account)

        # left: playlists
        self.pl = QListWidget()
        self.pl.currentItemChanged.connect(lambda *_: self.fill_songs())
        self.pl.itemDoubleClicked.connect(lambda it: self.rename_playlist())
        self.pl.setContextMenuPolicy(Qt.CustomContextMenu)
        self.pl.customContextMenuRequested.connect(self.playlist_menu)
        left = QWidget()
        left.setMinimumWidth(200)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(QLabel("<b>" + T("Playlists", "Playlists") + "</b>"))
        lv.addWidget(self.pl, 1)
        row = QHBoxLayout()
        for txt, tip, fn in (("+", T("Nouvelle playlist", "New playlist"), self.new_playlist),
                             ("✎", T("Renommer", "Rename"), self.rename_playlist),
                             ("🗑", T("Supprimer la playlist (les chansons restent dans la bibliothèque)",
                                     "Delete the playlist (the songs stay in the library)"), self.delete_playlist)):
            b = QPushButton(txt)
            b.setToolTip(tip)
            b.setFixedWidth(34)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lv.addLayout(row)

        # center: songs
        self.table = SongTable()
        self.table.setHorizontalHeaderLabels([T("Titre", "Title"), T("Artiste", "Artist"), "Audio",
                                              T("Multipiste", "Multitrack"), T("Partition", "Score"),
                                              T("Séparé", "Separated"), T("Calé", "Synced")])
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        for c in range(2, 7):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.table.itemChanged.connect(self.cell_edited)
        self.table.itemSelectionChanged.connect(self.fill_detail)
        self.table.cellDoubleClicked.connect(lambda r, c: c >= 2 and self.play())
        self.table.dropped.connect(self.dropped)
        self.table.reordered.connect(self.reorder)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.song_menu)
        mid = QWidget()
        mv = QVBoxLayout(mid)
        mv.setContentsMargins(0, 0, 0, 0)
        self.pl_title = QLabel()
        mv.addWidget(self.pl_title)
        mv.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.up_btn, self.down_btn = QPushButton("▲"), QPushButton("▼")
        for b, step in ((self.up_btn, -1), (self.down_btn, 1)):
            b.setFixedWidth(34)
            b.clicked.connect(lambda _=False, s=step: self.move(s))
            row.addWidget(b)
        self.add_to_btn = QPushButton(T("Ajouter à une playlist…", "Add to a playlist…"))
        self.add_to_btn.clicked.connect(self.add_to_playlist_menu)
        row.addWidget(self.add_to_btn)
        self.remove_btn = QPushButton()
        self.remove_btn.clicked.connect(self.remove_song)
        row.addWidget(self.remove_btn)
        row.addStretch(1)
        hint = QLabel(T("Glisse des fichiers ici : mp3/flac/wav, Guitar Pro, .rpp, .dawproject ou dossier de stems "
                        "(sur une chanson pour l'y associer)",
                        "Drop files here: mp3/flac/wav, Guitar Pro, .rpp, .dawproject or a stems folder (on a song "
                        "to attach them to it)"))
        hint.setStyleSheet("color:palette(mid)")
        row.addWidget(hint)
        mv.addLayout(row)

        # right: the selected song
        self.detail = QGroupBox()
        g = QGridLayout(self.detail)
        self.path_labels, r = {}, 0
        for k, label, tip in (("audio", "Audio", T("Le morceau complet (mp3, flac, wav…) : lecture, séparation, calage",
                                                  "The full song (mp3, flac, wav…): playback, separation, sync")),
                              ("project", T("Multipiste", "Multitrack"),
                               T("Projet REAPER, .dawproject ou dossier de stems : pour écrire la partition depuis les "
                                 "vraies pistes", "REAPER project, .dawproject or stems folder: to write the score from "
                                 "the real tracks")),
                              ("score", T("Partition", "Score"), T("Fichier Guitar Pro (.gp, .gp5, .gp3…)",
                                                                   "Guitar Pro file (.gp, .gp5, .gp3…)"))):
            name = QLabel(f"<b>{label}</b>")
            name.setToolTip(tip)
            lab = QLabel()
            lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lab.setWordWrap(True)
            lab.setMinimumWidth(220)
            pick = QPushButton("…")
            pick.setFixedWidth(30)
            pick.setToolTip(T("Choisir", "Choose"))
            pick.clicked.connect(lambda _=False, kk=k: self.pick(kk))
            clear = QPushButton("×")
            clear.setFixedWidth(30)
            clear.setToolTip(T("Dissocier (le fichier n'est pas supprimé)", "Detach (the file is not deleted)"))
            clear.clicked.connect(lambda _=False, kk=k: self.set_field(kk, None))
            g.addWidget(name, r, 0, Qt.AlignTop)
            g.addWidget(lab, r, 1)
            g.addWidget(pick, r, 2, Qt.AlignTop)
            g.addWidget(clear, r, 3, Qt.AlignTop)
            self.path_labels[k] = lab
            r += 1
        self.state = QLabel()
        self.state.setWordWrap(True)
        g.addWidget(self.state, r, 0, 1, 4)
        r += 1
        self.play_btn = QPushButton("▶ " + T("Jouer", "Play"))
        self.gp_btn = QPushButton("✎ " + T("Modifier dans Guitar Pro", "Edit in Guitar Pro"))
        self.gp_btn.setToolTip(T("Ouvre la partition dans Guitar Pro. À chaque enregistrement, Riffdesk la relit : "
                                 "elle fait foi pour la chanson (accords, sections, paroles, notes).",
                                 "Opens the score in Guitar Pro. Every time you save, Riffdesk reads it again: it is "
                                 "the reference for the song (chords, sections, lyrics, notes)."))
        self.gp_btn.clicked.connect(self.edit_in_gp)
        self.play_btn.clicked.connect(self.play)
        # one "write the score" button; its source is the multitrack when there is one (the most accurate
        # notes, then the song's audio goes in the score), else the audio; both there -> a source choice
        self.write_btn = QPushButton()
        self.write_btn.clicked.connect(self.write_score)
        self.src_cb = QComboBox()
        self.src_cb.addItem(T("depuis le multipiste", "from the multitrack"), "project")
        self.src_cb.addItem(T("depuis l'audio seul", "from the audio alone"), "audio")
        self.src_cb.setToolTip(T("Le multipiste donne les notes les plus justes (pistes isolées) ; l'audio du morceau "
                                 "est ensuite intégré et calé exactement. « Audio seul » sépare le mix en instruments : "
                                 "moins juste.", "The multitrack gives the most accurate notes (isolated tracks); "
                                 "the song's audio is then embedded and synced exactly. \"Audio alone\" separates the "
                                 "mix into instruments: less accurate."))
        self.src_cb.currentIndexChanged.connect(lambda *_: self.fill_detail())
        self.sheet_btn = QPushButton("📄 " + T("Fiche du morceau (PDF)", "Song sheet (PDF)"))
        self.sheet_btn.setToolTip(T("Une page imprimable : structure, grille d'accords, paroles (depuis la partition)",
                                    "One printable page: structure, chord chart, lyrics (from the score)"))
        self.sheet_btn.clicked.connect(self.song_sheet)
        self.lyrics_btn = QPushButton(T("Paroles…", "Lyrics…"))
        self.lyrics_btn.clicked.connect(self.edit_lyrics)
        self.sep_btn = QPushButton(T("Séparer les instruments", "Separate the instruments"))
        self.sep_btn.clicked.connect(self.separate)
        self.sync_btn = QPushButton(T("Caler la partition sur l'audio", "Sync the score to the audio"))
        self.sync_btn.clicked.connect(self.sync)
        self.folder_btn = QPushButton(T("Ouvrir le dossier", "Open the folder"))
        self.folder_btn.clicked.connect(self.open_folder)
        self.add_inst_btn = QPushButton("➕ " + T("Ajouter un instrument à la partition…",
                                                 "Add an instrument to the score…"))
        self.add_inst_btn.setToolTip(T("Transcrit une basse ou une guitare (piste du multipiste, instrument séparé de "
                                       "l'audio ou fichier audio) et l'ajoute comme nouvelle piste du .gp",
                                       "Transcribes a bass or a guitar (multitrack track, instrument separated from "
                                       "the audio, or an audio file) and adds it as a new track of the .gp"))
        self.add_inst_btn.clicked.connect(self.add_instrument)
        for b in (self.play_btn, self.write_btn, self.sheet_btn, self.add_inst_btn, self.sep_btn, self.sync_btn,
                  self.folder_btn):
            if b in (self.play_btn, self.write_btn, self.sheet_btn):  # a second control on the same line
                row = QHBoxLayout()
                row.addWidget(b, 2 if b is self.play_btn else 3)
                row.addWidget({self.play_btn: self.gp_btn, self.write_btn: self.src_cb}.get(b, self.lyrics_btn),
                              3 if b is self.play_btn else 2)
                g.addLayout(row, r, 0, 1, 4)
            else:
                g.addWidget(b, r, 0, 1, 4)
            r += 1
        g.setRowStretch(r, 1)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setMaximumHeight(110)
        self.progress = QProgressBar()
        self.progress.setVisible(False)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(mid)
        split.addWidget(self.detail)
        split.setSizes([210, 610, 360])
        split.setStretchFactor(1, 1)
        c = QWidget()
        v = QVBoxLayout(c)
        v.addWidget(split, 1)
        v.addWidget(self.progress)
        v.addWidget(self.log)
        self.setCentralWidget(c)
        self.fill_playlists()
        from PySide6.QtCore import QFileSystemWatcher
        self.gp_watch = QFileSystemWatcher(self)  # scores open in Guitar Pro
        self.gp_watch.fileChanged.connect(self._score_file_changed)
        self._gp_timer = QTimer(self)
        self._gp_timer.setSingleShot(True)
        self._gp_timer.setInterval(1500)  # Guitar Pro writes the file in several steps
        self._gp_timer.timeout.connect(lambda: self.check_scores(self.gp_watch.files() or None))
        QTimer.singleShot(400, self.check_scores)  # scores edited while Riffdesk was closed
        QTimer.singleShot(800, lambda: self.cloud_sync(quiet=True))  # band playlists, when signed in

    # ------------------------------------------------------------ helpers
    def current_playlist(self):
        it = self.pl.currentItem()
        pid = it.data(Qt.UserRole) if it else ALL
        return None if pid == ALL else pid

    def current_song(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        return self.table.item(rows[0].row(), 0).data(Qt.UserRole)

    def note(self, text):
        self.log.appendPlainText(text)

    def save(self):
        self.lib.save()

    def fill_playlists(self, select=None):
        cur = select or self.current_playlist() or ALL
        self.pl.blockSignals(True)
        self.pl.clear()
        it = QListWidgetItem("♫ " + T("Toutes les chansons", "All songs"))
        it.setData(Qt.UserRole, ALL)
        self.pl.addItem(it)
        for p in self.lib.playlists:
            c = p.get("cloud")
            it = QListWidgetItem(("☁ " if c else "") + f"{p['name']}  ({len(p['songs'])})")
            it.setData(Qt.UserRole, p["id"])
            if c:
                it.setToolTip(T("Partagée avec ", "Shared with ") + (c.get("band_name") or T("le groupe", "the band")))
            self.pl.addItem(it)
        self.pl.blockSignals(False)
        for k in range(self.pl.count()):
            if self.pl.item(k).data(Qt.UserRole) == cur:
                self.pl.setCurrentRow(k)
                break
        else:
            self.pl.setCurrentRow(0)
        self.fill_songs()

    def fill_songs(self, select=None):
        pid = self.current_playlist()
        sel = select or self.current_song()
        p = self.lib.playlist(pid) if pid else None
        self.pl_title.setText(f"<b>{p['name'] if p else T('Toutes les chansons', 'All songs')}</b>")
        self.remove_btn.setText(T("Retirer de la playlist", "Remove from the playlist") if pid else
                                T("Supprimer de la bibliothèque", "Delete from the library"))
        self.up_btn.setEnabled(bool(pid))
        self.down_btn.setEnabled(bool(pid))
        self.table.reorder = bool(pid)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for sid in self.lib.songs_of(pid):
            s = self.lib.songs[sid]
            st = status(s)
            r = self.table.rowCount()
            self.table.insertRow(r)
            t = QTableWidgetItem(s.get("title") or "")
            t.setData(Qt.UserRole, sid)
            self.table.setItem(r, 0, t)
            self.table.setItem(r, 1, QTableWidgetItem(s.get("artist") or ""))
            for c, k in ((2, "audio"), (3, "project"), (4, "score"), (5, "stems"), (6, "synced")):
                missing = k in FIELDS and s.get(k) and not st[k]
                it = QTableWidgetItem("⚠" if missing else ("✓" if st[k] else "—"))
                it.setTextAlignment(Qt.AlignCenter)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                if k in FIELDS and s.get(k):
                    it.setToolTip(s[k] + ("\n" + T("introuvable", "not found") if missing else ""))
                self.table.setItem(r, c, it)
            if sid == sel:
                self.table.selectRow(r)
        self.table.blockSignals(False)
        self.fill_detail()

    def fill_detail(self):
        sid = self.current_song()
        s = self.lib.songs.get(sid) if sid else None
        self.detail.setEnabled(s is not None)
        self.detail.setTitle(s["title"] if s else T("Aucune chanson choisie", "No song selected"))
        st = status(s) if s else {}
        for k, lab in self.path_labels.items():
            p = s.get(k) if s else None
            name = html.escape(os.path.basename(p.rstrip("/\\")) or p) if p else ""
            lab.setText((name if st.get(k) else f"<span style='color:{_err()}'>{name} ({T('introuvable', 'not found')})</span>")
                        if p else f"<i style='color:gray'>{T('aucun', 'none')}</i>")
            lab.setToolTip(p or "")  # the full path
        if s:
            todo = []
            if not st["score"]:
                todo.append(T("pas encore de partition : clique « Écrire la partition »",
                              "no score yet: click \"Write the score\""))
            elif not st["audio"]:
                todo.append(T("associe l'audio du morceau pour le jouer synchronisé",
                              "attach the song's audio to play it in sync"))
            elif not st["synced"]:
                todo.append(T("partition pas encore calée sur l'audio", "score not synced to the audio yet"))
            self.state.setText("<span style='color:gray'>" + ("<br>".join(todo) or T("prête à jouer", "ready to play"))
                               + "</span>")
        busy = self.job is not None
        self.export_action.setEnabled(bool(self.current_playlist()) and not busy)
        self.play_btn.setEnabled(bool(s) and (st.get("score") or st.get("audio")))
        self.gp_btn.setEnabled(bool(s) and bool(st.get("score")) and not busy)
        src = self.score_source(st) if s else None
        self.src_cb.setVisible(bool(s) and bool(st.get("project")) and bool(st.get("audio")))
        self.write_btn.setText("✎ " + (T("Écrire la partition…", "Write the score…") if src == "project" else
                                       T("Écrire la partition depuis l'audio", "Write the score from the audio")
                                       if src == "audio" else T("Écrire la partition", "Write the score")))
        self.write_btn.setToolTip(
            T("Ouvre l'éditeur de partition sur le multipiste ; la partition exportée est rattachée à la chanson"
              + (", avec l'audio du morceau intégré et calé" if st.get("audio") else ""),
              "Opens the score writer on the multitrack; the exported score is attached to the song"
              + (", with the song's audio embedded and synced" if st.get("audio") else "")) if src == "project" else
            T("Partition complète depuis le morceau seul : batterie, basse, grille d'accords, audio intégré "
              "(séparation des instruments la première fois : quelques minutes)", "Full score from the song alone: "
              "drums, bass, chord chart, embedded audio (the first time the instruments are separated: a few "
              "minutes)") if src == "audio" else T("Associe un multipiste ou l'audio du morceau",
                                                   "Attach a multitrack or the song's audio"))
        self.write_btn.setEnabled(bool(src) and not busy)
        self.sheet_btn.setEnabled(bool(s) and bool(st.get("score")) and not busy)
        self.lyrics_btn.setEnabled(bool(s))
        n = len([x for x in (s or {}).get("lyrics", "").splitlines() if x.strip()]) if s else 0
        self.lyrics_btn.setText(T("Paroles…", "Lyrics…") + (f" ({n})" if n else ""))
        self.sep_btn.setEnabled(bool(s) and st.get("audio") and not st.get("stems") and not busy)
        self.sync_btn.setEnabled(bool(s) and st.get("audio") and st.get("score") and not busy and
                                 not has_backing(s.get("score")))
        self.folder_btn.setEnabled(bool(s) and any(st.get(k) for k in FIELDS))
        self.add_inst_btn.setEnabled(bool(s) and bool(st.get("score")) and s["score"].lower().endswith(".gp")
                                     and bool(st.get("audio") or st.get("project")) and not busy)

    # ------------------------------------------------------------ playlists
    def new_playlist(self):
        name, ok = QInputDialog.getText(self, appinfo.NAME, T("Nom de la playlist :", "Playlist name:"))
        if ok and name.strip():
            pid = self.lib.new_playlist(name.strip())
            self.save()
            self.fill_playlists(pid)

    def rename_playlist(self):
        pid = self.current_playlist()
        p = self.lib.playlist(pid) if pid else None
        if not p:
            return
        name, ok = QInputDialog.getText(self, appinfo.NAME, T("Nom de la playlist :", "Playlist name:"), text=p["name"])
        if ok and name.strip():
            p["name"] = name.strip()
            self.save()
            self.fill_playlists(pid)

    def delete_playlist(self):
        pid = self.current_playlist()
        p = self.lib.playlist(pid) if pid else None
        if not p:
            return
        link = p.get("cloud")
        msg = T(f"Supprimer la playlist « {p['name']} » ? Les chansons restent dans la bibliothèque.",
                f"Delete the playlist \"{p['name']}\"? The songs stay in the library.")
        if link:
            msg += "\n\n" + T(f"Elle est partagée avec « {link.get('band_name')} » : elle sera aussi supprimée pour tout "
                              "le groupe (chacun garde ses fichiers).", f"It is shared with \"{link.get('band_name')}\": "
                              "it will also be deleted for the whole band (everyone keeps their files).")
        if QMessageBox.question(self, appinfo.NAME, msg) == QMessageBox.Yes:
            if link:
                import cloud
                try:
                    cloud.Client().delete_playlist(link["id"])
                except cloud.CloudError as e:
                    QMessageBox.warning(self, appinfo.NAME, T("Suppression en ligne impossible : ",
                                                              "Could not delete it online: ") + str(e))
                    return
            self.lib.delete_playlist(pid)
            self.save()
            self.fill_playlists(ALL)

    def playlist_menu(self, pos):
        if not self.current_playlist():
            return
        m = QMenu(self)
        m.addAction(T("Renommer", "Rename"), self.rename_playlist)
        m.addAction(T("Supprimer", "Delete"), self.delete_playlist)
        m.exec(self.pl.mapToGlobal(pos))

    # ------------------------------------------------------------ songs
    def attach(self, sid, kind, path):
        """Sets a file of a song. A score or audio (re)attached starts from scratch: its sync (old and new
        pair, also when the same file name comes back with other contents) and what was recorded about the
        previous score (sha, bar count, lyrics placed in time) are dropped, so auto_sync redoes the sync.
        The typed lyrics and the saved loops are kept."""
        import align
        s = self.lib.songs[sid]
        if kind in ("score", "audio"):
            old = (s.get("score"), s.get("audio"))
            new = (path if kind == "score" else s.get("score"), path if kind == "audio" else s.get("audio"))
            for sc_, au in {old, new}:
                if exists(sc_) and exists(au):
                    try:
                        os.remove(align.sync_path(sc_, au))
                    except OSError:
                        pass
            if kind == "score":
                for k in ("score_sha", "score_bars", "lyrics_lines", "lyrics_sha"):
                    s.pop(k, None)
        self.lib.update(sid, **{kind: path})

    def add_paths(self, paths, sid=None):
        """Files dropped or picked: attached to song `sid` by kind, else each one a song of the current
        playlist (an audio and a score with the same name go to the same song)."""
        pid = self.current_playlist()
        last, skipped, touched = None, [], []
        for p in paths:
            kind = kind_of(p)
            if not kind:
                skipped.append(os.path.basename(p))
                continue
            if sid:
                self.attach(sid, kind, p)
                last = sid
                touched.append(sid)
                continue
            twin = None
            if kind != "project":
                stem = os.path.normcase(os.path.splitext(os.path.abspath(p))[0])
                twin = next((k for k, s in self.lib.songs.items() if not s.get(kind) and any(
                    s.get(f) and os.path.normcase(os.path.splitext(s[f])[0]) == stem for f in ("audio", "score"))), None)
            if twin:
                self.attach(twin, kind, p)
                if pid:
                    self.lib.add_to(pid, twin)
                last = twin
                touched.append(twin)
            else:
                last = self.lib.add_path(p, pid)
        self.save()
        self.fill_playlists()
        self.fill_songs(last)
        if skipped:
            self.note(T("ignorés (type inconnu) : ", "ignored (unknown type): ") + ", ".join(skipped))
        self.auto_sync(touched)

    def dropped(self, paths, sid):
        self.add_paths(paths, sid)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.toLocalFile()]
        pkgs = [p for p in paths if p.lower().endswith(PKG_EXT)]
        for p in pkgs:
            self.import_pkg(p)
        if len(pkgs) < len(paths):
            self.add_paths([p for p in paths if p not in pkgs])

    # ------------------------------------------------------------ sharing
    def export(self):
        from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox
        pid = self.current_playlist()
        p = self.lib.playlist(pid) if pid else None
        if not p:
            QMessageBox.information(self, appinfo.NAME, T("Choisis d'abord une playlist (à gauche).",
                                                          "Choose a playlist first (on the left)."))
            return
        rows, size, warn = [], 0, []
        for sid in self.lib.songs_of(pid):
            s = self.lib.songs[sid]
            st = status(s)
            if not st["score"]:
                warn.append(T(f"« {s['title']} » : pas de partition", f"\"{s['title']}\": no score"))
            if not st["audio"]:
                warn.append(T(f"« {s['title']} » : pas d'audio", f"\"{s['title']}\": no audio"))
            elif st["score"] and not st["synced"]:
                warn.append(T(f"« {s['title']} » : pas calée (chaque membre devra la caler)",
                              f"\"{s['title']}\": not synced (every member will have to sync it)"))
        d = QDialog(self)
        d.setWindowTitle(T("Partager la playlist", "Share the playlist"))
        v = QVBoxLayout(d)
        v.addWidget(QLabel(T(f"<b>{p['name']}</b> : {len(p['songs'])} chansons. Les membres l'ouvrent avec "
                             f"« Ouvrir une playlist » (ou un double-clic sur le fichier) et la jouent synchronisée.",
                             f"<b>{p['name']}</b>: {len(p['songs'])} songs. Band members open it with \"Open a "
                             f"playlist\" (or a double-click on the file) and play it in sync.")))
        mp3 = QCheckBox(T("Audio en MP3 (environ 6 Mo par morceau ; décoché : fichiers d'origine)",
                          "Audio as MP3 (about 6 MB per song; unticked: the original files)"))
        mp3.setChecked(True)
        stems = QCheckBox(T("Inclure les instruments séparés (lourd : ~150 Mo par morceau ; sinon chaque membre "
                            "peut les séparer lui-même)", "Include the separated instruments (heavy: ~150 MB per "
                            "song; otherwise each member can separate them)"))
        v.addWidget(mp3)
        v.addWidget(stems)
        if warn:
            lab = QLabel(f"<span style='color:{_err()}'>" + "<br>".join(warn) + "</span>")
            lab.setWordWrap(True)
            v.addWidget(lab)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        v.addWidget(bb)
        if d.exec() != QDialog.Accepted:
            return
        out, _ = QFileDialog.getSaveFileName(self, T("Partager la playlist", "Share the playlist"),
                                             os.path.join(os.path.expanduser("~"), _safe(p["name"]) + PKG_EXT),
                                             f"{appinfo.NAME} (*{PKG_EXT})")
        if not out:
            return
        if not out.lower().endswith(PKG_EXT):
            out += PKG_EXT
        m, st_ = mp3.isChecked(), stems.isChecked()

        def done(path):
            mb = os.path.getsize(path) / 1e6
            self.note(T(f"playlist partagée : {path} ({mb:.0f} Mo)", f"playlist shared: {path} ({mb:.0f} MB)"))
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))
        self.run(lambda: export_playlist(self.lib, pid, out, mp3=m, stems=st_), done,
                 T("Export de la playlist ", "Exporting the playlist ") + p["name"] + "…")

    def import_dialog(self):
        p, _ = QFileDialog.getOpenFileName(self, T("Ouvrir une playlist", "Open a playlist"), "",
                                           f"{appinfo.NAME} (*{PKG_EXT})")
        if p:
            self.import_pkg(p)

    def import_pkg(self, pkg):
        try:
            m = read_manifest(pkg)
        except (SystemExit, OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
            QMessageBox.warning(self, appinfo.NAME, str(e))
            return
        dest = default_import_dir()
        box = QMessageBox(self)
        box.setWindowTitle(T("Ouvrir une playlist", "Open a playlist"))
        update = any(x.get("source") == m["id"] for x in self.lib.playlists)
        box.setText(T(f"<b>{m['name']}</b> : {len(m['songs'])} chansons" + (" (mise à jour de la playlist "
                      "existante)" if update else "") + f".<br>Les fichiers seront copiés dans {dest}\\"
                      f"{_safe(m['name'])}.", f"<b>{m['name']}</b>: {len(m['songs'])} songs" + (" (update of the "
                      "existing playlist)" if update else "") + f".<br>The files will be copied to {dest}\\"
                      f"{_safe(m['name'])}."))
        ok = box.addButton(T("Ouvrir", "Open"), QMessageBox.AcceptRole)
        other = box.addButton(T("Autre dossier…", "Other folder…"), QMessageBox.ActionRole)
        box.addButton(T("Annuler", "Cancel"), QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is other:
            dest = QFileDialog.getExistingDirectory(self, T("Dossier des playlists", "Playlists folder"), dest)
            if not dest:
                return
        elif box.clickedButton() is not ok:
            return
        self.run(lambda: import_playlist(self.lib, pkg, dest), lambda r: (self.fill_playlists(r[0]), self.note(
                 T("playlist ouverte, fichiers dans ", "playlist opened, files in ") + r[1])),
                 T("Ouverture de la playlist ", "Opening the playlist ") + m["name"] + "…")

    def add_files(self):
        exts = " ".join("*" + x for x in AUDIO_EXT + SCORE_EXT + PROJECT_EXT)
        ps, _ = QFileDialog.getOpenFileNames(self, T("Ajouter des chansons", "Add songs"), "",
                                             T(f"Audio, partitions, projets ({exts});;Tous les fichiers (*)",
                                               f"Audio, scores, projects ({exts});;All files (*)"))
        if ps:
            self.add_paths(ps)

    def add_folder(self):
        p = QFileDialog.getExistingDirectory(self, T("Dossier de stems", "Stems folder"))
        if p:
            self.add_paths([p], self.current_song() if QMessageBox.question(
                self, appinfo.NAME, T("Associer ce dossier à la chanson choisie ? (Non : nouvelle chanson)",
                                      "Attach this folder to the selected song? (No: new song)")) == QMessageBox.Yes
                and self.current_song() else None)

    def new_song(self):
        title, ok = QInputDialog.getText(self, appinfo.NAME, T("Titre :", "Title:"))
        if ok and title.strip():
            sid = self.lib.add_song(title.strip())
            if self.current_playlist():
                self.lib.add_to(self.current_playlist(), sid)
            self.save()
            self.fill_playlists()
            self.fill_songs(sid)

    def cell_edited(self, it):
        sid = self.table.item(it.row(), 0).data(Qt.UserRole)
        if it.column() in (0, 1) and sid in self.lib.songs:
            self.lib.songs[sid]["title" if it.column() == 0 else "artist"] = it.text().strip()
            self.save()
            self.fill_detail()

    def remove_song(self):
        sid, pid = self.current_song(), self.current_playlist()
        if not sid:
            return
        if pid:
            self.lib.remove_from(pid, sid)
        elif QMessageBox.question(self, appinfo.NAME, T("Supprimer cette chanson de la bibliothèque et de toutes les "
                                                        "playlists ? Ses fichiers ne sont pas supprimés.",
                                                        "Delete this song from the library and every playlist? Its "
                                                        "files are not deleted.")) == QMessageBox.Yes:
            self.lib.remove_song(sid)
        else:
            return
        self.save()
        self.fill_playlists()

    def reorder(self, sid, row):
        """A song dragged (or Ctrl+arrows) to another row of the playlist."""
        pid = self.current_playlist()
        if pid and sid in self.lib.songs:
            self.lib.move_to(pid, sid, row)
            self.save()
            self.fill_songs(sid)

    def move(self, step):
        sid, pid = self.current_song(), self.current_playlist()
        if sid and pid:
            self.lib.move(pid, sid, step)
            self.save()
            self.fill_songs(sid)

    def add_to_playlist_menu(self):
        sid = self.current_song()
        if not sid:
            return
        m = QMenu(self)
        for p in self.lib.playlists:
            a = m.addAction(p["name"], lambda pid=p["id"]: (self.lib.add_to(pid, sid), self.save(), self.fill_playlists()))
            a.setEnabled(sid not in p["songs"])
        m.addSeparator()
        m.addAction(T("Nouvelle playlist…", "New playlist…"), lambda: self._new_with(sid))
        m.exec(self.add_to_btn.mapToGlobal(self.add_to_btn.rect().bottomLeft()))

    def _new_with(self, sid):
        name, ok = QInputDialog.getText(self, appinfo.NAME, T("Nom de la playlist :", "Playlist name:"))
        if ok and name.strip():
            pid = self.lib.new_playlist(name.strip())
            self.lib.add_to(pid, sid)
            self.save()
            self.fill_playlists()

    def song_menu(self, pos):
        if not self.current_song():
            return
        m = QMenu(self)
        m.addAction("▶ " + T("Jouer", "Play"), self.play)
        m.addAction(T("Associer une partition Guitar Pro… (calée automatiquement)",
                      "Attach a Guitar Pro score… (synced automatically)"), lambda: self.pick("score"))
        m.addAction(T("Ajouter à une playlist…", "Add to a playlist…"), self.add_to_playlist_menu)
        m.addAction(self.remove_btn.text(), self.remove_song)
        m.exec(self.table.viewport().mapToGlobal(pos))

    def pick(self, kind):
        sid = self.current_song()
        if not sid:
            return
        s = self.lib.songs[sid]
        start = os.path.dirname(next((s[k] for k in FIELDS if exists(s.get(k))), "")) if any(
            exists(s.get(k)) for k in FIELDS) else ""
        if kind == "project":
            m = QMenu(self)
            m.addAction(T("Projet (.rpp, .dawproject)…", "Project (.rpp, .dawproject)…"), lambda: self._pick_file(
                kind, start, T("Projets (*.rpp *.dawproject)", "Projects (*.rpp *.dawproject)")))
            m.addAction(T("Dossier de stems…", "Stems folder…"), lambda: self._pick_dir(kind, start))
            m.exec(self.cursor().pos())
            return
        exts = AUDIO_EXT if kind == "audio" else SCORE_EXT
        self._pick_file(kind, start, f"{'Audio' if kind == 'audio' else 'Guitar Pro'} ("
                        + " ".join("*" + x for x in exts) + ")")

    def _pick_file(self, kind, start, flt):
        p, _ = QFileDialog.getOpenFileName(self, appinfo.NAME, start, flt)
        if p:
            self.set_field(kind, p)

    def _pick_dir(self, kind, start):
        p = QFileDialog.getExistingDirectory(self, appinfo.NAME, start)
        if p:
            self.set_field(kind, p)

    def set_field(self, kind, path):
        sid = self.current_song()
        if sid:
            self.attach(sid, kind, path)
            self.save()
            self.fill_songs(sid)
            if path and kind in ("score", "audio"):
                self.auto_sync([sid])

    # ------------------------------------------------------------ actions
    def play(self):
        import gui
        sid = self.current_song()
        if not sid:
            return
        s = self.lib.songs[sid]
        st = status(s)
        gui.open_player(s["score"] if st["score"] else None, s["audio"] if st["audio"] else None)

    def song_sheet(self):
        sid = self.current_song()
        if not sid:
            return
        s = dict(self.lib.songs[sid])

        def work():
            placed = auto_place(s)
            return make_sheet(s, placed=placed), placed

        def done(r):
            path, placed = r
            self.store_placed({sid: placed})
            self.note(T("fiche : ", "sheet: ") + path)
            self.open_file(path)
        self.run(work, done, T("Fiche du morceau : ", "Song sheet: ") + s["title"] + "…")

    def store_placed(self, placed):
        """{song id: auto_place result or None}: keep the lyrics placed for the sheets (same as the Lyrics
        dialog's From the audio, without the score write)."""
        n = 0
        for sid, r in placed.items():
            if r and sid in self.lib.songs:
                self.lib.update(sid, lyrics_lines=r["lines"], lyrics_sha=r["sha"])
                n += 1
        if n:
            self.save()
            self.note(T(f"paroles placées depuis l'audio : {n} chanson(s)", f"lyrics placed from the audio: {n} song(s)"))

    def playlist_sheets(self):
        pid = self.current_playlist()
        p = self.lib.playlist(pid) if pid else None
        if not p:
            QMessageBox.information(self, appinfo.NAME, T("Choisis d'abord une playlist à gauche.",
                                                          "Choose a playlist on the left first."))
            return
        ids = list(self.lib.songs_of(pid))
        songs = [self.lib.songs[k] for k in ids]
        with_score = [s for s in songs if status(s)["score"]]
        if not with_score:
            QMessageBox.information(self, appinfo.NAME, T("Aucune chanson de cette playlist n'a de partition.",
                                                          "No song of this playlist has a score."))
            return
        start = os.path.join(default_import_dir(), _safe(p["name"]) + " - " + T("fiches", "sheets") + ".pdf")
        out, _ = QFileDialog.getSaveFileName(self, T("Fiches de la playlist", "Playlist sheets"), start, "PDF (*.pdf)")
        if not out:
            return
        missing = [s["title"] for s in songs if s not in with_score]
        import gui, sheet
        lang = gui.LANG
        todo = [(k, dict(s)) for k, s in zip(ids, songs) if s in with_score]

        def work():
            placed, items = {}, []
            for k, s in todo:
                placed[k] = auto_place(s)
                items.append((s["score"], s.get("title"), s.get("lyrics") or None,
                              placed[k]["lines"] if placed[k] else timed_lyrics(s)))
            return sheet.book(items, out, title=p["name"], lang=lang), placed

        def done(r):
            (path, failed), placed = r
            self.store_placed(placed)
            for title in missing:
                self.note(T("sans partition, pas de fiche : ", "no score, no sheet: ") + title)
            for title, err in failed:
                self.note(T("fiche impossible : ", "sheet failed: ") + f"{title} ({err})")
            self.note(T("fiches : ", "sheets: ") + path)
            self.open_file(path)
        self.run(work, done,
                 T("Fiches de la playlist…", "Playlist sheets…"))

    def edit_lyrics(self):
        from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox
        sid = self.current_song()
        if not sid:
            return
        s = self.lib.songs[sid]
        st = status(s)
        can_audio = st["score"] and (st["audio"] or (st["project"] and s.get("made_from") == "project"))
        d = QDialog(self)
        d.setWindowTitle(T("Paroles : ", "Lyrics: ") + s["title"])
        d.resize(580, 660)
        v = QVBoxLayout(d)
        hint = QLabel(T(
            "Texte facultatif. Avec « Depuis l'audio », les paroles sont reconnues sur la voix (piste chant du "
            "multipiste, sinon voix séparée du morceau) et placées dans le temps : si tu as tapé le texte, c'est "
            "ton texte qui est calé sur la voix (plus juste que la reconnaissance). Chaque ligne va alors dans sa "
            "section de la fiche et au-dessus du temps où elle est chantée dans la partition.\n"
            "Sans audio, une ligne [Nom de section] place une partie à côté de cette section sur la fiche.",
            "Optional text. With \"From the audio\", the lyrics are recognized on the vocals (the multitrack's "
            "vocal track, else the song's separated vocals) and placed in time: if you typed the text, your text "
            "is synced to the vocals (more accurate than the recognition). Each line then goes to its section of "
            "the sheet and above the beat where it is sung in the score.\n"
            "Without audio, a line [Section name] puts a part next to that section on the sheet."))
        hint.setWordWrap(True)
        hint.setStyleSheet("color:palette(mid)")
        v.addWidget(hint)
        ed = QPlainTextEdit(s.get("lyrics") or "")
        v.addWidget(ed, 1)
        timed = timed_lyrics(s)
        info = QLabel(T(f"{len(timed)} lignes placées dans le temps sur la partition actuelle.",
                        f"{len(timed)} lines placed in time on the current score.") if timed else
                      T("Pas encore placées dans le temps.", "Not placed in time yet."))
        info.setStyleSheet("color:palette(mid)")
        v.addWidget(info)
        in_score = QCheckBox(T("Écrire aussi les paroles dans la partition (.gp)", "Also write the lyrics in the score (.gp)"))
        in_score.setChecked(True)
        in_score.setEnabled(bool(st["score"]) and s["score"].lower().endswith(".gp"))
        v.addWidget(in_score)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        from_audio = bb.addButton("🎤 " + T("Depuis l'audio", "From the audio"), QDialogButtonBox.ActionRole)
        from_audio.setEnabled(bool(can_audio) and not self.job)
        if not can_audio:
            from_audio.setToolTip(T("Il faut une partition et l'audio du morceau (ou le multipiste dont la partition "
                                    "a été écrite)", "Needs a score and the song's audio (or the multitrack the score "
                                    "was written from)"))
        else:
            import lyrics as lyr_mod
            if not lyr_mod.model_ready():
                from_audio.setToolTip(T("La première fois, le modèle de reconnaissance (environ 460 Mo) est téléchargé "
                                        "une fois ; l'audio reste sur ton ordinateur.", "The first time, the recognition "
                                        "model (about 460 MB) is downloaded once; the audio stays on your computer."))
        want = {"audio": False}
        from_audio.clicked.connect(lambda: (want.update(audio=True), d.accept()))
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        v.addWidget(bb)
        if not d.exec():
            return
        text = ed.toPlainText().strip()
        changed = text != (s.get("lyrics") or "")
        self.lib.update(sid, lyrics=text)
        self.save()
        self.fill_detail()
        # from the audio, or the typed text changed while it was placed in time: place it (again)
        if want["audio"] or (changed and timed and can_audio):
            song = dict(self.lib.songs[sid])
            write_score = in_score.isChecked() and in_score.isEnabled()

            def done(r):
                if sid not in self.lib.songs:
                    return
                self.lib.update(sid, lyrics=r["text"], lyrics_lines=r["lines"], lyrics_sha=r["sha"])
                self.save()
                self.fill_songs(sid)
                self.note(T(f"paroles placées : {len(r['lines'])} lignes", f"lyrics placed: {len(r['lines'])} lines") +
                          (T(f", écrites dans la partition (piste {r['track']})", f", written in the score (track "
                             f"{r['track']})") if r["track"] else ""))
            self.run(lambda: place_lyrics(song, write_score), done,
                     T("Paroles depuis l'audio : ", "Lyrics from the audio: ") + s["title"] + "…")

    def open_file(self, p):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        if p and os.path.exists(p):
            QDesktopServices.openUrl(QUrl.fromLocalFile(p))

    def score_source(self, st):
        """Where the score is written from: "project", "audio" or None."""
        if st.get("project") and st.get("audio"):
            return self.src_cb.currentData()
        return "project" if st.get("project") else "audio" if st.get("audio") else None

    def write_score(self):
        sid = self.current_song()
        if sid:
            src = self.score_source(status(self.lib.songs[sid]))
            if src == "project":
                self.write()
            elif src == "audio":
                self.generate()

    def write(self):
        import gui
        sid = self.current_song()
        if not sid:
            return
        s = self.lib.songs[sid]
        w = gui.open_writer(s["project"])
        w.export_hooks = [(os.path.abspath(s["project"]), lambda outs, sid=sid: self.exported(sid, outs, "project"))]

    def exported(self, sid, outs, how):
        score = next((o for o in outs if o.lower().endswith(SCORE_EXT) and os.path.exists(o)), None)
        if score and sid in self.lib.songs:
            self.lib.update(sid, score=score, made_from=how)
            self.save()
            self.fill_songs(sid)
            self.note(T("partition rattachée : ", "score attached: ") + score)
            st = status(self.lib.songs[sid])
            if how == "project" and st["audio"] and exists(self.lib.songs[sid].get("project")):
                s = dict(self.lib.songs[sid])
                self.run(lambda: master_audio(s), lambda how_: (self.note(
                    T("audio du morceau calé exactement sur la partition", "song audio synced exactly to the score")
                    if how_ == "offset" else T("calage automatique enregistré", "automatic sync saved")),
                    self.fill_songs(sid)),
                         T("Audio du morceau dans la partition : ", "Song audio into the score: ") + s["title"] + "…")

    def run(self, fn, done, label, quiet=False):
        """Runs fn in a thread (one task at a time); quiet = failures only written in the log."""
        import gui
        if self.job:
            return False
        self.job = gui.Job(fn)
        self.job.log.connect(lambda t: self.log.insertPlainText(t) or self.log.ensureCursorVisible())
        self.job.done.connect(done)
        self.job.failed.connect(lambda m: self._failed(m, quiet))
        self.job.finished.connect(self._finished)
        self.statusBar().showMessage(label)
        self.progress.setRange(0, 0)
        self.progress.setVisible(True)
        self.note(f"=== {label}")
        self.log.appendPlainText("")  # the task's output starts on its own line
        self.job.start()
        self.fill_detail()
        return True

    # ------------------------------------------------------------ editing in Guitar Pro
    def edit_in_gp(self):
        import gpedit
        sid = self.current_song()
        if not sid or not status(self.lib.songs[sid])["score"]:
            return
        s = self.lib.songs[sid]
        try:
            base = gpedit.reconcile(s)[0]  # changes made before (Riffdesk closed): taken first
            if base:
                self.lib.update(sid, **base)
            if not self.lib.songs[sid].get("score_bars"):
                self.lib.update(sid, **gpedit.baseline(s))
            self.save()
        except Exception as e:  # noqa: BLE001 - the score opens anyway
            self.note(T("ERREUR : ", "ERROR: ") + str(e))
        app = gpedit.open_in_guitar_pro(s["score"])
        p = os.path.abspath(s["score"])
        if p not in [os.path.abspath(f) for f in self.gp_watch.files()]:
            self.gp_watch.addPath(p)
        self.note(T(f"partition ouverte dans {app or 'Guitar Pro'} : enregistre-la (Ctrl+S) et Riffdesk la relit",
                    f"score opened in {app or 'Guitar Pro'}: save it (Ctrl+S) and Riffdesk reads it again"))

    def _score_file_changed(self, path):
        if os.path.exists(path) and path not in self.gp_watch.files():
            self.gp_watch.addPath(path)  # saved by replacing the file: watch the new one
        self._gp_timer.start()

    def check_scores(self, paths=None):
        """Takes into account the scores changed since last seen (all songs, or those at `paths`)."""
        import gpedit
        if paths is not None:
            paths = {os.path.normcase(os.path.abspath(p)) for p in paths}
        changed = False
        for sid, s in list(self.lib.songs.items()):
            if not exists(s.get("score")):
                continue
            if paths is not None and os.path.normcase(os.path.abspath(s["score"])) not in paths:
                continue
            try:
                up, msgs = gpedit.reconcile(s)
            except Exception as e:  # noqa: BLE001 - a file being written, unreadable...
                self.note(f"{s['title']}: " + T("partition illisible pour l'instant : ", "score unreadable for now: ") + str(e))
                continue
            if up:
                self.lib.update(sid, **up)
                changed = True
                if "score_bars" in up:  # a real change (not only the first sight)
                    self.note(T(f"{s['title']} : partition modifiée, prise en compte", f"{s['title']}: score changed, "
                                "taken into account") + "".join(f" — {T(*m)}" for m in msgs))
        if changed:
            self.save()
            self.fill_songs(self.current_song())

    def changeEvent(self, e):
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.ActivationChange and self.isActiveWindow() and self.gp_watch.files():
            self._gp_timer.start()  # back from Guitar Pro (in case a save was missed)
        super().changeEvent(e)

    def _failed(self, m, quiet):
        import cloud
        self.note(T("ERREUR : ", "ERROR: ") + m)
        if cloud.UPDATE_MARK in (m or ""):  # band server needs a newer version: offer it (even on auto-sync)
            import re
            mv = re.search(r"Riffdesk (\S+) or newer", m)
            if QMessageBox.question(self, appinfo.NAME, T(
                    f"Ton groupe utilise une version plus récente de Riffdesk{' (' + mv.group(1) + ' ou plus)' if mv else ''}. "
                    "Mets à jour pour partager et synchroniser les playlists (le reste de l'appli fonctionne sans).\n\n"
                    "Mettre à jour maintenant ?",
                    f"Your band uses a newer Riffdesk{' (' + mv.group(1) + ' or newer)' if mv else ''}. Update to share "
                    "and sync playlists (the rest of the app works without it).\n\nUpdate now?")) == QMessageBox.Yes:
                import updates
                updates.update_now(self)
            return
        if not quiet:
            QMessageBox.warning(self, appinfo.NAME, m.splitlines()[0] if m else "")

    def _finished(self):
        self.job = None
        self.progress.setVisible(False)
        self.statusBar().clearMessage()
        self.fill_songs()

    def generate(self):
        sid = self.current_song()
        if not sid:
            return
        s = dict(self.lib.songs[sid])
        if exists(s.get("score")) and QMessageBox.question(
                self, appinfo.NAME, T("Cette chanson a déjà une partition. En générer une nouvelle depuis l'audio ? "
                                      "(l'actuelle n'est pas effacée)", "This song already has a score. Generate a new "
                                      "one from the audio? (the current one is not erased)")) != QMessageBox.Yes:
            return
        s["score"] = None  # never overwrite a file: score_path_for picks a free name
        out = score_path_for(s)
        self.run(lambda: generate(s, out), lambda o: self.exported(sid, [o], "audio"),
                 T("Génération de la partition : ", "Generating the score: ") + s["title"] + "…")

    def separate(self):
        sid = self.current_song()
        if sid:
            s = self.lib.songs[sid]
            self.run(lambda: separate_song(s), lambda _r: None,
                     T("Séparation des instruments : ", "Separating the instruments: ") + s["title"] + "…")

    def sync(self):
        sid = self.current_song()
        if sid:
            s = self.lib.songs[sid]
            self.run(lambda: sync(s), lambda p: self.note(T("calage enregistré : ", "sync saved: ") + p),
                     T("Calage de la partition : ", "Syncing the score: ") + s["title"] + "…")

    def add_instrument(self):
        """Dialog: which instrument, from where (multitrack track, separated stem, audio file), its name."""
        from PySide6.QtWidgets import QButtonGroup, QDialog, QDialogButtonBox, QLineEdit, QRadioButton
        import add_instrument
        sid = self.current_song()
        if not sid:
            return
        s = self.lib.songs[sid]
        st = status(s)
        tracks = add_instrument.sources(s)["tracks"] if st["project"] else []
        d = QDialog(self)
        d.setWindowTitle(T("Ajouter un instrument : ", "Add an instrument: ") + s["title"])
        v = QVBoxLayout(d)
        kind = QComboBox()
        kind.addItem(T("Basse", "Bass"), "bass")
        kind.addItem(T("Guitare (ligne mélodique, une note à la fois)", "Guitar (melody line, one note at a time)"),
                     "guitar")
        v.addWidget(QLabel(T("<b>Instrument</b>", "<b>Instrument</b>")))
        v.addWidget(kind)
        v.addWidget(QLabel(T("<b>Depuis</b>", "<b>From</b>")))
        grp = QButtonGroup(d)
        r_track = QRadioButton(T("une piste du multipiste :", "a track of the multitrack:"))
        trk = QComboBox()
        for i, n in tracks:
            trk.addItem(n, i)
        r_stem = QRadioButton(T("l'instrument séparé de l'audio de la chanson", "the instrument separated from the "
                                "song's audio"))
        r_file = QRadioButton(T("des fichiers audio (DI, pistes du multipiste…) :", "audio files (DI, multitrack "
                                "tracks…):"))
        r_file.setToolTip(T("Plusieurs fichiers possibles (Ctrl+clic) : quand l'instrument a été enregistré sur "
                            "plusieurs pistes (une par passage), choisis-les toutes, elles sont mélangées.",
                            "Several files allowed (Ctrl+click): when the instrument was recorded on several "
                            "tracks (one per section), choose them all, they are mixed."))
        path = QLineEdit()
        path.setPlaceholderText(T("calé automatiquement sur l'audio de la chanson",
                                  "synced automatically on the song's audio"))
        browse = QPushButton("…")
        browse.setFixedWidth(30)
        browse.clicked.connect(lambda: (lambda ps: ps and (path.setText(" ; ".join(ps)), r_file.setChecked(True)))(
            QFileDialog.getOpenFileNames(d, appinfo.NAME, os.path.dirname(s.get("audio") or ""),
                                         "Audio (" + " ".join("*" + x for x in AUDIO_EXT) + ")")[0]))
        for b in (r_track, r_stem, r_file):
            grp.addButton(b)
        row = QHBoxLayout(); row.addWidget(r_track); row.addWidget(trk, 1); v.addLayout(row)
        v.addWidget(r_stem)
        row = QHBoxLayout(); row.addWidget(r_file); row.addWidget(path, 1); row.addWidget(browse); v.addLayout(row)
        r_track.setEnabled(bool(tracks)); trk.setEnabled(bool(tracks))
        r_stem.setEnabled(st["audio"]); r_file.setEnabled(st["audio"]); path.setEnabled(st["audio"])
        browse.setEnabled(st["audio"])
        name = QLineEdit()
        v.addWidget(QLabel(T("<b>Nom de la piste</b>", "<b>Track name</b>")))
        v.addWidget(name)

        def pick_defaults():
            k = kind.currentData()
            name.setText({"bass": T("Basse", "Bass"), "guitar": T("Guitare", "Guitar")}[k])
            words = ("bass", "basse") if k == "bass" else ("gt", "gtr", "guit", "solo", "lead")
            hit = next((j for j in range(trk.count()) if any(w in trk.itemText(j).lower() for w in words)), None)
            if hit is not None:
                trk.setCurrentIndex(hit)
            (r_track if tracks and (hit is not None or not st["audio"]) else r_stem).setChecked(True)
        kind.currentIndexChanged.connect(lambda *_: pick_defaults())
        pick_defaults()
        note = QLabel(T("La partition garde ses pistes ; la nouvelle s'ajoute à la fin (copie de l'original : "
                        "<i>nom.before-bass.gp</i>). Dans les reprises, seul le premier passage est écrit.",
                        "The score keeps its tracks; the new one is added at the end (copy of the original: "
                        "<i>name.before-bass.gp</i>). In repeats, only the first pass is written."))
        note.setWordWrap(True)
        note.setStyleSheet("color:palette(mid)")
        v.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(T("Ajouter", "Add"))
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        v.addWidget(bb)
        if d.exec() != QDialog.Accepted:
            return
        if r_track.isChecked():
            source = {"track": trk.currentData()}
        elif r_file.isChecked():
            files = [x.strip() for x in path.text().split(";") if x.strip()]
            if not files or not all(os.path.isfile(x) for x in files):
                QMessageBox.warning(self, appinfo.NAME, T("Choisis un ou plusieurs fichiers audio.",
                                                          "Choose one or more audio files."))
                return
            source = {"file": files if len(files) > 1 else files[0], "offset": None}
        else:
            source = {"stem": True}
        k, nm, s2 = kind.currentData(), name.text().strip() or add_instrument.KINDS[kind.currentData()]["name"], dict(s)
        same = add_instrument.track_names(s["score"]).count(nm)
        replace = False
        if same:
            box = QMessageBox(self)
            box.setWindowTitle(appinfo.NAME)
            box.setText(T(f"La partition a déjà {same} piste(s) « {nm} ». La nouvelle piste la remplace ?",
                          f"The score already has {same} track(s) \"{nm}\". Replace with the new track?"))
            rep = box.addButton(T("Remplacer", "Replace"), QMessageBox.AcceptRole)
            box.addButton(T("Ajouter en plus", "Add another"), QMessageBox.ActionRole)
            cancel = box.addButton(T("Annuler", "Cancel"), QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is cancel:
                return
            replace = box.clickedButton() is rep

        def done(r):
            self.check_scores([s2["score"]])  # the score changed: taken into account (sha, lyrics)
            text = T(f"Piste « {nm} » {'remplacée' if replace else 'ajoutée'} : {r['notes']} notes sur {r['bars']} des "
                     f"{r['of']} mesures. L'original est gardé à côté (.before-{k}.gp).",
                     f"Track \"{nm}\" {'replaced' if replace else 'added'}: {r['notes']} notes in {r['bars']} of the "
                     f"{r['of']} bars. The original is kept next to it (.before-{k}.gp).")
            if r["sparse"]:
                QMessageBox.warning(self, appinfo.NAME, text + "\n\n" + T(
                    "Peu de mesures ont des notes : si l'instrument a été enregistré sur plusieurs pistes (une par "
                    "passage), recommence en choisissant tous ses fichiers, ils seront mélangés.",
                    "Few bars have notes: if the instrument was recorded on several tracks (one per section), do "
                    "it again choosing all its files, they will be mixed."))
            else:
                QMessageBox.information(self, appinfo.NAME, text)
        self.run(lambda: add_instrument.add(s2, k, source, nm, log=lambda m: print(m, flush=True),
                                            replace=replace), done,
                 T("Ajout d'un instrument : ", "Adding an instrument: ") + s["title"] + "…")

    def auto_sync(self, todo):
        """Songs that just got a score or an audio: once they have both and no sync yet, the instruments are
        separated (the sync is much better on the stems) and the score synced, one song after the other."""
        todo = list(dict.fromkeys(todo))
        while todo:
            s = self.lib.songs.get(todo[0])
            st = status(s) if s else {}
            if st.get("audio") and st.get("score") and not st.get("synced"):
                break
            todo.pop(0)
        if not todo:
            return
        sid = todo.pop(0)
        s = dict(self.lib.songs[sid])

        def work():
            import separate
            if not separate.cached(s["audio"]):
                print("separating the instruments first (the sync is more precise on them)...", flush=True)
                separate_song(s)
            return sync(s)

        def done(p):
            self.note(T(f"{s['title']} : partition calée sur l'audio", f"{s['title']}: score synced to the audio"))
            QTimer.singleShot(0, lambda: self.auto_sync(todo))
        if not self.run(work, done, T("Calage automatique : ", "Automatic sync: ") + s["title"] + "…"):
            QTimer.singleShot(5000, lambda: self.auto_sync([sid] + todo))  # another task running: later

    # ------------------------------------------------------------ band (cloud)
    def account(self):
        from account import AccountDialog
        d = AccountDialog(self)
        d.exec()
        self.fill_playlists()

    def _client(self):
        """A signed-in cloud client, or None after offering the account window."""
        import cloud
        if cloud.configured():
            cl = cloud.Client()
            if cl.signed_in():
                return cl
        self.account()
        if cloud.configured():
            cl = cloud.Client()
            if cl.signed_in():
                return cl
        return None

    def publish(self):
        pid = self.current_playlist()
        p = self.lib.playlist(pid) if pid else None
        if not p:
            QMessageBox.information(self, appinfo.NAME, T("Choisis d'abord une playlist à gauche.",
                                                          "Choose a playlist on the left first."))
            return
        cl = self._client()
        if not cl:
            return
        if p.get("cloud"):
            return self.cloud_sync()
        import cloud
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            bands = cl.bands()
        except cloud.CloudError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, appinfo.NAME, str(e))
            return
        QApplication.restoreOverrideCursor()
        if not bands:
            QMessageBox.information(self, appinfo.NAME, T("Tu n'es dans aucun groupe : crée-le (et invite les membres) "
                                                          "dans Compte.", "You are not in a band: create it (and invite "
                                                          "the members) in Account."))
            return self.account()
        if len(bands) == 1:
            b = bands[0]
            if QMessageBox.question(self, appinfo.NAME, T(
                    f"Partager « {p['name']} » avec « {b['name']} » ? Les partitions et l'audio (en MP3) sont envoyés "
                    "sur le serveur du groupe.", f"Share \"{p['name']}\" with \"{b['name']}\"? The scores and the "
                    "audio (as MP3) are uploaded to the band's server.")) != QMessageBox.Yes:
                return
        else:
            name, ok = QInputDialog.getItem(self, appinfo.NAME, T("Partager avec quel groupe ?", "Share with which band?"),
                                            [x["name"] for x in bands], 0, False)
            if not ok:
                return
            b = next(x for x in bands if x["name"] == name)
        missing = [self.lib.songs[k]["title"] for k in self.lib.songs_of(pid)
                   if not status(self.lib.songs[k])["score"] or not status(self.lib.songs[k])["audio"]]
        if missing:
            self.note(T("sans partition ou sans audio (partagées quand même) : ",
                        "no score or no audio (shared anyway): ") + ", ".join(missing))

        def work():
            link = cloud.push(cl, self.lib, pid, b["id"])
            link["band_name"] = b["name"]
            self.lib.save()
            return link
        self.run(work, lambda _r: (self.note(T(f"playlist partagée avec {b['name']}", f"playlist shared with {b['name']}")),
                                   self.fill_playlists(pid)),
                 T("Envoi de la playlist au groupe…", "Uploading the playlist to the band…"))

    def cloud_sync(self, quiet=False):
        """Two-way sync with the bands, then separates (in the background) the received songs."""
        import cloud
        if quiet:
            cl = cloud.Client() if cloud.configured() else None
            if not cl or not cl.signed_in():
                return
        else:
            cl = self._client()
            if not cl:
                return

        def done(r):
            report, todo = r
            for line in report or [T("tout est à jour", "everything is up to date")]:
                self.note(line)
            self.fill_playlists()
            if todo:
                self._separate_queue(list(todo))
        self.run(lambda: cloud.sync(cl, self.lib), done,
                 T("Synchronisation avec le groupe…", "Syncing with the band…"), quiet=quiet)

    def _separate_queue(self, todo):
        """Separates the songs one after the other (each its own task: the window stays usable)."""
        while todo and (todo[0] not in self.lib.songs or status(self.lib.songs[todo[0]])["stems"]):
            todo.pop(0)
        if not todo:
            return
        sid = todo.pop(0)
        s = self.lib.songs[sid]
        if not self.run(lambda: separate_song(s), lambda _r: QTimer.singleShot(0, lambda: self._separate_queue(todo)),
                        T("Séparation des instruments : ", "Separating the instruments: ") + s["title"] + "…",
                        quiet=True):
            QTimer.singleShot(5000, lambda: self._separate_queue([sid] + todo))

    def open_folder(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        sid = self.current_song()
        if not sid:
            return
        s = self.lib.songs[sid]
        p = next((s[k] for k in ("score", "audio", "project") if exists(s.get(k))), None)
        if p:
            QDesktopServices.openUrl(QUrl.fromLocalFile(p if os.path.isdir(p) else os.path.dirname(p)))

    def closeEvent(self, e):
        if self.job and self.job.isRunning():
            if QMessageBox.question(self, appinfo.NAME, T("Une tâche est en cours. Fermer quand même ? Elle continue "
                                                          "en arrière-plan jusqu'à la fin.",
                                                          "A task is running. Close anyway? It goes on in the "
                                                          "background until it ends.")) != QMessageBox.Yes:
                e.ignore()
                return
        super().closeEvent(e)
