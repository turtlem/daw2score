"""Riffdesk cloud (V0, Supabase): account, bands, invitations and band playlists shared between the members.

Server side: supabase/schema.sql (tables + row level security + storage bucket "band-files") and the
"invite" Edge Function (supabase/functions/invite). Setup: supabase/README.md.

Configuration (the project URL and its public "anon" key; both are meant to be shipped in clients):
the environment variables RIFFDESK_SUPABASE_URL / RIFFDESK_SUPABASE_KEY, else <APP_DIR>/cloud.json,
else gp_export/cloud_config.json (git-ignored, bundled by the installer when present):
    {"url": "https://<project>.supabase.co", "anon_key": "eyJ..."}

Sign-in: a 6-digit code sent by email (Supabase "Magic Link" template with {{ .Token }}), or Google
through the browser (OAuth PKCE, redirect to http://localhost:<REDIRECT_PORT>/callback). The session
(refresh token) is kept in <APP_DIR>/cloud_session.json.

A band playlist = cloud_playlists row + cloud_songs rows (title, artist, files, sync) saved in one go by
the save_playlist RPC with optimistic locking (rev). Files are content addressed in the bucket:
<band id>/<sha256>.<ext>, uploaded once; the audio is sent as MP3 (converted when needed, and when an
MP3 is over MAX_MP3 bytes: Supabase's free plan refuses files over 50 MB). Members separate the
instruments themselves (library window, after a sync).

Local link: library playlist["cloud"] = {band, band_name, id, rev, digest}; digest = what the playlist
held at the last sync, to tell local changes from remote ones (sync()).
"""
import base64, hashlib, http.server, json, os, secrets, sys, threading, time, urllib.error, urllib.parse
import urllib.request, webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import appinfo

BUCKET = "band-files"
REDIRECT_PORT = 53682
MAX_MP3 = 40_000_000
TIMEOUT = 60


class CloudError(Exception):
    pass


class Conflict(CloudError):
    pass


UPDATE_MARK = "Riffdesk update required"


class UpdateRequired(CloudError):
    """The band server needs a newer Riffdesk (app_config min_version): sharing/syncing refused, the
    rest of the app works. The message starts with UPDATE_MARK (recognized by the windows)."""


# ---------------------------------------------------------------- configuration and session

def config():
    url, key = os.environ.get("RIFFDESK_SUPABASE_URL"), os.environ.get("RIFFDESK_SUPABASE_KEY")
    if url and key:
        return {"url": url.rstrip("/"), "anon_key": key}
    for p in (os.path.join(appinfo.APP_DIR, "cloud.json"),
              os.path.join(os.path.dirname(os.path.abspath(__file__)), "cloud_config.json")):
        try:
            c = json.load(open(p, encoding="utf-8"))
            if c.get("url") and c.get("anon_key"):
                return {"url": c["url"].rstrip("/"), "anon_key": c["anon_key"]}
        except (OSError, ValueError):
            pass
    return None


def configured():
    return config() is not None


def _session_path():
    return os.path.join(appinfo.APP_DIR, "cloud_session.json")


def _b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class Client:
    def __init__(self, cfg=None):
        self.cfg = cfg or config()
        if not self.cfg:
            raise CloudError("cloud not configured")
        self.url, self.key = self.cfg["url"], self.cfg["anon_key"]
        try:
            self.session = json.load(open(_session_path(), encoding="utf-8"))
        except (OSError, ValueError):
            self.session = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ http
    def _http(self, method, path, body=None, headers=None, raw=False, token=True, out_file=None):
        h = {"apikey": self.key}
        if token:
            h["Authorization"] = "Bearer " + (self._access() if self.session else self.key)
        data = None
        if body is not None and not raw:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        elif raw:
            data = body
        h.update(headers or {})
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                if out_file:
                    with open(out_file + ".part", "wb") as f:
                        while True:
                            b = r.read(1 << 20)
                            if not b:
                                break
                            f.write(b)
                    os.replace(out_file + ".part", out_file)
                    return None
                txt = r.read().decode("utf-8") if r.status != 204 else ""
                return json.loads(txt) if txt.strip() else None
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")
            try:
                j = json.loads(txt)
                msg = j.get("msg") or j.get("message") or j.get("error_description") or j.get("error") or txt
            except ValueError:
                j, msg = {}, txt
            if "conflict" in str(msg):
                raise Conflict(msg) from None
            if "update_required" in str(msg):
                raise UpdateRequired(f"{UPDATE_MARK}: {msg}") from None
            err = CloudError(f"{e.code}: {msg}")
            err.status, err.body = e.code, j
            raise err from None
        except urllib.error.URLError as e:
            raise CloudError(f"network: {e.reason}") from None

    # ------------------------------------------------------------ session
    def _save(self, s):
        if s and "expires_at" not in s and s.get("expires_in"):
            s["expires_at"] = int(time.time()) + int(s["expires_in"])
        self.session = s
        os.makedirs(appinfo.APP_DIR, exist_ok=True)
        if s:
            p = _session_path()
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                json.dump(s, f)
            os.replace(p + ".tmp", p)
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
        elif os.path.exists(_session_path()):
            os.remove(_session_path())

    def _access(self):
        with self._lock:
            s = self.session
            if s.get("expires_at", 0) - time.time() < 60:
                try:
                    new = self._http("POST", "/auth/v1/token?grant_type=refresh_token",
                                     {"refresh_token": s["refresh_token"]}, token=False)
                except CloudError as e:
                    if getattr(e, "status", 0) in (400, 401, 403):
                        self._save(None)
                        raise CloudError("session expired: sign in again") from None
                    raise
                self._save(new)
            return self.session["access_token"]

    def signed_in(self):
        return bool(self.session)

    def user(self):
        return (self.session or {}).get("user") or {}

    def user_id(self):
        return self.user().get("id")

    def email(self):
        return (self.user().get("email") or "").lower()

    # ------------------------------------------------------------ sign-in
    def send_code(self, email):
        """Emails a 6-digit code (and a link) to sign in or create the account."""
        self._http("POST", "/auth/v1/otp", {"email": email.strip().lower(), "create_user": True}, token=False)

    def verify_code(self, email, code):
        s = self._http("POST", "/auth/v1/verify", {"type": "email", "email": email.strip().lower(),
                                                   "token": code.strip()}, token=False)
        if not s or "access_token" not in s:
            raise CloudError("invalid code")
        self._save(s)
        return self.user()

    def providers(self):
        """Sign-in providers turned on in the project (email, google, ...)."""
        try:
            ext = (self._http("GET", "/auth/v1/settings", token=False) or {}).get("external") or {}
        except CloudError:
            return {"email"}
        return {k for k, v in ext.items() if v is True}

    def sign_in_browser(self, provider="google", timeout=300, open_url=webbrowser.open, cancel=None):
        """OAuth in the browser (PKCE): a local server on REDIRECT_PORT receives the code. `cancel`
        (threading.Event) stops the wait."""
        verifier = _b64url(secrets.token_bytes(48))
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        redirect = f"http://localhost:{REDIRECT_PORT}/callback"
        got = {}
        done = threading.Event()

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                if not q:
                    self.send_response(404)
                    self.end_headers()
                    return
                got.update({k: v[0] for k, v in q.items()})
                ok = "code" in got
                page = ("<h2>Riffdesk</h2><p>" + ("Connecté : tu peux fermer cette page et retourner dans Riffdesk. / "
                        "Signed in: you can close this page and go back to Riffdesk." if ok else
                        "Échec de la connexion / Sign-in failed: " + got.get("error_description", got.get("error", "")))
                        + "</p>").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(page)
                done.set()

            def log_message(self, *a):
                pass

        try:
            srv = http.server.HTTPServer(("127.0.0.1", REDIRECT_PORT), H)
        except OSError:
            raise CloudError(f"port {REDIRECT_PORT} is busy: close the other sign-in window and retry") from None
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            q = urllib.parse.urlencode({"provider": provider, "redirect_to": redirect, "code_challenge": challenge,
                                        "code_challenge_method": "s256"})
            open_url(f"{self.url}/auth/v1/authorize?{q}")
            end = time.time() + timeout
            while not done.wait(0.3):
                if cancel is not None and cancel.is_set():
                    raise CloudError("sign-in cancelled")
                if time.time() > end:
                    raise CloudError("no answer from the browser (timeout)")
        finally:
            srv.shutdown()
            srv.server_close()
        if "code" not in got:
            raise CloudError(got.get("error_description") or got.get("error") or "sign-in cancelled")
        s = self._http("POST", "/auth/v1/token?grant_type=pkce", {"auth_code": got["code"], "code_verifier": verifier},
                       token=False)
        self._save(s)
        return self.user()

    def sign_out(self):
        if self.session:
            try:
                self._http("POST", "/auth/v1/logout")
            except CloudError:
                pass
        self._save(None)

    # ------------------------------------------------------------ REST
    def rest(self, method, table, query="", body=None, prefer=None):
        h = {"Prefer": prefer} if prefer else {}
        return self._http(method, f"/rest/v1/{table}{'?' + query if query else ''}", body, headers=h)

    def rpc(self, fn, **args):
        return self._http("POST", f"/rest/v1/rpc/{fn}", args)

    # profile
    def profile(self):
        r = self.rest("GET", "profiles", f"id=eq.{self.user_id()}&select=id,display_name")
        return r[0] if r else {"id": self.user_id(), "display_name": None}

    def set_name(self, name):
        self.rest("PATCH", "profiles", f"id=eq.{self.user_id()}", {"display_name": name.strip()[:80]})

    # bands
    def bands(self):
        """[{id, name, created_by, members: [{user_id, role, name}], invitations: [{id, email}]}]"""
        bs = self.rest("GET", "bands", "select=id,name,created_by,band_members(user_id,role,profiles(display_name)),"
                                       "invitations(id,email,accepted_at)&order=name")
        out = []
        for b in bs or []:
            out.append({"id": b["id"], "name": b["name"], "created_by": b["created_by"],
                        "members": [{"user_id": m["user_id"], "role": m["role"],
                                     "name": (m.get("profiles") or {}).get("display_name") or "?"}
                                    for m in b.get("band_members") or []],
                        "invitations": [i for i in b.get("invitations") or [] if not i.get("accepted_at")]})
        return out

    def create_band(self, name):
        return self.rpc("create_band", p_name=name.strip()[:80])

    def rename_band(self, band, name):
        self.rest("PATCH", "bands", f"id=eq.{band}", {"name": name.strip()[:80]})

    def leave_band(self, band):
        self.rest("DELETE", "band_members", f"band_id=eq.{band}&user_id=eq.{self.user_id()}")

    def remove_member(self, band, user):
        self.rest("DELETE", "band_members", f"band_id=eq.{band}&user_id=eq.{user}")

    def invite(self, band, email):
        """Invitation + email (Edge Function "invite"). Returns how the email went: "invite",
        "magiclink", or None when only the invitation was recorded (function not deployed: the
        invitee sees it when they sign in)."""
        email = email.strip().lower()
        try:
            r = self._http("POST", "/functions/v1/invite", {"band_id": band, "email": email})
            return (r or {}).get("emailed")
        except CloudError as e:
            if getattr(e, "status", 0) not in (404, 500, 502, 503):
                raise
        try:
            self.rest("POST", "invitations", body={"band_id": band, "email": email})
        except CloudError as e:
            if getattr(e, "status", 0) != 409:
                raise
        return None

    def cancel_invitation(self, inv):
        self.rest("DELETE", "invitations", f"id=eq.{inv}")

    def my_invitations(self):
        return self.rest("GET", "invitations", f"email=eq.{urllib.parse.quote(self.email())}&accepted_at=is.null"
                                               "&select=id,band_id,band_name,created_at") or []

    def accept(self, inv):
        return self.rpc("accept_invitation", inv=inv)

    def decline(self, inv):
        self.cancel_invitation(inv)

    # playlists
    def playlists(self):
        return self.rest("GET", "cloud_playlists", "select=id,band_id,name,rev,updated_at,bands(name),"
                                                   "cloud_songs(*)&order=name") or []

    def save_playlist(self, band, pid, name, songs, base_rev):
        from version import __version__
        return self.rpc("save_playlist", p_band=band, p_id=pid, p_name=name, p_songs=songs, p_base_rev=base_rev,
                        p_app_version=__version__)

    def min_version(self):
        """The oldest Riffdesk the band server accepts (table app_config), None when not set."""
        try:
            rows = self.rest("GET", "app_config", "key=eq.min_version&select=value") or []
        except CloudError as e:
            if getattr(e, "status", None) in (404, 400):  # server set up before app_config existed
                return None
            raise
        return rows[0]["value"] if rows and rows[0].get("value") else None

    def check_version(self):
        """Raises UpdateRequired when this Riffdesk is older than the server's minimum."""
        from version import __version__
        import updates
        mv = self.min_version()
        if mv and updates.version_tuple(__version__) < updates.version_tuple(mv):
            raise UpdateRequired(f"{UPDATE_MARK}: the band needs Riffdesk {mv} or newer (this is {__version__})")

    def delete_playlist(self, pid):
        self.rest("DELETE", "cloud_playlists", f"id=eq.{pid}")

    # storage
    def upload(self, path, file, content_type):
        with open(file, "rb") as f:
            data = f.read()
        try:
            self._http("POST", f"/storage/v1/object/{BUCKET}/{path}", data, raw=True,
                       headers={"Content-Type": content_type, "x-upsert": "false"})
        except CloudError as e:  # content addressed: already there = done
            body = getattr(e, "body", {}) or {}
            if getattr(e, "status", 0) == 409 or "Duplicate" in str(e) or str(body.get("statusCode")) == "409":
                return
            raise

    def download(self, path, out):
        os.makedirs(os.path.dirname(out), exist_ok=True)
        self._http("GET", f"/storage/v1/object/authenticated/{BUCKET}/{path}", out_file=out)


# ---------------------------------------------------------------- files

_SHA = {}


def sha256(path):
    """sha256 of a file, cached by (path, size, mtime) in <APP_DIR>/sha_cache.json."""
    st = os.stat(path)
    key = f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}"
    cache_file = os.path.join(appinfo.APP_DIR, "sha_cache.json")
    if not _SHA:
        try:
            _SHA.update(json.load(open(cache_file, encoding="utf-8")))
        except (OSError, ValueError):
            _SHA["_"] = ""
    if key in _SHA:
        return _SHA[key]
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    _SHA[key] = h.hexdigest()
    try:
        os.makedirs(appinfo.APP_DIR, exist_ok=True)
        with open(cache_file + ".tmp", "w", encoding="utf-8") as f:
            json.dump(_SHA, f)
        os.replace(cache_file + ".tmp", cache_file)
    except OSError:
        pass
    return _SHA[key]


def mp3_for(audio):
    """The MP3 sent for an audio file: itself when it is an MP3 small enough, else a conversion cached in
    <APP_DIR>/mp3/<sha>.mp3 (libsndfile keeps the timing: the sync stays valid)."""
    if audio.lower().endswith(".mp3") and os.path.getsize(audio) <= MAX_MP3:
        return audio
    out = os.path.join(appinfo.APP_DIR, "mp3", sha256(audio)[:24] + ".mp3")
    if not os.path.exists(out):
        import separate
        import soundfile as sf
        os.makedirs(os.path.dirname(out), exist_ok=True)
        y = separate.load_audio(audio)
        sf.write(out + ".part.mp3", y.T, separate.SR, format="MP3")
        os.replace(out + ".part.mp3", out)
    return out


SCORE_TYPES = {".gp": "application/zip", ".gpx": "application/octet-stream", ".gp5": "application/octet-stream",
               ".gp4": "application/octet-stream", ".gp3": "application/octet-stream"}


# ---------------------------------------------------------------- playlists <-> library

def digest(lib, p):
    """What a local playlist holds (name, order, songs' titles, files, syncs), as one hash."""
    import align
    from library import status
    items = [p["name"]]
    for sid in lib.songs_of(p["id"]):
        s = lib.songs[sid]
        st = status(s)
        bars = align.load(s["score"], s["audio"]) if st["score"] and st["audio"] else None
        items.append([sid, s.get("title"), s.get("artist"), s.get("lyrics") or "", sha256(s["score"]) if st["score"] else None,
                      sha256(s["audio"]) if st["audio"] else None, bars])
        if s.get("loops"):  # only when set: digests made before loops existed stay valid
            items[-1].append(s["loops"])
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()


def push(cl, lib, pid, band=None, progress=print):
    """Uploads a local playlist to its band (or to `band`, first time): files then the playlist rows.
    Raises Conflict when the band's copy changed since this machine last saw it."""
    cl.check_version()
    import align
    from library import status
    p = lib.playlist(pid)
    link = p.get("cloud") or {}
    band = band or link.get("band")
    if not band:
        raise CloudError("no band for this playlist")
    songs = []
    for n, sid in enumerate(lib.songs_of(pid)):
        s = lib.songs[sid]
        st = status(s)
        progress(f"[{n + 1}] {s.get('title')}")
        e = {"position": n, "song_key": sid, "title": s.get("title"), "artist": s.get("artist"),
             "made_from": s.get("made_from"), "lyrics": s.get("lyrics") or None, "sync": None,
             "lyrics_lines": None, "loops": s.get("loops") or None}
        if st["score"]:
            ext = os.path.splitext(s["score"])[1].lower()
            e["score_file"], e["score_ext"] = f"{band}/{sha256(s['score'])}{ext}", ext
            cl.upload(e["score_file"], s["score"], SCORE_TYPES.get(ext, "application/octet-stream"))
        if st["audio"]:
            mp3 = mp3_for(s["audio"])
            e["audio_file"] = f"{band}/{sha256(mp3)}.mp3"
            # the original the MP3 came from (the uploader's own file): kept when this machine only has
            # the MP3 that was downloaded, so the uploader still recognises its file
            ca = s.get("cloud_audio") or {}
            e["audio_src_sha"] = ca["src"] if ca.get("file") == e["audio_file"] and ca.get("src") else sha256(s["audio"])
            s["cloud_audio"] = {"file": e["audio_file"], "src": e["audio_src_sha"]}
            cl.upload(e["audio_file"], mp3, "audio/mpeg")
            if st["score"]:
                e["sync"] = align.load(s["score"], s["audio"])
        if st["score"]:
            from library import timed_lyrics
            e["lyrics_lines"] = timed_lyrics(s)
        songs.append(e)
    r = cl.save_playlist(band, link.get("id"), p["name"], songs, link.get("rev"))
    p["cloud"] = {"band": band, "band_name": link.get("band_name"), "id": r["id"], "rev": r["rev"]}
    p["cloud"]["digest"] = digest(lib, p)
    lib.save()
    return p["cloud"]


def _safe(name):
    import re
    return re.sub(r'[<>:"/\\|?*]+', "_", name or "").strip(" .")[:40] or "song"


def apply(cl, lib, cp, root, progress=print):
    """Brings a band playlist (cloud_playlists row with its cloud_songs) into the library: the songs
    keep their key as library id (the uploader's own songs are recognised and keep their files), missing
    files are downloaded under <root>/<band>/<playlist>/, syncs restored. Returns the local playlist id."""
    import align
    band_name = (cp.get("bands") or {}).get("name") or "band"
    p = next((x for x in lib.playlists if (x.get("cloud") or {}).get("id") == cp["id"]), None)
    if p is None:
        p = lib.playlist(lib.new_playlist(cp["name"]))
    folder = os.path.join(root, _safe(band_name), _safe(cp["name"]))
    ids = []
    for e in sorted(cp.get("cloud_songs") or [], key=lambda x: x["position"]):
        sid = e["song_key"]
        progress(f"[{e['position'] + 1}] {e.get('title')}")
        s = lib.songs.get(sid)
        if s is None:
            lib.songs[sid] = s = {"title": e.get("title") or "?", "artist": "", "audio": None, "project": None,
                                  "score": None, "made_from": e.get("made_from"), "added": time.strftime("%Y-%m-%d")}
        s["title"], s["artist"] = e.get("title") or s.get("title"), e.get("artist") or ""
        s["lyrics"] = e.get("lyrics") or ""
        if "loops" in e:  # a server set up before loops existed has no such column: keep ours
            s["loops"] = e.get("loops") or []
        d = os.path.join(folder, f"{e['position'] + 1:02d} - {_safe(e.get('title'))}")
        if e.get("score_file"):
            want = e["score_file"].split("/")[-1].split(".")[0]
            if not (s.get("score") and os.path.exists(s["score"]) and sha256(s["score"]) == want):
                out = os.path.join(d, _safe(e.get("title")) + (e.get("score_ext") or ".gp"))
                if not (os.path.exists(out) and sha256(out) == want):
                    cl.download(e["score_file"], out)
                s["score"] = out
        if e.get("audio_file"):
            want = e["audio_file"].split("/")[-1].split(".")[0]
            mine = s.get("audio") and os.path.exists(s["audio"]) and sha256(s["audio"]) in (want, e.get("audio_src_sha"))
            if not mine:
                out = os.path.join(d, _safe(e.get("title")) + ".mp3")
                if not (os.path.exists(out) and sha256(out) == want):
                    cl.download(e["audio_file"], out)
                s["audio"] = out
            s["cloud_audio"] = {"file": e["audio_file"], "src": e.get("audio_src_sha")}
        if e.get("lyrics_lines") and s.get("score"):
            s["lyrics_lines"], s["lyrics_sha"] = e["lyrics_lines"], sha256(s["score"])
        if e.get("sync") and s.get("score") and s.get("audio"):
            align.save(s["score"], s["audio"], e["sync"])
        ids.append(sid)
    p["name"], p["songs"] = cp["name"], ids
    p["cloud"] = {"band": cp["band_id"], "band_name": band_name, "id": cp["id"], "rev": cp["rev"]}
    p["cloud"]["digest"] = digest(lib, p)
    lib.save()
    return p["id"]


def default_root():
    from library import default_import_dir
    return default_import_dir()


def sync(cl, lib, root=None, progress=print):
    """Two-way sync of the library with the user's bands. For every band playlist: new here -> added;
    changed on the band only -> applied; changed here only -> uploaded; changed on both -> the band's
    version is applied and the local one kept as a copy "<name> (mine)". A linked playlist deleted from
    the band is unlinked (kept locally). Returns (report lines, song ids to separate)."""
    root = root or default_root()
    report = []
    cl.check_version()  # an old version would send playlists without the newer fields (lyrics...)
    remote = {cp["id"]: cp for cp in cl.playlists()}
    my_bands = {b["id"] for b in cl.bands()}
    for p in list(lib.playlists):
        link = p.get("cloud")
        if not link or not link.get("id"):
            continue
        cp = remote.get(link["id"])
        if cp is None:
            if link["band"] in my_bands or not my_bands:
                p.pop("cloud")
                report.append(f"- {p['name']}: no longer shared with the band (kept here)")
            continue
        local_changed = digest(lib, p) != link.get("digest")
        remote_changed = cp["rev"] != link.get("rev")
        if local_changed and not remote_changed:
            try:
                push(cl, lib, p["id"], progress=progress)
                report.append(f"↑ {p['name']}: sent to {link.get('band_name') or 'the band'}")
            except Conflict:
                remote_changed = True
                cp = {x["id"]: x for x in cl.playlists()}.get(link["id"]) or cp
        if remote_changed:
            if local_changed:
                copy = lib.new_playlist(p["name"] + " (mine)")
                lib.playlist(copy)["songs"] = list(p["songs"])
                report.append(f"! {p['name']}: changed here and in the band: the band's version is kept, yours "
                              f"is in \"{p['name']} (mine)\"")
            apply(cl, lib, cp, root, progress)
            report.append(f"↓ {cp['name']}: updated")
    linked = {(p.get("cloud") or {}).get("id") for p in lib.playlists}
    for cid, cp in remote.items():
        if cid not in linked:
            apply(cl, lib, cp, root, progress)
            report.append(f"+ {cp['name']} ({(cp.get('bands') or {}).get('name')}): new band playlist")
    lib.save()
    from library import status
    todo = [sid for p in lib.playlists if p.get("cloud") for sid in lib.songs_of(p["id"])
            if status(lib.songs[sid])["audio"] and not status(lib.songs[sid])["stems"]]
    return report, list(dict.fromkeys(todo))
