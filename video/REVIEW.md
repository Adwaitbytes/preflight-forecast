# Review: Preflight Forecast demo film

142.5 s, 1920 x 1080, 30 fps. `npx hyperframes check`: ok, no errors. Snapshot review: `snapshot --review` plus 18 targeted frames (hook dive, every scene's settled state, end card).

## Creative calls
- Storyline A (STORYLINES.md): the hook is a real mainnet week on every seat, and one replaced seat (SN 61 UID 6) is carried into the commodity.
- The round is drawn as a labelled schematic ("Schematic of one round · MECHANISM.md §2-3"); its outcome squares are illustrative. Every number elsewhere is real: hook from `backtest/data/raw` via `scripts/seats_week.py`; ladder from `backtest/results/prune.csv`; terminal from `assets/data/simulate-2026-12-15.txt` (this run, 89 s; the absolute data path is shortened to `backtest/data`); pricing and the alert are labelled as hypothesis and planned, from `docs/PITCH.md`.

## Open items
- **Voice is a scratch track.** Gemini TTS (Despina, gemini-3.8-flash-tts) could not run: the keys file named in the brief did not exist, and using another keys file was refused. The scratch narration is Kokoro `af_heart` with the same script (`voice/lines.json`). To swap: `voice/synth.sh <keys-file>` from `video/`, then re-transcribe, update each `vo-*` duration in `index.html` and nudge scene cue times to the new word times in `voice/words/`.
- **Localnet scene is a placeholder** (`compositions/localnet.html`): fill the `.v` values from `docs/LOCALNET_RUN.md` and remove `#ln-tag`.
- The landing capture (`assets/screens/landing.jpg`, 31 Oct) still shows the old demo miner chip.

## Kept warnings
- `line_unread` on the sim header lines and the S4/S6 lines: they scroll away for the table, as the real terminal does; the voice is on the table.
- `line_unread` on the score gate and the "2,000 calls" subline (about 2.2-2.7 s): the scenes end on the voice.

## Weakest shot
The dive at 12-13 s upscales the canvas, so neighbouring seats are soft before the tile covers them. With more time: redraw the field at the zoomed scale instead of scaling the canvas.

Sound was measured, not heard.
