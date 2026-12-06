"""A Guitar Pro file read for the player: gp7/dumpscore.mjs (alphaTab, any GP3-8 file) -> JSON, cached.

Positions are alphaTab ticks (960 per quarter). The timeline lists the bars in playing order (repeats
expanded); `sec(tick)` / `tick(sec)` convert along it with the score's tempo map or, when the file
has a backing track, its sync points. Audio time = score time + `offset`.
"""
import bisect, hashlib, json, os, zipfile

import numpy as np

import separate

QN = 960
DUMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gp7", "dumpscore.mjs")


def cache_path(path, ext):
    st, dump = os.stat(path), os.stat(DUMP)  # a newer dump script invalidates the cached JSON
    key = hashlib.sha1(f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}|{int(dump.st_mtime)}"
                       .encode()).hexdigest()[:16]
    d = os.path.join(separate.app_dir(), "scores")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, key + ext)


class Score:
    def __init__(self, path):
        self.path = path
        out = cache_path(path, ".json")
        if not os.path.exists(out):
            import exporter
            exporter.run_node("dumpscore.mjs", path, out)
        d = json.load(open(out, encoding="utf-8"))
        self.title, self.artist = d.get("title") or os.path.splitext(os.path.basename(path))[0], d.get("artist")
        self.bars, self.tracks, self.timeline = d["bars"], d["tracks"], d["timeline"]
        self.has_backing = d.get("backing", False)
        self.sync = d["sync"] or [[0, 0.0, d["tempo"]]]
        self._sync_ticks = [p[0] for p in self.sync]
        self._sync_secs = [p[1] for p in self.sync]
        self._starts = [m["start"] for m in self.timeline]
        self.offset = 0.0
        self.align = None
        self.length = self.sec(self.timeline[-1]["end"]) if self.timeline else 0.0

    def set_alignment(self, points):
        """points [[played bar index, audio seconds]] (align.py): bar starts at those times, linear inside
        a bar; None goes back to the tempo map."""
        if not points:
            self.align = None
        else:
            at = [self.timeline[k]["start"] for k, _ in points]
            secs = [s for _, s in points]
            k, s = points[-1]
            end = self.timeline[k]["end"]
            at.append(end)
            secs.append(s + self.tempo_sec(end) - self.tempo_sec(at[-2]))
            self.align = (np.array(at, float), np.array(secs, float))
        self.length = self.sec(self.timeline[-1]["end"]) if self.timeline else 0.0

    def sec(self, tick):
        """Absolute timeline tick -> seconds of score time (aligned on the audio when an alignment is set;
        audio time = this + offset)."""
        if self.align is not None:
            return float(np.interp(tick, *self.align))
        return self.tempo_sec(tick)

    def tick(self, sec):
        if self.align is not None:
            return float(np.interp(sec, self.align[1], self.align[0]))
        return self.tempo_tick(sec)

    def tempo_sec(self, tick):
        """Absolute timeline tick -> seconds from the score's own tempo map (or GP8 sync points)."""
        i = max(0, bisect.bisect_right(self._sync_ticks, tick) - 1)
        t, s, bpm = self.sync[i]
        return s + (tick - t) / QN * 60.0 / bpm

    def tempo_tick(self, sec):
        i = max(0, bisect.bisect_right(self._sync_secs, sec) - 1)
        t, s, bpm = self.sync[i]
        return t + (sec - s) * bpm / 60.0 * QN

    def locate(self, audio_sec):
        """Audio time -> (played bar index, master bar index, tick inside the bar) or None outside."""
        tk = self.tick(audio_sec - self.offset)
        k = bisect.bisect_right(self._starts, tk) - 1
        if k < 0 or tk >= self.timeline[-1]["end"]:
            return None
        m = self.timeline[k]
        return k, m["bar"], tk - m["start"]

    def bar_time(self, bar, frac=0.0, after=0.0):
        """Audio time of a point of a master bar (`frac` of its length), in its first occurrence played
        after `after`, else in its first occurrence."""
        occ = [m["start"] for m in self.timeline if m["bar"] == bar]
        if not occ:
            return 0.0
        tk = frac * self.bars[bar]["len"]
        times = [self.sec(st + tk) + self.offset for st in occ]
        return next((t for t, st in zip(times, occ) if self.sec(st) + self.offset >= after - 1e-6), times[0])

    def backing_audio(self):
        """The embedded GP8 audio track extracted to the cache, or None."""
        if not self.has_backing or not zipfile.is_zipfile(self.path):
            return None
        with zipfile.ZipFile(self.path) as z:
            assets = [n for n in z.namelist() if n.startswith("Content/Assets/") and not n.endswith("/")]
            if not assets:
                return None
            out = cache_path(self.path, os.path.splitext(assets[0])[1])
            if not os.path.exists(out):
                with open(out, "wb") as f:
                    f.write(z.read(assets[0]))
            return out
