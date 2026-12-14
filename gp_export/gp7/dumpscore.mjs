// Dump a Guitar Pro file (GP3-5, .gp/.gpx GP6-8) to JSON for the native score player.
// usage: node dumpscore.mjs <score> <out.json>
// Ticks are alphaTab's (960 per quarter note). "timeline" = the bars in playing order (repeats and
// jumps expanded); "sync" = points mapping absolute ticks to seconds: on [tick, next tick) the time is
// sec + (t - tick) / 960 * 60 / bpm (the score's tempo map, or its backing-track sync points if any).
import * as alphaTab from "@coderline/alphatab";
import fs from "node:fs";

const [src, dst] = process.argv.slice(2);
if (!src || !dst) {
  console.error("usage: node dumpscore.mjs <score> <out.json>");
  process.exit(2);
}
const score = alphaTab.importer.ScoreLoader.loadScoreFromBytes(new Uint8Array(fs.readFileSync(src)));

const midi = new alphaTab.midi.MidiFile();
const gen = new alphaTab.midi.MidiFileGenerator(score, null, new alphaTab.midi.AlphaSynthMidiFileHandler(midi));
gen.generate();

const timeline = gen.tickLookup.masterBars.map((m) => ({
  bar: m.masterBar.index,
  start: m.start,
  end: m.end,
  tempo: m.tempoChanges.map((c) => [c.tick, c.tempo]),
}));

// tick -> seconds: tempo changes in playing order, or the backing track's sync points
let sync = [];
const hasSync = score.backingTrack && score.masterBars.some((b) => b.syncPoints && b.syncPoints.length);
if (hasSync) {
  for (const p of alphaTab.midi.MidiFileGenerator.generateSyncPoints(score, false))
    sync.push([p.synthTick, p.syncTime / 1000, p.syncBpm]);
} else {
  let tick = 0, sec = 0, bpm = score.tempo;
  for (const m of timeline)
    for (const [t, b] of m.tempo) {
      if (sync.length && b === bpm) continue;
      sec += ((t - tick) / 960) * (60 / bpm);
      tick = t;
      bpm = b;
      sync.push([tick, sec, bpm]);
    }
  if (!sync.length || sync[0][0] > 0) sync.unshift([0, 0, score.tempo]);
}
sync.sort((a, b) => a[0] - b[0]);

const bars = score.masterBars.map((b) => ({
  num: b.timeSignatureNumerator,
  den: b.timeSignatureDenominator,
  start: b.start,
  len: b.calculateDuration(),
  section: b.section ? b.section.text || b.section.marker : null,
  repeatStart: b.isRepeatStart,
  repeatCount: b.repeatCount,
  ending: b.alternateEndings,
  directions: b.directions ? [...b.directions] : [], // alphaTab Direction values (segno, coda, D.S. ...)
}));

const tracks = score.tracks.map((t) => {
  const staff = t.staves[0];
  return {
    name: t.name,
    percussion: t.isPercussion,
    program: t.playbackInfo.program,
    tuning: staff.stringTuning ? [...staff.stringTuning.tunings] : [], // highest string first
    capo: staff.capo,
    keys: staff.bars.map((bar) => bar.keySignature || 0), // sharps (> 0) or flats (< 0) of each bar
    bars: staff.bars.map((bar) =>
      bar.voices
        .filter((v) => !v.isEmpty)
        .map((v) =>
          v.beats.map((beat) => ({
            pos: beat.playbackStart,
            len: beat.playbackDuration,
            dur: beat.duration,
            dots: beat.dots,
            tuplet: beat.hasTuplet ? [beat.tupletNumerator, beat.tupletDenominator] : null,
            rest: beat.isRest,
            chord: beat.hasChord ? beat.chord.name : null,
            text: beat.text || null,
            tap: beat.tap || undefined,
            trem: beat.isTremolo ? beat.tremoloSpeed : undefined,
            whammy: beat.hasWhammyBar || undefined,
            vib: beat.vibrato || undefined,
            pick: beat.pickStroke || undefined,
            notes: beat.notes.map((n) => {
              const o = { s: n.string, f: n.fret, p: n.realValue }; // p: sounding MIDI pitch (any instrument)
              if (t.isPercussion) {
                // GM note: the track's articulation list, else alphaTab's GP7 default ids (= GM numbers)
                const arts = t.percussionArticulations, i = n.percussionArticulation;
                o.m = i >= 0 && i < arts.length ? arts[i].outputMidiNumber : i;
              }
              if (n.isTieDestination) o.tie = 1;
              if (n.isDead) o.x = 1;
              if (n.isGhost) o.g = 1;
              if (n.harmonicType) {
                o.h = n.harmonicType; // 1 natural, 2 artificial, 3 pinch, 4 tap, 5 semi, 6 feedback
                if (n.harmonicValue) o.hv = n.harmonicValue;
              }
              if (n.isPalmMute) o.pm = 1;
              if (n.isLetRing) o.lr = 1;
              if (n.slideOutType) o.sl = n.slideOutType; // 1 shift, 2 legato, 3 out up, 4 out down, 5/6 pick slide
              if (n.slideInType) o.si = n.slideInType; // 1 from below, 2 from above
              if (n.isHammerPullOrigin)
                o.hp = n.hammerPullDestination && n.hammerPullDestination.fret < n.fret ? "P" : "H";
              if (n.isLeftHandTapped) o.lt = 1;
              if (n.hasBend) {
                o.b = n.bendType || 1; // 2 bend, 3 release, 4 bend+release, 5 hold, 6 prebend, 7/8 prebend+bend/release
                o.bp = n.bendPoints.map((p) => [p.offset, p.value]); // offset 0..60, value in quarter tones
              }
              if (n.vibrato) o.v = n.vibrato;
              if (n.isTrill) o.tr = n.trillValue;
              if (n.isStaccato) o.st = 1;
              if (n.accentuated) o.ac = n.accentuated;
              return o;
            }),
          })),
        ),
    ),
  };
});

const out = {
  title: score.title,
  artist: score.artist,
  tempo: score.tempo,
  backing: !!score.backingTrack,
  bars,
  tracks,
  timeline,
  sync,
};
fs.writeFileSync(dst, JSON.stringify(out));
console.log(`dumped ${tracks.length} tracks, ${bars.length} bars, ${timeline.length} played bars, ${sync.length} sync points`);
