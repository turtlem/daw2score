# Riffdesk

*Formerly daw2score.*

[![Ko-fi](https://img.shields.io/badge/Ko--fi-support-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/vincentmouge)

Two tools in one app, opened from its home page:

- **Write a score:** turn a finished song (MP3, FLAC, WAV…: separated into instruments first), a [REAPER](https://www.reaper.fm/) project, a [DAWproject](https://github.com/bitwig/dawproject) file (Bitwig Studio, Studio One, Cubase 14+) — or stems and MIDI files exported from any DAW — into a Guitar Pro score (or MusicXML for Finale, MuseScore, Dorico, Sibelius): MIDI tracks become notation, audio tracks are transcribed (pitched instruments with basic-pitch, multitrack drums from the close mics, rhythm guitars as named chords), and the result can be paired with an embedded, synced audio track in Guitar Pro 8.
- **Play a score:** open any Guitar Pro file (`.gp`, `.gpx`, `.gp5`, `.gp4`, `.gp3`, written with Riffdesk or not) with the song's full audio (MP3, FLAC, WAV…): the tab scrolls in sync with the recording, bar by bar, and the audio can be split into drums, bass, guitar, vocals, piano and other, to mute or lower the instrument you play.

Built and tested on Windows with REAPER 7, Guitar Pro 8.1 and Toontrack EZdrummer 3 / EZkeys 2. macOS builds (Apple Silicon and Intel) are produced and self-tested on GitHub Actions.

## What it does

| Script | Purpose |
|---|---|
| `gp_export/export_gp.py` | Selected REAPER tracks → Guitar Pro 7/8 `.gp`, `.gp5` or MusicXML (`.musicxml`, `.mxl`). Folder tracks are expanded. MIDI is read from the `.rpp`; audio is transcribed with Spotify's [basic-pitch](https://github.com/spotify/basic-pitch). Keeps time-signature changes and markers (as sections). Options for recordings: tempo override, sections by bar, merged tracks, audio drums, chord tracks, bass cleanup (see below). |
| `gp_export/gui.py` | Export window (Qt): tracks, roles, merged tracks, tempo, sections, formats, audio track; settings remembered per project. |
| `gp_export/sections.py` | Proposes song sections from the tracks (novelty of per-bar levels and harmony), labelled A, B, C… by similarity. |
| `gp_export/musicxml.py` | MusicXML 4.0 writer used for `.musicxml`/`.mxl` outputs: bass and guitars on a standard staff + TAB staff, keys and vocals on real notation staves, drums on a percussion staff, chord names with diagrams, sections as rehearsal marks. |
| `gp_export/drums_audio.py` | Multitrack drum recording (kick / snare / toms / hi-hat / overheads mics) → GM drum hits. Used automatically by `export_gp.py` for a drum folder without MIDI. |
| `gp_export/harmony.py` | Chord detection from the guitars + bass audio, written as strummed chords with chord names and diagrams, following the guitar's own attacks (`--chords`). |
| `gp_export/bass_fix.py` | Cleans a transcribed bass while exporting (`--clean-bass`): octave errors, incoherent leaps, passing-note parasites, fragments. |
| `gp_export/clean_bass.py` | Same idea on an existing Guitar Pro 7/8 `.gp`, for MIDI-drum projects: fixes octave errors by checking the bass audio, merges fragmented notes, removes quiet off-kick parasites, re-frets. |
| `gp_export/add_backing.py` | Mixes REAPER tracks (e.g. stems) into one MP3 and embeds it as the Guitar Pro 8 audio track, synced to bar 1. |
| `gp_export/tempo.py` | Detects the tempo of a recording played to a click (`--tempo auto`) and warns if the beat grid does not start at 0 s. |
| `gp_export/project.py` | Reads the input: a REAPER `.rpp`, a `.dawproject` or a stems + MIDI folder, into one DAW-independent model. |
| `gp_export/dawproject.py` | DAWproject reader: tracks and group tracks, audio clips (embedded or external, time-stretched), note clips (loops), markers, time signatures. |
| `gp_export/inspect_rpp.py` | Prints a project's (or stems folder's) tempo/time-signature map, markers, folder tree and items. |
| `gp_export/player.py` | Play window (Qt): tab + rhythm view with guitar techniques, cursor following the audio, mixer of the separated instruments. |
| `gp_export/separate.py` | Splits a recording into 6 stems with [Demucs](https://github.com/facebookresearch/demucs) `htdemucs_6s` exported to ONNX (no PyTorch at run time); stems cached next to the audio. |
| `gp_export/align.py` | Syncs a score on a recording: onsets + harmony of the stems vs the score, two-pass DTW, per-bar fine-tuning on the attacks. |
| `gp_export/score.py`, `gp7/dumpscore.mjs` | Reads any Guitar Pro file through alphaTab (bars in playing order, tempo map, notes and techniques). |
| `gp_export/merge.py` | *Main guitar*: the score's guitar tracks merged bar by bar (a solo wins over the accompaniment, a 7-string part over its 6-string adaptation). |

## Install

Download the installer from the [Releases](https://github.com/turtlem/daw2score/releases) page. Everything is bundled: Python, the transcription and separation models and Node.js. Installing over daw2score upgrades it: same folder, settings, recent projects and drum maps carried over.

### Windows 10/11 (64-bit)

Run `Riffdesk-<version>-setup.exe`. It needs no administrator rights (installs for the current user; choose "all users" in the first dialog if you prefer).

The installer is not code-signed yet: Windows SmartScreen may show "Windows protected your PC" — click *More info* → *Run anyway*.

- **Start:** Riffdesk in the Start menu: the home page offers *Write a score* and *Play a score* (a project or a Guitar Pro file dropped on it opens the right one).
- **From REAPER:** *Actions → Show action list → New action → Load ReaScript…* and pick `reaper\riffdesk_export.lua` in the install folder (default `%LOCALAPPDATA%\Programs\Riffdesk`; an upgraded daw2score keeps `...\Programs\daw2score`, and actions made with `daw2score_export.lua` keep working). The action saves the project if needed and opens the score writer on it; give it a shortcut or a toolbar button.
- **Fix the sync:** *Fix the sync…* in the player opens the song's waveform under the score, with its attacks (blue ticks) and the bar lines. Drag a bar line onto the attack where the bar really starts (Shift+drag moves the rest of the song too; it snaps to attacks, Alt to place freely; ←/→ nudge 10 ms), then *Save*: the library, the song sheet and the band use the corrected sync.
- **Saved loops and metronome:** drag over bars in the score to loop them; ★ saves the loop with its speed (in the song, shared with the band), the list next to it brings it back. *Metronome* clicks every beat, in sync with the score, at the chosen speed.
- **Practice:** in the player, *Loop* (or L) repeats the section being played; Shift+click a bar to loop from the current bar to that one. *Speed* slows down or speeds up the audio without changing its pitch, *Transpose* changes its key (±12 semitones), and *+5 % each pass* raises the speed on every loop pass up to 100 %. The count-in follows the speed.
- **Edit in Guitar Pro:** *Edit in Guitar Pro* (song panel in Playlists, or the player's toolbar) opens the score in Guitar Pro. Fix notes, chords, sections or lyrics there and save: Riffdesk reads the file again and it becomes the reference for the song (song sheet, lyrics, player, band sync). Lyrics are the texts above the beats of the vocal track (where *Lyrics… › From the audio* writes them). If you add or remove bars, sync the score to the audio again.
- **Appearance:** dark by default; the menu next to the language on the home page switches to light or to the system's setting. Scores always stay white.
- **Updates:** at launch Riffdesk checks (at most once a day) whether a newer version is published; if so, a bar at the top of the window offers *Update*: the installer is downloaded, checked and run, and Riffdesk restarts in the new version with your settings, library and account (on macOS the disk image opens: drag the app to Applications). *Later* hides it until the next launch; *?* → *Check for updates* checks right away. Updating is never required to use Riffdesk, except to sync playlists with a band whose server asks for a newer version.
- **Problems:** the log is `%LOCALAPPDATA%\Riffdesk\riffdesk.log` (link in the *?* dialog); attach it to a [GitHub issue](https://github.com/turtlem/daw2score/issues). `Riffdesk.exe --selftest report.txt` checks an installation end to end.
- **Uninstall:** Windows *Settings → Apps*. Settings, the log and caches in `%LOCALAPPDATA%\Riffdesk` are kept.

### macOS 12+ (Apple Silicon or Intel)

Open `Riffdesk-<version>-macos-arm64.dmg` (M1/M2/M3/M4… Macs) or `-macos-x86_64.dmg` (Intel Macs) and drag `Riffdesk.app` onto *Applications*.

The app is not notarized by Apple yet. On the first launch macOS refuses to open it: go to *System Settings → Privacy & Security* and click *Open Anyway* (macOS 15+), or right-click the app → *Open* (macOS 14 and earlier). Only once.

- **From REAPER:** *Actions → Show action list → New action → Load ReaScript…* and pick `riffdesk_export.lua` from the disk image (copy it somewhere first, e.g. REAPER's `Scripts` folder). It finds the app in `/Applications` or `~/Applications`.
- You can also drop a `.rpp`, a `.dawproject`, a stems folder or a Guitar Pro file on the app's Dock icon.
- **Log:** `~/Library/Application Support/Riffdesk/riffdesk.log`. **Uninstall:** move the app to the Bin.

## Install from source (development)

Requires [uv](https://docs.astral.sh/uv/) (`winget install astral-sh.uv`), which provides Python 3.11 itself, and [Node.js](https://nodejs.org/) to write `.gp` files (the GP5 → GP7/8 conversion uses [alphaTab](https://github.com/CoderLine/alphaTab); `npm ci` runs in `gp_export/gp7` on first use).

```powershell
git clone <this repo> && cd daw2score
uv sync
uv sync --extra gui      # optional: the windows (PySide6, sounddevice)
uv run python gp_export/selftest.py   # end-to-end check (synthetic song -> .gp + .musicxml -> read back, separated, synced)
```

### Building the installer

```powershell
winget install JRSoftware.InnoSetup      # once
uv sync --extra gui
uv run python packaging/build.py         # -> dist/Riffdesk-<version>-setup.exe
```

`build.py` builds for the platform it runs on: it checks that `gp_export/version.py` and `pyproject.toml` agree, adds a pinned Node.js (downloaded once, SHA-256 checked, retried on network errors), the separation model (exported once from Demucs with `packaging/export_demucs.py` in a throwaway PyTorch environment when `gp_export/models` lacks it; it is not committed) and the third-party licenses, freezes the app with PyInstaller (`packaging/riffdesk.spec`: a folder on Windows, `Riffdesk.app` on macOS), runs the self-test on the built app, then compiles `packaging/riffdesk.iss` (Windows) or makes a `.dmg` (macOS, `hdiutil`).

The GitHub Actions workflow `.github/workflows/build.yml` runs it on Windows, macOS arm64 and macOS Intel (manually from the *Actions* tab, or on a tag). To release: bump the version in both files, add a `CHANGELOG.md` entry, commit, then `git tag vX.Y.Z && git push --tags`: the workflow builds the three installers and attaches them to a **draft** release with the changelog section as notes; check it and publish it (the window's update check reads the latest published release).

## Export window

```powershell
uv run python gp_export/gui.py ["D:\Music\Song\Song.rpp"]
```

Drop a REAPER project, a `.dawproject` or a stems folder on the window, then:

- **Pistes (tracks):** tick the tracks to export and pick their role (drums, bass, distorted / clean / lead guitar, guitar as chords, vocals, keys; *Auto* guesses it from the name). Tracks given the same score name are merged into one score track (e.g. a lead vocal split over several tracks). A folder of drum mics exports as one drum track. *Audio .gp* = mixed into the Guitar Pro 8 audio track; *Accords* = listened to when detecting the chords.
- **Tempo et sections:** project tempo, a typed one, or detection from the drums; sections from the project markers, typed by bar, or proposed automatically from the tracks (changes in levels and harmony; repeated parts get the same letter) and then renamed.
- **One-pager:** tick the *One-pager PDF* format for a one-page A4 PDF: structure, chord grid per section (repeats folded), estimated key, and the lyrics you paste with *Lyrics…* (`[Couplet 1]` lines put each part next to its grid). Chords and structure are detected automatically when not given; name your sections (Tempo and sections tab) for real section names.
- **Récents / Partitions:** the *Recent* menu reopens a project; the *Scores* tab lists the scores written, to open them (double-click), show them in their folder or reopen their project.
- **Sortie (output):** folder, file name, formats (`.gp`, MusicXML, `.gp5`), bass cleanup, consistent rhythm (transcribed onsets aligned on the drums and on the song's repeated bars, chord strumming kept the same across similar bars; on by default, `--no-rhythm` on the command line), MIDI drum map (automatic, or *Edit…* to choose the Guitar Pro sound of every note your drum plugin plays), audio track name.

The settings are remembered per project (`gp_export_cache/gui_<project>.json` next to the project). The window runs the same export as `export_gp.py` (`exporter.py`). It is in English or French (system language by default, switch in the top-right corner).

## Playlists

From the home page (*Playlists*): a library of songs, organised in playlists (a song can be in several). Each song gathers:

- its **audio** (MP3, FLAC, WAV…): playback, instrument separation, sync;
- its **multitrack** (REAPER project, `.dawproject` or stems folder), to write the score from the real tracks: *Write from the multitrack…* opens the score writer on it, and the score exported there is attached to the song;
- its **score** (any Guitar Pro file), or one made by *Generate from the audio* (drums, bass, chord chart, the song embedded as the audio track, written next to the audio).

**Sharing with the band:** *Share the playlist…* writes one `.riffdesk` file with every song's score, audio (MP3 by default, about 6 MB per song) and sync, optionally the separated instruments (heavy; otherwise each member separates them in the app). Multitrack projects are not included. A member who installed Riffdesk double-clicks the file (or *Open a playlist…*, or drops it on the window): the songs are copied to `Documents\Riffdesk\<playlist>` and the playlist appears, ready to play in sync. Opening a newer export of the same playlist updates it.

**Multitrack + recording:** a single *Write the score* button uses the multitrack when the song has one (a source choice, *from the multitrack* / *from the audio alone*, appears when it has both). From the multitrack, it writes the notes from the tracks and then puts the song's recording (the master) in the score as its audio track, placed exactly (the offset between the project and the master is measured, not guessed), with the player's sync saved. If the recording is another edit of the song, the automatic sync is used instead.

**Song sheets:** *Song sheet (PDF)* makes a printable page from the song's score: structure, chord chart and the lyrics (*Lyrics…*; a line `[Section name]` puts a part next to its section). *Playlist sheets…* makes one PDF with a page per song, in playlist order, to print or send. The sections and chords come from the score (its markers and chord names; when it has none, they are proposed from its notes: check them by ear). The lyrics travel with shared playlists.

**Lyrics from the audio:** *Lyrics…* › *From the audio* recognizes the lyrics on the vocals (the multitrack's vocal tracks when the score was written from it, else the vocals separated from the song) or, if you typed the text, places your text in time on the vocals. Each line then appears in its section on the song sheet and above the beat where it is sung in the `.gp` score (on the vocal track). Recognition runs on your computer with Whisper; the first time, its model (about 460 MB) is downloaded once from Hugging Face. Recognized lyrics of sung voices contain mistakes: typing the text gives the best result.

**Bands (online):** with *Account* (home page or Playlists window) you sign in with a code received by email or with Google, create your band and invite the members by email. *Share with the band…* puts a playlist online (scores, MP3s, syncs); *Sync*, which also runs when the Playlists window opens, brings every member the band's playlists and their changes (files in `Documents\Riffdesk\<band>\<playlist>`), then separates the instruments of the new songs in the background. A playlist changed on both sides keeps the band's version and saves yours as "*name* (mine)". It needs a band server: a free Supabase project, set up once with [`supabase/README.md`](supabase/README.md).

The table shows for every song what is there and what is done (audio, multitrack, score, instruments separated, score synced); *Separate the instruments* and *Sync the score to the audio* run in the background, *Play* (or a double-click) opens the player with the song's score and audio. Drop files on the window to add songs, or on a song to attach them to it (an audio and a score with the same name go to the same song). Titles and artists are edited in the table. In a playlist, drag a song up or down to change the order (or Ctrl+↑/↓, or the ▲/▼ buttons): it is the order of the playlist's sheets and of the band's copy. The library is saved in `%LOCALAPPDATA%\Riffdesk\library.json` (macOS: `~/Library/Application Support/Riffdesk/library.json`); removing a song or a playlist never deletes files.

## Play window

```powershell
uv run python gp_export/player.py ["song.gp"] ["song.mp3"]
```

From the home page (*Play a score*), the *Play* button of the *Scores* tab, or *Play the score* after an export:

- **Score… / Audio…:** any Guitar Pro file and the song's audio (MP3, FLAC, WAV, OGG, AIFF). A `.gp` with an embedded audio track (Guitar Pro 8, or written here with *Audio .gp* tracks) plays it directly. The audio chosen for a score is remembered, and the home page lists the recent songs.
- **Separate instruments:** splits the audio into drums, bass, guitar, vocals, piano and other (Demucs, a few minutes per song on the CPU, once: the stems are kept in `gp_export_cache/stems` next to the audio). Each instrument then has a volume, *M* (mute) and *S* (solo), live.
- **Sync to audio:** places every bar of the score on the recording (about a minute for a 20-minute song once separated; saved in `gp_export_cache/sync` and reloaded). *Offset* shifts the whole score by hand.
- **Track:** any track of the score, or *Main guitar* (the guitar tracks merged, a solo taking over the accompaniment; the source track is named where it changes). Tab with rhythm, time signatures, sections, repeats, hammer-ons / pull-offs, slides, bends, vibrato, let ring, palm mute, harmonics, tapping; drums on a five-line staff.
- **Count-in** (optional, 1 or 2 bars, remembered): metronome clicks before playback starts, in the time signature and tempo (synced if the score is) of the bar it starts from; playback resumes on the beat. From before bar 1, the audio plays under the clicks so they lead into bar 1.
- Click a bar to jump there, *Space* plays / pauses, *Follow* keeps the cursor in view, *Zoom* resizes the tab.

## Command line

Save the REAPER project first: the scripts read the `.rpp` from disk. Tracks are given by their REAPER name (case-insensitive); a folder track exports all its children. When two tracks share a name, pass the 0-based track index instead (`inspect_rpp.py` lists them).

```powershell
# 1. Export the "Drums" and "Bass" tracks to Guitar Pro 8
uv run python gp_export/export_gp.py "D:\Music\Song\Song.rpp" "D:\Music\Song\Song.gp" Drums Bass

# 2. Clean the bass (MIDI drums project; for recordings use --clean-bass at export instead)
uv run python gp_export/clean_bass.py "D:\Music\Song\Song.gp" "D:\Music\Song\Song.rpp" --track Bass

# 3. Embed the guitar stem as the audio track
uv run python gp_export/add_backing.py "D:\Music\Song\Song.gp" "D:\Music\Song\Song.rpp" "Guitars - stem"
```

### A finished song (MP3, FLAC, WAV…)

Open the audio file itself (window: *Write a score*, or `export_gp.py song.mp3 out.gp Drums Bass --chords Guitar=Guitar --harmony Guitar+Piano+Other --clean-bass`). It is separated into Mix, Drums, Bass, Guitar, Vocals, Piano and Other (Demucs, once per song, a few minutes); the window then pre-selects the drums, the bass and the guitar as a chord tab, with the original mix as the `.gp` audio track. At export, the tempo and the bar lines are detected from the drums (the downbeat is the beat with the most kicks and crashes and no snare, which works for a backbeat and for half-time) and the song is delayed so that its first downbeat falls on a bar line (saved in `gp_export_cache/song_<name>.json`).

Measured on a band's mastered song (134 BPM, played to a click) against the score made from the same song's multitrack: snare F 0.88, kick 0.78, hi-hat 0.72 (same 16th), toms not detected; bass 69% of notes at the same pitch on the same 16th; chords 83% of bars with the same chord. Limits: 4/4 at a steady tempo only; guitars as notes, vocals and piano are rough drafts (the guitar stem mixes every guitar).

### Bitwig Studio, Studio One, Cubase 14+: DAWproject

Export the song as `.dawproject` from the DAW (export or save-as menu, depending on the DAW) and pass that file instead of a `.rpp`. Tracks, group tracks (as folders), audio and MIDI clips, tempo, time signatures and markers are read directly; no stems needed. Embedded audio is extracted once to `gp_export_cache/dawproject_media/`.

```powershell
uv run python gp_export/export_gp.py "D:\Music\Song.dawproject" "D:\Music\Song.gp" Drums Bass
```

Instrument tracks are read as their MIDI notes (like REAPER). Tempo automation is not supported (constant tempo only).

### Other DAWs: stems + MIDI folder

For DAWs without DAWproject (Ableton Live, Logic, Pro Tools, FL Studio, older Cubase…), any DAW (Ableton Live, Logic, Cubase, Pro Tools, FL Studio, Bitwig, Studio One…) can export stems and MIDI. Export every track **from the song start** (bar 1, so that all files start together) and pass the folder instead of a `.rpp`:

```
Song/
  Bass.wav                 one track per audio file (wav, flac, aif, ogg, mp3), named after the file
  Guitar front.wav
  Guitar back.wav
  Drums/                   a sub-folder is a folder track (here: drum mics, transcribed hit by hit)
    Kick.wav
    Snare top.wav
    HH.wav
    OH L.wav
  song.mid                 optional: each MIDI track becomes a track (channel 10 = drums);
                           tempo, time-signature changes and markers are read from it
```

```powershell
uv run python gp_export/export_gp.py "D:\Music\Song" "D:\Music\Song.gp" Drums Bass `
    --chords "Rhythm=Guitar front+Guitar back" --clean-bass --tempo auto
```

Without a MIDI file, the tempo is unknown: use `--tempo BPM` or `--tempo auto` (constant tempo, played to a click). `add_backing.py` and `clean_bass.py` accept the folder too. MIDI tracks named like a bass, guitar or vocal line are fretted as such; other MIDI tracks are written as keys.

### Multitrack recordings

For a band recorded to a click and imported into REAPER (project left at the default 120 BPM, drums as separate mics, a part split over several tracks):

```powershell
uv run python gp_export/export_gp.py Song.rpp Song.gp Drums "Bass=Bass DI" `
    "Vocals=Lead verse+Lead chorus" `
    --chords "Rhythm=Gtr front+Gtr back" --harmony "Gtr front+Gtr back+Lead gtr" `
    --clean-bass --tempo auto --section 3=Intro --section "20=Verse 1" --section "58=Chorus"
```

- `--tempo` overrides the project tempo (`--tempo auto` detects it); `--section BAR=NAME` places section markers by bar.
- `NAME=trackA+trackB` writes several audio tracks as one Guitar Pro track.
- A folder named like `drums`/`batterie` with audio mics only is transcribed by `drums_audio.py` (mic roles come from the track names: kick, snare, tom hi/mid/lo, hh, oh, cowbell; rooms and shakers are ignored).
- `--chords` writes the guitar as chords detected from the `--harmony` tracks plus the bass.

`clean_bass.py` and `add_backing.py` write a `*.before-*.gp` backup before modifying the file (or use `--out`). Transcriptions are cached in `<project dir>/gp_export_cache/`.

### Other notation programs: MusicXML

Use a `.musicxml` (or compressed `.mxl`) output, or add one to a Guitar Pro export with `--also`:

```powershell
uv run python gp_export/export_gp.py Song.rpp Song.gp Drums Bass --also Song.musicxml
```

MusicXML opens in Finale, MuseScore, Dorico, Sibelius and Guitar Pro. The file is checked against the measure lengths on export and validates against the MusicXML 4.0 schema. The Guitar Pro audio track (`add_backing.py`) has no MusicXML equivalent.

### MIDI inside plugins

Patterns written inside EZdrummer/EZkeys (their own song track) are not visible to REAPER. Drag them from the plugin onto the REAPER timeline as MIDI items before exporting.

## Limitations

- **Audio transcription is approximate.** Bass is usable after cleanup; distorted guitars, clean/solo guitars and vocals are rough drafts at best. MIDI tracks are the reliable part.
- **Audio drums:** kick, snare and toms (close mics) are reliable; hi-hat open/closed and crashes are approximate; ride and hi-hat pedal are not detected.
- **Chords:** major, minor, power (5), sus2 and sus4 only, at most one change per 2 beats; check them by ear. Voicings assume standard tuning.
- **Everything is quantized to 16th notes** (triplets and flams are simplified).
- **Constant tempo only.** Time-signature changes are supported, tempo changes are not (recordings must be played to a click).
- **Drum note map.** Drum plugins play articulations on their own notes (EZdrummer: hi-hat variants 12–26 and 60–64, ride edge on 52…). A drum map turns each plugin note into a Guitar Pro drum sound: a General MIDI note, or one of the Guitar Pro articulations GM lacks (snare rimshot, hi-hat half open, ride edge, cymbal chokes), kept in `.gp` and folded into the closest GM note in `.gp5` and MusicXML. By default the map is chosen from the drum plugin found on the track (or elsewhere in the project, for MIDI sent to a plugin track): `drum_maps/ezdrummer3.json` for Toontrack (EZdrummer, Superior Drummer; inferred from EZdrummer 3's groove database and articulation names, kits can differ), else General MIDI. Notes missing from the map are listed in the log.
- **Other drum plugins** (Addictive Drums, Steven Slate, GetGood, BFD…): in the window, *Output → MIDI drum map → Edit…* lists the notes your drum tracks play, with how many hits each, unknown ones in red; pick the Guitar Pro sound of each (your plugin's manual or its mapping page tells what each note plays), give the map a name and the plugin's name, and save. Maps are saved in `%LOCALAPPDATA%\Riffdesk\drum_maps` (macOS: `~/Library/Application Support/Riffdesk/drum_maps`) and chosen automatically for projects using that plugin. On the command line: `--drum-map my_kit.json`. Maps for more plugins are welcome as contributions.
- **The Guitar Pro score is built as GP5 first**, which has no notation-only staff: keys and vocals are written on 7-"string" pseudo-instruments; switch them to standard notation in Guitar Pro 8. The MusicXML output writes them as normal staves.
- **MusicXML:** no key signature is written (accidentals are spelled with sharps or flats from the estimated key); each instrument is a single voice. Validated against the schema and re-imported with alphaTab, not yet opened in Finale or Dorico.
- **Player sync:** automatic, bar by bar; very repetitive passages (an arpeggio repeated for many bars, a rubato intro) can come out a beat or a bar off. There is no per-bar manual correction yet, only the global offset.
- **Player display:** tab and rhythm only (no standard notation), one track at a time, no playback speed change or loops yet.
- **Separation** runs on the CPU: about 0.6× the song's duration on a recent PC; a 23-minute song takes ~14 minutes and 1.2 GB of stems.
- **Guitar Pro 8 audio track:** the format is undocumented; the layout follows [alphaTab](https://github.com/CoderLine/alphaTab)'s GPIF writer and was verified in Guitar Pro 8.1.4.

## Optional: drive REAPER from Claude Code

The repo is set up to work with [Claude Code](https://claude.com/claude-code) and the [TwelveTake REAPER MCP server](https://github.com/TwelveTake-Studios/reaper-mcp), which lets the assistant read the current selection and project:

```powershell
uvx twelvetake-reaper-mcp --install-bridge --autostart
copy .mcp.json.example .mcp.json
```

Then run the bridge script in REAPER (it starts automatically on the next launch with `--autostart`). `CLAUDE.md` holds the notes for the assistant.

## License

MIT, see [LICENSE](LICENSE). Dependencies keep their own licenses (basic-pitch: Apache-2.0, Demucs: MIT, PyGuitarPro: LGPL-3.0, alphaTab: MPL-2.0, Qt/PySide6: LGPL-3.0); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for what the installer bundles.
