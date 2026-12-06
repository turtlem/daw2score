"""Sync editor of the player: the audio's waveform with its detected attacks and the score's bar lines, to
fix the automatic sync by hand (it can be a beat off on long repeated passages).

- drag a bar line: moves that bar only (the bars around keep their times);
- Shift+drag: moves that bar and every bar after it (a whole passage late or early);
- the bar line snaps to the nearest detected attack within SNAP (Alt: no snap);
- selected bar: Left/Right nudges it by 10 ms (Shift: with the following bars);
- click elsewhere: plays from there; wheel: scroll, Ctrl+wheel: zoom.
The score follows live (Score.set_alignment); *Save* writes the sync like the automatic one (align.save),
so the library, the song sheet's lyrics and the band get it.
"""
import os, sys, threading

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QScrollBar, QVBoxLayout, QWidget

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ENV_RATE = 200   # waveform envelope points per second
SNAP = 0.06      # s
GRAB = 6         # px around a bar line


def T(fr, en):
    import player
    return player.T(fr, en)


class SyncView(QWidget):
    changed = Signal()
    seek = Signal(float)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(110)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.env = np.zeros(0, np.float32)
        self.onsets = np.zeros(0)
        self.bars = np.zeros(0)       # audio time of every played bar start
        self.labels = []              # master bar number shown at each played bar
        self.edited = set()
        self.sel = None
        self.drag = None              # (bar, shift)
        self.t0, self.pps = 0.0, 90.0  # view start (s), pixels per second
        self.length = 1.0
        self.playhead = 0.0
        self.snap = True

    # geometry
    def x(self, t):
        return (t - self.t0) * self.pps

    def t(self, x):
        return self.t0 + x / self.pps

    def bar_at(self, x):
        if not len(self.bars):
            return None
        k = int(np.argmin(np.abs(self.x(self.bars) - x)))
        return k if abs(self.x(self.bars[k]) - x) <= GRAB else None

    def show_time(self, t):
        """Scrolls so that t is visible (with some context before it)."""
        w = self.width() / self.pps
        if not self.t0 + 0.1 * w <= t <= self.t0 + 0.9 * w:
            self.t0 = max(0.0, t - 0.25 * w)
            self.update()

    # painting
    def paintEvent(self, e):
        import theme
        c = theme.C
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(c["base"]))
        h, w = self.height(), self.width()
        mid = h * 0.55
        if len(self.env):
            a = max(0, int(self.t0 * ENV_RATE))
            b = min(len(self.env), int(self.t(w) * ENV_RATE) + 2)
            if b > a:
                seg = self.env[a:b]
                step = max(1, int(len(seg) / max(1, w)))  # at most one point per pixel
                seg = seg[: len(seg) // step * step].reshape(-1, step).max(1) if step > 1 else seg
                xs = self.x((a + np.arange(len(seg)) * step) / ENV_RATE)
                amp = seg / (self.env.max() + 1e-9) * (h * 0.38)
                poly = QPolygonF([QPointF(x, mid - y) for x, y in zip(xs, amp)] +
                                 [QPointF(x, mid + y) for x, y in zip(xs[::-1], amp[::-1])])
                col = QColor(c["muted"])
                col.setAlpha(110)
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawPolygon(poly)
        # detected attacks
        p.setPen(QPen(QColor(c["tab_accent2"]), 1))
        vis = self.onsets[(self.onsets >= self.t0) & (self.onsets <= self.t(w))]
        for o in vis:
            x = self.x(o)
            p.drawLine(QPointF(x, h - 10), QPointF(x, h - 2))
        # bar lines
        f = p.font()
        f.setPointSize(8)
        p.setFont(f)
        for k in np.nonzero((self.bars >= self.t0 - 1) & (self.bars <= self.t(w) + 1))[0]:
            x = self.x(self.bars[k])
            edited, sel = k in self.edited, k == self.sel
            col = QColor(c["accent"]) if edited or sel else QColor(c["text"])
            if not (edited or sel):
                col.setAlpha(150)
            p.setPen(QPen(col, 2.5 if sel else 1.3))
            p.drawLine(QPointF(x, 16), QPointF(x, h - 12))
            p.drawText(QRectF(x + 3, 1, 60, 14), Qt.AlignLeft | Qt.AlignVCenter, str(self.labels[k]))
        # playhead
        x = self.x(self.playhead)
        p.setPen(QPen(QColor(96, 165, 250), 2))
        p.drawLine(QPointF(x, 0), QPointF(x, h))
        if not len(self.env):
            p.setPen(QColor(c["muted"]))
            p.drawText(self.rect(), Qt.AlignCenter, T("Ouvre l'audio du morceau", "Open the song's audio"))
        p.end()

    # interaction
    def mousePressEvent(self, e):
        x = e.position().x()
        k = self.bar_at(x)
        self.setFocus()
        if k is not None and e.button() == Qt.LeftButton:
            self.sel = k
            self.drag = (k, bool(e.modifiers() & Qt.ShiftModifier))
            self.update()
        elif e.button() == Qt.LeftButton:
            self.seek.emit(max(0.0, self.t(x)))

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if self.drag is None:
            self.setCursor(Qt.SizeHorCursor if self.bar_at(x) is not None else Qt.ArrowCursor)
            return
        k, shift = self.drag
        t = self.t(x)
        if self.snap and not e.modifiers() & Qt.AltModifier and len(self.onsets):
            j = int(np.argmin(np.abs(self.onsets - t)))
            if abs(self.onsets[j] - t) <= SNAP:
                t = float(self.onsets[j])
        self.move(k, t, shift)

    def mouseReleaseEvent(self, e):
        self.drag = None

    def move(self, k, t, shift):
        lo = self.bars[k - 1] + 0.05 if k > 0 else 0.0
        if shift:
            hi = self.length + 60
        else:
            hi = self.bars[k + 1] - 0.05 if k + 1 < len(self.bars) else self.length + 60
        t = min(max(t, lo), hi)
        d = t - self.bars[k]
        if abs(d) < 1e-4:
            return
        if shift:
            self.bars[k:] += d
            self.edited.update(range(k, len(self.bars)))
        else:
            self.bars[k] = t
            self.edited.add(k)
        self.update()
        self.changed.emit()

    def keyPressEvent(self, e):
        if self.sel is not None and e.key() in (Qt.Key_Left, Qt.Key_Right):
            d = -0.01 if e.key() == Qt.Key_Left else 0.01
            self.move(self.sel, self.bars[self.sel] + d, bool(e.modifiers() & Qt.ShiftModifier))
            return
        super().keyPressEvent(e)

    def wheelEvent(self, e):
        dy = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier:
            tx = self.t(e.position().x())
            self.pps = min(1200.0, max(15.0, self.pps * (1.25 if dy > 0 else 0.8)))
            self.t0 = max(0.0, tx - e.position().x() / self.pps)
        else:
            self.t0 = max(0.0, self.t0 - dy / 120 * 0.15 * self.width() / self.pps)
        self.update()
        self.parent().sync_scroll()


class SyncEditor(QWidget):
    """Panel under the tab view (Player.edit_sync)."""

    def __init__(self, player):
        super().__init__()
        self.player = player
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 2, 6, 4)
        top = QHBoxLayout()
        title = QLabel("<b>" + T("Correction du calage", "Sync correction") + "</b>")
        top.addWidget(title)
        hint = QLabel(T("Glisse une barre de mesure sur l'attaque où commence la mesure · Maj+glisser : décale aussi "
                        "la suite · ←/→ : 10 ms · Ctrl+molette : zoom",
                        "Drag a bar line onto the attack where the bar starts · Shift+drag: moves the rest too · "
                        "←/→: 10 ms · Ctrl+wheel: zoom"))
        hint.setStyleSheet("color: palette(mid);")
        top.addWidget(hint, 1)
        top.addWidget(QLabel(T("Décalage global", "Global offset")))
        player.offset.setParent(None)
        top.addWidget(player.offset)  # the whole score earlier/later (audio time of bar 1)
        self.snap = QCheckBox(T("Aimanter aux attaques", "Snap to attacks"))
        self.snap.setChecked(True)
        self.snap.toggled.connect(lambda on: setattr(self.view, "snap", on))
        top.addWidget(self.snap)
        self.revert = QPushButton(T("Annuler", "Undo all"))
        self.revert.clicked.connect(self.load)
        top.addWidget(self.revert)
        self.save_btn = QPushButton(T("Enregistrer", "Save"))
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self.save)
        top.addWidget(self.save_btn)
        close = QPushButton("✕")
        close.setFixedWidth(30)
        close.clicked.connect(lambda: player.edit_sync(False))
        top.addWidget(close)
        v.addLayout(top)
        self.view = SyncView()
        self.view.changed.connect(self.changed)
        self.view.seek.connect(player.seek)
        v.addWidget(self.view, 1)
        self.bar = QScrollBar(Qt.Horizontal)
        self.bar.valueChanged.connect(self.scrolled)
        v.addWidget(self.bar)
        self.dirty = False
        self._onset_job = None

    def load(self):
        """Bar times and waveform from the player's current score and audio."""
        from player import SR
        pl, sc = self.player, self.player.score
        if not sc or not pl.engine.n:
            self.view.bars = np.zeros(0)
            self.view.update()
            return
        tl = sc.timeline
        if getattr(self, "_orig", None) is not None and self.sender() is self.revert:
            sc.offset = self._orig[1]
            sc.set_alignment(self._orig[0])
            pl.offset.blockSignals(True)
            pl.offset.setValue(sc.offset)
            pl.offset.blockSignals(False)
        else:
            self._orig = (None if sc.align is None else
                          [[k, float(sc.sec(m["start"]))] for k, m in enumerate(tl)], sc.offset)
        self.view.bars = np.array([sc.sec(m["start"]) + sc.offset for m in tl], float)
        self.view.labels = [m["bar"] + 1 for m in tl]
        self.view.edited, self.view.sel = set(), None
        self.view.length = pl.engine.n / SR
        self.view.env = self.envelope()
        self.dirty = False
        self.save_btn.setEnabled(False)
        self.sync_scroll()
        self.view.show_time(pl.engine.time())
        self.view.update()
        self.find_onsets()
        pl.after_sync_change()

    def envelope(self):
        """Peak level per 1/ENV_RATE s over every channel."""
        from player import SR
        eng = self.player.engine
        hop = SR // ENV_RATE
        n = eng.n // hop
        env = np.zeros(n, np.int32)
        for d in eng.data:
            m = len(d) // hop
            r = d[:m * hop].reshape(m, hop * 2)
            env[:m] = np.maximum(env[:m], np.maximum(r.max(1).astype(np.int32), -r.min(1).astype(np.int32)))
        return env.astype(np.float32)

    def find_onsets(self):
        """Attacks of the drums (when separated, else the whole audio), in a thread."""
        from player import SR
        eng, sr = self.player.engine, SR
        names = eng.names
        idx = [i for i, nm in enumerate(names) if "drum" in nm.lower()] or list(range(len(eng.data)))
        data = [eng.data[i] for i in idx]
        self.view.onsets = np.zeros(0)
        res = {}

        def work():
            try:
                import librosa, soxr
                n = min(len(d) for d in data)
                y = sum(d[:n].astype(np.float32).mean(1) for d in data) / 32767.0
                y = soxr.resample(y, sr, 22050)
                res["o"] = librosa.onset.onset_detect(y=y, sr=22050, hop_length=256, units="time", backtrack=True)
            except Exception as e:  # noqa: BLE001 - no snapping then
                res["o"] = np.zeros(0)
                print("attacks:", e, flush=True)
        th = threading.Thread(target=work, daemon=True)
        th.start()

        def poll():
            if th.is_alive():
                QTimer.singleShot(200, poll)
            else:
                self.view.onsets = np.asarray(res.get("o", []), float)
                self.view.update()
        QTimer.singleShot(200, poll)

    def changed(self):
        pl, sc = self.player, self.player.score
        sc.offset = 0.0
        pl.offset.blockSignals(True)
        pl.offset.setValue(0.0)
        pl.offset.blockSignals(False)
        sc.set_alignment([[k, float(t)] for k, t in enumerate(self.view.bars)])
        self.dirty = True
        self.save_btn.setEnabled(True)
        pl.after_sync_change()

    def save(self):
        import align
        pl = self.player
        if not (pl.score and pl.audio):
            return
        pts = [[k, round(float(t), 4)] for k, t in enumerate(self.view.bars)]
        align.save(pl.score.path, pl.audio, pts)
        self.dirty = False
        self.save_btn.setEnabled(False)
        self.view.edited = set()
        self.view.update()
        pl.status.setText(T("Calage enregistré (corrigé à la main)", "Sync saved (fixed by hand)"))

    # scrolling
    def sync_scroll(self):
        v = self.view
        span = max(1.0, v.width() / v.pps)
        self.bar.blockSignals(True)
        self.bar.setRange(0, int(max(0.0, v.length - span) * 100))
        self.bar.setPageStep(int(span * 100))
        self.bar.setValue(int(v.t0 * 100))
        self.bar.blockSignals(False)

    def scrolled(self, val):
        self.view.t0 = val / 100.0
        self.view.update()

    def follow(self, t, playing):
        self.view.playhead = t
        if playing and self.view.drag is None:
            before = self.view.t0
            self.view.show_time(t)
            if self.view.t0 != before:
                self.sync_scroll()
        self.view.update()
