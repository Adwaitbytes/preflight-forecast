# SPEC: Preflight Forecast, demo film

GOAL: a hackathon judge ends the film knowing what is forecast, how a round is sealed, scored and paid, that the numbers are real (backtest, simulator), and who pays.

OUTPUT: HyperFrames, 1920 x 1080, 30 fps. TIME: 165.4 s x 30 = 4,962 frames. Narrated: the voice is the clock (`voice/words/*.json` holds every word's time per line; line placement in `index.html`). Bed: `assets/bgm/score.mp3` (the Preflight film's score) at 0.13.

LOOK (Preflight's own): space `#040407`; terminal `#0b0c10` with window `#111215` radius 20; paper `#efeae2`, ink `#17191e`, muted `#4a4f5a`. Accent indigo `#7c93ff`/`#9db0ff` on dark, `#2f4fe0` on paper, one word or one mark per frame. Orange `#ff8a4c` only for "replaced / zero weight". Green `#56d68a` only for "earns weight / matched". Display Geist 300, tracking -0.045em; one Instrument Serif italic accent word per title; data in Geist Mono, never under 28 px.

MOTION: arrive `expo.out` 0.7 s; camera and floods `power2.inOut`; exits and the dive `power3.in`. Titles per word, blur 8 px to 0 in 0.18-0.2 s, no translate, dead still after landing. Text lands 0-0.15 s before the word that names it.

SHOTS (global s)
1. hook 0-15.6: 32,729 real seats (blocks 9,621,900 to 9,672,300, 3-hour steps); each turns orange at the step it changed hands; the count lands on 5,698; dive into SN 61 UID 6 (replaced at block 9,642,600).
2. reveal 15.6-24.8: the seat is carried in; "Preflight Forecast"; P(pruned within 7 days) = [sealed slot]; then 1 day.
3. round 24.8-51.6: schematic of one round on a block axis (O_r, C_r, C_r + E, T): seal and commit, cutoff checks S1-S6, drand reveal and local decrypt, outcomes read from the archive.
4. score 51.6-60.8: colour flood to paper; Brier and pinball; ratio-of-sums skill; weight ∝ e^(15·S) with the gate.
5. backtest 60.8-84.4: 41 days, 138 subnets; the 7-day ladder 0.161 / 0.308 / 0.414 with 95% CIs and AUC, from `backtest/results/prune.csv`; the gap bracket.
6. sim 84.4-110.4: the real `uv run python scripts/simulate.py` output of 15 Dec 2026; the model row goes green, each attacker orange as named; the bit-for-bit line.
7. localnet 110.4-124.9: the real localnet run from `docs/LOCALNET_RUN.md` (netuid 2, 5 rounds, 31.1 min): score table, on-chain weights [(2, 65535)], model incentive 1.0; caption "local subtensor chain, mainnet state replayed"; then "Live on testnet: netuid 726" (validator UID 1, miners UID 2 to 5, registry hash on chain, round genesis block 8,669,099; no testnet scores yet).
8. market 124.9-157.4: buyers one at a time; whip through Prune Radar (live captures of /radar and /radar/finney/19, 16 Dec 2026): every UID's 7-day and 1-day odds with reasons, the held-out calibration (Brier skill +0.43, AUC 0.926); "about 2,000" calls; paper: Pro $29, the planned alert, half of revenue burned.
9. end 157.4-165.4: the Preflight mark draws, "Preflight Forecast" wipes in, repo URL, "Built by Adwait Keshari".

BANNED: invented numbers or UI; floating cards standing in for a scene; three cards in a row; glow, particles, gradients; titles that drift; the logo before the end card; text under 28 px.
