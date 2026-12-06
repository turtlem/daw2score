"""Updates: the latest published GitHub release vs this version, checked at launch (in the background, at
most every CHECK_EVERY; the result is cached so the offer comes back at every launch), offered in a bar at
the top of the windows ("Later" hides it until the next launch). "Update" downloads the installer of the
release for this platform (Riffdesk-<v>-setup.exe / Riffdesk-<v>-macos-<arch>.dmg, checked against the
SHA-256 digest GitHub gives), then: Windows = silent upgrade by Inno Setup (same AppId: settings, library
and account kept), Riffdesk relaunched by the installer; macOS = the disk image is opened (drag the app to
Applications). Not frozen (development): the release page is opened.

Updating is not required to use the app; only band sync requires the server's minimum version
(cloud.UpdateRequired)."""
import hashlib, json, os, platform, subprocess, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import appinfo
from version import __version__

RELEASES_API = "https://api.github.com/repos/turtlem/daw2score/releases/latest"
CHECK_EVERY = 20 * 3600  # s
FROZEN = getattr(sys, "frozen", False)
STATE = {"release": None, "hidden": False}
_THREADS = set()


def version_tuple(v):
    return tuple(int(x) for x in str(v).lstrip("vV").split("-")[0].split(".") if x.isdigit())


def latest():
    """The latest published release: {version, url, notes, assets: [{name, url, size, digest}]}. Sends
    nothing but the request itself."""
    req = urllib.request.Request(RELEASES_API, headers={"User-Agent": f"Riffdesk/{__version__}",
                                                        "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=8) as r:
        d = json.load(r)
    return {"version": d["tag_name"].lstrip("vV"), "url": d["html_url"], "notes": d.get("body") or "",
            "assets": [{"name": a["name"], "url": a["browser_download_url"], "size": a.get("size", 0),
                        "digest": a.get("digest")} for a in d.get("assets") or []]}


def newer(rel):
    return bool(rel) and version_tuple(rel["version"]) > version_tuple(__version__)


def asset_for(rel):
    """The installer of `rel` for this computer, or None."""
    names = {a["name"]: a for a in rel.get("assets") or []}
    if os.name == "nt":
        return next((a for n, a in names.items() if n.endswith("-setup.exe")), None)
    if sys.platform == "darwin":
        arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"
        return next((a for n, a in names.items() if n.endswith(f"-macos-{arch}.dmg")), None)
    return None


def download(asset, progress=None):
    """-> local path of the installer (APP_DIR/updates), its SHA-256 checked when GitHub gives one."""
    d = os.path.join(appinfo.APP_DIR, "updates")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, asset["name"])
    req = urllib.request.Request(asset["url"], headers={"User-Agent": f"Riffdesk/{__version__}"})
    h, done = hashlib.sha256(), 0
    with urllib.request.urlopen(req, timeout=30) as r, open(out + ".part", "wb") as f:
        total = int(r.headers.get("Content-Length") or asset.get("size") or 0)
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
            h.update(b)
            done += len(b)
            if progress:
                progress(done, total)
    dig = asset.get("digest") or ""
    if dig.startswith("sha256:") and dig[7:].lower() != h.hexdigest():
        os.remove(out + ".part")
        raise ValueError("the downloaded installer is damaged (checksum mismatch): try again")
    os.replace(out + ".part", out)
    return out


def install(path):
    """Starts the installer; the caller then quits the app."""
    if os.name == "nt":
        # silent upgrade (progress window only); the installer relaunches Riffdesk ([Run] skipifnotsilent)
        subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                         close_fds=True)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        raise OSError("no installer for this platform")


# ---------------------------------------------------------------- settings cache

def _settings():
    return appinfo.settings()


def cached():
    try:
        return json.loads(_settings().value("updates/latest", "") or "null")
    except ValueError:
        return None


def due():
    try:
        return time.time() - float(_settings().value("updates/checked", 0) or 0) > CHECK_EVERY
    except (TypeError, ValueError):
        return True


def remember(rel):
    qs = _settings()
    qs.setValue("updates/checked", time.time())
    qs.setValue("updates/latest", json.dumps(rel))


# ---------------------------------------------------------------- Qt: bar + update flow

def T(fr, en):
    import gui
    return gui.T(fr, en)


def start_check():
    """At launch: offer the cached newer release at once, refresh it in the background when due."""
    rel = cached()
    if newer(rel):
        STATE["release"] = rel
        attach_all()
    if not due() or os.environ.get("RIFFDESK_NO_UPDATE_CHECK"):
        return
    import gui
    th = gui.Fetch(latest)

    def got(res):
        if isinstance(res, Exception):  # offline, no release yet, rate limit: try again next launch
            return
        remember(res)
        if newer(res):
            STATE["release"] = res
            attach_all()
    th.done.connect(got)
    _THREADS.add(th)
    gui._THREADS.add(th)
    th.finished.connect(lambda: (_THREADS.discard(th), gui._THREADS.discard(th)))
    th.start()


def watch(app):
    """Adds the update bar to every main window shown from now on."""
    from PySide6.QtCore import QEvent, QObject, QTimer
    from PySide6.QtWidgets import QMainWindow

    class Watch(QObject):
        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Show and isinstance(obj, QMainWindow) and STATE["release"]:
                QTimer.singleShot(0, lambda: attach(obj))
            return False
    app._update_watch = Watch(app)
    app.installEventFilter(app._update_watch)


def attach_all():
    from PySide6.QtWidgets import QApplication, QMainWindow
    for w in QApplication.topLevelWidgets():
        if isinstance(w, QMainWindow) and w.isVisible():
            attach(w)


def attach(w):
    """Adds the update bar at the top of window w when a newer release is known."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QToolBar, QWidget
    rel = STATE["release"]
    if not newer(rel) or STATE["hidden"] or getattr(w, "_update_bar", None) is not None:
        return
    tb = QToolBar()
    tb.setMovable(False)
    import theme
    c = theme.C
    tb.setStyleSheet(f"QToolBar{{background:{c['bar_bg']};border:none;border-bottom:1px solid {c['bar_border']}}}")
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(8, 2, 8, 2)
    lab = QLabel("⬆ " + T(f"<b>Riffdesk {rel['version']}</b> est disponible (tu as la {__version__}).",
                          f"<b>Riffdesk {rel['version']}</b> is available (you have {__version__})."))
    lab.setStyleSheet(f"color:{c['bar_text']}")
    lay.addWidget(lab, 1)
    up = QPushButton(T("Mettre à jour", "Update"))
    up.clicked.connect(lambda: update_now(w))
    news = QPushButton(T("Nouveautés", "What's new"))
    news.clicked.connect(lambda: _open_url(rel["url"]))
    later = QPushButton(T("Plus tard", "Later"))
    later.clicked.connect(hide_all)
    for b in (up, news, later):
        lay.addWidget(b)
    tb.addWidget(box)
    first = next((t for t in w.findChildren(QToolBar) if t is not tb and w.toolBarArea(t) == Qt.TopToolBarArea), None)
    if first is not None:  # above the window's own toolbar, on its own row
        w.insertToolBar(first, tb)
        w.insertToolBarBreak(first)
    else:
        w.addToolBar(Qt.TopToolBarArea, tb)
    w._update_bar = tb


def hide_all():
    from PySide6.QtWidgets import QApplication
    STATE["hidden"] = True
    for w in QApplication.topLevelWidgets():
        tb = getattr(w, "_update_bar", None)
        if tb is not None:
            w.removeToolBar(tb)
            tb.deleteLater()
            w._update_bar = None


def _open_url(url):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    QDesktopServices.openUrl(QUrl(url))


def update_now(parent, rel=None):
    """Downloads and starts the installer (progress dialog), then quits; the release page otherwise."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog
    import gui
    rel = rel or STATE["release"]
    if rel is None:  # asked by a band sync refusal before the launch check: look now
        try:
            rel = latest()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(parent, appinfo.NAME, T("Impossible de vérifier les mises à jour : ",
                                                        "Could not check for updates: ") + str(e))
            return
        if not newer(rel):
            QMessageBox.information(parent, appinfo.NAME, T(f"Aucune version plus récente que la {__version__} n'est "
                                                            "publiée pour l'instant.", f"No version newer than "
                                                            f"{__version__} is published yet."))
            return
    asset = asset_for(rel)
    if not FROZEN or asset is None:
        _open_url(rel["url"])
        return
    if QMessageBox.question(parent, appinfo.NAME, T(
            f"Télécharger et installer Riffdesk {rel['version']} ({asset['size'] / 1e6:.0f} Mo) ? Riffdesk se ferme "
            "pendant l'installation" + (" puis se relance." if os.name == "nt" else " ; glisse ensuite l'app dans "
                                        "Applications."),
            f"Download and install Riffdesk {rel['version']} ({asset['size'] / 1e6:.0f} MB)? Riffdesk closes during "
            "the installation" + (" and restarts." if os.name == "nt" else "; then drag the app to Applications."))
    ) != QMessageBox.Yes:
        return
    dlg = QProgressDialog(T("Téléchargement de la mise à jour…", "Downloading the update…"), T("Annuler", "Cancel"),
                          0, 100, parent)
    dlg.setWindowModality(Qt.WindowModal)
    dlg.setMinimumDuration(0)
    dlg.setValue(0)
    state = {"cancel": False}
    dlg.canceled.connect(lambda: state.update(cancel=True))

    def work():
        def prog(done, total):
            if state["cancel"]:
                raise InterruptedError("cancelled")
            if total:
                th.progress_value = int(done * 100 / total)
        return download(asset, prog)
    th = gui.Fetch(work)
    th.progress_value = 0
    from PySide6.QtCore import QTimer
    timer = QTimer(dlg)
    timer.timeout.connect(lambda: dlg.setValue(th.progress_value))
    timer.start(200)

    def got(res):
        timer.stop()
        dlg.close()
        if isinstance(res, InterruptedError):
            return
        if isinstance(res, Exception):
            QMessageBox.warning(parent, appinfo.NAME, T("Échec du téléchargement : ", "Download failed: ") + str(res))
            return
        try:
            install(res)
        except OSError as e:
            QMessageBox.warning(parent, appinfo.NAME, str(e))
            return
        QApplication.quit()
    th.done.connect(got)
    _THREADS.add(th)
    gui._THREADS.add(th)
    th.finished.connect(lambda: (_THREADS.discard(th), gui._THREADS.discard(th)))
    th.start()
