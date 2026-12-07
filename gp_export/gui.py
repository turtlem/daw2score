"""Riffdesk window: pick a project (REAPER .rpp, .dawproject or stems folder), choose tracks and roles,
tempo, sections and output formats, then export (same code as export_gp.py, through exporter.py).

    uv sync --extra gui
    uv run python gp_export/gui.py [project]

Settings are remembered per project in <project dir>/gp_export_cache/gui_<project name>.json.
"""
import contextlib, datetime, glob, json, os, sys, traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PySide6.QtCore import Qt, QThread, Signal, QObject, QSettings, QUrl
from PySide6.QtCore import QEvent
from PySide6.QtGui import QFont, QIcon, QFontDatabase, QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QGridLayout, QLabel,
    QPushButton, QLineEdit, QTreeWidget, QTreeWidgetItem, QComboBox, QTabWidget, QGroupBox, QRadioButton,
    QDoubleSpinBox, QTableWidget, QTableWidgetItem, QCheckBox, QPlainTextEdit, QProgressBar, QFileDialog,
    QMessageBox, QSplitter, QHeaderView, QButtonGroup, QAbstractItemView, QDialog, QDialogButtonBox,
    QToolButton, QMenu, QListWidget, QListWidgetItem)

KOFI_URL = "https://ko-fi.com/vincentmouge"
GITHUB_URL = "https://github.com/turtlem/daw2score"

import appinfo, project, exporter, transcribe, drummap, separate
from version import __version__

HERE = os.path.dirname(os.path.abspath(__file__))
FROZEN = getattr(sys, "frozen", False)  # running from the installed build (PyInstaller)
APP_NAME = appinfo.NAME
APP_DIR = appinfo.APP_DIR
LOG_PATH = os.path.join(APP_DIR, "riffdesk.log")
EXPORTS_PATH = os.path.join(APP_DIR, "exports.json")  # history of the scores written, for the Scores tab
MAX_RECENT, MAX_EXPORTS = 12, 300
PLAYABLE = (".gp", ".gpx", ".gp5", ".gp4", ".gp3")  # what the player opens
LOG = None  # log file, opened by main(); everything shown in the window's log is also written there
LANG = "en"  # "en" or "fr", set by main() from the saved choice or the system language


def T(fr, en):
    """The label in the current language (French and English are written side by side)."""
    return fr if LANG == "fr" else en


def role_labels():  # (kind or None for automatic, label)
    return [(None, "Auto"), ("drums", T("Batterie", "Drums")), ("bass", T("Basse", "Bass")),
            ("gtr_heavy", T("Guitare saturée", "Distorted guitar")),
            ("gtr_clean", T("Guitare claire", "Clean guitar")), ("gtr_solo", T("Guitare solo", "Lead guitar")),
            ("chords", T("Guitare (accords)", "Guitar (chords)")), ("vocal", T("Chant", "Vocals")),
            ("keys", T("Claviers", "Keys"))]


def kind_label(k):
    labels = {kk: l for kk, l in role_labels() if kk}
    labels |= {"other": T("autre", "other"), "drums_audio": T("batterie, micros", "drums, mics"),
               "drums_stem": T("batterie séparée", "separated drums")}
    return labels.get(k, k)


def type_label(typ):
    return {"drum_folder": T("Dossier batterie (audio)", "Drum folder (audio)"), "folder": T("Dossier", "Folder"),
            "drum_stem": T("Batterie séparée", "Separated drums"), "stem": T("Piste séparée", "Separated track"),
            "mix": T("Morceau (mix)", "Song (mix)"), "midi": "MIDI", "audio": "Audio", "empty": T("Vide", "Empty")}[typ]


COL_TRACK, COL_TYPE, COL_ROLE, COL_NAME, COL_AUDIO, COL_HARM = range(6)


def formats():
    return [(".gp", "Guitar Pro 7/8 (.gp)"), (".musicxml", "MusicXML (Finale, MuseScore, Dorico…)"),
            (".gp5", "Guitar Pro 5 (.gp5)"),
            (".pdf", T("One-pager PDF : structure, accords et paroles sur une page (.pdf)",
                       "One-pager PDF: structure, chords and lyrics on one page (.pdf)"))]


# ---------------------------------------------------------------- background jobs
class _Stream(QObject):
    text = Signal(str)

    def write(self, s):
        if s:
            self.text.emit(s)

    def flush(self):
        pass


class Job(QThread):
    """Runs fn() in a thread; its prints go to the log. done(result) or failed(message)."""
    log = Signal(str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        stream = _Stream()
        stream.text.connect(self.log.emit)
        try:
            with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                res = self.fn()
            self.done.emit(res)
        except SystemExit as e:
            self.failed.emit(str(e.code) if e.code not in (None, 0) else T("arrêt", "stopped"))
        except Exception as e:  # noqa: BLE001 - shown to the user
            self.failed.emit(f"{type(e).__name__}: {e}\n{traceback.format_exc()}")


# ---------------------------------------------------------------- helpers
def track_type(trs, t):
    stem = t.get("stem")
    if stem:  # a separated song (project.load of an audio file)
        return "drum_stem" if stem == "drums" else "mix" if stem == "mix" else "stem"
    if t["is_folder"]:
        return "drum_folder" if exporter.is_audio_drum_folder(trs, t) else "folder"
    its = [i for i in t["items"] if not i["mute"]]
    if any(i.get("src_type") == "MIDI" for i in its):
        return "midi"
    return "audio" if any(i.get("file") for i in its) else "empty"


def auto_kind(trs, t):
    """The role build_gp would pick without an override."""
    typ = track_type(trs, t)
    if typ == "drum_folder":
        return "drums_audio"
    if typ == "drum_stem":
        return "drums_stem"
    if typ == "midi":
        if drummap.is_drum_track(t):
            return "drums"
        k = transcribe.guess_kind(t["name"])
        return "keys" if k == "other" else k
    return transcribe.guess_kind(t["name"])


def tempo_suspect(P):
    """True when the project tempo is probably not the song's: audio only (no MIDI to carry a tempo)
    and REAPER's default 120 BPM with no tempo map, or a stems folder without a MIDI file."""
    if project.is_song(P.path):  # tempo and bar lines are detected at export
        return False
    if any(i.get("src_type") == "MIDI" for t in P.tracks for i in t["items"]):
        return False
    if not any(i.get("file") for t in P.tracks for i in t["items"]):
        return False
    info = P.info
    if os.path.isdir(P.path) and not info.get("tempo_source"):
        return True
    return abs(info["tempo"] - 120) < 1e-6 and len(info.get("tempo_points") or []) <= 1


def track_keys(trs):
    """Stable keys for remembering settings: name, plus #n when several tracks share it."""
    seen, keys = {}, []
    for t in trs:
        n = seen.get(t["name"], 0)
        seen[t["name"]] = n + 1
        keys.append(t["name"] if n == 0 else f'{t["name"]}#{n + 1}')
    return keys


# ---------------------------------------------------------------- window
class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {__version__} - " + T("Écrire une partition", "Write a score"))
        self.resize(1100, 760)
        self.setAcceptDrops(True)
        self.P = None
        self.job = None
        self.qs = appinfo.settings()

        central = QWidget()
        lay = QVBoxLayout(central)
        top = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText(T("Glisse ici un projet REAPER (.rpp), un .dawproject, un dossier de stems "
                                            "ou un morceau (mp3, flac, wav…)",
                                            "Drop a REAPER project (.rpp), a .dawproject, a stems folder or a song "
                                            "(mp3, flac, wav…) here"))
        b_file = QPushButton(T("Ouvrir un projet…", "Open project…"))
        b_file.clicked.connect(self.pick_file)
        b_dir = QPushButton(T("Dossier de stems…", "Stems folder…"))
        b_dir.clicked.connect(self.pick_dir)
        b_recent = QToolButton()
        b_recent.setText(T("Récents", "Recent"))
        b_recent.setToolTip(T("Rouvrir un projet récent", "Reopen a recent project"))
        b_recent.setPopupMode(QToolButton.InstantPopup)
        self.recent_menu = QMenu(b_recent)
        self.recent_menu.aboutToShow.connect(self._fill_recent_menu)
        b_recent.setMenu(self.recent_menu)
        self.lang = QComboBox()
        self.lang.addItem("English", "en")
        self.lang.addItem("Français", "fr")
        self.lang.setCurrentIndex(self.lang.findData(LANG))
        self.lang.currentIndexChanged.connect(self.switch_language)
        b_home = QPushButton("⌂")
        b_home.setFixedWidth(32)
        b_home.setToolTip(T("Accueil", "Home"))
        b_home.clicked.connect(show_home)
        top.addWidget(b_home)
        top.addWidget(QLabel(T("Projet :", "Project:")))
        top.addWidget(self.path_edit, 1)
        top.addWidget(b_file)
        top.addWidget(b_dir)
        top.addWidget(b_recent)
        top.addWidget(self.lang)
        b_about = QPushButton("?")
        b_about.setFixedWidth(28)
        b_about.setToolTip(T("À propos de Riffdesk", "About Riffdesk"))
        b_about.clicked.connect(lambda: About(self).exec())
        top.addWidget(b_about)
        lay.addLayout(top)
        self.info = QLabel(" ")
        self.info.setStyleSheet("color: palette(mid);")
        lay.addWidget(self.info)

        split = QSplitter(Qt.Vertical)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._tracks_tab(), T("Pistes", "Tracks"))
        self.tabs.addTab(self._tempo_tab(), T("Tempo et sections", "Tempo and sections"))
        self.tabs.addTab(self._output_tab(), T("Sortie", "Output"))
        self.tabs.addTab(self._scores_tab(), T("Partitions", "Scores"))
        split.addWidget(self.tabs)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        mono.setPointSize(9 if sys.platform != "darwin" else 11)
        self.log.setFont(mono)
        self.log.setMaximumBlockCount(5000)
        split.addWidget(self.log)
        split.setSizes([560, 160])
        lay.addWidget(split, 1)

        bottom = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setTextVisible(False)
        self.status = QLabel("")
        self.export_btn = QPushButton(T("Exporter", "Export"))
        self.export_btn.setMinimumWidth(140)
        self.export_btn.setDefault(True)
        self.export_btn.clicked.connect(self.do_export)
        kofi = QLabel(f'<a href="{KOFI_URL}">☕ {T("Soutenir le projet", "Support the project")}</a>')
        kofi.setOpenExternalLinks(True)
        kofi.setToolTip(KOFI_URL)
        bottom.addWidget(kofi)
        bottom.addWidget(self.status, 1)
        self.open_last = QPushButton(T("Ouvrir la partition", "Open the score"))
        self.open_last.setVisible(False)
        self.open_last.clicked.connect(lambda: self.last_outputs and open_file(self.last_outputs[0]))
        self.last_outputs = []
        self.play_last = QPushButton("▶ " + T("Jouer la partition", "Play the score"))
        self.play_last.setToolTip(T("Ouvre la partition dans le lecteur synchronisé", "Opens the score in the synced "
                                    "player"))
        self.play_last.setVisible(False)
        self.play_last.clicked.connect(lambda: open_player(next((o for o in self.last_outputs
                                                                 if o.lower().endswith(PLAYABLE)), None)))
        bottom.addWidget(self.open_last)
        bottom.addWidget(self.play_last)
        bottom.addWidget(self.progress)
        bottom.addWidget(self.export_btn)
        lay.addLayout(bottom)
        self.setCentralWidget(central)
        self._set_enabled(False)

    # ------------------------------------------------------------ tabs
    def _tracks_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([T("Piste", "Track"), "Type", T("Rôle", "Role"),
                                   T("Nom dans la partition", "Name in the score"), "Audio .gp", T("Accords", "Chords")])
        h = self.tree.header()
        h.setSectionResizeMode(COL_TRACK, QHeaderView.Stretch)
        for c, wd in ((COL_TYPE, 150), (COL_ROLE, 170), (COL_NAME, 200), (COL_AUDIO, 75), (COL_HARM, 70)):
            h.setSectionResizeMode(c, QHeaderView.Interactive)
            self.tree.setColumnWidth(c, wd)
        self.tree.headerItem().setToolTip(COL_AUDIO, T("Mixée dans la piste audio du .gp (Guitar Pro 8)",
                                                       "Mixed into the audio track of the .gp (Guitar Pro 8)"))
        self.tree.headerItem().setToolTip(COL_HARM, T("Écoutée pour détecter les accords, écrits dans les pistes en rôle "
                                                      "« Guitare (accords) » (cocher une guitare la met dans ce rôle)",
                                                      "Listened to when detecting the chords, written in the tracks with the "
                                                      "Guitar (chords) role (ticking a guitar gives it that role)"))
        self.tree.headerItem().setToolTip(COL_NAME, T("Les pistes qui portent le même nom sont fusionnées en une seule piste",
                                                      "Tracks with the same name are merged into one score track"))
        self.tree.itemChanged.connect(self._item_changed)
        self.tree.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                                  | QAbstractItemView.SelectedClicked)
        v.addWidget(self.tree, 1)
        hint = QLabel(T("Coche les pistes à exporter. Même nom dans la partition = pistes fusionnées "
                        "(ex. un chant réparti sur plusieurs pistes). Un dossier de micros de batterie "
                        "s'exporte en une seule piste de batterie. Pour une tab en accords, choisis le rôle « Guitare (accords) » ; "
                        "la colonne « Accords » choisit les pistes écoutées pour les détecter (par défaut, ces guitares).",
                        "Tick the tracks to export. Same name in the score = merged tracks (e.g. a lead "
                        "vocal split over several tracks). A folder of drum mics exports as one drum track. "
                        "For a chord tab, choose the Guitar (chords) role; the Chords column picks the tracks "
                        "listened to when detecting them (by default, those guitars)."))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: palette(mid);")
        v.addWidget(hint)
        return w

    def _tempo_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        g = QGroupBox("Tempo")
        gl = QGridLayout(g)
        self.t_group = QButtonGroup(self)
        self.t_project = QRadioButton(T("Tempo du projet", "Project tempo"))
        self.t_manual = QRadioButton(T("Tempo manuel", "Manual tempo"))
        self.t_auto = QRadioButton(T("Détecter à l'export (batterie)", "Detect when exporting (drums)"))
        for k, b in enumerate((self.t_project, self.t_manual, self.t_auto)):
            self.t_group.addButton(b, k)
        self.t_project.setChecked(True)
        self.t_spin = QDoubleSpinBox()
        self.t_spin.setRange(20, 400)
        self.t_spin.setDecimals(2)
        self.t_spin.setSuffix(" BPM")
        self.t_spin.setValue(120)
        self.t_spin.valueChanged.connect(lambda _: self.t_manual.setChecked(True))
        self.t_detect = QPushButton(T("Détecter maintenant", "Detect now"))
        self.t_detect.clicked.connect(self.detect_tempo)
        self.t_note = QLabel(T("Enregistrement fait au clic mais projet resté à 120 BPM : détecte ou saisis le vrai tempo.",
                               "Recorded to a click but the project stayed at 120 BPM? Detect or type the real tempo."))
        self.t_note.setWordWrap(True)
        self.t_note.setStyleSheet("color: palette(mid);")
        gl.addWidget(self.t_project, 0, 0)
        gl.addWidget(self.t_manual, 1, 0)
        gl.addWidget(self.t_spin, 1, 1)
        gl.addWidget(self.t_detect, 1, 2)
        gl.addWidget(self.t_auto, 2, 0)
        gl.addWidget(self.t_note, 3, 0, 1, 4)
        gl.setColumnStretch(3, 1)
        v.addWidget(g)

        g2 = QGroupBox("Sections")
        g2l = QVBoxLayout(g2)
        row = QHBoxLayout()
        self.s_markers = QRadioButton(T("Marqueurs du projet", "Project markers"))
        self.s_custom = QRadioButton(T("Sections ci-dessous", "Sections below"))
        self.s_markers.setChecked(True)
        row.addWidget(self.s_markers)
        row.addWidget(self.s_custom)
        row.addStretch(1)
        g2l.addLayout(row)
        self.s_table = QTableWidget(0, 2)
        self.s_table.setHorizontalHeaderLabels([T("Mesure", "Bar"), T("Nom", "Name")])
        self.s_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.s_table.verticalHeader().setVisible(False)
        self.s_table.itemChanged.connect(lambda _: self.s_custom.setChecked(True))
        g2l.addWidget(self.s_table, 1)
        row = QHBoxLayout()
        for text, fn in ((T("Ajouter", "Add"), self.add_section), (T("Supprimer", "Remove"), self.del_section),
                         (T("Copier les marqueurs", "Copy markers"), self.copy_markers),
                         (T("Proposer automatiquement", "Suggest sections"), self.propose_sections)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        g2l.addLayout(row)
        note = QLabel(T("« Proposer » analyse les pistes cochées (niveaux, harmonie) et marque les changements "
                        "de partie, à renommer (A, B, C… = parties qui se ressemblent). Le tempo doit être juste.",
                        "Suggest analyses the ticked tracks (levels, harmony) and marks where the song changes, "
                        "for you to rename (A, B, C… = parts that sound alike). The tempo must be right."))
        note.setWordWrap(True)
        note.setStyleSheet("color: palette(mid);")
        g2l.addWidget(note)
        v.addWidget(g2, 1)
        return w

    def _output_tab(self):
        w = QWidget()
        f = QFormLayout(w)
        row = QHBoxLayout()
        self.o_dir = QLineEdit()
        b = QPushButton("…")
        b.setFixedWidth(32)
        b.clicked.connect(self.pick_out_dir)
        row.addWidget(self.o_dir, 1)
        row.addWidget(b)
        f.addRow(T("Dossier :", "Folder:"), row)
        self.o_name = QLineEdit()
        f.addRow(T("Nom du fichier :", "File name:"), self.o_name)
        fmt = QVBoxLayout()
        self.o_formats = {}
        for ext, label in formats():
            c = QCheckBox(label)
            c.setChecked(ext == ".gp")
            self.o_formats[ext] = c
            fmt.addWidget(c)
        f.addRow(T("Formats :", "Formats:"), fmt)
        self.o_clean_bass = QCheckBox(T("Nettoyer les basses transcrites (octaves, sauts, notes parasites)",
                                        "Clean transcribed bass lines (octaves, leaps, stray notes)"))
        self.o_clean_bass.setChecked(True)
        f.addRow(T("Basse :", "Bass:"), self.o_clean_bass)
        self.o_rhythm = QCheckBox(T("Rythme cohérent : caler les pistes transcrites sur la batterie et sur leurs mesures répétées",
                                    "Consistent rhythm: align transcribed tracks on the drums and on their repeated bars"))
        self.o_rhythm.setToolTip(T("Déplace d'une double-croche au plus les attaques ambiguës des pistes audio, uniformise "
                                   "les grattages des accords sur les mesures semblables et comble les petits silences. "
                                   "Le MIDI n'est jamais modifié.",
                                   "Moves ambiguous onsets of audio tracks by one 16th at most, makes the chord strumming "
                                   "the same across similar bars and fills short gaps. MIDI is never changed."))
        self.o_rhythm.setChecked(True)
        f.addRow(T("Rythme :", "Rhythm:"), self.o_rhythm)
        self.o_drum_map = QComboBox()
        self.fill_drum_maps()
        self.o_drum_map.activated.connect(self._drum_map_other)
        edit = QPushButton(T("Modifier…", "Edit…"))
        edit.setToolTip(T("Voir les notes jouées par la batterie MIDI et choisir le son Guitar Pro de chacune",
                          "See the notes played by the MIDI drums and choose the Guitar Pro sound of each"))
        edit.clicked.connect(self.edit_drum_map)
        row = QHBoxLayout()
        row.addWidget(self.o_drum_map, 1)
        row.addWidget(edit)
        f.addRow(T("Table batterie MIDI :", "MIDI drum map:"), row)
        self.lyrics = ""
        self.o_lyrics = QPushButton(T("Paroles…", "Lyrics…"))
        self.o_lyrics.setToolTip(T("Paroles du one-pager", "Lyrics of the one-pager"))
        self.o_lyrics.clicked.connect(self.edit_lyrics)
        self.o_lyrics_info = QLabel("")
        self.o_lyrics_info.setStyleSheet("color: palette(mid);")
        row = QHBoxLayout()
        row.addWidget(self.o_lyrics)
        row.addWidget(self.o_lyrics_info, 1)
        f.addRow(T("One-pager :", "One-pager:"), row)
        self.o_backing_name = QLineEdit()
        self.o_backing_name.setPlaceholderText(T("par défaut : noms des pistes cochées « Audio .gp »",
                                                 "default: names of the tracks ticked Audio .gp"))
        f.addRow(T("Piste audio .gp :", "Audio track (.gp):"), self.o_backing_name)
        self.o_force = QCheckBox(T("Écraser les fichiers existants", "Overwrite existing files"))
        f.addRow("", self.o_force)
        return w

    def _scores_tab(self):
        w = QWidget()
        self.scores_page = w
        v = QVBoxLayout(w)
        row = QHBoxLayout()
        self.sc_this = QCheckBox(T("Seulement ce projet", "This project only"))
        self.sc_this.toggled.connect(self.refresh_scores)
        row.addWidget(self.sc_this)
        row.addStretch(1)
        v.addLayout(row)
        self.sc_table = QTableWidget(0, 4)
        self.sc_table.setHorizontalHeaderLabels([T("Partition", "Score"), "Format", T("Projet", "Project"), "Date"])
        self.sc_table.verticalHeader().setVisible(False)
        self.sc_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.sc_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        h = self.sc_table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        h.setSectionResizeMode(2, QHeaderView.Stretch)
        for c in (1, 3):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.sc_table.cellDoubleClicked.connect(lambda r, c: self.open_score())
        v.addWidget(self.sc_table, 1)
        row = QHBoxLayout()
        for text, fn in (("▶ " + T("Jouer", "Play"), self.play_score),
                         (T("Ouvrir", "Open"), self.open_score),
                         (T("Afficher dans le dossier", "Show in folder"), self.show_score),
                         (T("Ouvrir son projet", "Open its project"), self.open_score_project),
                         (T("Retirer de la liste", "Remove from list"), self.remove_score)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        note = QLabel(T("Les partitions écrites par Riffdesk, les plus récentes en haut (double-clic : ouvrir avec "
                        "Guitar Pro ou le logiciel associé au format). Les fichiers supprimés ou déplacés disparaissent de la liste.",
                        "Scores written by Riffdesk, newest first (double-click: open in Guitar Pro or the app associated "
                        "with the format). Deleted or moved files drop out of the list."))
        note.setWordWrap(True)
        note.setStyleSheet("color: palette(mid);")
        v.addWidget(note)
        self.refresh_scores()
        return w

    def refresh_scores(self):
        rows = [e for e in read_exports() if os.path.exists(e["path"])]
        if self.sc_this.isChecked() and self.P:
            here = os.path.normcase(os.path.abspath(self.path_edit.text()))
            rows = [e for e in rows if os.path.normcase(e.get("project", "")) == here]
        self.sc_table.setRowCount(len(rows))
        for r, e in enumerate(rows):
            proj = e.get("project", "")
            cells = (os.path.basename(e["path"]), os.path.splitext(e["path"])[1].lstrip(".").lower(),
                     os.path.basename(proj.rstrip("/\\")), e.get("time", ""))
            for c, txt in enumerate(cells):
                it = QTableWidgetItem(txt)
                it.setToolTip(e["path"] if c == 0 else proj if c == 2 else txt)
                if c == 0:
                    it.setData(Qt.UserRole, e)
                self.sc_table.setItem(r, c, it)

    def _score(self):
        r = self.sc_table.currentRow()
        it = self.sc_table.item(r, 0) if r >= 0 else None
        return it.data(Qt.UserRole) if it else None

    def open_score(self):
        e = self._score()
        if e:
            open_file(e["path"])

    def play_score(self):
        e = self._score()
        if not e:
            return
        if not e["path"].lower().endswith(PLAYABLE):
            QMessageBox.information(self, APP_NAME, T("Le lecteur lit les fichiers Guitar Pro.",
                                                      "The player reads Guitar Pro files."))
            return
        open_player(e["path"])

    def show_score(self):
        e = self._score()
        if e:
            show_in_folder(e["path"])

    def open_score_project(self):
        e = self._score()
        if not e:
            return
        if not os.path.exists(e.get("project", "")):
            QMessageBox.information(self, APP_NAME, T("Le projet de cette partition n'existe plus.",
                                                         "The project of this score no longer exists."))
            return
        self.load(e["project"])
        self.tabs.setCurrentIndex(0)

    def remove_score(self):
        e = self._score()
        if e:
            write_exports([x for x in read_exports() if x["path"] != e["path"]])
            self.refresh_scores()

    def recent(self):
        v = self.qs.value("recent", [])
        return [v] if isinstance(v, str) else list(v or [])

    def add_recent(self, path):
        rec = [path] + [p for p in self.recent() if os.path.normcase(p) != os.path.normcase(path)]
        self.qs.setValue("recent", rec[:MAX_RECENT])

    def _fill_recent_menu(self):
        m = self.recent_menu
        m.clear()
        rec = [p for p in self.recent() if os.path.exists(p)]
        for p in rec:
            q = p.rstrip("/\\")
            a = m.addAction(os.path.basename(q) + "    (" + os.path.dirname(q) + ")")
            a.setToolTip(p)
            a.triggered.connect(lambda checked=False, p=p: self.load(p))
        if not rec:
            a = m.addAction(T("(aucun projet récent)", "(no recent project)"))
            a.setEnabled(False)
        else:
            m.addSeparator()
            m.addAction(T("Vider la liste", "Clear the list"), lambda: self.qs.setValue("recent", []))

    # ------------------------------------------------------------ project loading
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = e.mimeData().urls()
        if urls:
            self.load(urls[0].toLocalFile())

    def pick_file(self):
        p, _ = QFileDialog.getOpenFileName(self, T("Projet", "Project"), self.qs.value("last_dir", ""),
                                           T("Projets ou morceaux (*.rpp *.dawproject *.mp3 *.flac *.wav *.ogg *.aif *.aiff);;"
                                               "Tous les fichiers (*)",
                                               "Projects or songs (*.rpp *.dawproject *.mp3 *.flac *.wav *.ogg *.aif *.aiff);;"
                                               "All files (*)"))
        if p:
            self.load(p)

    def pick_dir(self):
        p = QFileDialog.getExistingDirectory(self, T("Dossier de stems", "Stems folder"), self.qs.value("last_dir", ""))
        if p:
            self.load(p)

    def pick_out_dir(self):
        p = QFileDialog.getExistingDirectory(self, T("Dossier de sortie", "Output folder"), self.o_dir.text())
        if p:
            self.o_dir.setText(p)

    def fill_drum_maps(self, select=None):
        """Drum map choices: automatic, the user's and built-in maps, another file."""
        c = self.o_drum_map
        cur = select or c.currentData() or "auto"
        c.clear()
        c.addItem(T("Automatique (selon le plugin de batterie)", "Automatic (from the drum plugin)"), "auto")
        for name, p, _ in drummap.available():
            c.addItem(name, p)
        if cur != "auto" and c.findData(cur) < 0 and os.path.exists(cur):
            c.addItem(os.path.basename(cur), cur)
        c.addItem(T("Autre fichier…", "Other file…"), None)
        c.setCurrentIndex(max(c.findData(cur), 0))

    def _drum_map_other(self, k):
        if self.o_drum_map.itemData(k) is None:
            p, _ = QFileDialog.getOpenFileName(self, T("Table batterie", "Drum map"), drummap.user_dir(), "JSON (*.json)")
            if p:
                self.o_drum_map.insertItem(k, os.path.basename(p), p)
                self.o_drum_map.setCurrentIndex(k)
            else:
                self.o_drum_map.setCurrentIndex(0)

    def drum_tracks(self):
        """MIDI drum tracks shown in the drum map editor: the checked ones, else all of the project."""
        trs = self.P.tracks

        def is_drums(t, role):
            return track_type(trs, t) == "midi" and (role or auto_kind(trs, t)) == "drums"
        sel = [trs[i] for i, role, _ in self.selection() if is_drums(trs[i], role)]
        return sel or [t for t in trs if is_drums(t, self.role_of(t["index"]))]

    def edit_drum_map(self):
        if not self.P:
            QMessageBox.information(self, APP_NAME, T("Ouvre d'abord un projet.", "Open a project first."))
            return
        trs = self.drum_tracks()
        if not trs:
            QMessageBox.information(self, APP_NAME, T("Ce projet n'a pas de piste de batterie MIDI.",
                                                         "This project has no MIDI drum track."))
            return
        project_fx = " | ".join(t["fx"] for t in self.P.tracks)
        base = drummap.resolve(self.o_drum_map.currentData(), trs[0]["fx"], project_fx)
        d = DrumMapEditor(self, trs, base)
        if d.exec() == QDialog.Accepted and d.saved:
            self.fill_drum_maps(d.saved)

    def set_lyrics(self, text):
        self.lyrics = text or ""
        n = len([l for l in self.lyrics.splitlines() if l.strip()])
        self.o_lyrics_info.setText(T(f"{n} lignes", f"{n} lines") if n else T("aucune parole (facultatif)",
                                                                               "no lyrics (optional)"))

    def edit_lyrics(self):
        d = QDialog(self)
        d.setWindowTitle(T("Paroles", "Lyrics"))
        d.resize(520, 600)
        v = QVBoxLayout(d)
        names = sorted(set(self.sections_table().values())) if self.s_custom.isChecked() else \
            sorted({n for _, n in (self.P.info.get("markers") or [])}) if self.P else []
        hint = T("Colle les paroles. Une ligne [Nom de section] au début de chaque partie la place à côté de la "
                 "grille de cette section", "Paste the lyrics. A line [Section name] at the start of each part puts "
                 "it next to that section's chord grid")
        if names:
            hint += T(" (sections : ", " (sections: ") + ", ".join(names[:12]) + ")"
        hint += T(". Sans repère, les paroles vont dans une colonne à droite.",
                  ". Without tags, the lyrics go in a column on the right.")
        lab = QLabel(hint)
        lab.setWordWrap(True)
        v.addWidget(lab)
        ed = QPlainTextEdit(self.lyrics)
        ed.setPlaceholderText("[Couplet 1]\n…\n\n[Refrain]\n…")
        v.addWidget(ed, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Cancel).setText(T("Annuler", "Cancel"))
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        v.addWidget(bb)
        if d.exec() == QDialog.Accepted:
            self.set_lyrics(ed.toPlainText())
            self.save_settings()

    def load(self, path):
        if self.job:
            return
        if project.is_song(path) and not separate.cached(path):
            if not separate.model_path():
                QMessageBox.warning(self, APP_NAME, T("Le modèle de séparation est absent : réinstalle l'application.",
                                                      "The separation model is missing: reinstall the application."))
                return
            self.save_settings()
            self.note(T("Séparation des instruments (une fois par morceau, quelques minutes)…",
                        "Separating the instruments (once per song, a few minutes)…"))
            def progress(done, total):
                if done * 10 // total != (done - 1) * 10 // total:
                    print(f"  {done * 100 // total} %", flush=True)
            self.start(lambda: separate.stems(path, progress=progress),
                       lambda _r: self.load(path), T("Séparation des instruments…", "Separating the instruments…"))
            return
        self.save_settings()
        try:
            P = project.load(path)
        except (SystemExit, Exception) as e:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, T(f"Impossible de lire {path} :\n{e}", f"Cannot read {path}:\n{e}"))
            return
        self.P = P
        self.qs.setValue("last_dir", os.path.dirname(os.path.abspath(path)))
        self.add_recent(os.path.abspath(path))
        self.open_last.setVisible(False)
        self.play_last.setVisible(False)
        self.path_edit.setText(os.path.abspath(path))
        song = project.is_song(path)
        kind = T("dossier de stems", "stems folder") if os.path.isdir(path) else (
            T("morceau audio (séparé)", "audio song (separated)") if song else
            "DAWproject" if path.lower().endswith(".dawproject") else "REAPER")
        info = P.info
        self.info.setText(f"{kind} · {len(P.tracks)} {T('pistes', 'tracks')} · {info['tempo']:g} BPM · "
                          f"{info['ts_num']}/{info['ts_den']} · {len(info['markers'])} {T('marqueurs', 'markers')}")
        self.t_project.setText(T("Tempo du projet", "Project tempo") + f" ({info['tempo']:g} BPM)")
        self._fill_tree()
        self.s_table.blockSignals(True)
        self.s_table.setRowCount(0)
        self.s_table.blockSignals(False)
        self.s_markers.setChecked(True)
        self.t_project.setChecked(True)
        self.t_spin.blockSignals(True)
        self.t_spin.setValue(info["tempo"])
        self.t_spin.blockSignals(False)
        self.o_dir.setText(P.dir)
        self.o_name.setText(P.name)
        self.set_lyrics("")  # a project without saved settings must not keep the previous one's lyrics
        if song:
            self.song_defaults()
        self.load_settings()
        self._set_enabled(True)
        self.note(T("projet chargé : ", "project loaded: ") + os.path.abspath(path))
        self.suspect = tempo_suspect(P)
        if song:
            self.t_note.setText(T("Morceau audio : le tempo et les barres de mesure sont détectés sur la batterie à "
                                  "l'export (4/4, tempo stable), sauf tempo saisi.",
                                  "Audio song: the tempo and bar lines are detected from the drums at export (4/4, "
                                  "steady tempo), unless you type a tempo."))
            self.t_note.setStyleSheet("color: palette(mid);")
        elif self.suspect:
            msg = T("Attention : projet audio au tempo par défaut (120 BPM). Si le morceau a été enregistré à un autre "
                    "tempo, rien ne tombera en mesure : onglet Tempo, « Détecter maintenant » ou saisis le vrai tempo.",
                    "Warning: audio project at the default tempo (120 BPM). If the song was recorded at another tempo, "
                    "nothing will line up with the bars: Tempo tab, Detect now or type the real tempo.")
            self.note(msg)
            self.t_note.setText(msg)
            import theme
            self.t_note.setStyleSheet(f"color: {theme.color('err')};")
        else:
            self.t_note.setText(T("Enregistrement fait au clic mais projet resté à 120 BPM : détecte ou saisis le vrai tempo.",
                                  "Recorded to a click but the project stayed at 120 BPM? Detect or type the real tempo."))
            self.t_note.setStyleSheet("color: palette(mid);")

    def song_defaults(self):
        """A separated song: drums, bass (cleaned) and the guitar as a chord tab, chords listened to on the
        guitar, piano and other stems, the original mix as the .gp audio track."""
        for i, t in enumerate(self.P.tracks):
            it, stem = self.items[t["index"]], t.get("stem")
            if stem in ("drums", "bass", "guitar"):
                it.setCheckState(COL_TRACK, Qt.Checked)
            if stem == "guitar":
                combo = self.tree.itemWidget(it, COL_ROLE)
                combo.setCurrentIndex(max(0, combo.findData("chords")))
            if stem in ("guitar", "piano", "other") and it.data(COL_HARM, Qt.CheckStateRole) is not None:
                it.setCheckState(COL_HARM, Qt.Checked)
            if stem == "mix":
                it.setCheckState(COL_AUDIO, Qt.Checked)

    def _fill_tree(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        trs = self.P.tracks
        self.items = {}
        stack = []
        for t in trs:
            while stack and stack[-1][0] >= t["depth"]:
                stack.pop()
            parent = stack[-1][1] if stack else self.tree
            it = QTreeWidgetItem(parent)
            it.setData(COL_TRACK, Qt.UserRole, t["index"])
            it.setText(COL_TRACK, t["name"])
            typ = track_type(trs, t)
            it.setText(COL_TYPE, type_label(typ))
            flags = it.flags() | Qt.ItemIsUserCheckable
            it.setCheckState(COL_TRACK, Qt.Unchecked)
            leaf_like = not t["is_folder"] or typ == "drum_folder"
            if leaf_like and typ != "empty":
                flags |= Qt.ItemIsEditable
                it.setText(COL_NAME, t["name"])
                it.setCheckState(COL_AUDIO, Qt.Unchecked)
                if typ in ("audio", "stem", "mix"):
                    it.setCheckState(COL_HARM, Qt.Unchecked)
            it.setFlags(flags)
            self.items[t["index"]] = it
            if leaf_like and typ != "empty":
                combo = QComboBox()
                auto = auto_kind(trs, t)
                for k, label in role_labels():
                    if typ in ("drum_folder", "drum_stem") and k not in (None, "drums"):
                        continue
                    if typ in ("audio", "stem", "mix") and k == "drums":  # only drum mics / a drum stem
                        continue
                    combo.addItem(f"Auto ({kind_label(auto)})" if k is None else label, k)
                combo.setProperty("track", t["index"])
                self.tree.setItemWidget(it, COL_ROLE, combo)
            if t["is_folder"]:
                stack.append((t["depth"], it))
                it.setExpanded(typ != "drum_folder")
        self.tree.blockSignals(False)

    def _item_changed(self, it, col):
        """Folder check -> children; columns other than the name are not editable."""
        if col == COL_TRACK and it.childCount():
            self.tree.blockSignals(True)
            if self._is_drum_folder(it):
                self._apply_drum_rule(it)
            else:
                for k in range(it.childCount()):
                    self._check_recursive(it.child(k), it.checkState(COL_TRACK))
            self.tree.blockSignals(False)
        elif col == COL_HARM and it.checkState(COL_HARM) == Qt.Checked:
            # "Chords" ticked on a guitar left on its automatic role: the user wants a chord tab, which only
            # the Guitar (chords) role writes (otherwise the chords are detected but the guitar is
            # transcribed note by note)
            idx = it.data(COL_TRACK, Qt.UserRole)
            t = self.P.tracks[idx]
            combo = self.tree.itemWidget(it, COL_ROLE)
            if combo and combo.currentData() is None and auto_kind(self.P.tracks, t).startswith("gtr"):
                combo.setCurrentIndex(combo.findData("chords"))
                self.note(T(f"« {t['name']} » passe en rôle Guitare (accords) : sa tab sera écrite en accords.",
                            f"\"{t['name']}\" set to the Guitar (chords) role: its tab will be written as chords."))

    def _is_drum_folder(self, it):
        return track_type(self.P.tracks, self.P.tracks[it.data(COL_TRACK, Qt.UserRole)]) == "drum_folder"

    def _apply_drum_rule(self, it):
        """The drum folder itself is the drum track: its mics are not exported one by one."""
        on = it.checkState(COL_TRACK) == Qt.Checked
        for k in range(it.childCount()):
            c = it.child(k)
            c.setCheckState(COL_TRACK, Qt.Unchecked)
            c.setDisabled(on)

    def _check_recursive(self, it, state):
        if it.flags() & Qt.ItemIsUserCheckable and not it.isDisabled():
            it.setCheckState(COL_TRACK, state)
        if it.childCount() and self._is_drum_folder(it):
            self._apply_drum_rule(it)
            return
        for k in range(it.childCount()):
            self._check_recursive(it.child(k), state)

    @staticmethod
    def exportable(it):
        """A track row that can be exported (it has the score-name / audio columns)."""
        return it.data(COL_AUDIO, Qt.CheckStateRole) is not None

    def role_of(self, idx):
        combo = self.tree.itemWidget(self.items[idx], COL_ROLE)
        return combo.currentData() if combo else None

    # ------------------------------------------------------------ settings
    def _settings_path(self):
        if not self.P:
            return None
        return os.path.join(self.P.dir, "gp_export_cache", f"gui_{self.P.name}.json")

    def collect_settings(self):
        keys = track_keys(self.P.tracks)
        tracks = {}
        for t in self.P.tracks:
            it = self.items[t["index"]]
            d = {"checked": it.checkState(COL_TRACK) == Qt.Checked}
            if self.exportable(it):
                d["name"] = it.text(COL_NAME).strip() or t["name"]
                d["audio"] = it.checkState(COL_AUDIO) == Qt.Checked
                d["harmony"] = it.data(COL_HARM, Qt.CheckStateRole) is not None and it.checkState(COL_HARM) == Qt.Checked
                d["role"] = self.role_of(t["index"])
            tracks[keys[t["index"]]] = d
        return {
            "tracks": tracks,
            "tempo_mode": self.t_group.checkedId(), "tempo": self.t_spin.value(),
            "sections_custom": self.s_custom.isChecked(), "sections": self.sections_table(),
            "out_dir": self.o_dir.text(), "out_name": self.o_name.text(),
            "formats": [e for e, c in self.o_formats.items() if c.isChecked()],
            "clean_bass": self.o_clean_bass.isChecked(), "rhythm": self.o_rhythm.isChecked(),
            "drum_map": self.o_drum_map.currentData(), "backing_name": self.o_backing_name.text(),
            "lyrics": self.lyrics,
        }

    def save_settings(self):
        p = self._settings_path() if self.P else None
        if not p:
            return
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump(self.collect_settings(), f, ensure_ascii=False, indent=1)
        except OSError:
            pass

    def load_settings(self):
        p = self._settings_path()
        if not p or not os.path.exists(p):
            return
        try:
            s = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            return
        keys = track_keys(self.P.tracks)
        self.tree.blockSignals(True)
        for t in self.P.tracks:
            d = s.get("tracks", {}).get(keys[t["index"]])
            if not d:
                continue
            it = self.items[t["index"]]
            if self.exportable(it) and "name" in d:
                it.setText(COL_NAME, d["name"] or t["name"])
                it.setCheckState(COL_AUDIO, Qt.Checked if d.get("audio") else Qt.Unchecked)
                if it.data(COL_HARM, Qt.CheckStateRole) is not None:
                    it.setCheckState(COL_HARM, Qt.Checked if d.get("harmony") else Qt.Unchecked)
                combo = self.tree.itemWidget(it, COL_ROLE)
                if combo:
                    k = combo.findData(d.get("role"))
                    combo.setCurrentIndex(max(k, 0))
            it.setCheckState(COL_TRACK, Qt.Checked if d.get("checked") else Qt.Unchecked)
        self.tree.blockSignals(False)
        for t in self.P.tracks:  # re-apply folder rules (drum folder disables its mics)
            it = self.items[t["index"]]
            if it.childCount() and self._is_drum_folder(it):
                self._apply_drum_rule(it)
        self.t_spin.blockSignals(True)
        self.t_spin.setValue(s.get("tempo", self.t_spin.value()))
        self.t_spin.blockSignals(False)
        b = self.t_group.button(s.get("tempo_mode", 0))
        if b:
            b.setChecked(True)
        self.set_sections(s.get("sections", {}))
        (self.s_custom if s.get("sections_custom") else self.s_markers).setChecked(True)
        if s.get("out_dir"):
            self.o_dir.setText(s["out_dir"])
        if s.get("out_name"):
            self.o_name.setText(s["out_name"])
        for e, c in self.o_formats.items():
            c.setChecked(e in s.get("formats", [".gp"]))
        self.o_clean_bass.setChecked(s.get("clean_bass", True))
        self.o_rhythm.setChecked(s.get("rhythm", True))
        self.fill_drum_maps(s.get("drum_map") or "auto")
        self.o_backing_name.setText(s.get("backing_name", ""))
        self.set_lyrics(s.get("lyrics", ""))

    def closeEvent(self, e):
        if self.job and self.job.isRunning() and not getattr(self, "replaced", False):
            r = QMessageBox.question(
                self, APP_NAME,
                T("Un traitement est en cours (export, transcription ou analyse).\n\nQuitter quand même ? "
                  "Les fichiers en cours d'écriture seront incomplets.",
                  "A job is running (export, transcription or analysis).\n\nQuit anyway? "
                  "Files being written will be incomplete."),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                e.ignore()
                return
            self.save_settings()
            log_write("\nquit during a running job\n")
            os._exit(1)  # the worker thread cannot be stopped cleanly; destroying it would abort Qt
        self.save_settings()
        super().closeEvent(e)

    # ------------------------------------------------------------ sections
    def sections_table(self):
        out = {}
        for r in range(self.s_table.rowCount()):
            b, n = self.s_table.item(r, 0), self.s_table.item(r, 1)
            if b and n and b.text().strip().isdigit() and n.text().strip():
                out[int(b.text())] = n.text().strip()
        return out

    def set_sections(self, secs):
        self.s_table.blockSignals(True)
        self.s_table.setRowCount(0)
        for b, n in sorted(((int(b), n) for b, n in secs.items())):
            r = self.s_table.rowCount()
            self.s_table.insertRow(r)
            self.s_table.setItem(r, 0, QTableWidgetItem(str(b)))
            self.s_table.setItem(r, 1, QTableWidgetItem(n))
        self.s_table.blockSignals(False)

    def add_section(self):
        r = self.s_table.rowCount()
        self.s_table.insertRow(r)
        self.s_table.setItem(r, 0, QTableWidgetItem(""))
        self.s_table.setItem(r, 1, QTableWidgetItem(""))
        self.s_table.editItem(self.s_table.item(r, 0))
        self.s_custom.setChecked(True)

    def del_section(self):
        for r in sorted({i.row() for i in self.s_table.selectedIndexes()}, reverse=True):
            self.s_table.removeRow(r)
        self.s_custom.setChecked(True)

    def bar_of(self, t_s):
        import build_gp
        info = dict(self.P.info)
        bpm = self.current_bpm()
        if self.t_group.checkedId() != 0:
            info["tempo"], info["tempo_points"] = bpm, []
        ms = build_gp.build_measures(info, t_s * bpm / 60.0 + 0.01)
        return len(ms)

    def copy_markers(self):
        if not self.P:
            return
        if self.t_group.checkedId() == 2:
            QMessageBox.information(self, APP_NAME, T("Détecte d'abord le tempo (bouton « Détecter maintenant ») : "
                                                         "les mesures en dépendent.",
                                                         "Detect the tempo first (Detect now button): "
                                                         "the bars depend on it."))
            return
        self.set_sections({self.bar_of(t): n for t, n in self.P.info["markers"]})
        self.s_custom.setChecked(True)

    def current_bpm(self):
        return self.t_spin.value() if self.t_group.checkedId() == 1 else self.P.info["tempo"]

    def propose_sections(self):
        idxs = [i for i, _, _ in self.selection()] or [t["index"] for t in self.P.tracks if not t["is_folder"]]
        if self.t_group.checkedId() == 2:
            QMessageBox.information(self, APP_NAME, T("Détecte d'abord le tempo (bouton « Détecter maintenant »).",
                                                         "Detect the tempo first (Detect now button)."))
            return
        bpm, path = self.current_bpm(), self.path_edit.text()
        override = bpm if self.t_group.checkedId() == 1 else None  # as exporter.export(tempo=...)

        def run():
            import sections
            print(T(f"analyse des sections ({len(idxs)} pistes, {bpm:g} BPM)...",
                    f"analysing sections ({len(idxs)} tracks, {bpm:g} BPM)..."))
            return sections.propose(path, idxs, override)
        self.start(run, self._sections_done, T("Analyse des sections…", "Analysing sections…"))

    def _sections_done(self, secs):
        self.set_sections(secs)
        self.s_custom.setChecked(True)
        self.note(T("sections proposées : ", "suggested sections: ") + str(secs))

    # ------------------------------------------------------------ tempo
    def detect_tempo(self):
        path = self.path_edit.text()

        def run():
            import tempo
            d = tempo.detect(path)
            tempo.report(d)
            return d
        self.start(run, self._tempo_done, T("Détection du tempo…", "Detecting the tempo…"))

    def _tempo_done(self, d):
        b = d["bpm"]
        b = float(round(b)) if abs(b - round(b)) < 0.15 else round(b, 2)
        self.t_spin.setValue(b)
        self.t_manual.setChecked(True)
        self.note(T(f"tempo détecté : {b:g} BPM (écart à la grille {d['residual_ms']:.0f} ms)",
                    f"detected tempo: {b:g} BPM (grid residual {d['residual_ms']:.0f} ms)"))

    # ------------------------------------------------------------ export
    def selection(self):
        """-> [(index, role, score name)] of the checked tracks, in project order."""
        out = []
        for t in self.P.tracks:
            it = self.items[t["index"]]
            if it.checkState(COL_TRACK) != Qt.Checked or it.isDisabled() or not self.exportable(it):
                continue
            out.append((t["index"], self.role_of(t["index"]), it.text(COL_NAME).strip() or t["name"]))
        return out

    def build_args(self):
        """GUI state -> exporter.export keyword arguments (raises ValueError with a message)."""
        sel = self.selection()
        if not sel:
            raise ValueError(T("Coche au moins une piste à exporter (onglet Pistes).",
                               "Tick at least one track to export (Tracks tab)."))
        groups, chords, roles = {}, {}, {}
        for i, role, name in sel:
            if role:
                roles[i] = role
            (chords if role == "chords" else groups).setdefault(name, []).append(i)
        harmony_idxs = [t["index"] for t in self.P.tracks
                        if self.items[t["index"]].data(COL_HARM, Qt.CheckStateRole) is not None
                        and self.items[t["index"]].checkState(COL_HARM) == Qt.Checked]
        if harmony_idxs and not chords:
            raise ValueError(T("Des pistes sont cochées dans la colonne « Accords », mais aucune piste exportée n'a le "
                               "rôle Guitare (accords) : les accords seraient détectés sans être écrits. Choisis ce "
                               "rôle (colonne Rôle) pour la guitare à écrire en accords, ou décoche « Accords ».",
                               "Some tracks are ticked in the Chords column, but no exported track has the Guitar "
                               "(chords) role: the chords would be detected but not written. Choose that role (Role "
                               "column) for the guitar to write as chords, or untick Chords."))
        backing = []
        for t in self.P.tracks:
            it = self.items[t["index"]]
            if self.exportable(it) and it.checkState(COL_AUDIO) == Qt.Checked:
                if t["is_folder"]:
                    import build_gp
                    backing += [c["index"] for c in build_gp.expand_selection(self.P.tracks, [t["index"]])]
                else:
                    backing.append(t["index"])
        backing = list(dict.fromkeys(backing))  # a folder and one of its tracks both ticked: mix it once
        exts = [e for e, c in self.o_formats.items() if c.isChecked()]
        if not exts:
            raise ValueError(T("Choisis au moins un format de sortie (onglet Sortie).",
                               "Choose at least one output format (Output tab)."))
        name = self.o_name.text().strip()
        if not name or not self.o_dir.text().strip():
            raise ValueError(T("Indique un dossier et un nom de fichier (onglet Sortie).",
                               "Enter a folder and a file name (Output tab)."))
        outs = [os.path.join(self.o_dir.text().strip(), name + e) for e in exts]
        mode = self.t_group.checkedId()
        tempo = None if mode == 0 else (self.t_spin.value() if mode == 1 else "auto")
        sections = self.sections_table() if self.s_custom.isChecked() else None
        if self.s_custom.isChecked() and not sections:
            raise ValueError(T("Le tableau des sections est vide : ajoute des sections ou choisis les marqueurs du projet.",
                               "The sections table is empty: add sections or use the project markers."))
        return dict(proj_path=self.path_edit.text(), outs=outs, groups=list(groups.items()),
                    chord_specs=list(chords.items()), harmony_idxs=harmony_idxs or None, tempo=tempo,
                    sections=sections, clean_bass=self.o_clean_bass.isChecked(), rhythm=self.o_rhythm.isChecked(),
                    drum_map=self.o_drum_map.currentData(), roles=roles, backing=backing or None,
                    backing_name=self.o_backing_name.text().strip() or None,
                    force=self.o_force.isChecked(), lyrics=self.lyrics or None, lang=LANG)

    def do_export(self):
        try:
            args = self.build_args()
        except ValueError as e:
            QMessageBox.information(self, APP_NAME, str(e))
            return
        existing = [o for o in args["outs"] if os.path.exists(o)]
        if existing and not args["force"]:
            if QMessageBox.question(self, APP_NAME, T("Ces fichiers existent déjà :", "These files already exist:")
                                    + "\n" + "\n".join(existing)
                                    + "\n\n" + T("Les remplacer ?", "Replace them?")) != QMessageBox.Yes:
                return
            args["force"] = True
        if getattr(self, "suspect", False) and self.t_group.checkedId() == 0:
            box = QMessageBox(self)
            box.setWindowTitle(APP_NAME)
            box.setIcon(QMessageBox.Warning)
            box.setText(T("Ce projet audio est au tempo par défaut de REAPER (120 BPM). Si le morceau a été enregistré "
                          "à un autre tempo, les notes ne tomberont pas en mesure.",
                          "This audio project is at REAPER's default tempo (120 BPM). If the song was recorded at "
                          "another tempo, the notes will not line up with the bars."))
            detect = box.addButton(T("Détecter le tempo", "Detect the tempo"), QMessageBox.AcceptRole)
            keep = box.addButton(T("Garder 120 BPM", "Keep 120 BPM"), QMessageBox.DestructiveRole)
            box.addButton(T("Annuler", "Cancel"), QMessageBox.RejectRole)
            box.setDefaultButton(detect)
            box.exec()
            if box.clickedButton() is detect:
                self.t_auto.setChecked(True)
                args["tempo"] = "auto"
            elif box.clickedButton() is not keep:
                return
        self.save_settings()
        self.note("\n=== export ===")
        self.start(lambda: exporter.export(**args), self._export_done, T("Export en cours…", "Exporting…"))

    def _export_done(self, res):
        outs = res["outputs"]
        self.note(T("terminé : ", "done: ") + ", ".join(outs))
        self.status.setText(T("Exporté : ", "Exported: ") + ", ".join(os.path.basename(o) for o in outs))
        add_exports(outs, self.path_edit.text())
        for proj, cb in getattr(self, "export_hooks", []):  # the playlist window waiting for this project's score
            if os.path.normcase(os.path.abspath(self.path_edit.text())) == os.path.normcase(proj):
                cb(outs)
        self.last_outputs = outs
        self.open_last.setVisible(True)
        self.play_last.setVisible(any(o.lower().endswith(PLAYABLE) for o in outs))
        self.refresh_scores()

    # ------------------------------------------------------------ job plumbing
    def _set_enabled(self, on):
        """Project tabs and export follow the project / running job; the Scores tab always works."""
        for k in range(self.tabs.count()):
            if self.tabs.widget(k) is not self.scores_page:
                self.tabs.widget(k).setEnabled(on)
        self.export_btn.setEnabled(on)

    def start(self, fn, on_done, label):
        if self.job:
            return
        self.job = Job(fn)
        self.job.log.connect(self._append_log)
        self.job.done.connect(on_done)
        self.job.failed.connect(self._failed)
        self.job.finished.connect(self._finished)
        self.status.setText(label)
        self.progress.setRange(0, 0)
        self._set_enabled(False)
        self.job.start()

    def switch_language(self):
        """Rebuild the window in the chosen language, keeping the project and its settings."""
        global LANG
        if self.job:
            self.lang.blockSignals(True)
            self.lang.setCurrentIndex(self.lang.findData(LANG))
            self.lang.blockSignals(False)
            return
        LANG = self.lang.currentData()
        self.qs.setValue("lang", LANG)
        self.save_settings()
        w = Main()
        w.setGeometry(self.geometry())
        if self.P:
            w.load(self.path_edit.text())
        w.show()
        set_window("main_window", w)
        self.replaced = True
        self.close()
        home = window("home")
        if home:
            home.build()

    def note(self, s):
        """A line of the window's own in the log (on its own line, after any job output)."""
        if self.log.toPlainText() and not self.log.toPlainText().endswith("\n"):
            s = "\n" + s
        self._append_log(s + "\n")

    def _append_log(self, s):
        log_write(s)
        self.log.moveCursor(self.log.textCursor().MoveOperation.End)
        self.log.insertPlainText(s)
        self.log.ensureCursorVisible()

    def _failed(self, msg):
        self.note(T("ERREUR : ", "ERROR: ") + msg)
        self.status.setText(T("Échec", "Failed"))
        QMessageBox.warning(self, APP_NAME, msg.splitlines()[0] if msg else T("Échec", "Failed"))

    def _finished(self):
        self.job = None
        self.progress.setRange(0, 1)
        self._set_enabled(self.P is not None)
        if self.status.text().endswith("…"):
            self.status.setText("")


# ---------------------------------------------------------------- about, updates, log file
class DrumMapEditor(QDialog):
    """Notes played by the MIDI drum tracks -> Guitar Pro sound, saved as a map in drummap.user_dir()."""

    def __init__(self, parent, trs, base):
        super().__init__(parent)
        import build_gp
        self.setWindowTitle(T("Table batterie MIDI", "MIDI drum map"))
        self.resize(580, 640)
        self.saved = None
        self.base = base
        j = drummap.read(base)
        self.mapping = drummap.load(base)
        counts = {}
        for t in trs:
            for n in build_gp.midi_notes(t["items"], 120.0):
                counts[n["pitch"]] = counts.get(n["pitch"], 0) + 1
        names = ", ".join(t["name"] for t in trs)
        start = j.get("name") or os.path.basename(base)
        lay = QVBoxLayout(self)
        intro = QLabel(T(f"Pistes : {names}. Table de départ : {start}.\n"
                         "Choisis le son Guitar Pro de chaque note jouée (numéro MIDI, puis nom avec 60 = C3 comme dans "
                         "la plupart des plugins de batterie ; REAPER affiche 60 = C4 par défaut). La doc de ton plugin "
                         "indique ce que joue chaque note. "
                         "En rouge : notes inconnues, écrites en caisse claire si tu ne choisis rien.",
                         f"Tracks: {names}. Starting map: {start}.\n"
                         "Choose the Guitar Pro sound of each note played (MIDI number, then name with 60 = C3 as in "
                         "most drum plugins; REAPER shows 60 = C4 by default). Your plugin's manual tells what each "
                         "note plays. "
                         "In red: unknown notes, written as snare unless you choose a sound."))
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.table = QTableWidget(len(counts), 3)
        self.table.setHorizontalHeaderLabels([T("Note", "Note"), T("Coups", "Hits"), T("Son Guitar Pro", "Guitar Pro sound")])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.combos, self.unknown = {}, set()
        for r, p in enumerate(sorted(counts)):
            for col, txt in ((0, f"{p}  {drummap.note_name(p)}"), (1, str(counts[p]))):
                it = QTableWidgetItem(txt)
                it.setFlags(Qt.ItemIsEnabled)
                self.table.setItem(r, col, it)
            c = QComboBox()
            c.addItem(T("— ignorer cette note —", "— drop this note —"), drummap.DROP)
            for sid, name in sorted(drummap.SOUNDS.items(), key=lambda kv: kv[1].lower()):
                c.addItem(f"{name}  ({sid})", sid)
            k = c.findData(self.mapping.get(p, p))
            if k < 0:
                k = c.findData(38)
                self.unknown.add(p)
                for col in (0, 1):
                    self.table.item(r, col).setForeground(Qt.red)
            c.setCurrentIndex(k)
            self.table.setCellWidget(r, 2, c)
            self.combos[p] = c
        lay.addWidget(self.table, 1)
        f = QFormLayout()
        own = os.path.normcase(os.path.dirname(os.path.abspath(base))) == os.path.normcase(os.path.abspath(drummap.user_dir()))
        self.name = QLineEdit(start if own else start + T(" (perso)", " (custom)"))
        f.addRow(T("Nom :", "Name:"), self.name)
        self.plugins = QLineEdit(", ".join(j.get("plugins", [])))
        self.plugins.setPlaceholderText(T("ex. Addictive Drums", "e.g. Addictive Drums"))
        self.plugins.setToolTip(T("En mode automatique, cette table est choisie quand le nom d'un plugin du projet "
                                  "contient un de ces mots (séparés par des virgules)",
                                  "In automatic mode, this map is chosen when a plugin name in the project contains "
                                  "one of these words (comma-separated)"))
        f.addRow(T("Plugins (choix auto) :", "Plugins (auto choice):"), self.plugins)
        lay.addLayout(f)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setText(T("Enregistrer", "Save"))
        bb.button(QDialogButtonBox.Cancel).setText(T("Annuler", "Cancel"))
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def save(self):
        name = self.name.text().strip()
        if not name:
            QMessageBox.information(self, APP_NAME, T("Donne un nom à la table.", "Give the map a name."))
            return
        slug = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name).strip("_") or "drum_map"
        path = os.path.join(drummap.user_dir(), slug + ".json")
        if os.path.exists(path) and os.path.normcase(os.path.abspath(path)) != os.path.normcase(os.path.abspath(self.base)):
            if QMessageBox.question(self, APP_NAME, T(f"La table « {name} » existe déjà. La remplacer ?",
                                                         f"The map \"{name}\" already exists. Replace it?")) != QMessageBox.Yes:
                return
        mapping = dict(self.mapping)
        for p, c in self.combos.items():
            v = c.currentData()
            if p in self.unknown and v == 38:
                continue  # left as is: stays unknown (and reported) instead of becoming a snare on purpose
            if v == p:
                mapping.pop(p, None)  # the note already is that sound
            else:
                mapping[p] = v
        plugins = [w.strip() for w in self.plugins.text().split(",") if w.strip()]
        try:
            drummap.save(path, name, plugins, mapping)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        self.saved = path
        self.accept()


def read_exports():
    try:
        with open(EXPORTS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def write_exports(rows):
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        with open(EXPORTS_PATH, "w", encoding="utf-8") as f:
            json.dump(rows[:MAX_EXPORTS], f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def add_exports(outs, project_path):
    """Record written scores (newest first, one entry per file)."""
    when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    new = [{"path": os.path.abspath(o), "project": os.path.abspath(project_path), "time": when} for o in outs]
    paths = {os.path.normcase(e["path"]) for e in new}
    write_exports(new + [e for e in read_exports() if os.path.normcase(e["path"]) not in paths])


def open_file(path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def show_in_folder(path):
    import subprocess
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))


def notices_path():
    """Third-party licenses: the licenses folder of the installed build, else the notices file."""
    lic = os.path.join(HERE, "licenses")  # bundled next to the modules (packaging/build.py)
    return lic if os.path.isdir(lic) else os.path.join(os.path.dirname(HERE), "THIRD_PARTY_NOTICES.md")


class App(QApplication):
    """macOS sends files opened from the Finder / Dock (or `open -a Riffdesk file`) as FileOpen events."""
    def event(self, e):
        if e.type() == QEvent.FileOpen and e.file():
            if self.property("started"):
                open_path(e.file())
            else:
                self.pending = e.file()
            return True
        return super().event(e)


_THREADS = set()


class Fetch(QThread):
    """fn() in a thread without touching stdout (unlike Job); done(result or the exception)."""
    done = Signal(object)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.done.emit(self.fn())
        except Exception as e:  # noqa: BLE001 - shown in the dialog
            self.done.emit(e)


class About(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(T("À propos de Riffdesk", "About Riffdesk"))
        lay = QVBoxLayout(self)
        text = QLabel(
            f"<h2>Riffdesk {__version__}</h2>"
            + T("<p>Partitions Guitar Pro et MusicXML à partir de projets REAPER, DAWproject ou de stems + MIDI.</p>",
                "<p>Guitar Pro and MusicXML scores from REAPER projects, DAWproject files or stems + MIDI.</p>")
            + f'<p><a href="{GITHUB_URL}">{GITHUB_URL}</a><br>'
            + f'<a href="{KOFI_URL}">☕ {T("Soutenir le projet sur Ko-fi", "Support the project on Ko-fi")}</a></p>'
            + T("<p>Licence MIT. Composants tiers : ", "<p>MIT license. Third-party components: ")
            + f'<a href="{QUrl.fromLocalFile(notices_path()).toString()}">{T("licences", "licenses")}</a> '
            + "(Qt / PySide6 LGPL-3.0, alphaTab MPL-2.0, basic-pitch Apache-2.0, librosa ISC, Node.js MIT…).</p>"
            + T("<p>Journal : ", "<p>Log: ")
            + f'<a href="{QUrl.fromLocalFile(APP_DIR).toString()}">{LOG_PATH}</a></p>')
        text.setTextFormat(Qt.RichText)
        text.setOpenExternalLinks(True)
        text.setWordWrap(True)
        text.setMinimumWidth(460)
        lay.addWidget(text)
        self.upd = QLabel("")
        self.upd.setOpenExternalLinks(True)
        self.upd.setWordWrap(True)
        lay.addWidget(self.upd)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        chk = bb.addButton(T("Vérifier les mises à jour", "Check for updates"), QDialogButtonBox.ActionRole)
        chk.clicked.connect(self.check)
        self._fetch = None
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def check(self):
        if self._fetch is not None:
            return
        self.upd.setText(T("Recherche…", "Checking…"))
        import updates
        self._fetch = Fetch(updates.latest)
        self._fetch.done.connect(self._checked)
        _THREADS.add(self._fetch)  # kept alive even if the dialog is closed first
        self._fetch.finished.connect(lambda th=self._fetch: _THREADS.discard(th))
        self._fetch.start()

    def _checked(self, res):
        self._fetch = None
        if isinstance(res, Exception):  # offline, no release yet, rate limit...
            if getattr(res, "code", None) == 404:
                self.upd.setText(T("Aucune version publiée pour l'instant.", "No published release yet."))
            else:
                self.upd.setText(T("Impossible de vérifier : ", "Could not check: ") + str(res))
            return
        import updates
        updates.remember(res)
        if updates.newer(res):
            news = T("nouveautés", "what's new")
            self.upd.setText(f'<b>{T("Nouvelle version", "New version")} {res["version"]}</b> — '
                             f'<a href="{res["url"]}">{news}</a>')
            updates.STATE.update(release=res, hidden=False)
            updates.update_now(self, res)
        else:
            self.upd.setText(T(f"Riffdesk {__version__} est à jour.", f"Riffdesk {__version__} is up to date."))


def log_write(s):
    if LOG:
        try:
            LOG.write(s)
        except (OSError, ValueError):
            pass


def open_log():
    """Append to APP_DIR/Riffdesk.log (previous one kept as .old above 2 MB)."""
    global LOG
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 2_000_000:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        LOG = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
        LOG.write(f"\n===== Riffdesk {__version__} {datetime.datetime.now():%Y-%m-%d %H:%M:%S} =====\n")
    except OSError:
        LOG = None
    if sys.stdout is None:  # windowed build: no console
        sys.stdout = LOG or open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = LOG or open(os.devnull, "w")


def excepthook(etype, value, tb):
    """An unexpected error in the window itself: logged and shown; the window keeps running."""
    msg = "".join(traceback.format_exception(etype, value, tb))
    log_write(msg)
    try:
        sys.__stderr__.write(msg)
    except (AttributeError, OSError, ValueError):
        pass
    box = QMessageBox(QMessageBox.Critical, APP_NAME,
                      T("Erreur inattendue. Détails dans le journal :\n", "Unexpected error. Details in the log:\n")
                      + LOG_PATH + "\n\n" + f"{etype.__name__}: {value}")
    box.setDetailedText(msg)
    box.exec()


# ---------------------------------------------------------------- home: write or play
_WINDOWS = {}  # name -> the open window of that kind (Python references: a QObject property holding a
               # deleted window returns a dangling pointer and crashes on use)


def window(name):
    """The open window registered under `name`, else None."""
    return alive(_WINDOWS.get(name))


def set_window(name, w):
    _WINDOWS[name] = w
    w.destroyed.connect(lambda *_: _WINDOWS.get(name) is w and _WINDOWS.pop(name, None))


def alive(w):
    """w if it is a window that still exists (closed windows are deleted), else None."""
    import shiboken6
    try:
        return w if w is not None and shiboken6.isValid(w) and w.isVisible() else None
    except RuntimeError:  # already deleted
        return None


def _raise(w):
    w.show()
    w.setWindowState(w.windowState() & ~Qt.WindowMinimized)
    w.raise_()
    w.activateWindow()


def show_home():
    app = QApplication.instance()
    h = window("home")
    if not h:
        h = Home()
        set_window("home", h)
    _raise(h)


def open_writer(path=None):
    app = QApplication.instance()
    w = window("main_window")
    if not w:
        w = Main()
        w.setAttribute(Qt.WA_DeleteOnClose)
        set_window("main_window", w)
    _raise(w)
    if path:
        w.load(path)
    return w


def open_library():
    import library
    app = QApplication.instance()
    w = window("library_window")
    if not w:
        w = library.LibraryWindow()
        w.setAttribute(Qt.WA_DeleteOnClose)
        w.home_action.triggered.connect(show_home)
        set_window("library_window", w)
    _raise(w)
    return w


def open_player(score=None, audio=None):
    import player
    player.LANG = LANG
    app = QApplication.instance()
    w = window("player_window")
    if not w:
        w = player.Player()
        w.setAttribute(Qt.WA_DeleteOnClose)
        w.home_action.triggered.connect(show_home)
        set_window("player_window", w)
    _raise(w)
    if score:
        w.load_score(score, audio)
    elif audio:
        w.load_audio(audio)
    return w


def open_path(path):
    """A Guitar Pro file opens the player, a shared playlist (.riffdesk) the playlists window, anything else
    (project, stems folder, audio song) the score writer."""
    if os.path.isfile(path) and path.lower().endswith(".riffdesk"):
        w = open_library()
        w.import_pkg(path)
        return w
    if os.path.isfile(path) and path.lower().endswith(PLAYABLE):
        return open_player(path)
    return open_writer(path)


class Home(QMainWindow):
    def __init__(self):
        super().__init__()
        self.qs = appinfo.settings()
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.resize(900, 600)
        self.setAcceptDrops(True)
        self.build()

    def build(self):
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(28, 20, 28, 14)
        head = QHBoxLayout()
        ico = QLabel()
        icon = QApplication.instance().windowIcon()
        if not icon.isNull():
            ico.setPixmap(icon.pixmap(56, 56))
        head.addWidget(ico)
        title = QLabel(f"<div style='font-size:22pt;font-weight:600'>{APP_NAME}</div>"
                       f"<div style='color:gray'>{T('Écrire des partitions depuis ta DAW, les jouer synchronisées sur le morceau', 'Write scores from your DAW, play them in sync with the song')}</div>")
        head.addWidget(title, 1)
        lang = QComboBox()
        lang.addItem("English", "en")
        lang.addItem("Français", "fr")
        lang.setCurrentIndex(lang.findData(LANG))
        lang.currentIndexChanged.connect(lambda: self.set_lang(lang.currentData()))
        head.addWidget(lang, 0, Qt.AlignTop)
        import theme
        look = QComboBox()
        for mode, fr, en in (("dark", "◐ Sombre", "◐ Dark"), ("light", "○ Clair", "○ Light"),
                             ("system", "◑ Système", "◑ System")):
            look.addItem(T(fr, en), mode)
        look.setCurrentIndex(look.findData(theme.STATE["mode"]))
        look.setToolTip(T("Apparence", "Appearance"))
        look.currentIndexChanged.connect(lambda: theme.apply(mode=look.currentData(), save=True))
        head.addWidget(look, 0, Qt.AlignTop)
        self.account_btn = QPushButton()
        self.account_btn.clicked.connect(self.account)
        head.addWidget(self.account_btn, 0, Qt.AlignTop)
        about = QPushButton("?")
        about.setFixedWidth(28)
        about.clicked.connect(lambda: About(self).exec())
        head.addWidget(about, 0, Qt.AlignTop)
        v.addLayout(head)
        v.addSpacing(14)
        self.show_account()

        cards = QHBoxLayout()
        for icon_txt, name, sub, fn in (
                ("✎", T("Écrire une partition", "Write a score"),
                 T("Depuis un projet REAPER, un .dawproject, des stems ou un morceau audio :\nGuitar Pro, MusicXML, "
                   "one-pager PDF", "From a REAPER project, a .dawproject, stems or an audio song:\nGuitar Pro, "
                   "MusicXML, one-page PDF"),
                 lambda: open_writer()),
                ("▶", T("Jouer une partition", "Play a score"),
                 T("Un Guitar Pro synchronisé sur l'audio du morceau (mp3, flac…),\ninstruments séparés à couper ou baisser",
                   "A Guitar Pro file in sync with the song's audio (mp3, flac…),\nseparated instruments to mute or lower"),
                 lambda: open_player()),
                ("♫", T("Playlists", "Playlists"),
                 T("Tes chansons : audio, multipiste, partition générée et synchronisée, rangées en playlists",
                   "Your songs: audio, multitrack, generated and synced score, organised in playlists"),
                 lambda: open_library())):
            b = QPushButton()
            b.setObjectName("card")
            b.setMinimumHeight(150)
            b.setCursor(Qt.PointingHandCursor)
            bl = QVBoxLayout(b)
            bl.setContentsMargins(22, 16, 22, 16)
            t = QLabel(f"<span style='font-size:26pt'>{icon_txt}</span>&nbsp;&nbsp;"
                       f"<span style='font-size:15pt;font-weight:600'>{name}</span>")
            d = QLabel(sub.replace("\n", " "))
            d.setWordWrap(True)
            d.setStyleSheet("color:palette(dark)")
            for lab in (t, d):
                lab.setAttribute(Qt.WA_TransparentForMouseEvents)
                bl.addWidget(lab)
            bl.addStretch(1)
            b.clicked.connect(fn)
            cards.addWidget(b, 1)
        v.addLayout(cards)
        v.addSpacing(10)

        lists = QHBoxLayout()
        self.projects = QListWidget()
        self.songs = QListWidget()
        for lst, label, fn in ((self.projects, T("Projets récents", "Recent projects"), self.open_project),
                               (self.songs, T("Morceaux récents", "Recent songs"), self.open_song)):
            col = QVBoxLayout()
            col.addWidget(QLabel(f"<b>{label}</b>"))
            lst.itemActivated.connect(fn)
            col.addWidget(lst)
            lists.addLayout(col, 1)
        v.addLayout(lists, 1)
        kofi = QLabel(f'<a href="{KOFI_URL}">☕ {T("Soutenir le projet", "Support the project")}</a>')
        kofi.setOpenExternalLinks(True)
        v.addWidget(kofi)
        self.setCentralWidget(c)
        self.refresh()

    def show_account(self):
        import cloud
        cl = cloud.Client() if cloud.configured() else None
        self.account_btn.setText("👤 " + (cl.email() if cl and cl.signed_in() else T("Se connecter", "Sign in")))
        self.account_btn.setToolTip(T("Compte et groupes : partager des playlists avec ton groupe",
                                      "Account and bands: share playlists with your band"))

    def account(self):
        from account import AccountDialog
        d = AccountDialog(self)
        d.changed.connect(self.show_account)
        d.exec()
        self.show_account()

    def refresh(self):
        self.projects.clear()
        rec = self.qs.value("recent", [])
        rec = [rec] if isinstance(rec, str) else list(rec or [])
        for p in rec:
            if os.path.exists(p):
                q = p.rstrip("/\\")
                it = QListWidgetItem(os.path.basename(q))
                it.setToolTip(p)
                it.setData(Qt.UserRole, p)
                self.projects.addItem(it)
        self.songs.clear()
        import player
        for e in player.recent_songs(self.qs):
            it = QListWidgetItem(os.path.splitext(os.path.basename(e["score"]))[0])
            it.setToolTip(e["score"] + ("\n" + e["audio"] if e.get("audio") else ""))
            it.setData(Qt.UserRole, e)
            self.songs.addItem(it)

    def showEvent(self, e):
        self.refresh()
        super().showEvent(e)

    def open_project(self, it):
        open_writer(it.data(Qt.UserRole))

    def open_song(self, it):
        e = it.data(Qt.UserRole)
        open_player(e["score"], e.get("audio") if e.get("audio") and os.path.exists(e["audio"]) else None)

    def set_lang(self, lang):
        global LANG
        if lang == LANG:
            return
        LANG = lang
        self.qs.setValue("lang", LANG)
        w = window("main_window")
        if w and not w.job:
            w.lang.setCurrentIndex(w.lang.findData(LANG))  # rebuilds the writer, which rebuilds this page
        self.build()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile():
                open_path(u.toLocalFile())
                break


def main():
    appinfo.migrate_dir()
    open_log()
    if FROZEN:  # numba (librosa) cannot cache next to the bundled modules
        os.environ.setdefault("NUMBA_CACHE_DIR", os.path.join(APP_DIR, "numba_cache"))
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":  # installation check, no window
        import selftest
        sys.exit(0 if selftest.run(sys.argv[2] if len(sys.argv) > 2 else None) else 1)
    sys.excepthook = excepthook
    app = App(sys.argv)
    app.pending = None
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    icon = os.path.join(HERE, "assets", "daw2score.ico" if os.name == "nt" else "daw2score.png")
    if os.path.exists(icon):
        app.setWindowIcon(QIcon(icon))
    import theme
    theme.apply(app)
    global LANG
    from PySide6.QtCore import QLocale
    saved = appinfo.settings().value("lang")
    LANG = saved if saved in ("en", "fr") else ("fr" if QLocale.system().language() == QLocale.French else "en")
    start = next((a for a in sys.argv[1:] if not a.startswith("-")), None) or app.pending
    if start:  # a project (REAPER action, Finder) goes straight to the writer, a Guitar Pro file to the player
        open_path(start)
    else:
        show_home()
    app.setProperty("started", True)
    import updates  # newer release: a bar at the top of the windows (never blocks; band sync may require it)
    updates.watch(app)
    updates.start_check()
    code = app.exec()
    for th in list(_THREADS):  # an update check still running
        th.wait(10000)
    sys.exit(code)


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
