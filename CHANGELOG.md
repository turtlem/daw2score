# Changelog

Versions follow `MAJOR.MINOR.PATCH` (semantic versioning; 0.x while the project is young).

## Unreleased

- Drums in `.gp` files now play and display the right instruments in Guitar Pro 7/8 (kick, snare, hi-hat,
  toms, cymbals were read as bongos, congas, agogos...): the converter wrote General MIDI numbers where
  Guitar Pro expects positions in the drum kit's sound list. `.gp5` and MusicXML were not affected.
- Drum maps for any drum plugin: chosen automatically from the plugin on the track (Toontrack map for
  EZdrummer / Superior Drummer, General MIDI otherwise), and *Edit…* in the Output tab lists the notes the
  drum tracks play so each one can be given a Guitar Pro sound (or dropped) and saved as a map for that plugin.
  Notes missing from the map are reported in the log.
- Snare rimshots, ride edge, hi-hat half open and cymbal chokes use Guitar Pro's own articulations in `.gp`
  (the Toontrack map now writes rimshot and ride edge this way instead of "electric snare" / "ride 2").
- Export window: ticking *Chords* on a guitar gives it the *Guitar (chords)* role (a chord tab), and an export
  with tracks ticked in *Chords* but no chord track is refused with an explanation (the chords were detected,
  then the guitar was written note by note).
- Export window: an audio-only project left at REAPER's default 120 BPM (typical of an imported multitrack
  recording) is flagged when loaded, and exporting it at the project tempo first offers to detect the real tempo:
  at the wrong tempo nothing lines up with the bars.
- Consistent rhythm for transcribed parts (on by default; checkbox in the Output tab, `--no-rhythm`):
  ambiguous audio onsets go to the side where the drums hit, onsets that disagree with the song's other
  bars of the same riff move by one 16th, short gaps are filled so one rhythm is written the same way, and
  chord strumming follows one pattern across similar bars. On a multitrack recording, the number of different
  bar rhythms dropped from 108 to 86 for the bass and from 101 to 64 for the chord guitar. MIDI is unchanged.

## 0.2.0 — 2026-11-25

First release with installers: Windows (setup.exe) and macOS (Apple Silicon and Intel .dmg).

- Export window (English / French): tracks and roles, merged tracks, tempo (project, typed, detected), sections
  (markers, typed, proposed automatically), output formats, Guitar Pro 8 audio track; settings remembered per project.
- Windows installer (no administrator rights needed) and macOS app, bundling Python, the transcription models
  and Node.js; built and self-tested on GitHub Actions.
- REAPER action script that opens the window on the current project.
- About dialog with the version, licenses, log file and an update check against the GitHub releases.
- Log file and error dialog; `--selftest` installation check.
- Automatic section proposal (`sections.py`).
- Track roles override the name guessing (transcription profile and score instrument).

## 0.1.0

Command-line tools: REAPER, DAWproject and stems + MIDI folders to Guitar Pro 7/8 `.gp`, `.gp5` and MusicXML;
audio transcription (basic-pitch), multitrack drums, chord detection, bass cleanup, embedded audio track.
