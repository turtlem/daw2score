"""Account window: sign in (email code or Google), profile name, bands (create, invite by email, members,
leave), invitations received. Talks to the server through cloud.Client; see cloud.py."""
import os, sys, threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QApplication, QDialog, QFormLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout, QWidget)

import appinfo, cloud


_RUNNING = set()  # sign-in tasks outlive the dialog (a QThread destroyed while running crashes Qt)


def T(fr, en):
    import gui
    return gui.T(fr, en)


class AccountDialog(QDialog):
    changed = Signal()   # signed in / out, bands or invitations changed

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(T("Compte", "Account") + " - " + appinfo.NAME)
        self.resize(640, 560)
        self.job = None
        self.cl = cloud.Client() if cloud.configured() else None
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(0, 0, 0, 0)
        self.body = None
        self.build()

    # ------------------------------------------------------------ helpers
    def call(self, fn, *a):
        """Runs a quick server call with a wait cursor; errors shown, None returned."""
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            return fn(*a)
        except cloud.CloudError as e:
            QMessageBox.warning(self, appinfo.NAME, str(e))
            return None
        finally:
            QApplication.restoreOverrideCursor()

    def build(self):
        """Rebuilds the content in a fresh widget (the old one is hidden at once, deleted later)."""
        if self.body is not None:
            self.body.hide()
            self.outer.removeWidget(self.body)
            self.body.deleteLater()
        self.body = QWidget()
        self.lay = QVBoxLayout(self.body)
        self.outer.addWidget(self.body)
        if not self.cl:
            lab = QLabel(T("Le serveur Riffdesk n'est pas configuré dans cette installation.<br><br>Pour l'activer : "
                           "crée le projet Supabase (voir <i>supabase/README.md</i>) puis mets son adresse et sa clé "
                           f"publique dans <code>{os.path.join(appinfo.APP_DIR, 'cloud.json')}</code> :<br>"
                           "<code>{\"url\": \"https://xxxx.supabase.co\", \"anon_key\": \"eyJ…\"}</code>",
                           "The Riffdesk server is not configured in this installation.<br><br>To enable it: create "
                           "the Supabase project (see <i>supabase/README.md</i>) then put its URL and public key in "
                           f"<code>{os.path.join(appinfo.APP_DIR, 'cloud.json')}</code>:<br>"
                           "<code>{\"url\": \"https://xxxx.supabase.co\", \"anon_key\": \"eyJ…\"}</code>"))
            lab.setWordWrap(True)
            lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.lay.addWidget(lab)
            self.lay.addStretch(1)
            return
        if self.cl.signed_in():
            self.build_account()
        else:
            self.build_sign_in()

    # ------------------------------------------------------------ signed out
    def build_sign_in(self):
        self.lay.addWidget(QLabel("<h3>" + T("Connexion", "Sign in") + "</h3>" + T(
            "Un compte sert à partager des playlists avec ton groupe : chaque membre retrouve les partitions "
            "synchronisées avec l'audio.", "An account lets you share playlists with your band: every member gets "
            "the scores in sync with the audio.")))
        box = QGroupBox(T("Par email", "By email"))
        f = QFormLayout(box)
        self.email = QLineEdit()
        self.email.setPlaceholderText("prenom@exemple.com")
        send = QPushButton(T("Recevoir un code", "Get a code"))
        send.clicked.connect(self.send_code)
        row = QHBoxLayout()
        row.addWidget(self.email, 1)
        row.addWidget(send)
        f.addRow("Email", row)
        self.code = QLineEdit()
        self.code.setPlaceholderText("123456")
        self.code.setMaxLength(10)
        self.code.returnPressed.connect(self.verify)
        ok = QPushButton(T("Se connecter", "Sign in"))
        ok.clicked.connect(self.verify)
        row = QHBoxLayout()
        row.addWidget(self.code, 1)
        row.addWidget(ok)
        f.addRow(T("Code reçu", "Code received"), row)
        hint = QLabel(T("Pas de mot de passe : un code à 6 chiffres arrive par email (le compte est créé à la "
                        "première connexion).", "No password: a 6-digit code arrives by email (the account is "
                        "created on the first sign-in)."))
        hint.setWordWrap(True)
        hint.setStyleSheet("color:palette(mid)")
        f.addRow(hint)
        self.lay.addWidget(box)
        g = QPushButton(T("Continuer avec Google", "Continue with Google"))
        g.setMinimumHeight(36)
        g.clicked.connect(self.google)
        if "google" not in self.cl.providers():
            g.setEnabled(False)
            g.setToolTip(T("Google n'est pas encore activé sur le serveur", "Google is not enabled on the server yet"))
        self.lay.addWidget(g)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.lay.addWidget(self.status)
        self.lay.addStretch(1)

    def send_code(self):
        e = self.email.text().strip()
        if "@" not in e:
            return
        if self.call(self.cl.send_code, e) is not None or True:
            self.status.setText(T(f"Code envoyé à {e} : regarde ta boîte mail (et les indésirables).",
                                  f"Code sent to {e}: check your mailbox (and the spam folder)."))
            self.code.setFocus()

    def verify(self):
        if self.call(self.cl.verify_code, self.email.text(), self.code.text()):
            self.after_sign_in()

    def google(self):
        import gui
        if self.job:
            return
        self.status.setText(T("Termine la connexion dans ton navigateur…", "Finish signing in in your browser…"))
        self.cancel = threading.Event()
        job = self.job = gui.Job(lambda: self.cl.sign_in_browser("google", cancel=self.cancel))
        _RUNNING.add(job)
        job.done.connect(lambda _u: self.after_sign_in())
        job.failed.connect(lambda m: self.status.setText(T("Échec : ", "Failed: ") + m.splitlines()[0]))
        job.finished.connect(lambda: (_RUNNING.discard(job), setattr(self, "job", None)))
        job.start()

    def done(self, r):
        if self.job:  # stop waiting for the browser; the task ends on its own
            self.cancel.set()
            for sig in (self.job.done, self.job.failed):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
        super().done(r)

    def after_sign_in(self):
        self.changed.emit()
        self.build()

    # ------------------------------------------------------------ signed in
    def build_account(self):
        prof = self.call(self.cl.profile) or {}
        head = QHBoxLayout()
        head.addWidget(QLabel(f"<h3>{T('Mon compte', 'My account')}</h3>{self.cl.email()}"), 1)
        out = QPushButton(T("Se déconnecter", "Sign out"))
        out.clicked.connect(self.sign_out)
        head.addWidget(out, 0, Qt.AlignTop)
        self.lay.addLayout(head)
        row = QHBoxLayout()
        row.addWidget(QLabel(T("Nom affiché au groupe :", "Name shown to the band:")))
        self.name = QLineEdit(prof.get("display_name") or "")
        self.name.setMaxLength(80)
        row.addWidget(self.name, 1)
        save = QPushButton(T("Enregistrer", "Save"))
        save.clicked.connect(lambda: self.call(self.cl.set_name, self.name.text()) is None or self.changed.emit())
        row.addWidget(save)
        self.lay.addLayout(row)

        invs = self.call(self.cl.my_invitations) or []
        if invs:
            box = QGroupBox(T("Invitations reçues", "Invitations received"))
            v = QVBoxLayout(box)
            for i in invs:
                r = QHBoxLayout()
                r.addWidget(QLabel(T(f"Rejoindre <b>{i.get('band_name') or '?'}</b>",
                                     f"Join <b>{i.get('band_name') or '?'}</b>")), 1)
                a = QPushButton(T("Accepter", "Accept"))
                a.clicked.connect(lambda _=False, x=i["id"]: self.answer(x, True))
                d = QPushButton(T("Refuser", "Decline"))
                d.clicked.connect(lambda _=False, x=i["id"]: self.answer(x, False))
                r.addWidget(a)
                r.addWidget(d)
                v.addLayout(r)
            self.lay.addWidget(box)

        box = QGroupBox(T("Mes groupes", "My bands"))
        v = QVBoxLayout(box)
        cols = QHBoxLayout()
        self.band_list = QListWidget()
        self.band_list.currentItemChanged.connect(lambda *_: self.show_band())
        cols.addWidget(self.band_list, 1)
        self.people = QListWidget()
        cols.addWidget(self.people, 1)
        v.addLayout(cols)
        btns = QHBoxLayout()
        for txt, fn in ((T("Créer un groupe…", "Create a band…"), self.create_band),
                        (T("Inviter par email…", "Invite by email…"), self.invite),
                        (T("Retirer / annuler", "Remove / cancel"), self.remove_person),
                        (T("Quitter le groupe", "Leave the band"), self.leave)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            btns.addWidget(b)
        v.addLayout(btns)
        self.lay.addWidget(box, 1)
        self.fill_bands()

    def fill_bands(self, select=None):
        self.bands = self.call(self.cl.bands) or []
        self.band_list.clear()
        for b in self.bands:
            it = QListWidgetItem(f"{b['name']}  ({len(b['members'])})")
            it.setData(Qt.UserRole, b["id"])
            self.band_list.addItem(it)
            if b["id"] == select:
                self.band_list.setCurrentItem(it)
        if self.band_list.count() and not self.band_list.currentItem():
            self.band_list.setCurrentRow(0)
        self.show_band()

    def band(self):
        it = self.band_list.currentItem()
        return next((b for b in self.bands if it and b["id"] == it.data(Qt.UserRole)), None)

    def show_band(self):
        self.people.clear()
        b = self.band()
        if not b:
            return
        me = self.cl.user_id()
        for m in b["members"]:
            tag = T(" (toi)", " (you)") if m["user_id"] == me else ""
            role = T(" — créateur", " — owner") if m["role"] == "owner" else ""
            it = QListWidgetItem(f"♪ {m['name']}{tag}{role}")
            it.setData(Qt.UserRole, ("member", m["user_id"]))
            self.people.addItem(it)
        for i in b["invitations"]:
            it = QListWidgetItem(f"✉ {i['email']} — " + T("invité", "invited"))
            it.setData(Qt.UserRole, ("invitation", i["id"]))
            it.setForeground(Qt.gray)
            self.people.addItem(it)

    def create_band(self):
        name, ok = QInputDialog.getText(self, appinfo.NAME, T("Nom du groupe :", "Band name:"))
        if ok and name.strip():
            bid = self.call(self.cl.create_band, name)
            if bid:
                self.fill_bands(bid)
                self.changed.emit()

    def invite(self):
        b = self.band()
        if not b:
            QMessageBox.information(self, appinfo.NAME, T("Crée d'abord un groupe.", "Create a band first."))
            return
        email, ok = QInputDialog.getText(self, appinfo.NAME, T(f"Email à inviter dans « {b['name']} » :",
                                                               f"Email to invite to \"{b['name']}\":"))
        email = email.strip().lower()
        if not ok or "@" not in email:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            how = self.cl.invite(b["id"], email)
        except cloud.CloudError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, appinfo.NAME, str(e))
            return
        QApplication.restoreOverrideCursor()
        msg = T(f"Invitation envoyée par email à {email}.", f"Invitation emailed to {email}.") if how else T(
            f"Invitation enregistrée, mais l'email n'est pas parti (fonction « invite » non déployée sur le serveur) : "
            f"préviens {email} d'installer Riffdesk et de se connecter avec cette adresse.",
            f"Invitation recorded, but no email was sent (the \"invite\" function is not deployed on the server): "
            f"tell {email} to install Riffdesk and sign in with this address.")
        QMessageBox.information(self, appinfo.NAME, msg)
        self.fill_bands(b["id"])

    def remove_person(self):
        b, it = self.band(), self.people.currentItem()
        if not b or not it:
            return
        kind, ident = it.data(Qt.UserRole)
        if kind == "invitation":
            self.call(self.cl.cancel_invitation, ident)
        elif ident == self.cl.user_id():
            return self.leave()
        elif QMessageBox.question(self, appinfo.NAME, T("Retirer ce membre du groupe ?",
                                                        "Remove this member from the band?")) == QMessageBox.Yes:
            self.call(self.cl.remove_member, b["id"], ident)
        self.fill_bands(b["id"])

    def leave(self):
        b = self.band()
        if b and QMessageBox.question(self, appinfo.NAME, T(
                f"Quitter « {b['name']} » ? Tu n'auras plus accès à ses playlists (tes fichiers restent sur ton PC).",
                f"Leave \"{b['name']}\"? You will lose access to its playlists (your files stay on your computer)."
        )) == QMessageBox.Yes:
            self.call(self.cl.leave_band, b["id"])
            self.fill_bands()
            self.changed.emit()

    def answer(self, inv, accept):
        if self.call(self.cl.accept if accept else self.cl.decline, inv) is not None or not accept:
            self.changed.emit()
        self.build()

    def sign_out(self):
        self.call(self.cl.sign_out)
        self.changed.emit()
        self.build()
