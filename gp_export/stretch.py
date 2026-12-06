"""Streaming slow-down / speed-up without changing the pitch, and transposition, for the player.

Phase vocoder with identity phase locking (Laroche & Dolson), processed hop by hop ahead of the playhead on
every channel of every stem at once (the player keeps mixing the stems live with their gains):
- analysis frames at any (fractional) input position a, the instantaneous frequency measured against a
  frame HD samples earlier, so seeking or looping only resets the phases (no history to rebuild);
- synthesis hop HS, analysis hop HS / alpha with alpha = pitch ratio / speed; then, when transposing,
  the output is resampled by the pitch ratio (soxr) so the duration comes back to input / speed.
Every output block carries the audio time it plays (Engine maps the playhead back to song time).
"""
import numpy as np

N = 2048      # frame (46 ms at 44.1 kHz)
HS = N // 4   # synthesis hop
HD = HS       # phase difference distance for the instantaneous frequency
WIN = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N) / N)).astype(np.float32)
NORM = 1.5    # sum of hann^2 at 75 % overlap
OMEGA = (2 * np.pi * np.arange(N // 2 + 1) / N).astype(np.float64)


def princarg(x):
    return (x + np.pi) % (2 * np.pi) - np.pi


class Stretcher:
    """data: list of int16 [n, 2] (stems); speed: 0.25..2; semis: transposition in semitones."""

    def __init__(self, data, sr, speed=1.0, semis=0.0):
        self.data, self.sr = data, sr
        self.n = max((len(d) for d in data), default=0)
        self.C = 2 * len(data)
        self.set(speed, semis)
        self.reset(0)

    def set(self, speed, semis):
        self.speed = float(speed)
        self.semis = float(semis)
        self.ratio = 2.0 ** (self.semis / 12.0)
        self.alpha = self.ratio / self.speed
        self.ha = HS / self.alpha
        self._resampler()

    def _resampler(self):
        self.rs = None
        if abs(self.ratio - 1.0) > 1e-6:
            import soxr
            self.rs = soxr.ResampleStream(self.sr * self.ratio, self.sr, self.C, dtype="float32", quality="MQ")

    def reset(self, a):
        """Next frame at input sample a (seek, loop)."""
        self.a = float(max(0, a))
        self.phase = None
        self.ola = np.zeros((self.C, N), np.float32)
        self._resampler()

    def _frame(self, i):
        x = np.zeros((self.C, N), np.float32)
        for k, d in enumerate(self.data):
            a, b = max(0, i), min(len(d), i + N)
            if b > a:
                x[2 * k:2 * k + 2, a - i:b - i] = d[a:b].T
        return x * (WIN / 32767.0)

    def hop(self):
        """One synthesis hop: (audio time in s of these samples, float32 [m, C]) (m = HS, or about HS/ratio
        when transposing; can be 0 while the resampler fills)."""
        i = int(round(self.a))
        X1 = np.fft.rfft(self._frame(i), axis=1)
        mag, ph1 = np.abs(X1), np.angle(X1)
        if self.phase is None:
            synth = ph1
        else:
            X0 = np.fft.rfft(self._frame(i - HD), axis=1)
            inst = OMEGA + princarg(ph1 - np.angle(X0) - OMEGA * HD) / HD
            adv = self.phase + inst * HS
            # identity phase locking: every bin keeps its phase relation to its nearest peak
            B = mag.shape[1]
            idx = np.arange(B)
            pk = np.zeros_like(mag, bool)
            pk[:, 1:-1] = (mag[:, 1:-1] > mag[:, :-2]) & (mag[:, 1:-1] >= mag[:, 2:])
            left = np.maximum.accumulate(np.where(pk, idx, -1), axis=1)
            right = np.minimum.accumulate(np.where(pk, idx, 2 * B)[:, ::-1], axis=1)[:, ::-1]
            near = np.where((left >= 0) & ((idx - left) <= (right - idx)) | (right >= B), left, right)
            near = np.where(near < 0, idx, near)
            rows = np.arange(self.C)[:, None]
            synth = adv[rows, near] + ph1 - ph1[rows, near]
        self.phase = synth
        y = np.fft.irfft(mag * np.exp(1j * synth), n=N, axis=1).astype(np.float32) * WIN
        self.ola += y
        out = self.ola[:, :HS] / NORM
        self.ola = np.concatenate([self.ola[:, HS:], np.zeros((self.C, HS), np.float32)], axis=1)
        t = (self.a - 2 * self.ha + N / 2) / self.sr  # input time at the middle of the frames summed here
        self.a += self.ha
        block = np.ascontiguousarray(out.T)
        if self.rs is not None:
            block = self.rs.resample_chunk(block)
        return max(0.0, t), block

    def done(self):
        return self.a >= self.n + N
