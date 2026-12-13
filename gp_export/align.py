"""Automatic alignment of a Guitar Pro score on a recording (a commercial track, a live take...).

Features on one frame grid (46 ms): onset envelopes of drums / bass / other pitched instruments and a
chroma vector, computed from the separated stems for the audio and from the notes for the score (score
seconds from its tempo map). Two DTW passes: coarse (0.5 s blocks, full matrix) then fine (46 ms, in a
band of +-BAND s around the coarse path). Result: the audio time of every played bar start, saved as
JSON next to the stems and used by score.Score.set_alignment.

    uv run python gp_export/align.py <score.gp> <audio>
"""
import json, os, sys, time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import separate
from score import QN, Score

SR = 22050
HOP = 1024               # 46 ms frames
COARSE = 11              # frames per coarse block (0.51 s)
BAND = 3.0               # s, fine pass search radius around the coarse path
W_CHROMA, W_ONSET = 1.0, 1.0
KINDS = ("drums", "bass", "pitched")


def track_kind(t):
    if t["percussion"]:
        return "drums"
    tun = t["tuning"]
    name = (t["name"] or "").lower()
    if any(k in name for k in ("bass", "basse", "bajo")) or (tun and max(tun) <= 50):
        return "bass"
    return "pitched"


def score_notes(sc):
    """[(kind, start s, end s, midi pitch or None)] in score seconds, ties merged into their first note."""
    out = []
    for tr in sc.tracks:
        if tr.get("virtual"):
            continue
        kind = track_kind(tr)
        tun = tr["tuning"]
        capo = tr.get("capo") or 0
        for m in sc.timeline:
            bar = tr["bars"][m["bar"]] if m["bar"] < len(tr["bars"]) else []
            for voice in bar:
                for bt in voice:
                    if bt["rest"] or not bt["notes"]:
                        continue
                    a = sc.tempo_sec(m["start"] + bt["pos"])
                    b = sc.tempo_sec(m["start"] + bt["pos"] + bt["len"])
                    for n in bt["notes"]:
                        if n.get("tie"):
                            continue
                        if kind == "drums":
                            out.append((kind, a, b, None))
                        elif tun and 1 <= n["s"] <= len(tun):
                            out.append((kind, a, b, tun[len(tun) - n["s"]] + n["f"] + capo))
    return out


def _norm_onset(x, frames_per_s):
    """Log-compressed onset envelope scaled by a running high percentile (10 s), clipped to [0, 1]."""
    x = np.log1p(np.maximum(x, 0) * 10)
    w = int(10 * frames_per_s)
    pad = np.pad(x, (w // 2, w // 2), mode="edge")
    ref = np.array([np.percentile(pad[i:i + w], 95) for i in range(0, len(x), max(1, w // 8))])
    ref = np.interp(np.arange(len(x)), np.arange(len(ref)) * max(1, w // 8), ref)
    return np.clip(x / np.maximum(ref, 1e-3), 0, 1)


def _chroma_norm(c):
    n = np.linalg.norm(c, axis=0, keepdims=True)
    c = c / np.maximum(n, 1e-6)
    c[:, n[0] < 1e-6] = 1 / np.sqrt(12)  # silence: flat
    return c


def score_features(sc, n_frames=None):
    """[3 + 12, T] onset envelopes + chroma of the score on the frame grid (score time)."""
    fps = SR / HOP
    notes = score_notes(sc)
    T = n_frames or int(sc.tempo_sec(sc.timeline[-1]["end"]) * fps) + 2
    ons = np.zeros((3, T))
    chroma = np.zeros((12, T))
    for kind, a, b, p in notes:
        i = int(a * fps)
        if i < T:
            ons[KINDS.index(kind), i] += 1
        if p is not None:
            j = min(T, max(i + 1, int(b * fps)))
            chroma[p % 12, i:j] += 1.0 / (1 + 0.5 * (KINDS.index(kind) == 1))
    k = np.exp(-np.arange(6) / 1.5)  # decay like an onset envelope
    for c in range(3):
        ons[c] = np.convolve(ons[c], k)[:T]
        ons[c] = np.clip(ons[c] / max(np.percentile(ons[c][ons[c] > 0], 95) if (ons[c] > 0).any() else 1, 1e-6), 0, 1)
    return np.vstack([ons, _chroma_norm(chroma)])


def audio_features(stems):
    """Same features from the separated stems ({name: path}); a single "mix" key works too (worse)."""
    import librosa, soundfile as sf, soxr

    def load(p):
        y, sr = sf.read(p, dtype="float32", always_2d=True)
        return soxr.resample(y.mean(1), sr, SR)
    fps = SR / HOP
    ys = {k: load(p) for k, p in stems.items()}
    N = max(len(y) for y in ys.values())
    ys = {k: np.pad(y, (0, N - len(y))) for k, y in ys.items()}
    if "mix" in ys:
        mix = ys["mix"]
        src = {"drums": mix, "bass": mix, "pitched": mix}
        harm = mix
    else:
        src = {"drums": ys["drums"], "bass": ys["bass"],
               "pitched": sum(ys[k] for k in ("guitar", "piano", "other") if k in ys)}
        harm = src["pitched"] + ys["bass"]
    ons = [_norm_onset(librosa.onset.onset_strength(y=src[k], sr=SR, hop_length=HOP), fps) for k in KINDS]
    T = min(len(o) for o in ons)
    chroma = librosa.feature.chroma_stft(y=harm, sr=SR, hop_length=HOP, n_fft=4096)[:, :T]
    return np.vstack([np.array([o[:T] for o in ons]), _chroma_norm(chroma)])


def _cost(X, Y):
    """X [D, n], Y [D, m] -> [n, m]: onset distance + chroma cosine distance."""
    on = np.sqrt(((X[:3, :, None] - Y[:3, None, :]) ** 2).sum(0) / 3)
    ch = 1 - X[3:].T @ Y[3:]
    return W_ONSET * on + W_CHROMA * ch


def _dtw_full(C):
    import librosa
    _, wp = librosa.sequence.dtw(C=C)
    return wp[::-1]


def _dtw_band(X, Y, center, radius):
    """DTW restricted to |j - center[i]| <= radius; cost computed on the fly."""
    import numba

    @numba.njit(cache=False)
    def run(X, Y, center, radius, wo, wc):
        D_, n = X.shape
        m = Y.shape[1]
        W = 2 * radius + 1
        D = np.full((n, W), np.inf)
        lo = np.empty(n, np.int64)
        for i in range(n):
            lo[i] = center[i] - radius
        for i in range(n):
            for w in range(W):
                j = lo[i] + w
                if j < 0 or j >= m:
                    continue
                on = 0.0
                for d in range(3):
                    t = X[d, i] - Y[d, j]
                    on += t * t
                ch = 0.0
                for d in range(3, D_):
                    ch += X[d, i] * Y[d, j]
                c = wo * np.sqrt(on / 3) + wc * (1 - ch)
                best = np.inf
                if i == 0:
                    if j == max(0, lo[0]):
                        best = 0.0
                    elif w > 0:
                        best = D[i, w - 1]
                else:
                    # (i-1, j-1), (i-1, j), (i, j-1)
                    wp = j - 1 - lo[i - 1]
                    if 0 <= wp < W and D[i - 1, wp] < best:
                        best = D[i - 1, wp]
                    wp = j - lo[i - 1]
                    if 0 <= wp < W and D[i - 1, wp] < best:
                        best = D[i - 1, wp]
                    if w > 0 and D[i, w - 1] < best:
                        best = D[i, w - 1]
                D[i, w] = c + best
        # backtrack from the best end cell of the last row
        path_i = np.empty(n + m, np.int64)
        path_j = np.empty(n + m, np.int64)
        i = n - 1
        w = 0
        bv = np.inf
        for ww in range(W):
            if D[i, ww] < bv:
                bv = D[i, ww]
                w = ww
        wl = m - 1 - lo[i]
        if 0 <= wl < W and D[i, wl] < np.inf:
            w = wl
        j = lo[i] + w
        k = 0
        while True:
            path_i[k] = i
            path_j[k] = j
            k += 1
            if i == 0:
                break
            best = np.inf
            ni, nj = i, j
            wp = j - 1 - lo[i - 1]
            if 0 <= wp < W and D[i - 1, wp] < best:
                best = D[i - 1, wp]
                ni, nj = i - 1, j - 1
            wp = j - lo[i - 1]
            if 0 <= wp < W and D[i - 1, wp] < best:
                best = D[i - 1, wp]
                ni, nj = i - 1, j
            w0 = j - lo[i]
            if w0 > 0 and D[i, w0 - 1] < best:
                best = D[i, w0 - 1]
                ni, nj = i, j - 1
            i, j = ni, nj
        return path_i[:k][::-1], path_j[:k][::-1]
    pi, pj = run(np.ascontiguousarray(X, np.float64), np.ascontiguousarray(Y, np.float64),
                 np.ascontiguousarray(center, np.int64), int(radius), W_ONSET, W_CHROMA)
    return np.stack([pi, pj], 1)


def _blocks(F, k):
    T = F.shape[1] // k * k
    B = F[:, :T].reshape(F.shape[0], -1, k).mean(2)
    B[3:] = _chroma_norm(B[3:])
    return B


def align(sc, stems, progress=print):
    """-> [[played bar index, audio seconds], ...] for every played bar start."""
    fps = SR / HOP
    t0 = time.time()
    progress("analysing the audio…")
    A = audio_features(stems)
    S = score_features(sc)
    progress(f"features: score {S.shape[1]} frames, audio {A.shape[1]} frames ({time.time() - t0:.0f}s)")
    Sb, Ab = _blocks(S, COARSE), _blocks(A, COARSE)
    coarse = _dtw_full(_cost(Sb, Ab))
    # coarse path -> audio frame centre for every fine score frame
    cs = coarse[:, 0] * COARSE + COARSE / 2
    ca = coarse[:, 1] * COARSE + COARSE / 2
    _, first = np.unique(cs, return_index=True)
    centre = np.interp(np.arange(S.shape[1]), cs[first], ca[first]).astype(np.int64)
    centre = np.clip(centre, 0, A.shape[1] - 1)
    progress(f"coarse alignment done ({time.time() - t0:.0f}s)")
    path = _dtw_band(S, A, centre, int(BAND * fps))
    progress(f"fine alignment done ({time.time() - t0:.0f}s)")
    # score frame -> its best matching audio frame along the path (not the mean: a frame held over a
    # lead-in or a pause would be dragged into it)
    s_idx, a_idx = path[:, 0], path[:, 1]
    c = (W_ONSET * np.sqrt(((S[:3, s_idx] - A[:3, a_idx]) ** 2).sum(0) / 3)
         + W_CHROMA * (1 - (S[3:, s_idx] * A[3:, a_idx]).sum(0)))
    best = {}
    for si, ai, ci in zip(s_idx, a_idx, c):
        if si not in best or ci < best[si][1]:
            best[si] = (ai, ci)
    frames = np.arange(S.shape[1])
    ks = np.array(sorted(best))
    amap = np.interp(frames, ks, np.maximum.accumulate(np.array([best[k][0] for k in ks], float)))
    out = []
    last = -1.0
    for k, m in enumerate(sc.timeline):
        t = float(np.interp(sc.tempo_sec(m["start"]) * fps, frames, amap)) / fps
        t = max(t, last + 0.05)
        out.append([k, round(t, 3)])
        last = t
    if len(out) >= 3:  # the first bar has no context before it: continue the tempo of the next bar back
        tl = sc.timeline
        d0 = sc.tempo_sec(tl[1]["start"]) - sc.tempo_sec(tl[0]["start"])
        d1 = sc.tempo_sec(tl[2]["start"]) - sc.tempo_sec(tl[1]["start"])
        if d1 > 0:
            out[0][1] = round(max(0.0, out[1][1] - d0 * (out[2][1] - out[1][1]) / d1), 3)
    return out


def _onsets(stems):
    """{kind: sorted onset times (s)} detected in the stems (hop 256: 12 ms)."""
    import librosa, soundfile as sf, soxr

    def load(keys):
        ys = []
        for k in keys:
            if k in stems:
                y, sr = sf.read(stems[k], dtype="float32", always_2d=True)
                ys.append(soxr.resample(y.mean(1), sr, SR))
        if not ys:
            return None
        n = max(len(y) for y in ys)
        return sum(np.pad(y, (0, n - len(y))) for y in ys)
    groups = {"drums": ["drums"], "bass": ["bass"], "pitched": ["guitar", "piano", "other"]}
    if "mix" in stems:
        groups = {k: ["mix"] for k in groups}
    out = {}
    for kind, keys in groups.items():
        y = load(keys)
        out[kind] = (librosa.onset.onset_detect(y=y, sr=SR, hop_length=256, units="time", backtrack=False)
                     if y is not None else np.zeros(0))
    return out


def _hits(sc):
    """{kind: sorted unique absolute ticks of note onsets}"""
    out = {k: set() for k in KINDS}
    for tr in sc.tracks:
        if tr.get("virtual"):
            continue
        kind = track_kind(tr)
        for m in sc.timeline:
            for v in (tr["bars"][m["bar"]] if m["bar"] < len(tr["bars"]) else []):
                for bt in v:
                    if bt["notes"] and not bt["rest"] and not all(n.get("tie") for n in bt["notes"]):
                        out[kind].add(m["start"] + bt["pos"])
    return {k: np.array(sorted(v), float) for k, v in out.items()}


def _near(on, t, tol):
    if not len(on) or not len(t):
        return np.zeros(len(t), bool)
    i = np.clip(np.searchsorted(on, t), 1, len(on) - 1)
    return np.minimum(np.abs(on[i] - t), np.abs(on[i - 1] - t)) <= tol


def refine(sc, points, onsets, radius=0.08, win=4, tol=0.03):
    """Per bar time shift (|shift| <= radius) that puts the most score onsets of bars k-win..k+win on
    detected onsets of the same instrument kind; median-smoothed. Fixes the frame lag of the DTW."""
    hits = _hits(sc)
    kinds = [k for k in KINDS if len(hits[k]) and len(onsets.get(k, ()))]
    if "drums" in kinds:
        kinds = ["drums", "bass"] if "bass" in kinds else ["drums"]  # the clearest attacks
    sc.set_alignment(points)
    times = {k: np.array([sc.sec(t) for t in hits[k]]) for k in kinds}
    starts = np.array([sc.timeline[k]["start"] for k, _ in points] + [sc.timeline[-1]["end"]], float)
    bar_of = {k: np.searchsorted(starts, hits[k], side="right") - 1 for k in kinds}
    shifts = np.arange(-radius, radius + 1e-9, 0.005)
    n = len(points)
    score = np.zeros((n, len(shifts)))  # per bar: matched onsets for each shift
    for k in kinds:
        for j, d in enumerate(shifts):
            ok = _near(onsets[k], times[k] + d, tol)
            score[:, j] += np.bincount(bar_of[k][ok], minlength=n + 1)[:n]
    best = np.zeros(n)
    csum = np.vstack([np.zeros(len(shifts)), np.cumsum(score, 0)])
    for i in range(n):
        a, b = max(0, i - win), min(n, i + win + 1)
        tot = csum[b] - csum[a]
        best[i] = shifts[int(np.argmax(tot))] if tot.max() > 0 else 0.0
    from scipy.signal import medfilt
    best = medfilt(best, 5)
    out, last = [], -1.0
    for (k, t), d in zip(points, best):
        t = max(t + d, last + 0.05)
        out.append([k, round(float(t), 3)])
        last = t
    return out


def straighten(sc, points, onsets, tol=0.03, log=print):
    """A song played at the score's own tempo (recorded to a click): the bar times are put on a straight
    line (audio = slope * score tempo time + offset) fitted robustly to the DTW points, slope and offset then
    tuned on the attacks. Kept only when it puts at least as many score onsets on detected attacks as the
    DTW (a live, drifting performance keeps the DTW). On a song recorded to a click (11/8, 131 bars) the
    DTW alone was 110 ms off the click in median (up to 1.6 s)."""
    t = np.array([sc.tempo_sec(sc.timeline[k]["start"]) for k, _ in points])
    a = np.array([s for _, s in points])
    if len(t) < 8:
        return points
    keep = np.ones(len(t), bool)
    for lim in (None, 0.4, 0.2, 0.2):
        m, c = np.polyfit(t[keep], a[keep], 1)
        res = np.abs(a - (m * t + c))
        keep = res < (lim if lim else max(0.4, float(np.median(res)) * 3))
        if keep.sum() < 4:
            return points
    if keep.mean() < 0.6 or not 0.8 < m < 1.25:
        return points
    hits = _hits(sc)
    kinds = ["drums"] if len(hits["drums"]) and len(onsets.get("drums", ())) else \
        [k for k in KINDS if len(hits[k]) and len(onsets.get(k, ()))]
    if not kinds:
        return points
    ts = {k: np.array([sc.tempo_sec(x) for x in hits[k]]) for k in kinds}
    n_hits = sum(len(ts[k]) for k in kinds)

    def fit(mm, cc):
        return sum(int(_near(onsets[k], mm * ts[k] + cc, tol).sum()) for k in kinds) / n_hits
    best = (fit(m, c), m, c)
    for mm in m * (1 + np.arange(-0.003, 0.0031, 0.0005)):
        mid = float(np.median(a[keep] - mm * t[keep]))
        for cc in mid + np.arange(-0.15, 0.1501, 0.005):
            best = max(best, (fit(mm, cc), mm, cc))
    f_line, m, c = best
    sc.set_alignment(points)
    f_dtw = onset_fit(sc, onsets, tol)
    log(f"steady tempo check: {keep.mean():.0%} of the bars on a line; onsets on attacks: line {f_line:.0%}, "
        f"bar by bar {f_dtw:.0%}")
    if f_line < f_dtw - 0.01:
        return points
    return [[k, round(float(m * tk + c), 3)] for (k, _), tk in zip(points, t)]


def onset_fit(sc, onsets, tol=0.03):
    """Share of the score's drum hits (else all notes) that land within tol s of a detected onset of the
    same kind, with the score's current timing: a quality check."""
    hits = _hits(sc)
    kinds = ["drums"] if len(hits["drums"]) and len(onsets.get("drums", ())) else list(KINDS)
    ok = np.concatenate([_near(onsets[k], np.array([sc.sec(t) + sc.offset for t in hits[k]]), tol)
                         for k in kinds])
    return float(ok.mean()) if len(ok) else 0.0


def sync_path(score_path, audio):
    d = os.path.join(os.path.dirname(separate.cache_dir(audio)), "..", "sync")
    return os.path.normpath(os.path.join(d, os.path.splitext(os.path.basename(score_path))[0] + "-" +
                                         os.path.basename(separate.cache_dir(audio)) + ".json"))


def save(score_path, audio, points):
    p = sync_path(score_path, audio)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    json.dump({"score": os.path.abspath(score_path), "audio": os.path.abspath(audio), "bars": points},
              open(p, "w", encoding="utf-8"))
    return p


def load(score_path, audio):
    try:
        return json.load(open(sync_path(score_path, audio), encoding="utf-8"))["bars"]
    except (OSError, ValueError, KeyError):
        return None


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    sc = Score(sys.argv[1])
    st = separate.stems(sys.argv[2], progress=lambda k, n: print(f"\rseparating {k}/{n}", end="", flush=True))
    on = _onsets(st)
    print(f"onsets within 30 ms, tempo map only: {onset_fit(sc, on):.0%}")
    pts = align(sc, st)
    sc.set_alignment(pts)
    print(f"onsets within 30 ms, DTW: {onset_fit(sc, on):.0%}")
    pts = refine(sc, pts, on)
    sc.set_alignment(pts)
    print(f"onsets within 30 ms, refined: {onset_fit(sc, on):.0%}")
    print("saved", save(sys.argv[1], sys.argv[2], pts))
