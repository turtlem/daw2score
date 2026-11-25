"""Drum maps: drum-plugin MIDI note -> drum sound written in the score.

A sound is a General MIDI drum note (35-81), or one of the Guitar Pro 7/8 articulations that GM has
no note for (ids above 90, the same ids alphaTab and the .gp drum kit use): the .gp keeps them, the
.gp5 and MusicXML outputs fall back to their GM note (GM_EQUIV).

Map files (drum_maps/*.json, and the user's own in user_dir()):
    {"name": "...", "plugins": ["EZdrummer", ...], "map": {"40": {"gm": 91, "name": "Snare rimshot"}, ...}}
"plugins" = substrings of the FX names that select the map automatically; "gm" = the sound
(-1 = drop the note); notes not listed are kept as they are.
"""
import glob, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
BUILTIN_DIR = os.path.join(HERE, "drum_maps")
GM_MAP = os.path.join(BUILTIN_DIR, "general_midi.json")
DROP = -1

SOUNDS = {
    35: "Acoustic Kick", 36: "Kick", 37: "Snare side stick", 38: "Snare", 39: "Hand clap",
    40: "Electric snare", 41: "Low floor tom", 42: "Hi-hat closed", 43: "High floor tom",
    44: "Hi-hat pedal", 45: "Low tom", 46: "Hi-hat open", 47: "Low-mid tom", 48: "High-mid tom",
    49: "Crash 1", 50: "High tom", 51: "Ride", 52: "China", 53: "Ride bell", 54: "Tambourine",
    55: "Splash", 56: "Cowbell", 57: "Crash 2", 58: "Vibraslap", 59: "Ride 2 (edge)",
    60: "Bongo high", 61: "Bongo low", 62: "Conga high mute", 63: "Conga high", 64: "Conga low",
    65: "Timbale high", 66: "Timbale low", 67: "Agogo high", 68: "Agogo low", 69: "Cabasa",
    70: "Maracas", 71: "Whistle short", 72: "Whistle long", 73: "Guiro short", 74: "Guiro long",
    75: "Claves", 76: "Woodblock high", 77: "Woodblock low", 78: "Cuica mute", 79: "Cuica open",
    80: "Triangle mute", 81: "Triangle open",
    91: "Snare rimshot", 92: "Hi-hat half open", 93: "Ride edge", 94: "Ride choke",
    95: "Splash choke", 96: "China choke", 97: "Crash 1 choke", 98: "Crash 2 choke",
}
GM_EQUIV = {91: 38, 92: 46, 93: 51, 94: 51, 95: 55, 96: 52, 97: 49, 98: 57}
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def note_name(n):
    """MIDI note -> name with middle C = C3 (REAPER's and most drum plugins' convention)."""
    return f"{NOTE_NAMES[n % 12]}{n // 12 - 2}"


def to_gm(sound):
    return GM_EQUIV.get(sound, sound)


def user_dir():
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support/daw2score")
    else:
        base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "daw2score")
    return os.path.join(base, "drum_maps")


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load(path):
    """-> {plugin note: sound} (sound = DROP to drop the note)."""
    return {int(k): int(v["gm"]) for k, v in read(path).get("map", {}).items()}


def available():
    """-> [(name, path, plugins)]: the user's maps first, then the built-in ones."""
    out = []
    for d in (user_dir(), BUILTIN_DIR):
        for p in sorted(glob.glob(os.path.join(d, "*.json"))):
            try:
                j = read(p)
            except (OSError, ValueError):
                continue
            out.append((j.get("name") or os.path.splitext(os.path.basename(p))[0], p, j.get("plugins", [])))
    return out


def auto(fx, project_fx=""):
    """The map for a track whose FX chain is `fx` (one string): the first map naming one of its
    plugins; else one naming a plugin anywhere in the project (`project_fx`: MIDI often goes through
    a send or a folder to the track hosting the drum plugin); else General MIDI."""
    maps = available()
    for chain in (fx, project_fx):
        low = (chain or "").lower()
        for _, p, plugins in maps:
            if any(s.lower() in low for s in plugins):
                return p
    return GM_MAP


def resolve(drum_map, fx, project_fx=""):
    """drum_map: a map path, or None / "auto" (chosen from the plugins, see auto)."""
    return auto(fx, project_fx) if drum_map in (None, "", "auto") else drum_map


def is_drum_track(t):
    """A MIDI track that plays drums, guessed from the project (REAPER drum mode), name or plugins."""
    return bool(t.get("drums")) or "drum" in t["name"].lower() or "batterie" in t["name"].lower() \
        or "drum" in (t.get("fx") or "").lower()


def save(path, name, plugins, mapping):
    """mapping: {plugin note: sound}."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    j = {"name": name, "plugins": list(plugins),
         "_about": "Drum map made in daw2score: plugin MIDI note -> drum sound (see gp_export/drummap.py).",
         "map": {str(k): {"gm": v, "name": SOUNDS.get(v, "dropped" if v == DROP else f"note {v}")}
                 for k, v in sorted(mapping.items())}}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(j, f, indent=1, ensure_ascii=False)
