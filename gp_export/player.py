"""Score player: plays an audio file (or its separated stems, with mute/solo/volume per instrument) and
shows a Guitar Pro score as tab + rhythm with a cursor that follows the audio.

    uv run python gp_export/player.py [score.gp] [audio.mp3|.flac|.wav]

A .gp with an embedded audio track (written with a backing track, GP8) plays that track when no audio is given.
Separation: separate.py (Demucs ONNX), stems cached per audio file. Audio out: sounddevice (PortAudio).
"""
import bisect, collections, math, os, re, sys, threading

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QObject, QPointF, QRectF, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QFontMetricsF, QKeySequence, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout,
                               QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QSlider, QSpinBox, QSplitter, QToolBar, QVBoxLayout, QWidget)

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
    """Mixes the channels (int16 [N, 2] each) in the PortAudio callback.

    Practice tools: `loop` = (start, end) in audio seconds (playback jumps back to start at end);
    speed / transposition (set_tempo): played through stretch.Stretcher, computed by a worker thread a
    little ahead of the playhead (`AHEAD` s), the channels still mixed live with their gains; `trainer` =
    (step, top): each loop pass raises the speed by `step` up to `top`. time() / seek() are always in
    audio (song) seconds."""
    AHEAD = 0.35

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
        self.loop = None
        self.loops = 0       # loop passes (the player watches it)
        self.trainer = None
        self.speed, self.semis = 1.0, 0
        self.proc = None     # stretch.Stretcher while speed != 1 or transposed
        self.queue = collections.deque()  # (audio sec, float32 [m, C]) ready to play
        self.queued = 0
        self.cur = None      # [audio sec of block start, block, offset]
        self.worker = None
        self.gen = 0         # bumped on every reset of the processed stream
        self.metro = False   # metronome clicks on the score's beats while playing
        self.beats = np.zeros(0)
        self.accents = np.zeros(0, bool)
        self.carry = None    # end of a click that did not fit in the last buffer
        n = int(0.03 * SR)
        env = np.exp(-np.arange(n) / (0.006 * SR)).astype(np.float32)
        self.click_hi = 0.55 * env * np.sin(2 * np.pi * 1600 * np.arange(n) / SR).astype(np.float32)
        self.click_lo = 0.38 * env * np.sin(2 * np.pi * 1050 * np.arange(n) / SR).astype(np.float32)

    def load(self, channels):
        """channels: [(name, int16 [N, 2] or float [2, N])]"""
        def pcm(w):
            if w.dtype == np.int16:
                return np.ascontiguousarray(w)
            return np.ascontiguousarray((np.clip(w, -1, 1).T * 32767).astype(np.int16))
        t = self.time()
        with self.lock:
            self.names = [c[0] for c in channels]
            self.data = [pcm(w) for _, w in channels]
            self.n = max((len(d) for d in self.data), default=0)
            self.gain = np.ones(len(self.data), np.float32)
            self.pos = min(self.pos, self.n)
        self.set_tempo(self.speed, self.semis, t)

    def set_gains(self, g):
        self.gain = np.asarray(g, np.float32)

    def set_beats(self, times, accents):
        """Song times of the score's beats (metronome), accents = first beat of each bar."""
        with self.lock:
            self.beats = np.asarray(times, float)
            self.accents = np.asarray(accents, bool)

    def _metro(self, mix, at, ts, rate, k):
        """Clicks of the beats in song time [ts, ts + k*rate/SR) into mix[at:at+k] (rate = song s per s)."""
        if not self.metro or not len(self.beats):
            return
        te = ts + k * rate / SR
        i0, i1 = np.searchsorted(self.beats, [ts, te])
        for j in range(i0, i1):
            w = self.click_hi if self.accents[j] else self.click_lo
            i = at + int((self.beats[j] - ts) * SR / rate)
            n = min(len(w), len(mix) - i)
            if n > 0:
                mix[i:i + n] += w[:n, None]
            if n < len(w):
                rest = w[max(0, n):]
                if self.carry is not None:
                    both = np.zeros(max(len(rest), len(self.carry)), np.float32)
                    both[:len(rest)] += rest
                    both[:len(self.carry)] += self.carry
                    rest = both
                self.carry = rest

    # ---- speed / transposition
    def processed(self):
        return self.proc is not None

    def set_tempo(self, speed, semis, at=None):
        import stretch
        at = self.time() if at is None else at
        speed, semis = max(0.25, min(2.0, float(speed))), int(semis)
        with self.lock:
            self.speed, self.semis = speed, semis
            if (abs(speed - 1) < 1e-6 and semis == 0 and not self.trainer) or not self.data:
                self.proc = None
            elif self.proc is None or self.proc.data is not self.data:
                self.proc = stretch.Stretcher(self.data, SR, speed, semis)
            else:
                self.proc.set(speed, semis)
        self.seek(at)
        if self.proc is not None and (self.worker is None or not self.worker.is_alive()):
            self.worker = threading.Thread(target=self._work, daemon=True)
            self.worker.start()

    def _reset_proc(self, sec):
        """(lock held) the processed stream restarts at audio time sec."""
        self.gen += 1
        self.queue.clear()
        self.queued = 0
        self.cur = None
        self.proc.reset(sec * SR)
        self.proc_t = sec

    def _work(self):
        import time as _time
        while True:
            with self.lock:
                proc = self.proc
                if proc is None:
                    return
                need = self.queued < self.AHEAD * SR and not proc.done()
                gen = self.gen
                if need:
                    lp = self.loop
                    if lp and proc.a / SR >= lp[1]:  # loop end reached: start the pass again
                        self.loops += 1
                        if self.trainer and self.speed < self.trainer[1] - 1e-6:
                            self.speed = min(self.trainer[1], self.speed + self.trainer[0])
                            proc.set(self.speed, self.semis)
                        proc.reset(lp[0] * SR)
            if not need:
                _time.sleep(0.01)
                continue
            t, block = proc.hop()  # outside the lock: the callback keeps playing what is queued
            with self.lock:
                if gen == self.gen and self.proc is proc and len(block):
                    self.queue.append((t, block))
                    self.queued += len(block)

    # ---- audio callback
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
            carry, self.carry = self.carry, None
            mix = self._mix_proc(frames) if self.proc is not None else self._mix_plain(frames)
            if carry is not None:
                mix[:min(len(carry), len(mix))] += carry[:len(mix), None]
            if pre is not None:  # the rest of the clicks over the audio
                seg = pre[self.pre_pos:self.pre_pos + len(mix)]
                mix[:len(seg)] += seg
                self.pre_pos += len(mix)
                if self.pre_pos >= len(pre):
                    self.pre = None
            out[:len(mix)] = np.clip(mix, -1, 1)

    def _mix_plain(self, frames):
        mix = np.zeros((frames, 2), np.float32)
        done = 0
        while done < frames:
            a = self.pos
            lend = min(int(self.loop[1] * SR), self.n) if self.loop else None
            end = lend if lend is not None and a < lend else self.n
            b = min(a + frames - done, end)
            for d, g in zip(self.data, self.gain):
                if g > 0 and a < len(d) and b > a:
                    seg = d[a:min(b, len(d))]
                    mix[done:done + len(seg)] += seg * (g / 32767.0)
            if b > a:
                self._metro(mix, done, a / SR, 1.0, b - a)
            done += max(0, b - a)
            self.pos = b
            if lend is not None and a < lend <= b:  # loop end: back to its start, in the same buffer
                self.pos = int(self.loop[0] * SR)
                self.loops += 1
                continue
            if b >= self.n:
                self.playing = False
                break
            if b <= a:
                break
        return mix

    def _mix_proc(self, frames):
        mix = np.zeros((frames, 2), np.float32)
        g = np.repeat(self.gain, 2)[:self.proc.C]
        done = 0
        while done < frames:
            if self.cur is None:
                if not self.queue:  # the worker is late (or the end): silence
                    if self.proc.done():
                        self.playing = False
                    break
                t, blk = self.queue.popleft()
                self.cur = [t, blk, 0]
            t, blk, off = self.cur
            k = min(frames - done, len(blk) - off)
            seg = blk[off:off + k]
            mix[done:done + k, 0] = seg[:, 0::2] @ g[0::2]
            mix[done:done + k, 1] = seg[:, 1::2] @ g[1::2]
            self._metro(mix, done, t + off * self.speed / SR, self.speed, k)
            done += k
            self.queued -= k
            self.cur[2] += k
            if self.cur[2] >= len(blk):
                self.cur = None
        return mix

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
        t = self.time()
        if self.loop and not self.loop[0] - 0.01 <= t < self.loop[1] - 0.05:
            self.seek(self.loop[0])  # looping: always play inside the loop
        elif t >= self.n / SR - 0.01:
            self.seek(0)
        with self.lock:
            self.pre, self.pre_pos = pre, 0
            self.lead = len(pre) if pre is not None and lead is None else int(lead or 0)
            self.playing = True

    def pause(self):
        with self.lock:
            self.playing = False
            self.pre = None

    def seek(self, sec):
        sec = min(max(sec, 0.0), self.n / SR)
        with self.lock:
            self.pos = int(sec * SR)
            self.pre = None
            if self.proc is not None:
                self._reset_proc(sec)

    def set_loop(self, loop):
        """(start, end) audio seconds, or None."""
        with self.lock:
            self.loop = (max(0.0, loop[0]), min(self.n / SR, loop[1])) if loop and loop[1] > loop[0] + 0.05 else None
            self.loops = 0

    def time(self):
        """Audio time of the sample being heard (output latency taken into account)."""
        clicks = self.pre is not None and self.pre_pos < self.lead
        lat = self.stream.latency if self.playing and not clicks and self.stream is not None else 0.0
        if self.proc is not None:
            with self.lock:
                if self.cur is not None:
                    t = self.cur[0] + self.cur[2] * self.speed / SR
                elif self.queue:
                    t = self.queue[0][0]
                else:
                    t = getattr(self, "proc_t", self.pos / SR)
            return max(0.0, t - lat * self.speed)
        return max(0.0, self.pos / SR - lat)

    def close(self):
        self.playing = False
        with self.lock:
            self.proc = None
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


def count_in(score, audio_sec, bars, speed=1.0):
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
    ob = beat / speed  # played slower or faster: the clicks follow
    clicks = click_track([j * ob for j in range(n)], [j % beats == 0 for j in range(n)], n * ob)
    at = max(0.0, score.sec(start) + score.offset)
    if before:  # the audio before bar 1 plays under the end of the count-in
        return audio_sec, clicks, max(0.0, n * ob - (at - audio_sec) / speed)
    return at, clicks, n * ob


# ---------------------------------------------------------------- score view

BG = INK = MUTE = LINE = ACCENT = CURSOR = PLAYBAR = ACCENT2 = LOOPC = CHORDC = None


def set_colors():
    """Tab view colours from the current theme (theme.apply calls it again on a change)."""
    import theme
    global BG, INK, MUTE, LINE, ACCENT, CURSOR, PLAYBAR, ACCENT2, LOOPC, CHORDC
    c = theme.C
    BG, INK, MUTE, LINE, ACCENT, ACCENT2 = (QColor(c[k]) for k in ("tab_bg", "tab_ink", "tab_mute", "tab_line",
                                                                     "tab_accent", "tab_accent2"))
    CURSOR, PLAYBAR = QColor(*c["tab_cursor"]), QColor(*c["tab_playbar"])
    LOOPC = QColor(234, 88, 12, 26)  # loop bars: a light orange wash
    CHORDC = QColor(29, 78, 216)     # chord names (the score stays paper-white in both themes)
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
# standard staff: pitch class -> (letter C=0..B=6, alteration), spelled with sharps or with flats
SPELL_SHARP = [(0, 0), (0, 1), (1, 0), (1, 1), (2, 0), (3, 0), (3, 1), (4, 0), (4, 1), (5, 0), (5, 1), (6, 0)]
SPELL_FLAT = [(0, 0), (1, -1), (1, 0), (2, -1), (2, 0), (3, 0), (4, -1), (4, 0), (5, -1), (5, 0), (6, -1), (6, 0)]
SHARP_ORDER, FLAT_ORDER = [3, 0, 4, 1, 5, 2, 6], [6, 2, 5, 1, 4, 0, 3]
CLEF_TOP = {"treble": 45, "treble8": 38, "bass": 33}  # diatonic index (octave * 7 + letter) of the top line:
                                                      # F5, F4 (treble clef an octave down: male voice), A3
# key signature: half spaces below the top line of each sharp / flat, in each clef
KEY_POS = {("treble", 1): [0, 3, -1, 2, 5, 1, 4], ("treble", -1): [4, 1, 5, 2, 6, 3, 7],
           ("bass", 1): [2, 5, 1, 4, 7, 3, 6], ("bass", -1): [6, 3, 7, 4, 8, 5, 9]}


def draw_accidental(p, acc, cx, cy, g, col):
    """Sharp (1), flat (-1) or natural (0) centred on (cx, cy), drawn with lines (the font glyphs come out
    as coloured emoji on Windows)."""
    from PySide6.QtGui import QPainterPath
    h = g * 0.62  # half height of the vertical strokes
    p.setBrush(Qt.NoBrush)
    if acc == 1:
        p.setPen(QPen(col, 1))
        for dx in (-g * 0.13, g * 0.13):
            p.drawLine(QPointF(cx + dx, cy - h - g * 0.05), QPointF(cx + dx, cy + h))
        p.setPen(QPen(col, g * 0.13))
        for dy in (-g * 0.2, g * 0.2):
            p.drawLine(QPointF(cx - g * 0.3, cy + dy + g * 0.08), QPointF(cx + g * 0.3, cy + dy - g * 0.08))
    elif acc == -1:
        p.setPen(QPen(col, 1.1))
        x = cx - g * 0.18
        p.drawLine(QPointF(x, cy - h * 1.5), QPointF(x, cy + g * 0.4))
        path = QPainterPath(QPointF(x, cy + g * 0.4))
        path.cubicTo(QPointF(x + g * 0.55, cy + g * 0.05), QPointF(x + g * 0.45, cy - g * 0.35), QPointF(x, cy - g * 0.05))
        p.setPen(QPen(col, 1.4))
        p.drawPath(path)
    else:
        p.setPen(QPen(col, 1))
        lx, rx = cx - g * 0.15, cx + g * 0.15
        p.drawLine(QPointF(lx, cy - h * 1.1), QPointF(lx, cy + g * 0.25))
        p.drawLine(QPointF(rx, cy - g * 0.25), QPointF(rx, cy + h * 1.1))
        p.setPen(QPen(col, g * 0.12))
        p.drawLine(QPointF(lx, cy - g * 0.17), QPointF(rx, cy - g * 0.27))
        p.drawLine(QPointF(lx, cy + g * 0.27), QPointF(rx, cy + g * 0.17))


def notation(t):
    """How a track is drawn: "drums", "tab" (guitars, basses and other fretted instruments) or "staff"
    (keys, voice, winds, strings...: a standard staff)."""
    if t.get("percussion"):
        return "drums"
    if 24 <= (t.get("program") or 0) <= 39 or re.search(r"gtr|guit|bass|basse|ukul|banjo|mando|tab", t.get("name") or "", re.I):
        return "tab"
    return "staff"


def note_pitch(t, n):
    if n.get("p") is not None:
        return n["p"]
    tun = t["tuning"]
    return tun[len(tun) - n["s"]] + n["f"] + (t.get("capo") or 0) if tun and n.get("s", 0) >= 1 else 60


REST_GLYPH = {1: "\U0001D13B", 2: "\U0001D13C", 4: "\U0001D13D", 8: "\U0001D13E", 16: "\U0001D13F",
              32: "\U0001D140", 64: "\U0001D141"}


def overlay(sc):
    """What is shown above every track: ({master bar: [(tick in bar, chord name)]}, {master bar: (section
    name, proposed)}). Chords = the score's chord names, else detected from the notes; sections = the
    score's markers, else proposed (sheet.inputs, as on the song sheet). Chords are written where they
    change, on the first time each bar is played. Cached on the score."""
    if getattr(sc, "_overlay", None) is not None:
        return sc._overlay
    chords, secs = {}, {}
    try:
        import onepager, sheet
        _, labels, sections, origin, named = sheet.inputs(sc)
        if not named:
            labels = onepager.smooth(labels)
        proposed = origin != "score"
        seen, prev = set(), None
        for k, m in enumerate(sc.timeline):
            b = m["bar"]
            first = b not in seen
            seen.add(b)
            if first and sections.get(k + 1):
                secs[b] = (sections[k + 1], proposed)
            beats = range(-(-m["start"] // QN), -(-m["end"] // QN))
            seq = [(i, labels[i] if i < len(labels) else "N") for i in beats]
            if any(c != "N" for _, c in seq):
                seq = [(i, c) for i, c in seq if c != "N"]
            for i, c in seq:
                if c != prev and c != "N" and first:
                    chords.setdefault(b, []).append((max(0, i * QN - m["start"]), c))
                prev = c
    except Exception as e:  # noqa: BLE001 - the score still shows without them
        print("chords/sections:", e, flush=True)
    sc._overlay = (chords, secs)
    return sc._overlay


# alphaTab Direction values (MasterBar.directions): targets drawn as signs, jumps as text
DIR_SIGNS = {1: "segno", 2: "segno2", 3: "coda", 4: "coda2"}
DIR_TEXT = {0: ("Fine", "Fine"), 5: ("D.C.", "D.C."), 6: ("D.C. al Coda", "D.C. al Coda"),
            7: ("D.C. al Double Coda", "D.C. al Double Coda"), 8: ("D.C. al Fine", "D.C. al Fine"),
            9: ("D.S.", "D.S."), 10: ("D.S. al Coda", "D.S. al Coda"), 11: ("D.S. al Double Coda", "D.S. al Double Coda"),
            12: ("D.S. al Fine", "D.S. al Fine"), 13: ("D.S.S.", "D.S.S."), 14: ("D.S.S. al Coda", "D.S.S. al Coda"),
            15: ("D.S.S. al Double Coda", "D.S.S. al Double Coda"), 16: ("D.S.S. al Fine", "D.S.S. al Fine"),
            17: ("Vers la Coda", "To Coda"), 18: ("Vers la Double Coda", "To Double Coda")}


class TabView(QWidget):
    seek = Signal(int, float)  # master bar, fraction of the bar
    select = Signal(int)       # master bar shift-clicked: loop range up to it
    select_range = Signal(int, int)  # master bars dragged over: loop them
    PAD = 12  # space before the first and after the last beat of a bar

    def __init__(self):
        super().__init__()
        self.score, self.track = None, 0
        self.zoom = 1.0
        self.rows, self.boxes = [], {}  # rows: (y, height, [bar idx]); boxes: bar -> QRectF of the staff
        self.cursor = None  # (bar, tick in bar)
        self.loop_bars = set()  # master bars of the loop (highlighted)
        self.setMinimumWidth(400)
        self.f_fret = QFont("Segoe UI", 9)
        self.f_fret.setBold(True)
        self.f_small = QFont("Segoe UI", 7)
        self.f_sec = QFont("Segoe UI", 9)
        self.f_sec.setBold(True)
        self.f_rest = QFont("Segoe UI Symbol", 13)
        self.f_src = QFont("Segoe UI", 7)
        self.f_src.setItalic(True)
        self.f_chord = QFont("Segoe UI", 9)
        self.f_chord.setBold(True)
        self.f_part = QFont("Segoe UI", 9)
        self.f_part.setItalic(True)
        self.chords, self.parts = {}, {}

    # geometry
    def strings(self):
        t = self.score.tracks[self.track]
        return 5 if self.mode != "tab" else max(1, len(t["tuning"]))

    def update_mode(self):
        """Notation of the current track; for a staff its clef (from the median pitch) and the widest key."""
        t = self.score.tracks[self.track] if self.score else None
        self.mode = notation(t) if t else "tab"
        self.clef, self.key_w, self.low, self.high = "treble", 0, 0, 0
        if self.mode == "staff":
            ps = [note_pitch(t, n) for bar in t["bars"] for v in bar for bt in v for n in bt["notes"] if not n.get("x")]
            med = float(np.median(ps)) if ps else 70
            voice = 52 <= (t.get("program") or 0) <= 54 or re.search(r"voc|voix|chant|voice|sing|lead", t.get("name") or "", re.I)
            if voice and 48 <= med < 65:  # female voices sit around G4-C5
                self.clef = "treble8"  # tenor / baritone voice: written an octave higher, as usual
            elif med < 57:
                self.clef = "bass"
            self.key_w = max((abs(k) for k in t.get("keys") or [0]), default=0)
            if ps:  # half spaces the lowest notes go under the bottom line (95th percentile: room for the
                lo = float(np.percentile(ps, 3))  # usual range, a rare low note may touch the rhythm)
                L = SPELL_SHARP[int(lo) % 12][0]
                self.low = max(0, CLEF_TOP[self.clef] - (int(lo) // 12 * 7 + L) - 8)
                hi = int(np.percentile(ps, 97))  # half spaces above the top line
                self.high = max(0, hi // 12 * 7 + SPELL_SHARP[hi % 12][0] - CLEF_TOP[self.clef])

    def left(self):
        """Left margin: tuning letters, or clef + key signature."""
        return 34 + (7 * min(7, self.key_w) if self.mode == "staff" else 0)

    def below(self):
        """Space between the bottom staff line and the rhythm (notes under a standard staff need room)."""
        if self.mode != "staff":
            return 12
        return 12 + min(6, max(2, self.low / 2 + 1)) * self.gap()

    def gap(self):
        return 13 * self.zoom

    def head(self):
        """Space above the staff (section name, bar number; drums: cymbals above the top line)."""
        base = 44 if self.mode == "drums" else 52  # room for bends / high notes above the staff
        high = max(0.0, min(6.0, self.high / 2) * self.gap() - 12) if self.mode == "staff" else 0
        return base + (16 if self.chords else 0) + high  # chord line, high notes over ledger lines

    def row_height(self):
        extra = 22 if self.mode == "tab" else 0  # palm mute / let ring lines
        return self.head() + (self.strings() - 1) * self.gap() + self.below() + 32 + 18 + extra

    def set_score(self, score, track=0):
        self.score, self.track, self.cursor = score, track, None
        self.chords, self.parts = overlay(score) if score else ({}, {})
        self.update_mode()
        self.relayout()

    def set_track(self, k):
        self.track = k
        self.update_mode()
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

    def has_ts(self, b):
        """The time signature is written at the first bar and where it changes."""
        bars = self.score.bars
        return b == 0 or (bars[b - 1]["num"], bars[b - 1]["den"]) != (bars[b]["num"], bars[b]["den"])

    def ts_width(self, b):
        """Room before the first beat: repeat sign (dots), then the time signature where it is written."""
        bars = self.score.bars
        rep = 8 if bars[b]["repeatStart"] else 0
        if self.has_ts(b):
            return rep + 18 + 6 * self.zoom * max(len(str(bars[b]["num"])), len(str(bars[b]["den"])))
        return rep

    def bar_width(self, b):
        return sum(self.onsets(b)[1]) + 2 * self.PAD + self.ts_width(b)

    def relayout(self):
        self.rows, self.boxes, self.xmap = [], {}, {}
        if not self.score:
            self.setFixedHeight(100)
            self.update()
            return
        W = max(400, self.width())
        left, right = self.left(), 12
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
                if e.modifiers() & Qt.ShiftModifier:
                    self.select.emit(b)
                else:
                    self._press = (b, None)
                    self.seek.emit(b, self.x_pos(b, p.x()) / max(1, self.score.bars[b]["len"]))
                return

    def bar_under(self, p):
        for b, r in self.boxes.items():
            if r.adjusted(0, -24, 0, 44).contains(p):
                return b
        return None

    def mouseMoveEvent(self, e):
        press = getattr(self, "_press", None)
        if not press or not e.buttons() & Qt.LeftButton:
            return
        b = self.bar_under(e.position())
        if b is not None and b != press[1] and (b != press[0] or press[1] is not None):
            self._press = (press[0], b)
            self.select_range.emit(press[0], b)

    def mouseReleaseEvent(self, e):
        self._press = None

    def set_loop_bars(self, bars):
        self.loop_bars = set(bars)
        self.update()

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
            for b in row:
                if b in self.loop_bars:
                    p.fillRect(self.boxes[b].adjusted(0, -10, 0, 44), LOOPC)
            if self.cursor and self.cursor[0] in row:
                p.fillRect(self.boxes[self.cursor[0]].adjusted(0, -10, 0, 44), PLAYBAR)
            # tuning letters at the start of the row
            p.setFont(self.f_small)
            p.setPen(MUTE)
            if self.mode == "staff":
                self.paint_clef(p, x0, top, g, tr.get("keys", [0])[row[0]] if tr.get("keys") else 0)
            elif tr["tuning"] and self.mode == "tab":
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

    def paint_repeats(self, p, b, bar, r, top, n, g):
        """Repeat signs: thick + thin bar lines and two dots; "xN" over the end when played more than twice."""
        bottom = top + (n - 1) * g
        mid, off = top + (n - 1) * g / 2, (g if n % 2 == 0 else g / 2) if n > 1 else 0
        p.setBrush(INK)
        for side in ("start", "end"):
            if side == "start" and not bar["repeatStart"] or side == "end" and not bar["repeatCount"]:
                continue
            d = 1 if side == "start" else -1
            x = r.left() if side == "start" else r.right()
            pen = QPen(INK, 3)
            pen.setCapStyle(Qt.FlatCap)
            p.setPen(pen)
            p.drawLine(QPointF(x + d * 1.5, top), QPointF(x + d * 1.5, bottom))
            p.setPen(QPen(INK, 1))
            p.drawLine(QPointF(x + d * 5, top), QPointF(x + d * 5, bottom))
            p.setPen(Qt.NoPen)
            for y in ((mid - off, mid + off) if off else (mid,)):
                p.drawEllipse(QPointF(x + d * 8.5, y), 1.8, 1.8)
        p.setBrush(Qt.NoBrush)
        if bar["repeatCount"] > 2:
            p.setPen(INK)
            p.setFont(self.f_small)
            p.drawText(QRectF(r.right() - 32, top - 14, 30, 12), Qt.AlignRight, f"x{bar['repeatCount']}")

    def paint_ending(self, p, b, r, hy, tx):
        """Alternate ending bracket ("1.", "2." ... = bits of the ending mask) over the bars it spans."""
        bars, e = self.score.bars, self.score.bars[b]["ending"]
        first = b == 0 or bars[b - 1].get("ending") != e
        last = b + 1 >= len(bars) or bars[b + 1].get("ending") != e
        y = hy - 1
        p.setPen(QPen(INK, 1))
        p.drawLine(QPointF(r.left() + 1, y), QPointF(r.right() - (3 if last else 0), y))
        if first:
            p.drawLine(QPointF(r.left() + 1, y), QPointF(r.left() + 1, y + 12))
            p.setFont(self.f_small)
            nums = [str(i + 1) for i in range(16) if e >> i & 1]
            p.drawText(QRectF(tx, hy, 80, 12), Qt.AlignLeft, ", ".join(nums) + ".")
        if last and self.score.bars[b]["repeatCount"]:  # closed bracket when the ending jumps back
            p.drawLine(QPointF(r.right() - 3, y), QPointF(r.right() - 3, y + 12))

    def paint_directions(self, p, bar, r, y):
        """Segno / coda / fine targets at the start of the bar, jumps (D.S., D.C., To Coda) at its end."""
        dirs = bar.get("directions") or []
        if not dirs:
            return
        p.setFont(self.f_sec)
        p.setPen(INK)
        fm = QFontMetricsF(self.f_sec)
        x = r.left() + 2
        if bar["section"]:  # after the section name
            x += QFontMetricsF(self.f_sec).horizontalAdvance(bar["section"]) + 10
        for d in dirs:
            if d in DIR_SIGNS:
                sign = DIR_SIGNS[d]
                for k in range(2 if sign.endswith("2") else 1):
                    (self.paint_segno if sign.startswith("segno") else self.paint_coda)(p, x + 6, y + 7)
                    x += 15
                x += 4
        jumps = [DIR_TEXT[d] for d in dirs if d in DIR_TEXT]
        if jumps:
            txt = " / ".join(T(*j) for j in jumps)
            w = fm.horizontalAdvance(txt) + 4
            p.drawText(QRectF(r.right() - w - 2, y, w, 14), Qt.AlignRight | Qt.AlignVCenter, txt)

    def paint_coda(self, p, x, y):
        p.setPen(QPen(INK, 1.3))
        p.drawEllipse(QPointF(x, y), 4, 5)
        p.drawLine(QPointF(x - 7, y), QPointF(x + 7, y))
        p.drawLine(QPointF(x, y - 7), QPointF(x, y + 7))

    def paint_segno(self, p, x, y):
        p.setPen(QPen(INK, 1.6))
        path = QPainterPath(QPointF(x + 3.5, y - 4.5))
        path.cubicTo(QPointF(x + 1, y - 8), QPointF(x - 5, y - 5), QPointF(x - 2, y - 1))
        path.cubicTo(QPointF(x + 1, y + 1), QPointF(x + 5, y + 4), QPointF(x - 3.5, y + 5))
        p.drawPath(path)
        p.setPen(QPen(INK, 1))
        p.drawLine(QPointF(x - 5, y + 6), QPointF(x + 5, y - 6))
        p.setPen(Qt.NoPen)
        p.setBrush(INK)
        p.drawEllipse(QPointF(x - 4.5, y + 0.5), 1.2, 1.2)
        p.drawEllipse(QPointF(x + 4.5, y - 0.5), 1.2, 1.2)
        p.setBrush(Qt.NoBrush)

    def paint_bar(self, p, b, tr, top, n, g):
        r = self.boxes[b]
        bar = self.score.bars[b]
        bottom = top + (n - 1) * g
        p.setPen(QPen(LINE, 1))
        p.drawLine(int(r.left()), int(top), int(r.left()), int(bottom))
        p.drawLine(int(r.right()), int(top), int(r.right()), int(bottom))
        self.paint_repeats(p, b, bar, r, top, n, g)
        p.setFont(self.f_small)
        p.setPen(MUTE)
        hy = top - self.head() + 16  # header line: bar number, time signature
        nx = r.left() + (5 if bar.get("ending") else 2)
        p.drawText(QRectF(nx, hy, 30, 12), Qt.AlignLeft, str(b + 1))
        if bar.get("ending"):
            self.paint_ending(p, b, r, hy, nx + QFontMetricsF(self.f_small).horizontalAdvance(str(b + 1)) + 5)
        self.paint_directions(p, bar, r, hy - 15)
        part = self.parts.get(b) or ((bar["section"], False) if bar["section"] else None)
        if part:
            name, proposed = part
            p.setFont(self.f_part if proposed else self.f_sec)
            p.setPen(ACCENT)
            p.drawText(QRectF(r.left() + 2, hy - 15, 400, 14), Qt.AlignLeft,
                       T("Partie ", "Part ") + name if proposed else name)
        if b in self.chords:
            p.setFont(self.f_chord)
            p.setPen(CHORDC)
            for pos, name in self.chords[b]:
                p.drawText(QRectF(self.beat_x(b, pos) - 4, hy + 14, 120, 15), Qt.AlignLeft | Qt.AlignVCenter, name)
        src = tr.get("src")
        if src and src[b] is not None and (b == 0 or src[b - 1] != src[b]):
            p.setFont(self.f_src)  # merged track: name of the track the bar comes from
            p.setPen(ACCENT2)
            name = self.score.tracks[src[b]]["name"] or ""
            r2 = QRectF(r.left() + 54, hy, max(10, r.width() - 56), 12)
            p.drawText(r2, Qt.AlignLeft, QFontMetricsF(self.f_src).elidedText(name, Qt.ElideRight, r2.width()))
        tw = self.ts_width(b)
        if self.has_ts(b):  # time signature: numerator over denominator across the staff
            h = bottom - top
            f = QFont("Segoe UI", 1)
            f.setBold(True)
            f.setPixelSize(max(10, int(h * 0.5)))
            p.setFont(f)
            p.setPen(INK)
            rep = 10 if bar["repeatStart"] else 0  # after the repeat sign
            x0, tw = r.left() + 4 + rep, tw - rep
            for txt, yc in ((str(bar["num"]), top + h * 0.25), (str(bar["den"]), top + h * 0.75)):
                rr = QRectF(x0, yc - h * 0.27, tw - 6, h * 0.54)
                p.fillRect(rr.adjusted(1, 2, -1, -2), BG)
                p.drawText(rr, Qt.AlignCenter, txt)
        voices = tr["bars"][b] if b < len(tr["bars"]) else []
        fm = QFontMetricsF(self.f_fret)
        if self.mode == "staff":
            self.paint_staff_notes(p, b, tr, voices, top, g)
            for vi, voice in enumerate(voices[:1]):
                self.paint_rhythm(p, b, voice, bottom + self.below())
            return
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

    def paint_clef(self, p, x0, top, g, key):
        """Clef and key signature in the left margin of a standard staff row."""
        left = x0 - self.left()
        f = QFont("Segoe UI Symbol", 1)
        treble = self.clef != "bass"
        f.setPixelSize(int(g * (4.6 if treble else 3.4)))
        p.setFont(f)
        p.setPen(INK)
        if treble:
            p.drawText(QRectF(left + 2, top - 2.2 * g, 30, 7.4 * g), Qt.AlignLeft | Qt.AlignVCenter, "\U0001D11E")
            if self.clef == "treble8":  # treble clef an octave down (male voice)
                p.setFont(self.f_small)
                p.drawText(QRectF(left + 2, top + 4.6 * g, 20, 10), Qt.AlignCenter, "8")
                p.setFont(f)
        else:
            p.drawText(QRectF(left + 3, top - 1.05 * g, 30, 4 * g), Qt.AlignLeft | Qt.AlignTop, "\U0001D122")
        if key:
            f.setPixelSize(int(g * 1.5))
            p.setFont(f)
            sign = 1 if key > 0 else -1
            for i, half in enumerate(KEY_POS[("treble" if treble else "bass", sign)][:min(7, abs(key))]):
                y = top + half * g / 2
                draw_accidental(p, sign, left + 37 + 7 * i, y, g, INK)

    def paint_staff_notes(self, p, b, tr, voices, top, g):
        """Note heads of every voice on a standard staff: spelled from the bar's key signature (sharps, or
        flats in flat keys), accidentals remembered through the bar, ledger lines, seconds side by side."""
        key = (tr.get("keys") or [0] * (b + 1))[b] if b < len(tr.get("keys") or []) else 0
        spell = SPELL_FLAT if key < 0 else SPELL_SHARP
        keyalt = [0] * 7
        for L in (SHARP_ORDER if key > 0 else FLAT_ORDER)[:min(7, abs(key))]:
            keyalt[L] = 1 if key > 0 else -1
        state = {}  # (letter, octave) -> alteration in force in this bar
        dtop = CLEF_TOP[self.clef]
        r = g * 0.34
        events = sorted(((bt["pos"], vi, bt) for vi, v in enumerate(voices) for bt in v if bt["notes"]),
                        key=lambda e: (e[0], e[1]))
        f_acc = QFont("Segoe UI Symbol", 1)
        f_acc.setPixelSize(int(g * 1.25))
        for pos, vi, bt in events:
            x = self.beat_x(b, pos)
            heads = []
            for nt in bt["notes"]:
                pitch = note_pitch(tr, nt)
                L, alt = spell[pitch % 12]
                octv = pitch // 12
                d = octv * 7 + L
                shown = state.get((L, octv), keyalt[L])
                acc = None if alt == shown or nt.get("tie") else alt
                if not nt.get("tie"):
                    state[(L, octv)] = alt
                heads.append((dtop - d, acc, nt))
            heads.sort(key=lambda h: -h[0])  # lowest first
            prev, dx0 = None, 0
            for half, acc, nt in heads:
                dx = 2.3 * r if prev is not None and prev - half == 1 and dx0 == 0 else 0
                dx0 = dx
                prev = half
                y = top + half * g / 2
                hx = x + dx
                p.setPen(QPen(LINE, 1))
                for lh in list(range(-2, half - 1, -2)) + list(range(10, half + 1, 2)):
                    ly = top + lh * g / 2
                    p.drawLine(QPointF(hx - r * 1.9, ly), QPointF(hx + r * 1.9, ly))
                col = MUTE if nt.get("tie") else INK
                if acc is not None:
                    p.setFont(f_acc)
                    p.setPen(col)
                    draw_accidental(p, acc, x - r * 1.3 - g * 0.5, y, g, col)
                if nt.get("x"):
                    p.setPen(QPen(col, 1.5))
                    p.drawLine(QPointF(hx - r, y - r), QPointF(hx + r, y + r))
                    p.drawLine(QPointF(hx - r, y + r), QPointF(hx + r, y - r))
                elif bt["dur"] >= 4:
                    p.setPen(Qt.NoPen)
                    p.setBrush(col)
                    p.drawEllipse(QRectF(hx - r * 1.25, y - r, 2.5 * r, 2 * r))
                    p.setBrush(Qt.NoBrush)
                else:  # whole and half notes: hollow
                    p.setPen(QPen(col, 1.4))
                    p.drawEllipse(QRectF(hx - r * 1.2, y - r * 0.9, 2.4 * r, 1.8 * r))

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

    CANCELLED = "cancelled"

    def __init__(self, audio):
        super().__init__()
        self.audio = audio
        self.cancelled = False

    def run(self):
        def progress(k, n):
            if self.cancelled:  # separate.stems stops between two segments (no stems.json: redone next time)
                raise KeyboardInterrupt
            self.progress.emit(k, n)
        try:
            self.done.emit(separate.stems(self.audio, progress=progress), "")
        except KeyboardInterrupt:
            self.done.emit(None, self.CANCELLED)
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


class VolSlider(QSlider):
    """Stem volume: UNITY = gain 1 (100 %); a double click goes back to it."""
    UNITY = 80

    def mouseDoubleClickEvent(self, e):
        self.setValue(self.UNITY)
        e.accept()


class Strip(QWidget):
    changed = Signal()

    def __init__(self, name):
        super().__init__()
        self.name = name
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 2)
        self.label = QLabel(T(*STEM_NAMES.get(name, (name, name))))
        self.label.setAlignment(Qt.AlignCenter)
        self.vol = VolSlider(Qt.Vertical)
        self.vol.setRange(0, 100)
        self.vol.setValue(VolSlider.UNITY)
        self.vol.setToolTip(T("Double-clic : 100 %", "Double click: 100 %"))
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
        self.fix_btn = QPushButton(T("Corriger le calage…", "Fix the sync…"))
        self.fix_btn.setCheckable(True)
        self.fix_btn.setToolTip(T("Affiche l'audio et les barres de mesure pour corriger le calage à la main",
                                  "Shows the audio and the bar lines to fix the sync by hand"))
        self.fix_btn.toggled.connect(self.edit_sync)
        tb.addWidget(self.fix_btn)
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
        self._tail = []  # on the second toolbar (build_practice); the offset goes in the sync editor
        self.offset = QDoubleSpinBox()
        self.offset.setRange(-600, 600)
        self.offset.setDecimals(2)
        self.offset.setSingleStep(0.05)
        self.offset.setSuffix(" s")
        self.offset.setToolTip(T("Instant de l'audio où commence la première mesure", "Audio time at which the "
                                 "first bar starts"))
        self.offset.valueChanged.connect(self.set_offset)
        self._tail.append(QLabel(T("  Zoom ", "  Zoom ")))
        self.zoom = QSlider(Qt.Horizontal)
        self.zoom.setRange(70, 180)
        self.zoom.setValue(100)
        self.zoom.setFixedWidth(90)
        self.zoom.valueChanged.connect(self.set_zoom)
        self._tail.append(self.zoom)
        self.follow = QCheckBox(T("Suivre", "Follow"))
        self.follow.setChecked(True)
        self._tail.append(self.follow)

        self.addToolBarBreak()
        self.build_practice()
        self.view.select.connect(self.select_bars)
        self.view.select_range.connect(self.select_range)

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
        self.split = split
        self.sync_ed = None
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
        if self.loop_btn.isChecked():
            self.loop_btn.setChecked(False)  # a loop of the previous score
        if self.sync_ed is not None and self.sync_ed.isVisible():
            self.edit_sync(False)
        self.score = sc
        self.fill_loops()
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
            if self.loop_range:
                self.apply_loop(self.loop_range)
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
            v = s.vol.value() / VolSlider.UNITY
            g.append(v * v if on else 0.0)
        self.engine.set_gains(g)

    def separate(self):
        if isinstance(getattr(self, "worker", None), SepWorker) and self.thread:
            self.worker.cancelled = True  # the button cancels while separating
            self.sep_btn.setEnabled(False)
            self.status.setText(T("Annulation de la séparation…", "Cancelling the separation…"))
            return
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
        self.worker.progress.connect(self.sep_progress)  # a method: runs in the GUI thread (a lambda would
                                                         # run in the worker's thread and crash Qt)
        self.worker.done.connect(self.separated)
        self.thread.start()
        self.update_buttons()

    def sep_progress(self, k, n):
        self.progress.setRange(0, n)
        self.progress.setValue(k)

    def separated(self, paths, err):
        self.thread.quit()
        self.thread.wait()
        self.thread = None
        self.worker = None
        self.progress.setVisible(False)
        if err == SepWorker.CANCELLED:
            self.status.setText(T("Séparation annulée.", "Separation cancelled."))
        elif err or not paths:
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
        self.fix_btn.setEnabled(bool(self.score and self.engine.n))
        separated = len(self.strips) > 1
        sep_running = bool(self.thread) and isinstance(getattr(self, "worker", None), SepWorker)
        self.sep_btn.setText(T("Annuler la séparation", "Cancel the separation") if sep_running else
                             T("Séparer les instruments", "Separate instruments"))
        self.sep_btn.setEnabled(sep_running and not self.worker.cancelled or
                                bool(self.audio) and not self.thread and not separated)
        self.align_btn.setEnabled(bool(self.audio and self.score) and not self.thread)
        self.play_btn.setEnabled(bool(self.engine.n))

    # transport
    # practice: loop, speed, transposition
    def build_practice(self):
        tb = QToolBar(T("Travail", "Practice"))
        tb.setMovable(False)
        self.addToolBar(tb)
        self.loop_btn = QPushButton("⟲ " + T("Boucle", "Loop"))
        self.loop_btn.setCheckable(True)
        self.loop_btn.setToolTip(T("Boucle la section en cours (L). Maj+clic sur une mesure : boucle de la mesure en "
                                   "cours jusqu'à celle-ci.", "Loops the current section (L). Shift+click a bar: "
                                   "loops from the current bar to that one."))
        self.loop_btn.toggled.connect(self.toggle_loop)
        import theme
        self.loop_btn.setStyleSheet(f"QPushButton:checked{{background:{theme.C['accent']};color:{theme.C['accent_text']};"
                                    f"border-color:{theme.C['accent']}}}")
        tb.addWidget(self.loop_btn)
        self.loop_lbl = QLabel("")
        self.loop_lbl.setMinimumWidth(150)
        tb.addWidget(self.loop_lbl)
        self.loops_cb = QComboBox()
        self.loops_cb.setMinimumWidth(150)
        self.loops_cb.setToolTip(T("Boucles enregistrées pour ce morceau (partagées avec le groupe quand il est dans "
                                   "une playlist)", "Loops saved for this song (shared with the band when it is in a "
                                   "playlist)"))
        self.loops_cb.activated.connect(self.use_saved_loop)
        tb.addWidget(self.loops_cb)
        save_loop = QPushButton("★")
        save_loop.setFixedWidth(30)
        save_loop.setToolTip(T("Enregistrer la boucle (avec sa vitesse)", "Save the loop (with its speed)"))
        save_loop.clicked.connect(self.save_loop)
        tb.addWidget(save_loop)
        del_loop = QPushButton("✕")
        del_loop.setFixedWidth(30)
        del_loop.setToolTip(T("Supprimer la boucle enregistrée choisie", "Delete the chosen saved loop"))
        del_loop.clicked.connect(self.delete_loop)
        tb.addWidget(del_loop)
        tb.addSeparator()
        self.metro_cb = QCheckBox(T("Métronome", "Metronome"))
        self.metro_cb.setToolTip(T("Clic sur chaque temps pendant la lecture (calé sur la partition, suit la vitesse)",
                                   "A click on every beat while playing (follows the score's sync and the speed)"))
        self.metro_cb.toggled.connect(lambda on: setattr(self.engine, "metro", on))
        tb.addWidget(self.metro_cb)
        tb.addSeparator()
        tb.addWidget(QLabel(T(" Vitesse ", " Speed ")))
        self.speed_cb = QComboBox()
        for v in range(40, 155, 5):
            self.speed_cb.addItem(f"{v} %", v)
        self.speed_cb.setCurrentIndex(self.speed_cb.findData(100))
        self.speed_cb.setToolTip(T("Ralentir ou accélérer sans changer la hauteur", "Slow down or speed up without "
                                   "changing the pitch"))
        self.speed_cb.currentIndexChanged.connect(self.set_tempo)
        tb.addWidget(self.speed_cb)
        self.trainer_cb = QCheckBox(T("+5 % à chaque tour", "+5% each pass"))
        self.trainer_cb.setToolTip(T("En boucle, la vitesse monte de 5 % à chaque passage, jusqu'à 100 %",
                                     "While looping, the speed goes up 5% on every pass, up to 100%"))
        self.trainer_cb.toggled.connect(self.set_tempo)
        tb.addWidget(self.trainer_cb)
        tb.addSeparator()
        tb.addWidget(QLabel(T(" Transposer ", " Transpose ")))
        self.semis = QSpinBox()
        self.semis.setRange(-12, 12)
        self.semis.setSuffix(T(" demi-tons", " semitones"))
        self.semis.setToolTip(T("Change la tonalité de l'audio (pour le chanteur, ou un accordage plus bas)",
                                "Changes the key of the audio (for the singer, or a lower tuning)"))
        self.semis.valueChanged.connect(self.set_tempo)
        tb.addWidget(self.semis)
        reset = QPushButton(T("Normal", "Normal"))
        reset.setToolTip(T("Vitesse 100 %, sans transposition", "100% speed, no transposition"))
        reset.clicked.connect(self.reset_tempo)
        tb.addWidget(reset)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        for w in self._tail:
            tb.addWidget(w)
        self.loop_range = None  # (first, last) played bar indices
        self._loops_seen = 0
        lk = QAction(self)
        lk.setShortcut(QKeySequence(Qt.Key_L))
        lk.triggered.connect(lambda: self.loop_btn.toggle())
        self.addAction(lk)

    # sync editor
    def edit_sync(self, on):
        if on and not (self.score and self.engine.n):
            self.fix_btn.setChecked(False)
            return
        if on and self.sync_ed is None:
            import syncedit
            self.sync_ed = syncedit.SyncEditor(self)
            self.split.insertWidget(1, self.sync_ed)
        if self.sync_ed is not None:
            if not on and self.sync_ed.dirty and QMessageBox.question(
                    self, appinfo.NAME, T("Enregistrer les corrections du calage ?", "Save the sync corrections?")) \
                    == QMessageBox.Yes:
                self.sync_ed.save()
            self.sync_ed.setVisible(on)
            if on:
                self.sync_ed.load()
                self.split.setSizes([500, 200, 120])
        if self.fix_btn.isChecked() != on:
            self.fix_btn.blockSignals(True)
            self.fix_btn.setChecked(on)
            self.fix_btn.blockSignals(False)

    def after_sync_change(self):
        """The bar times changed (sync editor): loop and metronome follow."""
        if self.loop_range:
            self.apply_loop(self.loop_range, seek=False)
        self._beats_key = None
        self.tick()

    def update_beats(self):
        """Metronome beats (song seconds) from the score as synced now; recomputed when it changes."""
        sc = self.score
        key = (id(sc), id(sc.align) if sc else None, sc.offset if sc else None)
        if key == getattr(self, "_beats_key", None):
            return
        self._beats_key = key
        times, acc = [], []
        if sc:
            for m in sc.timeline:
                bar = sc.bars[m["bar"]]
                num, den = bar["num"], bar["den"]
                beats = num // 3 if den == 8 and num % 3 == 0 and num > 3 else num
                blen = (m["end"] - m["start"]) / beats
                for j in range(beats):
                    times.append(sc.sec(m["start"] + j * blen) + sc.offset)
                    acc.append(j == 0)
        self.engine.set_beats(times, acc)

    # saved loops: the library song's "loops" when the score is in the library, else the player settings
    def _song_ref(self):
        import library
        w = None
        if "gui" in sys.modules:
            g = sys.modules["gui"]
            w = g.window("library_window")
        lib = w.lib if w else library.Library()
        sid = library.song_by_score(lib, self.score.path)
        return lib, sid, (w.save if w else lib.save)

    def _loops_key(self):
        import hashlib
        return "player/loops/" + hashlib.sha1(os.path.normcase(os.path.abspath(self.score.path)).encode()).hexdigest()

    def saved_loops(self):
        import json
        if not self.score:
            return []
        lib, sid, _ = self._song_ref()
        if sid:
            return list(lib.songs[sid].get("loops") or [])
        try:
            return json.loads(self.qs.value(self._loops_key(), "[]") or "[]")
        except ValueError:
            return []

    def store_loops(self, loops):
        import json
        lib, sid, save = self._song_ref()
        if sid:
            lib.update(sid, loops=loops)
            save()
        else:
            self.qs.setValue(self._loops_key(), json.dumps(loops))
        self.fill_loops()

    def fill_loops(self, select=None):
        self.loops_cb.blockSignals(True)
        self.loops_cb.clear()
        loops = self.saved_loops()
        self.loops_cb.addItem(T("Boucles enregistrées…", "Saved loops…") if loops else T("(aucune boucle)", "(no loop)"))
        for i, lp in enumerate(loops):
            self.loops_cb.addItem(f"{lp['name']} · {lp.get('speed', 100)} %", i)
        if select is not None:
            self.loops_cb.setCurrentIndex(select + 1)
        self.loops_cb.blockSignals(False)

    def use_saved_loop(self, idx):
        loops = self.saved_loops()
        if idx < 1 or idx > len(loops) or not self.score:
            return
        lp = loops[idx - 1]
        n = len(self.score.timeline)
        a, b = max(0, min(n - 1, lp["a"])), max(0, min(n - 1, lp["b"]))
        k = self.speed_cb.findData(int(lp.get("speed", 100)))
        if k >= 0:
            self.speed_cb.setCurrentIndex(k)
        self.apply_loop((min(a, b), max(a, b)))

    def save_loop(self):
        from PySide6.QtWidgets import QInputDialog
        if not self.score or not self.loop_range:
            QMessageBox.information(self, appinfo.NAME, T("Choisis d'abord une boucle (bouton Boucle, ou glisse sur des "
                                                          "mesures).", "Choose a loop first (Loop button, or drag over "
                                                          "bars)."))
            return
        a, b = self.loop_range
        tl = self.score.timeline
        sec = next((self.score.bars[tl[i]["bar"]]["section"] for i in range(a, -1, -1)
                    if self.score.bars[tl[i]["bar"]].get("section")), None)
        default = f"{sec or T('Mesures', 'Bars')} {tl[a]['bar'] + 1}–{tl[b]['bar'] + 1}"
        name, ok = QInputDialog.getText(self, appinfo.NAME, T("Nom de la boucle :", "Loop name:"), text=default)
        if not ok or not name.strip():
            return
        loops = [lp for lp in self.saved_loops() if lp["name"] != name.strip()]
        loops.append({"name": name.strip(), "a": a, "b": b, "speed": int(self.speed_cb.currentData() or 100)})
        self.store_loops(loops)
        self.fill_loops(len(loops) - 1)

    def delete_loop(self):
        idx = self.loops_cb.currentIndex()
        loops = self.saved_loops()
        if 1 <= idx <= len(loops):
            del loops[idx - 1]
            self.store_loops(loops)

    def select_range(self, b0, b1):
        """Bars dragged over in the tab view: loop them (occurrences nearest to the current bar)."""
        if not self.score:
            return
        k = self.current_played()
        tl = self.score.timeline
        o0 = [i for i, m in enumerate(tl) if m["bar"] == b0]
        o1 = [i for i, m in enumerate(tl) if m["bar"] == b1]
        if not o0 or not o1:
            return
        i0 = min(o0, key=lambda i: abs(i - k))
        i1 = min(o1, key=lambda i: abs(i - i0))
        self.apply_loop((min(i0, i1), max(i0, i1)))

    def speed(self):
        return (self.speed_cb.currentData() or 100) / 100.0

    def set_tempo(self, *_):
        self.engine.trainer = (0.05, 1.0) if self.trainer_cb.isChecked() and self.speed() < 1.0 else None
        self.engine.set_tempo(self.speed(), self.semis.value())
        self.tick()

    def reset_tempo(self):
        for w, v in ((self.speed_cb, self.speed_cb.findData(100)), (self.semis, 0)):
            w.blockSignals(True)
            w.setCurrentIndex(v) if w is self.speed_cb else w.setValue(v)
            w.blockSignals(False)
        self.trainer_cb.setChecked(False)
        self.set_tempo()

    def section_range(self, k):
        """(first, last) played bars of the section around played bar k: the score's markers, else the
        proposed sections (as on the song sheet), else 4 bars."""
        tl = self.score.timeline
        starts = sorted({i for i, m in enumerate(tl) if self.score.bars[m["bar"]].get("section")} | {0})
        if len(starts) < 2:
            if getattr(self.score, "_proposed", None) is None:
                try:
                    import sheet
                    self.score._proposed = sorted({max(0, b - 1) for b in sheet.propose(self.score)} | {0})
                except Exception:  # noqa: BLE001
                    self.score._proposed = [0]
            starts = self.score._proposed
        if len(starts) < 2:
            a = k - k % 4
            return a, min(len(tl) - 1, a + 3)
        i = bisect.bisect_right(starts, k) - 1
        return starts[i], (starts[i + 1] - 1 if i + 1 < len(starts) else len(tl) - 1)

    def current_played(self):
        loc = self.score.locate(self.engine.time() + 0.02) if self.score else None  # a bar start rounds into it
        return loc[0] if loc else 0

    def select_bars(self, bar):
        """Shift+click: loop from the current bar to `bar` (its occurrence nearest to the current one)."""
        if not self.score:
            return
        k = self.loop_range[0] if self.loop_btn.isChecked() and self.loop_range else self.current_played()
        occ = [i for i, m in enumerate(self.score.timeline) if m["bar"] == bar]
        if not occ:
            return
        j = min(occ, key=lambda i: abs(i - k))
        self.apply_loop((min(k, j), max(k, j)))

    def toggle_loop(self, on):
        if not on:
            self.loop_range = None
            self.engine.set_loop(None)
            self.view.set_loop_bars([])
            self.loop_lbl.setText("")
            return
        if not self.score:
            self.loop_btn.setChecked(False)
            return
        if not self.loop_range:
            self.apply_loop(self.section_range(self.current_played()))

    def apply_loop(self, rng, seek=True):
        sc = self.score
        a, b = rng
        tl = sc.timeline
        self.loop_range = (a, b)
        t0, t1 = sc.sec(tl[a]["start"]) + sc.offset, sc.sec(tl[b]["end"]) + sc.offset
        self.engine.set_loop((t0, t1))
        self.view.set_loop_bars({tl[i]["bar"] for i in range(a, b + 1)})
        name = next((sc.bars[tl[i]["bar"]]["section"] for i in range(a, -1, -1) if sc.bars[tl[i]["bar"]].get("section")),
                    None)
        self.loop_lbl.setText(T(f"mes. {tl[a]['bar'] + 1}–{tl[b]['bar'] + 1}", f"bars {tl[a]['bar'] + 1}–{tl[b]['bar'] + 1}")
                              + (f" · {name}" if name else ""))
        if not self.loop_btn.isChecked():
            self.loop_btn.blockSignals(True)
            self.loop_btn.setChecked(True)
            self.loop_btn.blockSignals(False)
        t = self.engine.time()
        if seek and not t0 - 0.01 <= t < t1 - 0.1:
            self.engine.seek(t0)
        self.tick()

    def toggle(self):
        if self.engine.playing:
            self.engine.pause()
        else:
            bars = self.count_cb.currentIndex()
            start, clicks, lead = count_in(self.score, self.engine.time(), bars, self.speed()) if bars else (0, None, 0)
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
            if self.loop_range:
                self.apply_loop(self.loop_range)
            self.tick()

    def set_zoom(self, v):
        self.view.zoom = v / 100.0
        self.view.relayout()

    def tick(self):
        t = self.engine.time()
        if self.score:
            self.update_beats()
        if self.sync_ed is not None and self.sync_ed.isVisible():
            self.sync_ed.follow(t, self.engine.playing)
        if self.engine.loops != self._loops_seen:  # a loop pass: the trainer may have raised the speed
            self._loops_seen = self.engine.loops
            v = int(round(self.engine.speed * 100))
            if v != self.speed_cb.currentData():
                self.speed_cb.blockSignals(True)
                self.speed_cb.setCurrentIndex(self.speed_cb.findData(v))
                self.speed_cb.blockSignals(False)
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
            if isinstance(getattr(self, "worker", None), SepWorker):
                self.worker.cancelled = True  # stops at the next segment
            self.thread.quit()
            self.thread.wait(15000)  # a thread still running when Python exits crashes it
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
