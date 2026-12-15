# Review: Preflight Forecast demo film

165.4 s, 1920 x 1080, 30 fps. `npx hyperframes check`: ok, no errors. Snapshot review: `snapshot --review` plus 18 targeted frames (hook dive, every scene's settled state, end card).

## Creative calls
- Storyline A (STORYLINES.md): the hook is a real mainnet week on every seat, and one replaced seat (SN 61 UID 6) is carried into the commodity.
- The round is drawn as a labelled schematic ("Schematic of one round · MECHANISM.md §2-3"); its outcome squares are illustrative. Every number elsewhere is real: hook from `backtest/data/raw` via `scripts/seats_week.py`; ladder from `backtest/results/prune.csv`; terminal from `assets/data/simulate-2026-12-15.txt` (this run, 89 s; the absolute data path is shortened to `backtest/data`); localnet lines copied from `docs/LOCALNET_RUN.md`; pricing and the alert are labelled as hypothesis and planned, from `docs/PITCH.md`.

## Open items
- Narration is Gemini TTS, voice Despina (`gemini-3.8-flash-tts`), synthesised by the owner with `voice/synth.sh`; word times in `voice/words/`. Scenes were re-timed from the scratch track with `scripts/retime.py` (piecewise anchors on the spoken words).
- Prune Radar captures (`assets/screens/radar-*.png`) are live pages from 16 Dec 2026; their block numbers and odds are that moment's. The radar plays under the existing l14 narration, so no new voice line is needed.

## Kept warnings
- `line_unread` on the sim header lines and the S4/S6 lines: they scroll away for the table, as the real terminal does; the voice is on the table.
- `line_unread` on the score gate and the "2,000 calls" subline (about 2.2-2.7 s): the scenes end on the voice.

## Weakest shot
The dive at 12-13 s upscales the canvas, so neighbouring seats are soft before the tile covers them. With more time: redraw the field at the zoomed scale instead of scaling the canvas.

Sound was measured, not heard.
