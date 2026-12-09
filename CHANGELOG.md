# Changelog

Versions follow `MAJOR.MINOR.PATCH` (semantic versioning; 0.x while the project is young).

## 0.3.1 — 2026-12-09

- **Bands work out of the box:** the installers now know the band server (0.3.0 was never released: it
  was built without it).

- **Lyrics always next to the sections on the song sheet:** before a song sheet (or the playlist sheets) the
  typed lyrics are placed from the audio automatically when they were not placed on this version of the
  score (vocals of the multitrack, else the separated vocals; about 45 s the first time, then cached; the
  score itself is not modified). Without audio, untagged lyrics are spread over the sung sections (not
  Intro/Solo/Outro) in proportion to their length instead of a separate column; `[Verse]`... tags still work.
- **Song sheet layout:** when no section has its own lyrics the chord grid takes the whole width, the
  lyrics column is as wide as its longest line, the page grows (up to 120 %) when it has room, and Guitar
  Pro's "(no5)" omissions are left out of chord names; two long chords in a bar shrink before being cut.
  Repeated rows get repeat bar lines (|: … :| ×2), so it is clear which rows the count applies to.
- **Standard staff in the player** for every instrument that is not a guitar or a bass (keys, voice, winds,
  strings...): treble or bass clef from the track's range (treble clef an octave down for a male voice), key
  signature, accidentals, ledger lines; guitars and basses keep the tab, drums their staff.
- **Reorder a playlist:** drag songs up or down in the list (a line shows where it lands), or Ctrl+↑/↓;
  the ▲/▼ buttons are still there. The new order is shared with the band on the next sync.
- **Chords and sections in the player:** every track shows the chords (written in the score, else detected
  from its notes) and the song's parts (markers, else proposed), drums included.
- **Fixes:** *Edit in Guitar Pro* now opens the score (Guitar Pro needs `--open`); reopening a window after
  closing it (e.g. *Write the score* after closing the export window) no longer crashes.
- **Cancel the separation** in the player (the button becomes *Cancel the separation*; closing the player
  cancels it too). Fixes a crash while separating: the progress bar was updated from the worker thread.
- **Sync editor, saved loops, metronome:** *Fix the sync…* shows the audio and its attacks under the score: drag
  a bar line (Shift: with the rest of the song) and save. Drag over bars to loop them, save loops with their
  speed (★, shared with the band), and turn on a metronome that follows the sync, the loop and the speed.
- **Practice tools in the player:** loop the current section (L) or any bars (Shift+click), slow down or
  speed up without changing the pitch (40–150 %), transpose ±12 semitones, and "+5 % each pass" to work a
  passage up to tempo; the instruments stay separately adjustable.

- **Edit in Guitar Pro:** from a song (Playlists) or in the player, the score opens in Guitar Pro; every save
  is taken into account and the edited score is the reference: chords and sections of the song sheet, lyrics
  (the lines above the beats on the vocal track), the player reloads it, and the band gets it at the next sync.

- **Modern dark look** by default (light or system theme in the home page); the scores stay white.

- **Updates at launch:** when a newer version is published, a bar offers to update; one click downloads the
  installer (checksum verified), installs it and restarts Riffdesk with your settings and library. Not
  mandatory, except for band sync when the band's server requires a newer version.

- **daw2score becomes Riffdesk**, with a home page and two tools: *Write a score* (the export window) and
  *Play a score*. Installing over daw2score upgrades it in place (same install folder, the settings, recent
  projects, written scores and drum maps are copied to the new `Riffdesk` folders; REAPER actions made with
  `daw2score_export.lua` keep working).
- **Score from a finished song:** open an MP3/FLAC/WAV in *Write a score*: it is separated into instruments,
  then drums (kick, snare, hi-hat, crash from the drum stem), cleaned bass and the guitar as a chord tab are
  written, with the tempo and bar lines detected from the drums and the original mix as the audio track.
  On a mastered song compared with its multitrack: snare 0.88, kick 0.78, hi-hat 0.72 (F-measure), bass 69% of
  notes right, chords 83% of bars. 4/4 at a steady tempo.
- **Playlists:** a song library (audio, multitrack project or stems, score) organised in playlists, with
  each song's state (separated, synced) and its next steps: write the score from the multitrack (the exported
  score is attached to the song), generate it from the audio, sync it, play it.
- **Shared playlists:** *Share the playlist* writes one `.riffdesk` file (scores, audio as MP3, syncs, optionally
  the separated instruments) that band members open with a double-click: the playlist arrives in their
  library, every song ready to play in sync; a newer export updates it.
- **Score from the multitrack, sound of the master:** in Playlists, a song with both a multitrack and its
  recording gets the score written from the tracks (the most accurate notes) with the master as its audio
  track, placed to the millisecond by cross-correlation with the project mix and saved as the player's sync.
  A recording that is another edit falls back to the automatic sync.
- **Song sheets:** for every song with a score, a printable one-page PDF with the structure, the chord chart
  and the lyrics (typed in the Playlists window, placed next to their section), and for a whole playlist one
  PDF with a page per song. Built from the score itself (its sections and chord names, else detected from its
  notes), so it works with any Guitar Pro file, including the band's; lyrics are shared with the playlist.
- **Lyrics from the audio:** in *Lyrics…*, *From the audio* recognizes the lyrics on the vocals (the
  multitrack's vocal tracks, else the song's separated vocals; Whisper on the computer, the model is downloaded
  once, about 460 MB) or, when you typed the text, syncs your text on the vocals. Every line then goes to the
  section where it is sung on the song sheet, and above the beat where it starts in the Guitar Pro score.
- **Bands (online):** an account (email code or Google), bands with email invitations, and playlists shared
  with the band: *Share with the band…* uploads scores, MP3s and syncs, *Sync* (also when the Playlists window
  opens) brings every member the band's playlists and their changes, then separates the new songs' instruments
  in the background. Runs on a Supabase project you own (setup in `supabase/README.md`); nothing is sent until
  someone signs in and shares.
- **Score player:** opens any Guitar Pro file (`.gp`/`.gpx`/`.gp5`/`.gp4`/`.gp3`) with the song's audio (MP3, FLAC,
  WAV…) and scrolls the tab in sync: tab + rhythm, time signatures, sections, repeats, guitar techniques
  (hammer-on/pull-off, slides, bends, vibrato, let ring, palm mute, harmonics, tapping), drums on a five-line
  staff, click a bar to jump there. A `.gp` with an embedded audio track plays it directly. Optional count-in
  (1 or 2 bars of clicks in the time signature and tempo of the starting bar).
- **Instrument separation** (Demucs `htdemucs_6s`, run with ONNX Runtime, bundled): drums, bass, guitar, vocals,
  piano and other, each with volume / mute / solo during playback. Stems are cached next to the audio.
- **Automatic sync** of a score on a recording, bar by bar (onsets and harmony of the stems vs the score, DTW,
  fine-tuning on the attacks), saved next to the audio; a global offset for manual adjustment.
- **Main guitar** track in the player: the score's guitar tracks merged bar by bar, a solo winning over the
  accompaniment and a 7-string part over its 6-string adaptation.
- *Play* in the *Scores* tab and *Play the score* after an export open the player; the audio chosen for a
  score is remembered and the home page lists recent projects and songs.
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
- One-pager PDF (`.pdf`, a format like the others): song structure, chord grid per section and lyrics on
  one A4 page (scaled down to fit; a second page only for very long songs). Chords are always detected (from the
  Chords sources, else every exported track but drums, vocals and bass; MIDI tracks now work as chord sources
  too) and the structure comes from the sections typed, else the project markers, else an automatic proposal.
  Repeated phrases are folded ("×4", pickups found automatically), a section identical to an earlier one says
  so; lyrics are pasted in the Output tab, `[Section]` lines place each part next to its grid (`--lyrics FILE`
  on the command line).
- Export window: *Recent* menu to reopen a project, *Scores* tab listing the scores written (newest first,
  open / show in folder / open its project), and an *Open the score* button after an export.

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
