"""Score player: plays an audio file (or its separated stems, with mute/solo/volume per instrument) and
shows a Guitar Pro score as tab + rhythm with a cursor that follows the audio.

    uv run python gp_export/player.py [score.gp] [audio.mp3|.flac|.wav]

A .gp with an embedded audio track (written with a backing track, GP8) plays that track when no audio is given.
Separation: separate.py (Demucs ONNX), stems cached per audio file. Audio out: sounddevice (PortAudio).
"""
import bisect, math, os, sys, threading

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QObject, QPointF, QRectF, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QFontMetricsF, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout,
                               QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton, QScrollArea,
                               QSlider, QSplitter, QToolBar, QVBoxLayout, QWidget)

import appinfo, separate
from score import QN, Score

LANG = "fr"
SR = separate.SR
AUDIO_FILTER = "Audio (*.mp3 *.flac *.wav *.ogg *.aiff *.aif)"
SCORE_FILTER = "Guitar Pro (*.gp *.gpx *.gp5 *.gp4 *.gp3)"
STEM_NAMES = {"drums": ("Batterie", "Drums"), "bass": ("Basse", "Bass"), "guitar": ("Guitare", "Guitar"),
              "piano": ("Piano", "Piano"), "vocals": ("Voix", "Vocals"), "other": ("Autres", "Other"),
              "mix": ("Mix", "Mix")}
STEM_ORDER = ["guitar", "bass", "drums", "vocals", "piano", "other"]


def T(fr, en):
    return fr if LANG == "fr" else en


def fmt_time(s):
    s = max(0, s)
    return f"{int(s // 60)}:{s % 60:04.1f}"


# ---------------------------------------------------------------- recent songs (score + audio pairs)

def recent_songs(qs):
    import json
    try:
        rows = json.loads(qs.value("player/recent", "[]") or "[]")
    except ValueError:
        rows = []
    return [r for r in rows if os.path.exists(r.get("score", ""))]


def remembered_audio(qs, score):
    key = os.path.normcase(os.path.abspath(score))
    for r in recent_songs(qs):
        if os.path.normcase(r["score"]) == key and r.get("audio") and os.path.exists(r["audio"]):
            return r["audio"]
    return None


def remember_song(qs, score, audio):
    import json
    if not score:
        return
    score = os.path.abspath(score)
    rows = [r for r in recent_songs(qs) if os.path.normcase(r["score"]) != os.path.normcase(score)]
    qs.setValue("player/recent", json.dumps([{"score": score, "audio": os.path.abspath(audio)}] + rows[:19]))


# ---------------------------------------------------------------- audio

class Engine:
    """Mixes the channels (int16 [N, 2] each) in the PortAudio callback."""

    def __init__(self):
        self.names, self.data, self.gain = [], [], np.zeros(0, np.float32)
        self.n = 0
        self.pos = 0
        self.playing = False
        self.stream = None
        self.lock = threading.Lock()
        self.pre = None      # float32 [M, 2] count-in clicks: the first `lead` samples alone, the rest over the audio
        self.pre_pos = 0
        self.lead = 0

    def load(self, channels):
        """channels: [(name, int16 [N, 2] or float [2, N])]"""
        def pcm(w):
            if w.dtype == np.int16:
                return np.ascontiguousarray(w)
            return np.ascontiguousarray((np.clip(w, -1, 1).T * 32767).astype(np.int16))
        with self.lock:
            self.names = [c[0] for c in channels]
            self.data = [pcm(w) for _, w in channels]
            self.n = max((len(d) for d in self.data), default=0)
            self.gain = np.ones(len(self.data), np.float32)
            self.pos = min(self.pos, self.n)

    def set_gains(self, g):
        self.gain = np.asarray(g, np.float32)

    def _callback(self, out, frames, _time, _status):
        out.fill(0)
        if not self.playing:
            return
        with self.lock:
            pre = self.pre
            if pre is not None and self.pre_pos < self.lead:  # clicks alone before the audio starts
                k = min(frames, self.lead - self.pre_pos)
                out[:k] = pre[self.pre_pos:self.pre_pos + k]
                self.pre_pos += k
                if k == frames:
                    return
                out = out[k:]
                frames -= k
            a = self.pos
            b = min(a + frames, self.n)
            if b > a:
                mix = np.zeros((b - a, 2), np.float32)
                for d, g in zip(self.data, self.gain):
                    if g > 0 and a < len(d):
                        seg = d[a:min(b, len(d))]
                        mix[:len(seg)] += seg * (g / 32767.0)
                if pre is not None:  # the rest of the clicks over the audio
                    seg = pre[self.pre_pos:self.pre_pos + (b - a)]
                    mix[:len(seg)] += seg
                    self.pre_pos += b - a
                    if self.pre_pos >= len(pre):
                        self.pre = None
                out[:b - a] = np.clip(mix, -1, 1)
            self.pos = b
            if b >= self.n:
                self.playing = False

    def _ensure_stream(self):
        if self.stream is None:
            import sounddevice as sd
            self.stream = sd.OutputStream(samplerate=SR, channels=2, dtype="float32", callback=self._callback,
                                          latency="low")
            self.stream.start()

    def play(self, pre=None, lead=None):
        """pre: float32 [M, 2] count-in clicks; the audio starts at the current position after `lead`
        samples of them (default all), the remaining clicks play over it."""
        if not self.n:
            return
        self._ensure_stream()
        with self.lock:
            if self.pos >= self.n:
                self.pos = 0
            self.pre, self.pre_pos = pre, 0
            self.lead = len(pre) if pre is not None and lead is None else int(lead or 0)
            self.playing = True

    def pause(self):
        with self.lock:
            self.playing = False
            self.pre = None

    def seek(self, sec):
        with self.lock:
            self.pos = int(min(max(sec, 0.0) * SR, self.n))
            self.pre = None

    def time(self):
        """Time of the sample being heard (output latency taken into account)."""
        t = self.pos / SR
        if self.playing and not (self.pre is not None and self.pre_pos < self.lead) and self.stream is not None:
            t -= self.stream.latency
        return max(0.0, t)

    def close(self):
        self.playing = False
        if self.stream is not None:
            self.stream.close()
            self.stream = None


def click_track(times, accents, length):
    """Clicks at `times` (s), accented ones higher, in a stereo float32 buffer of `length` seconds."""
    out = np.zeros((int(round(length * SR)), 2), np.float32)
    n = int(0.035 * SR)
    t = np.arange(n) / SR
    env = np.exp(-t / 0.008).astype(np.float32)
    for at, acc in zip(times, accents):
        a = int(round(at * SR))
        w = (0.6 if acc else 0.4) * env * np.sin(2 * np.pi * (1600 if acc else 1050) * t).astype(np.float32)
        w = w[:max(0, len(out) - a)]
        out[a:a + len(w)] += w[:, None]
    return out


def count_in(score, audio_sec, bars):
    """Count-in before playing from `audio_sec`: (audio time to start from = the beat at or before it,
    clicks buffer, seconds of clicks before the audio starts). The beats are those of the bar played there
    (6/8, 9/8, 12/8: dotted quarters), with its tempo (synced if the score is). Before the first bar, the
    audio plays from `audio_sec` and the clicks run over it so that they lead into bar 1."""
    if not score or not score.timeline or bars <= 0:
        return audio_sec, None, 0.0
    tl = score.timeline
    tk = score.tick(audio_sec - score.offset)
    k = bisect.bisect_right(score._starts, tk) - 1
    before = k < 0 or audio_sec < score.sec(tl[0]["start"]) + score.offset - 1e-3  # sync clamps tick()
    if before:
        k, tk = 0, tl[0]["start"]
    if tk >= tl[-1]["end"]:
        return audio_sec, None, 0.0
    m = tl[k]
    bar = score.bars[m["bar"]]
    num, den = bar["num"], bar["den"]
    beats = num // 3 if den == 8 and num % 3 == 0 and num > 3 else num
    blen = (m["end"] - m["start"]) / beats
    i = int((tk - m["start"]) // blen)
    start = m["start"] + i * blen
    beat = (score.sec(m["end"]) - score.sec(m["start"])) / beats  # linear inside a bar
    if beat <= 0.05 or beat > 4:
        return audio_sec, None, 0.0
    n = beats * bars
    clicks = click_track([j * beat for j in range(n)], [j % beats == 0 for j in range(n)], n * beat)
    at = max(0.0, score.sec(start) + score.offset)
    if before:  # the audio before bar 1 plays under the end of the count-in
        return audio_sec, clicks, max(0.0, n * beat - (at - audio_sec))
    return at, clicks, n * beat


# ---------------------------------------------------------------- score view

BG = INK = MUTE = LINE = ACCENT = CURSOR = PLAYBAR = ACCENT2 = None


def set_colors():
    """Tab view colours from the current theme (theme.apply calls it again on a change)."""
    import theme
    global BG, INK, MUTE, LINE, ACCENT, CURSOR, PLAYBAR, ACCENT2
    c = theme.C
    BG, INK, MUTE, LINE, ACCENT, ACCENT2 = (QColor(c[k]) for k in ("tab_bg", "tab_ink", "tab_mute", "tab_line",
                                                                     "tab_accent", "tab_accent2"))
    CURSOR, PLAYBAR = QColor(*c["tab_cursor"]), QColor(*c["tab_playbar"])
    try:
        from PySide6.QtWidgets import QApplication
        for w in QApplication.allWidgets():
            if isinstance(w, QScrollArea) and w.objectName() == "tabscroll":
                w.setStyleSheet(f"QScrollArea#tabscroll{{background:{c['tab_bg']};border:none}}")
                w.viewport().update()
            elif type(w).__name__ == "TabView":
                w.update()
    except Exception:  # noqa: BLE001 - no app yet
        pass



set_colors()
# drum staff: GM note -> (position in half spaces from the top line, x head); unknown -> snare
DRUM_POS = {35: (7, 0), 36: (7, 0), 38: (3, 0), 40: (3, 0), 37: (3, 1), 91: (3, 1), 42: (-1, 1), 92: (-1, 1),
            46: (-1, 2), 44: (9, 1), 49: (-2, 1), 57: (-2, 1), 55: (-2, 1), 52: (-2, 1), 51: (0, 1), 59: (0, 1),
            93: (0, 1), 53: (0, 3), 50: (1, 0), 48: (1, 0), 47: (2, 0), 45: (2, 0), 43: (5, 0), 41: (5, 0),
            39: (3, 1), 54: (-1, 1), 56: (1, 1)}
REST_GLYPH = {1: "\U0001D13B", 2: "\U0001D13C", 4: "\U0001D13D", 8: "\U0001D13E", 16: "\U0001D13F",
              32: "\U0001D140", 64: "\U0001D141"}


class TabView(QWidget):
    seek = Signal(int, float)  # master bar, fraction of the bar
    PAD = 12  # space before the first and after the last beat of a bar

    def __init__(self):
        super().__init__()
        self.score, self.track = None, 0
        self.zoom = 1.0
        self.rows, self.boxes = [], {}  # rows: (y, height, [bar idx]); boxes: bar -> QRectF of the staff
        self.cursor = None  # (bar, tick in bar)
        self.setMinimumWidth(400)
        self.f_fret = QFont("Segoe UI", 9)
        self.f_fret.setBold(True)
        self.f_small = QFont("Segoe UI", 7)
        self.f_sec = QFont("Segoe UI", 9)
        self.f_sec.setBold(True)
        self.f_rest = QFont("Segoe UI Symbol", 13)
        self.f_src = QFont("Segoe UI", 7)
        self.f_src.setItalic(True)

    # geometry
    def strings(self):
        t = self.score.tracks[self.track]
        return 5 if t["percussion"] else max(1, len(t["tuning"]))

    def gap(self):
        return 13 * self.zoom

    def head(self):
        """Space above the staff (section name, bar number; drums: cymbals above the top line)."""
        return 44 if self.score.tracks[self.track]["percussion"] else 52  # room for bends above the staff

    def row_height(self):
        extra = 0 if self.score.tracks[self.track]["percussion"] else 22  # palm mute / let ring lines
        return self.head() + (self.strings() - 1) * self.gap() + 44 + 18 + extra

    def set_score(self, score, track=0):
        self.score, self.track, self.cursor = score, track, None
        self.relayout()

    def set_track(self, k):
        self.track = k
        self.relayout()

    def resizeEvent(self, e):
        if self.score and e.oldSize().width() != e.size().width():
            self.relayout()

    def onsets(self, b):
        """Beat positions of a bar (all voices) and the natural width of each step to the next one."""
        bar = self.score.bars[b]
        tr = self.score.tracks[self.track]
        pos = sorted({bt["pos"] for v in (tr["bars"][b] if b < len(tr["bars"]) else []) for bt in v
                      if bt["pos"] < bar["len"]} | {0})
        ends = pos[1:] + [bar["len"]]
        steps = [self.zoom * (12 + 24 * math.sqrt(max(e - p, 1) / QN)) for p, e in zip(pos, ends)]
        return pos, steps

    def ts_width(self, b):
        """Room for the time signature at the start of a bar where it changes (and of the first bar)."""
        bars = self.score.bars
        if b == 0 or (bars[b - 1]["num"], bars[b - 1]["den"]) != (bars[b]["num"], bars[b]["den"]):
            return 16 + 6 * self.zoom * max(len(str(bars[b]["num"])), len(str(bars[b]["den"])))
        return 0

    def bar_width(self, b):
        return sum(self.onsets(b)[1]) + 2 * self.PAD + self.ts_width(b)

    def relayout(self):
        self.rows, self.boxes, self.xmap = [], {}, {}
        if not self.score:
            self.setFixedHeight(100)
            self.update()
            return
        W = max(400, self.width())
        left, right = 34, 12
        h = self.row_height()
        y, row, x = 10, [], left
        widths = [self.bar_width(b) for b in range(len(self.score.bars))]

        def flush(row, y):
            used = sum(widths[b] for b in row)
            k = (W - left - right) / used if used else 1
            if len(row) < 3 and used < 0.6 * (W - left - right):
                k = 1  # a short last row keeps its natural widths
            xx = left
            for b in row:
                w = widths[b] * k
                self.boxes[b] = QRectF(xx, y + self.head(), w, (self.strings() - 1) * self.gap())
                pos, steps = self.onsets(b)
                tw = self.ts_width(b)
                f = (w - 2 * self.PAD - tw) / max(sum(steps), 1)
                xs = [xx + self.PAD + tw]
                for st in steps:
                    xs.append(xs[-1] + st * f)
                self.xmap[b] = (pos + [self.score.bars[b]["len"]], xs)
                xx += w
            self.rows.append((y, h, list(row)))
        for b, w in enumerate(widths):
            if row and x + w > W - right:
                flush(row, y)
                y += h
                row, x = [], left
            row.append(b)
            x += w
        if row:
            flush(row, y)
            y += h
        self.setFixedHeight(int(y + 20))
        self.update()

    def beat_x(self, b, pos):
        ps, xs = self.xmap[b]
        i = max(0, min(bisect.bisect_right(ps, pos) - 1, len(ps) - 2))
        return xs[i] + (xs[i + 1] - xs[i]) * (pos - ps[i]) / max(1, ps[i + 1] - ps[i])

    def x_pos(self, b, x):
        """Inverse of beat_x: tick inside bar b under the x coordinate."""
        ps, xs = self.xmap[b]
        i = max(0, min(bisect.bisect_right(xs, x) - 1, len(xs) - 2))
        return ps[i] + (ps[i + 1] - ps[i]) * max(0.0, min(1.0, (x - xs[i]) / max(1e-6, xs[i + 1] - xs[i])))

    def cursor_rect(self):
        if not self.cursor or self.cursor[0] not in self.boxes:
            return None
        b, tk = self.cursor
        r = self.boxes[b]
        return QRectF(self.beat_x(b, tk) - 1.5, r.top() - 12, 3, r.height() + 54)

    def set_cursor(self, c):
        old = self.cursor_rect()
        oldbar = self.cursor[0] if self.cursor else None
        self.cursor = c
        new = self.cursor_rect()
        for r in (old, new):
            if r is not None:
                self.update(r.adjusted(-4, -4, 4, 4).toAlignedRect())
        for b in {oldbar, c[0] if c else None} - {None}:
            if b in self.boxes:
                self.update(self.boxes[b].adjusted(-2, -14, 2, 46).toAlignedRect())

    def mousePressEvent(self, e):
        p = e.position()
        for b, r in self.boxes.items():
            if r.adjusted(0, -24, 0, 44).contains(p):
                self.seek.emit(b, self.x_pos(b, p.x()) / max(1, self.score.bars[b]["len"]))
                return

    # painting
    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(e.rect(), BG)
        if not self.score:
            p.setPen(MUTE)
            p.drawText(self.rect(), Qt.AlignCenter, T("Ouvrez une partition Guitar Pro", "Open a Guitar Pro score"))
            return
        p.setRenderHint(QPainter.Antialiasing)
        tr = self.score.tracks[self.track]
        n, g = self.strings(), self.gap()
        clip = QRectF(e.rect())
        for y, h, row in self.rows:
            if y > clip.bottom() or y + h < clip.top():
                continue
            top = y + self.head()
            x0, x1 = self.boxes[row[0]].left(), self.boxes[row[-1]].right()
            if self.cursor and self.cursor[0] in row:
                p.fillRect(self.boxes[self.cursor[0]].adjusted(0, -10, 0, 44), PLAYBAR)
            # tuning letters at the start of the row
            p.setFont(self.f_small)
            p.setPen(MUTE)
            if tr["tuning"] and not tr["percussion"]:
                for i, m in enumerate(tr["tuning"]):
                    p.drawText(QRectF(x0 - 30, top + i * g - 6, 24, 12), Qt.AlignRight | Qt.AlignVCenter,
                               "C C# D D# E F F# G G# A A# B".split()[m % 12])
            p.setPen(QPen(LINE, 1))
            for i in range(n):
                p.drawLine(int(x0), int(top + i * g), int(x1), int(top + i * g))
            for b in row:
                self.paint_bar(p, b, tr, top, n, g)
        r = self.cursor_rect()
        if r is not None:
            p.fillRect(r, CURSOR)
        p.end()

    def paint_bar(self, p, b, tr, top, n, g):
        r = self.boxes[b]
        bar = self.score.bars[b]
        bottom = top + (n - 1) * g
        p.setPen(QPen(INK if bar["repeatStart"] or bar["repeatCount"] else LINE, 1))
        p.drawLine(int(r.left()), int(top), int(r.left()), int(bottom))
        p.drawLine(int(r.right()), int(top), int(r.right()), int(bottom))
        if bar["repeatStart"]:
            p.setPen(QPen(INK, 2.5))
            p.drawLine(int(r.left() + 2), int(top), int(r.left() + 2), int(bottom))
        if bar["repeatCount"]:
            p.setPen(QPen(INK, 2.5))
            p.drawLine(int(r.right() - 2), int(top), int(r.right() - 2), int(bottom))
            p.setFont(self.f_small)
            p.drawText(QRectF(r.right() - 30, top - 14, 28, 12), Qt.AlignRight, f"x{bar['repeatCount']}")
        p.setFont(self.f_small)
        p.setPen(MUTE)
        hy = top - self.head() + 16  # header line: bar number, time signature
        p.drawText(QRectF(r.left() + 2, hy, 30, 12), Qt.AlignLeft, str(b + 1))
        if bar["section"]:
            p.setFont(self.f_sec)
            p.setPen(ACCENT)
            p.drawText(QRectF(r.left() + 2, hy - 15, 400, 14), Qt.AlignLeft, bar["section"])
        src = tr.get("src")
        if src and src[b] is not None and (b == 0 or src[b - 1] != src[b]):
            p.setFont(self.f_src)  # merged track: name of the track the bar comes from
            p.setPen(ACCENT2)
            name = self.score.tracks[src[b]]["name"] or ""
            r2 = QRectF(r.left() + 54, hy, max(10, r.width() - 56), 12)
            p.drawText(r2, Qt.AlignLeft, QFontMetricsF(self.f_src).elidedText(name, Qt.ElideRight, r2.width()))
        tw = self.ts_width(b)
        if tw:  # time signature: numerator over denominator across the staff
            h = bottom - top
            f = QFont("Segoe UI", 1)
            f.setBold(True)
            f.setPixelSize(max(10, int(h * 0.5)))
            p.setFont(f)
            p.setPen(INK)
            x0 = r.left() + 4
            for txt, yc in ((str(bar["num"]), top + h * 0.25), (str(bar["den"]), top + h * 0.75)):
                rr = QRectF(x0, yc - h * 0.27, tw - 6, h * 0.54)
                p.fillRect(rr.adjusted(1, 2, -1, -2), BG)
                p.drawText(rr, Qt.AlignCenter, txt)
        voices = tr["bars"][b] if b < len(tr["bars"]) else []
        fm = QFontMetricsF(self.f_fret)
        for vi, voice in enumerate(voices):
            for beat in voice:
                x = self.beat_x(b, beat["pos"])
                for nt in beat["notes"]:
                    if tr["percussion"]:
                        self.paint_drum(p, x, top, g, nt.get("m", 38))
                        continue
                    y = top + (n - nt["s"]) * g
                    txt = self.fret_text(nt)
                    w = fm.horizontalAdvance(txt) + 2
                    p.fillRect(QRectF(x - w / 2, y - 6, w, 12), BG)
                    p.setFont(self.f_fret)
                    p.setPen(MUTE if nt.get("tie") else INK)
                    p.drawText(QRectF(x - w / 2, y - 7, w, 14), Qt.AlignCenter, txt)
            if vi == 0:
                self.paint_rhythm(p, b, voice, bottom + 12)
        if not tr["percussion"]:
            self.paint_techniques(p, b, tr, top, n, g, bottom)

    @staticmethod
    def fret_text(nt):
        txt = "x" if nt.get("x") else str(nt["f"])
        if nt.get("h") == 1:
            txt = f"<{txt}>"
        if nt.get("tie") or nt.get("g"):
            txt = f"({txt})"
        return txt

    def next_note(self, tr, b, vi, k, string):
        """(bar, beat) of the next note on `string` after beat k of voice vi in bar b (this bar or the next)."""
        voice = tr["bars"][b][vi]
        for bt in voice[k + 1:]:
            if any(n["s"] == string for n in bt["notes"]):
                return b, bt
            if bt["notes"]:
                return None
        if b + 1 < len(tr["bars"]) and vi < len(tr["bars"][b + 1]):
            for bt in tr["bars"][b + 1][vi][:1]:
                if any(n["s"] == string for n in bt["notes"]):
                    return b + 1, bt
        return None

    def paint_techniques(self, p, b, tr, top, n, g, bottom):
        """Hammer-on/pull-off arcs, slides, bends, vibrato, harmonics/tapping/trill marks above the staff,
        palm mute / let ring lines under the rhythm."""
        fm = QFontMetricsF(self.f_fret)
        r = self.boxes[b]
        lane = top - 9  # just above the top line
        lanes = {"pm": bottom + 50, "lr": bottom + 50}
        pen = QPen(INK, 1.1)
        same_row = lambda b2: b2 in self.boxes and self.boxes[b2].top() == r.top()
        for vi, voice in enumerate(tr["bars"][b]):
            for k, bt in enumerate(voice):
                x = self.beat_x(b, bt["pos"])
                x_end = self.beat_x(b, min(bt["pos"] + bt["len"], self.score.bars[b]["len"]))
                marks = []
                if bt.get("vib") or any(nt.get("v") for nt in bt["notes"]):
                    wide = bt.get("vib") == 2 or any(nt.get("v") == 2 for nt in bt["notes"])
                    self.wave(p, x - 2, max(x + 12, x_end - 4), lane, 2.6 if wide else 1.6)
                if bt.get("tap") or any(nt.get("lt") for nt in bt["notes"]):
                    marks.append("T")
                if bt.get("trem"):  # tremolo picking: slashes on the stem
                    p.setPen(QPen(INK, 1.4))
                    for i in range(3):
                        yy = bottom + 18 + i * 4
                        p.drawLine(QPointF(x - 4, yy + 2), QPointF(x + 4, yy - 2))
                if bt.get("whammy"):
                    marks.append("w/bar")
                for nt in bt["notes"]:
                    y = top + (n - nt["s"]) * g
                    w = fm.horizontalAdvance(self.fret_text(nt)) + 2
                    if nt.get("h") in (2, 3, 4, 5, 6):
                        marks.append({2: "A.H.", 3: "P.H.", 4: "T.H.", 5: "S.H.", 6: "Fdbk."}[nt["h"]])
                    if nt.get("tr"):
                        marks.append("tr")
                    nxt = None
                    if nt.get("hp") or nt.get("sl") in (1, 2):
                        nxt = self.next_note(tr, b, vi, k, nt["s"])
                    x2 = None
                    if nxt:
                        b2, bt2 = nxt
                        x2 = self.beat_x(b2, bt2["pos"]) if (b2 == b or same_row(b2)) else r.right() + 6
                    if nt.get("hp"):  # arc over the two notes, H or P on top
                        xa, xb = x + w / 2 - 2, (x2 - 4) if x2 else x + 16
                        p.setPen(pen)
                        p.setBrush(Qt.NoBrush)
                        p.drawArc(QRectF(xa, y - 12, max(6, xb - xa), 10), 0, 180 * 16)
                        p.setFont(self.f_small)
                        p.drawText(QRectF((xa + xb) / 2 - 6, y - 23, 12, 11), Qt.AlignCenter, nt["hp"])
                    sl = nt.get("sl")
                    if sl in (1, 2):  # slide to the next note, up or down
                        f2 = next((m["f"] for m in nxt[1]["notes"] if m["s"] == nt["s"]), nt["f"]) if nxt else nt["f"]
                        d = -1 if f2 > nt["f"] else 1
                        xa, xb = x + w / 2 + 1, (x2 - 7) if x2 else x + 16
                        p.setPen(QPen(INK, 1.2))
                        p.drawLine(QPointF(xa, y + 3 * d), QPointF(max(xa + 4, xb), y - 3 * d))
                        if sl == 2:
                            p.setPen(pen)
                            p.drawArc(QRectF(xa - 3, y - 13, max(6, xb - xa + 6), 10), 0, 180 * 16)
                    elif sl in (3, 4, 5, 6):  # slide out of the note
                        d = -1 if sl in (3, 6) else 1
                        p.setPen(QPen(INK, 1.2))
                        p.drawLine(QPointF(x + w / 2 + 1, y), QPointF(x + w / 2 + 12, y + 5 * d))
                    si = nt.get("si")
                    if si:  # slide into the note
                        d = 1 if si == 1 else -1
                        p.setPen(QPen(INK, 1.2))
                        p.drawLine(QPointF(x - w / 2 - 12, y + 5 * d), QPointF(x - w / 2 - 1, y))
                    if nt.get("bp"):
                        self.bend(p, x + w / 2, y, lane - 6, nt["bp"])
                if marks:
                    p.setFont(self.f_small)
                    p.setPen(INK)
                    p.drawText(QRectF(x - 20, lane - 20, 40, 11), Qt.AlignCenter, " ".join(dict.fromkeys(marks)))
        # palm mute / let ring: one line per run of beats
        for key, label in (("pm", "P.M."), ("lr", "let ring")):
            beats = [bt for v in tr["bars"][b][:1] for bt in v]
            on = [any(nt.get(key) for nt in bt["notes"]) for bt in beats]
            prev = tr["bars"][b - 1][0][-1] if b and tr["bars"][b - 1] and tr["bars"][b - 1][0] else None
            cont = bool(prev and any(nt.get(key) for nt in prev["notes"])) and same_row(b - 1)
            i = 0
            while i < len(beats):
                if not on[i]:
                    i += 1
                    continue
                j = i
                while j + 1 < len(beats) and (on[j + 1] or not beats[j + 1]["notes"]):
                    j += 1
                while j > i and not on[j]:
                    j -= 1
                xa = self.beat_x(b, beats[i]["pos"]) - 4
                last = beats[j]
                xb = self.beat_x(b, min(last["pos"] + last["len"], self.score.bars[b]["len"])) - 2
                yy = lanes[key] + (11 if key == "lr" and any(any(nt.get("pm") for nt in bt["notes"]) for bt in beats) else 0)
                p.setFont(self.f_small)
                p.setPen(MUTE)
                if i == 0 and cont:
                    xa = r.left()
                else:
                    p.drawText(QRectF(xa, yy - 6, 60, 11), Qt.AlignLeft | Qt.AlignVCenter, label)
                    xa += QFontMetricsF(self.f_small).horizontalAdvance(label) + 3
                if xb > xa:
                    p.setPen(QPen(MUTE, 1, Qt.DashLine))
                    p.drawLine(QPointF(xa, yy), QPointF(xb, yy))
                i = j + 1

    def wave(self, p, xa, xb, y, amp):
        from PySide6.QtGui import QPainterPath
        path = QPainterPath(QPointF(xa, y))
        x, up = xa, True
        while x < xb:
            path.quadTo(QPointF(x + 2, y - amp if up else y + amp), QPointF(x + 4, y))
            x += 4
            up = not up
        p.setPen(QPen(INK, 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)

    @staticmethod
    def bend_label(v):
        whole, q = divmod(int(v), 4)
        frac = {0: "", 1: "¼", 2: "½", 3: "¾"}[q]
        if whole == 1 and not frac:
            return "full"
        return (str(whole) if whole else "") + frac or "0"

    def bend(self, p, x, y, ytop, points):
        """Bend arrows from the bend points (offset 0..60, value in quarter tones): prebend, bend, release."""
        from PySide6.QtGui import QPainterPath, QPolygonF
        vals = [v for _, v in points]
        v0, vmax, vend = vals[0], max(vals), vals[-1]
        p.setPen(QPen(INK, 1.2))
        p.setFont(self.f_small)

        def head(xh, yh, up):
            d = -1 if up else 1
            p.setBrush(INK)
            p.drawPolygon(QPolygonF([QPointF(xh, yh), QPointF(xh - 3, yh - 5 * d), QPointF(xh + 3, yh - 5 * d)]))
            p.setBrush(Qt.NoBrush)
        xp = x + 2
        if v0 > 0:  # prebend: straight up
            p.drawLine(QPointF(xp, y - 4), QPointF(xp, ytop + 5))
            head(xp, ytop, True)
            p.drawText(QRectF(xp - 14, ytop - 12, 28, 11), Qt.AlignCenter, self.bend_label(v0))
        if vmax > v0:
            path = QPainterPath(QPointF(xp, y - 2))
            path.quadTo(QPointF(xp + 9, y - 2), QPointF(xp + 9, ytop + 5))
            p.drawPath(path)
            head(xp + 9, ytop, True)
            p.drawText(QRectF(xp - 5, ytop - 12, 28, 11), Qt.AlignCenter, self.bend_label(vmax))
            xp += 9
        if vend < vmax:  # release
            path = QPainterPath(QPointF(xp, ytop + 1))
            path.quadTo(QPointF(xp + 9, ytop + 1), QPointF(xp + 9, y - 9))
            p.drawPath(path)
            head(xp + 9, y - 4, False)

    def paint_drum(self, p, x, top, g, midi):
        half, head = DRUM_POS.get(midi, (3, 0))
        y = top + half * g / 2
        r = g * 0.32
        p.setPen(QPen(LINE, 1))
        for ly in ([top - g] if half <= -2 else []) + ([top + 5 * g] if half >= 9 else []):
            p.drawLine(int(x - r - 3), int(ly), int(x + r + 3), int(ly))  # ledger line
        if head == 0:
            p.setPen(Qt.NoPen)
            p.setBrush(INK)
            p.drawEllipse(QRectF(x - r * 1.2, y - r, 2.4 * r, 2 * r))
            p.setBrush(Qt.NoBrush)
            return
        p.setPen(QPen(INK, 1.5))
        p.drawLine(QPointF(x - r, y - r), QPointF(x + r, y + r))
        p.drawLine(QPointF(x - r, y + r), QPointF(x + r, y - r))
        if head == 2:  # open hi-hat
            p.setPen(QPen(INK, 1))
            p.drawEllipse(QRectF(x - 3, y - g - 4, 6, 6))
        elif head == 3:  # bell
            p.drawEllipse(QRectF(x - r - 1.5, y - r - 1.5, 2 * r + 3, 2 * r + 3))

    def paint_rhythm(self, p, b, voice, y0):
        stem = 22
        flags = lambda bt: max(0, int(math.log2(max(bt["dur"], 1))) - 2) if bt["dur"] >= 8 else 0
        p.setPen(QPen(INK, 1.2))
        beamed = []  # groups of consecutive flagged notes inside one quarter
        group, gq = [], None
        for bt in voice:
            x = self.beat_x(b, bt["pos"])
            if bt["rest"]:
                p.setFont(self.f_rest)
                p.setPen(MUTE)
                p.drawText(QRectF(x - 8, y0 - 2, 16, 26), Qt.AlignCenter, REST_GLYPH.get(bt["dur"], ""))
                p.setPen(QPen(INK, 1.2))
                if group:
                    beamed.append(group)
                group, gq = [], None
                continue
            if bt["dur"] >= 2:
                p.drawLine(int(x), int(y0 + (stem / 2 if bt["dur"] == 2 else 0)), int(x), int(y0 + stem))
            for d in range(bt["dots"]):
                p.setBrush(INK)
                p.drawEllipse(QRectF(x + 3 + 4 * d, y0 + stem - 4, 2.6, 2.6))
                p.setBrush(Qt.NoBrush)
            q = bt["pos"] // QN
            if flags(bt):
                if group and q != gq:
                    beamed.append(group)
                    group = []
                group.append((x, flags(bt), bt))
                gq = q
            else:
                if group:
                    beamed.append(group)
                group, gq = [], None
        if group:
            beamed.append(group)
        for grp in beamed:
            for lvl in range(4):
                yb = y0 + stem - lvl * 4
                if len(grp) == 1:
                    x, f, _ = grp[0]
                    if f > lvl:
                        p.fillRect(QRectF(x, yb - 2, 7, 2.4), INK)
                    continue
                for (xa, fa, _), (xb, fb, _) in zip(grp, grp[1:]):
                    if fa > lvl and fb > lvl:
                        p.fillRect(QRectF(xa, yb - 2, xb - xa, 2.4), INK)
                    elif fa > lvl and lvl > 0:
                        p.fillRect(QRectF(xa, yb - 2, 6, 2.4), INK)
                    elif fb > lvl and lvl > 0:
                        p.fillRect(QRectF(xb - 6, yb - 2, 6, 2.4), INK)
            tup = grp[0][2]["tuplet"]
            if tup:
                p.setFont(self.f_small)
                p.drawText(QRectF(grp[0][0], y0 + stem + 1, grp[-1][0] - grp[0][0] + 1, 11), Qt.AlignCenter,
                           str(tup[0]))
        for bt in voice:  # lone tuplets (quarter triplets...)
            if bt["tuplet"] and not flags(bt) and not bt["rest"]:
                p.setFont(self.f_small)
                x = self.beat_x(b, bt["pos"])
                p.drawText(QRectF(x - 6, y0 + stem + 1, 12, 11), Qt.AlignCenter, str(bt["tuplet"][0]))


# ---------------------------------------------------------------- window

class SepWorker(QObject):
    progress = Signal(int, int)
    done = Signal(object, str)

    def __init__(self, audio):
        super().__init__()
        self.audio = audio

    def run(self):
        try:
            self.done.emit(separate.stems(self.audio, progress=lambda k, n: self.progress.emit(k, n)), "")
        except BaseException as e:  # noqa: BLE001 - SystemExit from a missing model included
            self.done.emit(None, str(e))


class AlignWorker(QObject):
    progress = Signal(str)
    done = Signal(object, str)

    def __init__(self, score, audio):
        super().__init__()
        self.score, self.audio = score, audio

    def run(self):
        try:
            import align
            cached = os.path.exists(os.path.join(separate.cache_dir(self.audio), "stems.json"))
            stems = separate.stems(self.audio) if cached else {"mix": self.audio}
            self.progress.emit(T("Calage : analyse de l'audio…", "Syncing: analysing the audio…"))
            pts = align.align(self.score, stems, progress=lambda m: None)
            self.progress.emit(T("Calage : ajustement fin sur les attaques…", "Syncing: fine-tuning on the attacks…"))
            pts = align.refine(self.score, pts, align._onsets(stems))
            align.save(self.score.path, self.audio, pts)
            self.done.emit(pts, "")
        except BaseException as e:  # noqa: BLE001
            self.done.emit(None, str(e))


class Strip(QWidget):
    changed = Signal()

    def __init__(self, name):
        super().__init__()
        self.name = name
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 2)
        self.label = QLabel(T(*STEM_NAMES.get(name, (name, name))))
        self.label.setAlignment(Qt.AlignCenter)
        self.vol = QSlider(Qt.Vertical)
        self.vol.setRange(0, 100)
        self.vol.setValue(80)
        self.vol.setMinimumHeight(70)
        row = QHBoxLayout()
        self.mute = QPushButton("M")
        self.solo = QPushButton("S")
        for bt, tip in ((self.mute, T("Couper", "Mute")), (self.solo, T("Solo", "Solo"))):
            bt.setCheckable(True)
            bt.setFixedWidth(26)
            bt.setToolTip(tip)
            bt.toggled.connect(self.changed)
            row.addWidget(bt)
        self.mute.setStyleSheet("QPushButton:checked{background:#dc2626;color:white}")
        self.solo.setStyleSheet("QPushButton:checked{background:#ca8a04;color:white}")
        self.vol.valueChanged.connect(self.changed)
        lay.addWidget(self.label)
        lay.addWidget(self.vol, 1, Qt.AlignHCenter)
        lay.addLayout(row)


class Player(QMainWindow):
    def __init__(self, score_path=None, audio_path=None):
        super().__init__()
        self.qs = appinfo.settings()
        self.setWindowTitle(T("Jouer une partition", "Play a score") + " - " + appinfo.NAME)
        self.resize(1200, 800)
        self.engine = Engine()
        self.score, self.audio, self.strips, self.thread = None, None, [], None
        self.view = TabView()
        self.view.seek.connect(self.seek_bar)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.view)
        self.scroll.setWidgetResizable(True)
        self.scroll.setObjectName("tabscroll")
        import theme
        self.scroll.setStyleSheet(f"QScrollArea#tabscroll{{background:{theme.C['tab_bg']};border:none}}")

        tb = QToolBar()
        tb.setMovable(False)
        self.addToolBar(tb)
        self.home_action = QAction("⌂", self)  # connected by the app (gui.open_player) to the home page
        self.home_action.setToolTip(T("Accueil", "Home"))
        tb.addAction(self.home_action)
        for txt, fn in ((T("Partition…", "Score…"), self.open_score), (T("Audio…", "Audio…"), self.open_audio)):
            a = QAction(txt, self)
            a.triggered.connect(fn)
            tb.addAction(a)
        self.sep_btn = QPushButton(T("Séparer les instruments", "Separate instruments"))
        self.sep_btn.setToolTip(T("Sépare l'audio en batterie, basse, guitare, voix, piano et autres (une fois par "
                                  "fichier, quelques minutes)", "Splits the audio into drums, bass, guitar, vocals, "
                                  "piano and other (once per file, a few minutes)"))
        self.sep_btn.clicked.connect(self.separate)
        tb.addWidget(self.sep_btn)
        self.align_btn = QPushButton(T("Caler sur l'audio", "Sync to audio"))
        self.align_btn.setToolTip(T("Cale automatiquement chaque mesure de la partition sur l'enregistrement "
                                    "(plus précis après la séparation des instruments)", "Automatically syncs every "
                                    "bar of the score to the recording (more accurate once the instruments are "
                                    "separated)"))
        self.align_btn.clicked.connect(self.auto_align)
        tb.addWidget(self.align_btn)
        self.gp_btn = QPushButton("✎ " + T("Modifier dans Guitar Pro", "Edit in Guitar Pro"))
        self.gp_btn.setToolTip(T("Ouvre la partition dans Guitar Pro ; à chaque enregistrement elle est rechargée ici",
                                 "Opens the score in Guitar Pro; every time you save it, it is reloaded here"))
        self.gp_btn.clicked.connect(self.edit_in_gp)
        tb.addWidget(self.gp_btn)
        from PySide6.QtCore import QFileSystemWatcher, QTimer
        self.gp_watch = QFileSystemWatcher(self)
        self.gp_watch.fileChanged.connect(self._score_file_changed)
        self._gp_timer = QTimer(self)
        self._gp_timer.setSingleShot(True)
        self._gp_timer.setInterval(1500)
        self._gp_timer.timeout.connect(self.reload_score)
        tb.addSeparator()
        self.play_btn = QPushButton("▶")
        self.play_btn.setFixedWidth(40)
        self.play_btn.setToolTip(T("Lecture / pause (espace)", "Play / pause (space)"))
        self.play_btn.clicked.connect(self.toggle)
        home = QPushButton("⏮")
        home.setFixedWidth(40)
        home.clicked.connect(lambda: self.seek(0))
        tb.addWidget(home)
        tb.addWidget(self.play_btn)
        self.count_cb = QComboBox()
        self.count_cb.addItems([T("Sans décompte", "No count-in"), T("Décompte 1 mesure", "Count-in 1 bar"),
                                T("Décompte 2 mesures", "Count-in 2 bars")])
        self.count_cb.setToolTip(T("Clics de métronome avant le départ de la lecture, au tempo et à la mesure "
                                   "de l'endroit où elle démarre", "Metronome clicks before playback starts, at "
                                   "the tempo and time signature of where it starts"))
        try:
            self.count_cb.setCurrentIndex(min(2, max(0, int(self.qs.value("player/count_in", 0)))))
        except (TypeError, ValueError):
            pass
        self.count_cb.currentIndexChanged.connect(lambda k: self.qs.setValue("player/count_in", k))
        tb.addWidget(self.count_cb)
        self.time_lbl = QLabel("0:00.0")
        self.time_lbl.setMinimumWidth(110)
        self.time_lbl.setAlignment(Qt.AlignCenter)
        tb.addWidget(self.time_lbl)
        tb.addSeparator()
        tb.addWidget(QLabel(T(" Piste ", " Track ")))
        self.track_cb = QComboBox()
        self.track_cb.setMinimumWidth(160)
        self.track_cb.currentIndexChanged.connect(lambda k: k >= 0 and self.view.set_track(k))
        tb.addWidget(self.track_cb)
        tb.addWidget(QLabel(T("  Décalage ", "  Offset ")))
        self.offset = QDoubleSpinBox()
        self.offset.setRange(-600, 600)
        self.offset.setDecimals(2)
        self.offset.setSingleStep(0.05)
        self.offset.setSuffix(" s")
        self.offset.setToolTip(T("Instant de l'audio où commence la première mesure", "Audio time at which the "
                                 "first bar starts"))
        self.offset.valueChanged.connect(self.set_offset)
        tb.addWidget(self.offset)
        tb.addWidget(QLabel(T("  Zoom ", "  Zoom ")))
        self.zoom = QSlider(Qt.Horizontal)
        self.zoom.setRange(70, 180)
        self.zoom.setValue(100)
        self.zoom.setFixedWidth(90)
        self.zoom.valueChanged.connect(self.set_zoom)
        tb.addWidget(self.zoom)
        self.follow = QCheckBox(T("Suivre", "Follow"))
        self.follow.setChecked(True)
        tb.addWidget(self.follow)

        self.mixer = QWidget()
        self.mixer_lay = QHBoxLayout(self.mixer)
        self.mixer_lay.setContentsMargins(6, 2, 6, 2)
        self.mixer_lay.addStretch(1)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.status = QLabel()
        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self.mixer)
        bl.addWidget(self.progress)
        bl.addWidget(self.status)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.scroll)
        split.addWidget(bottom)
        split.setStretchFactor(0, 1)
        self.setCentralWidget(split)

        sp = QAction(self)
        sp.setShortcut(QKeySequence(Qt.Key_Space))
        sp.triggered.connect(self.toggle)
        self.addAction(sp)
        self.timer = QTimer(self)
        self.timer.setInterval(25)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        if score_path:
            self.load_score(score_path, audio_path)
        elif audio_path:
            self.load_audio(audio_path)
        self.update_buttons()

    # loading
    def open_score(self):
        p, _ = QFileDialog.getOpenFileName(self, T("Partition", "Score"), self.qs.value("player/score_dir", ""),
                                           SCORE_FILTER)
        if p:
            self.qs.setValue("player/score_dir", os.path.dirname(p))
            self.load_score(p)

    def open_audio(self):
        p, _ = QFileDialog.getOpenFileName(self, "Audio", self.qs.value("player/audio_dir", ""), AUDIO_FILTER)
        if p:
            self.qs.setValue("player/audio_dir", os.path.dirname(p))
            self.load_audio(p)

    def load_score(self, path, audio=None):
        """Open a score with `audio`, else the audio last played with it, else its embedded audio track."""
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            sc = Score(path)
        except BaseException as e:  # noqa: BLE001
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, appinfo.NAME, T("Lecture impossible :\n", "Cannot read:\n") + str(e))
            return
        QApplication.restoreOverrideCursor()
        sc.offset = self.offset.value()
        self.score = sc
        import cloud
        self._score_sha = cloud.sha256(path)
        for f in self.gp_watch.files():
            if os.path.normcase(f) != os.path.normcase(os.path.abspath(path)):
                self.gp_watch.removePath(f)
        self.track_cb.blockSignals(True)
        self.track_cb.clear()
        import merge
        main = merge.merge(sc, LANG)  # the guitar tracks merged, bar by bar (solos first)
        self.track_cb.addItems([t["name"] or f"Track {i + 1}" for i, t in enumerate(sc.tracks)])
        if main is not None:
            self.track_cb.setItemData(main, T("Les pistes de guitare fusionnées mesure par mesure : un solo passe "
                                              "devant l'accompagnement", "The guitar tracks merged bar by bar: a "
                                              "solo wins over the accompaniment"), Qt.ToolTipRole)
        first = main if main is not None else next((i for i, t in enumerate(sc.tracks) if not t["percussion"]), 0)
        self.track_cb.setCurrentIndex(first)
        self.track_cb.blockSignals(False)
        self.view.set_score(sc, first)
        self.setWindowTitle(f"{sc.title} - {appinfo.NAME}")
        self.engine.pause()
        self.engine.seek(0)
        self.audio = None  # a new song: drop the previous one's audio
        self.set_channels([])
        audio = audio or remembered_audio(self.qs, path)
        if audio:
            self.load_audio(audio)
        else:
            emb = sc.backing_audio()
            if emb:
                self.load_audio(emb, T("piste audio de la partition", "the score's audio track"))
            else:
                self.status.setText(T("Choisis l'audio du morceau (bouton « Audio… ») : mp3, flac, wav…",
                                      "Pick the song's audio (\"Audio…\" button): mp3, flac, wav…"))
        self.update_buttons()

    def load_audio(self, path, label=None):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        self.engine.pause()
        try:
            if os.path.exists(os.path.join(separate.cache_dir(path), "stems.json")):
                self.use_stems(separate.stems(path))  # already separated: straight to the stems
            else:
                self.set_channels([("mix", separate.load_audio(path))])
        except Exception as e:  # noqa: BLE001
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, appinfo.NAME, T("Lecture impossible :\n", "Cannot read:\n") + str(e))
            return
        self.audio = path
        QApplication.restoreOverrideCursor()
        self.status.setText(T("Audio : ", "Audio: ") + (label or os.path.basename(path)))
        self.load_alignment()
        remember_song(self.qs, self.score.path if self.score else None, path)
        self.update_buttons()

    def load_alignment(self):
        """Apply the saved automatic sync of this score on this audio, if any."""
        if not (self.score and self.audio):
            return
        import align
        pts = align.load(self.score.path, self.audio)
        self.score.set_alignment(pts)
        if pts:
            self.status.setText(self.status.text() + T(" — partition calée sur l'audio", " — score synced to the audio"))

    def auto_align(self):
        if not (self.score and self.audio) or self.thread:
            return
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.status.setText(T("Calage en cours…", "Syncing…"))
        self.thread = QThread()
        self.worker = AlignWorker(self.score, self.audio)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self.status.setText)
        self.worker.done.connect(self.aligned)
        self.thread.start()
        self.update_buttons()

    def aligned(self, pts, err):
        self.thread.quit()
        self.thread.wait()
        self.thread = None
        self.progress.setVisible(False)
        if err or not pts:
            self.status.setText(T("Échec du calage : ", "Sync failed: ") + err)
        else:
            self.score.set_alignment(pts)
            self.offset.setValue(0.0)
            self.status.setText(T(f"Partition calée : {len(pts)} mesures placées sur l'enregistrement.",
                                  f"Score synced: {len(pts)} bars placed on the recording."))
            self.tick()
        self.update_buttons()

    def set_channels(self, channels):
        self.engine.load(channels)
        for s in self.strips:
            s.setParent(None)
        self.strips = []
        for name, _ in channels:
            s = Strip(name)
            s.changed.connect(self.update_gains)
            self.mixer_lay.insertWidget(self.mixer_lay.count() - 1, s)
            self.strips.append(s)
        self.update_gains()

    def use_stems(self, paths):
        import soundfile as sf
        order = [s for s in STEM_ORDER if s in paths] + [s for s in paths if s not in STEM_ORDER]
        self.set_channels([(s, sf.read(paths[s], dtype="int16", always_2d=True)[0]) for s in order])

    def update_gains(self):
        solo = any(s.solo.isChecked() for s in self.strips)
        g = []
        for s in self.strips:
            on = not s.mute.isChecked() and (s.solo.isChecked() or not solo)
            v = s.vol.value() / 80.0
            g.append(v * v if on else 0.0)
        self.engine.set_gains(g)

    def separate(self):
        if not self.audio or self.thread:
            return
        if not separate.model_path():
            QMessageBox.warning(self, appinfo.NAME, T("Modèle de séparation introuvable.", "Separation model not "
                                                     "found."))
            return
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.status.setText(T("Séparation en cours… (vous pouvez continuer à écouter)", "Separating… (you can keep "
                              "listening)"))
        self.thread = QThread()
        self.worker = SepWorker(self.audio)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(lambda k, n: (self.progress.setRange(0, n), self.progress.setValue(k)))
        self.worker.done.connect(self.separated)
        self.thread.start()
        self.update_buttons()

    def separated(self, paths, err):
        self.thread.quit()
        self.thread.wait()
        self.thread = None
        self.progress.setVisible(False)
        if err or not paths:
            self.status.setText(T("Échec de la séparation : ", "Separation failed: ") + err)
        else:
            playing, t = self.engine.playing, self.engine.time()
            self.engine.pause()
            self.use_stems(paths)
            self.engine.seek(t)
            if playing:
                self.engine.play()
            self.status.setText(T("Instruments séparés : coupez ou baissez ceux que vous voulez jouer.",
                                  "Instruments separated: mute or lower the ones you want to play."))
        self.update_buttons()

    def edit_in_gp(self):
        import gpedit
        if not self.score:
            return
        gpedit.open_in_guitar_pro(self.score.path)
        if self.score.path not in self.gp_watch.files():
            self.gp_watch.addPath(self.score.path)

    def _score_file_changed(self, path):
        if os.path.exists(path) and path not in self.gp_watch.files():
            self.gp_watch.addPath(path)
        self._gp_timer.start()

    def reload_score(self):
        """The score was saved in Guitar Pro: reloaded with the same audio, at the same place."""
        if not self.score or not os.path.exists(self.score.path):
            return
        import cloud
        sha = cloud.sha256(self.score.path)
        if sha == getattr(self, "_score_sha", None):
            return
        self._score_sha = sha
        pos, audio, track = self.engine.pos, self.audio, self.track_cb.currentIndex()
        self.load_score(self.score.path, audio)
        if 0 <= track < self.track_cb.count():
            self.track_cb.setCurrentIndex(track)
        self.engine.pos = min(pos, self.engine.n)
        self.status.setText(T("Partition rechargée (modifiée dans Guitar Pro)", "Score reloaded (changed in Guitar Pro)"))

    def update_buttons(self):
        self.gp_btn.setEnabled(bool(self.score))
        separated = len(self.strips) > 1
        self.sep_btn.setEnabled(bool(self.audio) and not self.thread and not separated)
        self.align_btn.setEnabled(bool(self.audio and self.score) and not self.thread)
        self.play_btn.setEnabled(bool(self.engine.n))

    # transport
    def toggle(self):
        if self.engine.playing:
            self.engine.pause()
        else:
            bars = self.count_cb.currentIndex()
            start, clicks, lead = count_in(self.score, self.engine.time(), bars) if bars else (0, None, 0)
            if clicks is not None:
                self.engine.seek(start)
            self.engine.play(clicks, int(round(lead * SR)))

    def seek(self, sec):
        self.engine.seek(sec)
        self.tick()

    def seek_bar(self, bar, frac):
        if not self.score:
            return
        self.seek(self.score.bar_time(bar, frac if frac > 0.05 else 0.0, self.engine.time() - 0.5))

    def set_offset(self, v):
        if self.score:
            self.score.offset = v
            self.tick()

    def set_zoom(self, v):
        self.view.zoom = v / 100.0
        self.view.relayout()

    def tick(self):
        t = self.engine.time()
        total = self.engine.n / SR
        self.time_lbl.setText(f"{fmt_time(t)} / {fmt_time(total)}")
        self.play_btn.setText("⏸" if self.engine.playing else "▶")
        if not self.score:
            return
        loc = self.score.locate(t)
        c = (loc[1], loc[2]) if loc else None
        if c != self.view.cursor:
            self.view.set_cursor(c)
            r = self.view.cursor_rect()
            if r is not None and self.follow.isChecked() and self.engine.playing:
                vb = self.scroll.verticalScrollBar()
                top, h = vb.value(), self.scroll.viewport().height()
                if r.top() - 40 < top or r.bottom() + 30 > top + h:
                    vb.setValue(int(r.top() - 50))

    def closeEvent(self, e):
        self.engine.close()
        if self.thread:
            self.thread.quit()
            self.thread.wait(100)
        super().closeEvent(e)


def main():
    global LANG
    app = QApplication.instance() or QApplication(sys.argv)
    import theme
    theme.apply(app)
    from PySide6.QtCore import QLocale
    saved = appinfo.settings().value("lang")
    LANG = saved if saved in ("en", "fr") else ("fr" if QLocale.system().language() == QLocale.French else "en")
    args = sys.argv[1:]
    score = next((a for a in args if os.path.splitext(a)[1].lower() in (".gp", ".gpx", ".gp5", ".gp4", ".gp3")), None)
    audio = next((a for a in args if a != score), None)
    w = Player(score, audio)
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
