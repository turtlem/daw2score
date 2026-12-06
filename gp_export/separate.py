"""Source separation for the player: Demucs htdemucs_6s (MIT) exported to ONNX, run with onnxruntime and
numpy (the STFT/iSTFT and the overlap-add chunking of demucs.apply are done here, no torch).
Stems: drums, bass, other, vocals, guitar, piano; cached as FLAC per audio file.

    uv run python gp_export/separate.py <audio> [out_dir]

The model (htdemucs_6s.onnx + .json) is made once with packaging/export_demucs.py; it is looked for in
gp_export/models, then <APP_DIR>/models.
"""
import hashlib, json, os, sys, time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = "htdemucs_6s.onnx"
SR = 44100


def app_dir():
    import appinfo
    return appinfo.APP_DIR


def model_path():
    for d in (os.path.join(HERE, "models"), os.path.join(app_dir(), "models")):
        p = os.path.join(d, MODEL)
        if os.path.exists(p) and os.path.exists(p + ".json"):
            return p
    return None


def load_audio(path):
    """-> float32 [2, N] at 44.1 kHz (mono duplicated, other rates resampled)."""
    import soundfile as sf
    wav, sr = sf.read(path, dtype="float32", always_2d=True)  # libsndfile >= 1.1 reads mp3 too
    if wav.shape[1] == 1:
        wav = np.repeat(wav, 2, axis=1)
    wav = wav[:, :2]
    if sr != SR:
        import soxr
        wav = soxr.resample(wav, sr, SR)
    return np.ascontiguousarray(wav.T, dtype=np.float32)


class Separator:
    def __init__(self, path=None, threads=0):
        import onnxruntime as ort
        path = path or model_path()
        if not path:
            raise SystemExit(f"separation model {MODEL} not found (gp_export/models or {app_dir()}/models)")
        cfg = json.load(open(path + ".json", encoding="utf-8"))
        self.sources, self.sr = cfg["sources"], cfg["samplerate"]
        self.L, self.nfft, self.hop = cfg["segment_samples"], cfg["nfft"], cfg["hop"]
        so = ort.SessionOptions()
        if threads:
            so.intra_op_num_threads = threads
        self.sess = ort.InferenceSession(path, so, providers=["CPUExecutionProvider"])
        n = np.arange(self.nfft)
        self.win = (0.5 - 0.5 * np.cos(2 * np.pi * n / self.nfft)).astype(np.float32)  # periodic hann

    def _stft(self, x):  # torch.stft(center=True, reflect, normalized=True, onesided)
        nfft, hop = self.nfft, self.hop
        x = np.pad(x, [(0, 0)] * (x.ndim - 1) + [(nfft // 2, nfft // 2)], mode="reflect")
        nfr = 1 + (x.shape[-1] - nfft) // hop
        idx = np.arange(nfft)[None, :] + hop * np.arange(nfr)[:, None]
        z = np.fft.rfft(x[..., idx] * self.win, axis=-1) / np.sqrt(nfft)
        return np.swapaxes(z, -1, -2)  # [..., freqs, frames]

    def _istft(self, z, length):
        nfft, hop = self.nfft, self.hop
        frames = np.fft.irfft(np.swapaxes(z, -1, -2) * np.sqrt(nfft), n=nfft, axis=-1) * self.win
        nfr = frames.shape[-2]
        out_len = nfft + hop * (nfr - 1)
        y = np.zeros(frames.shape[:-2] + (out_len,), np.float64)
        wsum = np.zeros(out_len, np.float64)
        w2 = self.win.astype(np.float64) ** 2
        for k in range(nfr):
            y[..., k * hop:k * hop + nfft] += frames[..., k, :]
            wsum[k * hop:k * hop + nfft] += w2
        y = (y / np.where(wsum > 1e-11, wsum, 1.0))[..., nfft // 2:]
        if y.shape[-1] < length:
            y = np.pad(y, [(0, 0)] * (y.ndim - 1) + [(0, length - y.shape[-1])])
        return y[..., :length]

    def _spec(self, x):  # HTDemucs._spec
        hl = self.hop
        le = int(np.ceil(x.shape[-1] / hl))
        pad = hl // 2 * 3
        x = np.pad(x, [(0, 0)] * (x.ndim - 1) + [(pad, pad + le * hl - x.shape[-1])], mode="reflect")
        return self._stft(x)[..., :-1, :][..., 2:2 + le]

    def _ispec(self, z, length):  # HTDemucs._ispec
        hl = self.hop
        z = np.pad(z, [(0, 0)] * (z.ndim - 2) + [(0, 1), (2, 2)])
        pad = hl // 2 * 3
        x = self._istft(z, hl * int(np.ceil(length / hl)) + 2 * pad)
        return x[..., pad:pad + length]

    def _segment(self, mix):
        """mix [2, L] -> [S, 2, L]"""
        z = self._spec(mix)  # [2, F, T] complex
        spec = np.stack([z.real, z.imag], axis=1).reshape(1, 4, z.shape[-2], z.shape[-1]).astype(np.float32)
        x, xt = self.sess.run(None, {"mix": mix[None].astype(np.float32), "spec": spec})
        S = x.shape[1]
        x = x[0].reshape(S, 2, 2, x.shape[-2], x.shape[-1])
        return self._ispec(x[:, :, 0] + 1j * x[:, :, 1], self.L) + xt[0]

    def stream(self, wav, sink, overlap=0.25, progress=None):
        """Separate wav [2, N] (at self.sr) chunk by chunk, calling sink(block) with consecutive finished
        blocks float32 [S, 2, n] covering the N samples in order. Memory stays O(segment) besides the
        input, whatever the length (demucs.apply: chunks centred in L samples, triangular overlap-add).
        progress(done, total) may raise to cancel."""
        N, L = wav.shape[-1], self.L
        ref = wav.mean(0, dtype=np.float64)
        mean, std = float(ref.mean()), float(ref.std()) + 1e-8
        del ref
        stride = int((1 - overlap) * L)
        weight = np.concatenate([np.arange(1, L // 2 + 1), np.arange(L - L // 2, 0, -1)]).astype(np.float64)
        weight /= weight.max()
        S = len(self.sources)
        acc, wacc, base = np.zeros((S, 2, L)), np.zeros(L), 0  # accumulator for samples [base, base + L)

        def flush(n):
            nonlocal acc, wacc, base
            if n <= 0:
                return
            sink(((acc[..., :n] / wacc[:n]) * std + mean).astype(np.float32))
            acc = np.concatenate([acc[..., n:], np.zeros((S, 2, n))], axis=-1)
            wacc = np.concatenate([wacc[n:], np.zeros(n)])
            base += n
        offsets = list(range(0, N, stride))
        for k, off in enumerate(offsets):
            flush(off - base)  # everything before this chunk is final
            chunk_len = min(L, N - off)
            delta = L - chunk_len
            start = off - delta // 2
            seg = np.zeros((2, L), np.float32)
            a, b = max(start, 0), min(start + L, N)
            seg[:, a - start:b - start] = (wav[:, a:b] - mean) / std
            y = self._segment(seg)[..., delta // 2:delta // 2 + chunk_len]
            acc[..., :chunk_len] += weight[:chunk_len] * y
            wacc[:chunk_len] += weight[:chunk_len]
            if progress:
                progress(k + 1, len(offsets))
        flush(N - base)

    def separate(self, wav, overlap=0.25, progress=None):
        """wav [2, N] at self.sr -> {source: float32 [2, N]} (in memory: for short audio)."""
        blocks = []
        self.stream(np.asarray(wav, np.float32), blocks.append, overlap, progress)
        out = np.concatenate(blocks, axis=-1)
        return {s: out[i] for i, s in enumerate(self.sources)}


def cache_dir(audio):
    """<audio dir>/gp_export_cache/stems/<name> (next to the audio, like the export caches), else in
    <APP_DIR>/stems when that folder is not writable."""
    st = os.stat(audio)
    key = hashlib.sha1(f"{os.path.abspath(audio)}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:8]
    name = os.path.splitext(os.path.basename(audio))[0][:40].strip() + "-" + key
    d = os.path.join(os.path.dirname(os.path.abspath(audio)), "gp_export_cache", "stems")
    try:
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, name)
    except OSError:
        return os.path.join(app_dir(), "stems", name)


def cached(audio, out_dir=None):
    """The cached stems of an audio file {source: path}, or None when it was not separated yet."""
    d = out_dir or cache_dir(audio)
    try:
        m = json.load(open(os.path.join(d, "stems.json"), encoding="utf-8"))
        paths = {s: os.path.join(d, f) for s, f in m["stems"].items()}
        return paths if all(os.path.exists(p) for p in paths.values()) else None
    except (OSError, ValueError, KeyError):
        return None


def stems(audio, out_dir=None, progress=None):
    """Separated stems of an audio file, from the cache when present: {source: FLAC path}."""
    import soundfile as sf
    d = out_dir or cache_dir(audio)
    meta = os.path.join(d, "stems.json")
    done = cached(audio, d)
    if done:
        return done
    sep = Separator()
    wav = load_audio(audio)
    t0 = time.time()
    os.makedirs(d, exist_ok=True)
    files = {s: f"{s}.flac" for s in sep.sources}
    if os.path.exists(meta):
        os.remove(meta)  # stems.json is written last: it marks a complete set
    outs = [sf.SoundFile(os.path.join(d, files[s]), "w", SR, 2, "PCM_24") for s in sep.sources]
    try:
        def sink(block):  # [S, 2, n]
            for f, y in zip(outs, block):
                f.write(np.clip(y.T, -1, 1))
        sep.stream(wav, sink, progress=progress)
    finally:
        for f in outs:
            f.close()
    json.dump({"source": os.path.abspath(audio), "model": MODEL, "stems": files,
               "seconds": round(time.time() - t0, 1)}, open(meta, "w", encoding="utf-8"), indent=1)
    return {s: os.path.join(d, f) for s, f in files.items()}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    t = time.time()
    r = stems(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None,
              progress=lambda k, n: print(f"\rseparating {k}/{n}", end="", flush=True))
    print(f"\n{len(r)} stems in {os.path.dirname(next(iter(r.values())))} ({time.time() - t:.0f}s)")
