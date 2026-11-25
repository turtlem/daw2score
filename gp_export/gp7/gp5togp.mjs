// Convert a Guitar Pro 5 file to Guitar Pro 7/8 (.gp) with alphaTab's GP7 exporter.
// usage: node gp5togp.mjs <in.gp5> <out.gp>
import * as alphaTab from "@coderline/alphatab";
import fs from "node:fs";

const [src, dst] = process.argv.slice(2);
if (!src || !dst) {
  console.error("usage: node gp5togp.mjs <in.gp5> <out.gp>");
  process.exit(2);
}
const load = (bytes) => alphaTab.importer.ScoreLoader.loadScoreFromBytes(bytes);
const exportGp = (s) => new alphaTab.exporter.Gp7Exporter().export(s);
const score = load(new Uint8Array(fs.readFileSync(src)));

// A GP5 drum note imports with percussionArticulation = its GM note, but in a .gp file a note's
// InstrumentArticulation is an index into the track's articulation list (alphaTab 1.8 writes the
// GM number as is: kick 36 -> list entry 36 = a bongo). Export once to get that list (an
// articulation's id is its first InputMidiNumber, as alphaTab's own reader assumes), then
// rewrite every drum note as its index in the list.
const drums = score.tracks.filter((t) => t.isPercussion && t.percussionArticulations.length === 0);
let bytes = exportGp(score);
if (drums.length) {
  const written = load(bytes);
  let missing = new Set();
  for (const t of drums) {
    const ids = written.tracks[t.index].percussionArticulations.map((a) => a.id);
    const snare = Math.max(0, ids.indexOf(38));
    for (const staff of t.staves)
      for (const bar of staff.bars)
        for (const voice of bar.voices)
          for (const beat of voice.beats)
            for (const note of beat.notes) {
              if (note.isTieDestination && note.tieOrigin) {
                // a hit held over a barline: same sound as the note it continues (already remapped)
                note.percussionArticulation = note.tieOrigin.percussionArticulation;
                continue;
              }
              if (note.percussionArticulation < 0) continue;
              const k = ids.indexOf(note.percussionArticulation);
              if (k < 0) missing.add(note.percussionArticulation);
              note.percussionArticulation = k < 0 ? snare : k;
            }
  }
  if (missing.size)
    console.log(`WARNING: drum notes ${[...missing].join(", ")} have no Guitar Pro sound: written as snare`);
  bytes = exportGp(score);
}
fs.writeFileSync(dst, bytes);
console.log(`converted to ${dst}: ${score.tracks.length} tracks, ${score.masterBars.length} bars`);
