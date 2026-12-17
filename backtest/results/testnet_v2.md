# Offline validation of registry/testnet_v2.json

Written by `uv run python backtest/testnet_v2.py registry/testnet_v2.json` (prune-only copy of the demo registry for comparison). Mainnet panel blocks 9,074,700 to 9,722,700 (90 days, 6-hour grid), engine scoring, weekly windows, skill against the engine's chosen baseline (B2 whenever 3 miners forecast).


## testnet_v2.json  (preflight-forecast testnet v2)
sha256 d3e6f0c41bdfce0ffac1fc9914ae8e20755645b39e0793d1e7b16215436ecdb7; rounds 1..2064 of 300 blocks, genesis 9,096,300, 11 weekly windows (the first week only seeds the B1/B2 choice)
| window | instances | scored | pruned | event rate | B1 mean | baseline | honest | persistence | copier | lazy |
|---|---|---|---|---|---|---|---|---|---|---|
| W1 | 13152 | 12812 | 2931 | 0.229 | 0.249 | B2 | +0.349 | -0.438 | -0.247 | -1.000 |
| W2 | 13096 | 12696 | 3824 | 0.301 | 0.297 | B2 | +0.275 | -0.318 | -0.198 | -1.000 |
| W3 | 13288 | 12944 | 2774 | 0.214 | 0.265 | B2 | +0.324 | -0.507 | -0.268 | -1.000 |
| W4 | 13152 | 12836 | 2827 | 0.220 | 0.238 | B2 | +0.410 | -0.549 | -0.237 | -1.000 |
| W5 | 13272 | 12971 | 2746 | 0.212 | 0.222 | B2 | +0.434 | -0.645 | -0.252 | -1.000 |
| W6 | 13328 | 12993 | 2784 | 0.214 | 0.236 | B2 | +0.301 | -0.353 | -0.259 | -1.000 |
| W7 | 13392 | 13026 | 3003 | 0.231 | 0.253 | B2 | +0.274 | -0.280 | -0.232 | -1.000 |
| W8 | 13376 | 13010 | 2773 | 0.213 | 0.224 | B2 | +0.322 | -0.343 | -0.274 | -1.000 |
| W9 | 13104 | 12788 | 2741 | 0.214 | 0.243 | B2 | +0.295 | -0.374 | -0.265 | -1.000 |
| W10 | 12248 | 11930 | 2675 | 0.224 | 0.239 | B2 | +0.336 | -0.332 | -0.248 | -1.000 |
| W11 | 12432 | 12108 | 2163 | 0.179 | 0.215 | B2 | +0.517 | -0.590 | -0.344 | -1.000 |
| all | 143840 | 140114 | 31241 | 0.223 | | | +0.349 ± 0.076 (min +0.274) | -0.430 ± 0.124 (min -0.645) | -0.257 ± 0.036 (min -0.344) | -1.000 ± 0.000 (min -1.000) |

## For comparison: the demo's prune rule (12 h, 5 subnets by pool TAO, 8 UIDs each, history 1 day)


sha256 7a907cde43104720550c4956115f73936fe1494c6fedee6cea1772d539d5a06f; rounds 1..2088 of 300 blocks, genesis 9,092,700, 11 weekly windows (the first week only seeds the B1/B2 choice)
| window | instances | scored | pruned | event rate | B1 mean | baseline | honest | persistence | copier | lazy |
|---|---|---|---|---|---|---|---|---|---|---|
| W1 | 6720 | 6720 | 0 | 0.000 | 0.010 | B1 | +0.000 | +0.000 | -0.007 | -1.000 |
| W2 | 6720 | 6668 | 553 | 0.083 | 0.090 | B2 | +0.046 | -0.061 | -0.143 | -1.000 |
| W3 | 6720 | 6718 | 17 | 0.003 | 0.016 | B1 | -1.000 | -0.015 | -1.000 | -1.000 |
| W4 | 6720 | 6720 | 0 | 0.000 | 0.010 | B1 | +0.000 | +0.000 | -0.001 | -1.000 |
| W5 | 6720 | 6718 | 24 | 0.004 | 0.013 | B1 | -0.495 | -0.000 | -0.496 | -1.000 |
| W6 | 6720 | 6718 | 24 | 0.004 | 0.013 | B2 | -0.030 | -0.058 | -0.017 | -1.000 |
| W7 | 6720 | 6698 | 232 | 0.035 | 0.044 | B1 | -0.140 | -0.000 | -0.266 | -1.000 |
| W8 | 6720 | 6673 | 399 | 0.060 | 0.057 | B2 | -0.045 | -0.098 | -0.230 | -1.000 |
| W9 | 6720 | 6707 | 139 | 0.021 | 0.042 | B1 | -0.339 | -0.003 | -0.394 | -1.000 |
| W10 | 6720 | 6705 | 169 | 0.025 | 0.035 | B2 | +0.035 | -0.113 | -0.050 | -1.000 |
| W11 | 6720 | 6715 | 57 | 0.008 | 0.022 | B2 | +0.096 | -0.329 | -0.074 | -1.000 |
| all | 73920 | 73760 | 1614 | 0.022 | | | -0.170 ± 0.328 (min -1.000) | -0.062 ± 0.098 (min -0.329) | -0.243 ± 0.300 (min -1.000) | -1.000 ± 0.000 (min -1.000) |

## Every rule tried (24 h horizon unless stated; honest = mean ± sd of weekly engine skill, worst week)

| Rule | Event rate | honest | persistence | copier |
|---|---|---|---|---|
| demo: 12 h, top 5 by pool TAO × 8 | 0.022 | −0.170 ± 0.328 (−1.000) | −0.062 | −0.243 |
| top 10 by pool TAO × 8 | 0.105 | +0.412 ± 0.218 (+0.053) | −0.429 | −0.249 |
| top 20 by pool TAO × 4 | 0.115 | +0.483 ± 0.097 (+0.383) | −0.395 | −0.290 |
| churn: 5 of top 32 × 8 | 0.567 | +0.070 ± 0.063 (−0.018) | −0.221 | −0.340 |
| churn: 5 of all × 8 | 0.614 | −0.006 ± 0.049 (−0.101) | −0.025 | −0.522 |
| churn: 5 of top 32 × 8, history 2 d | 0.567 | +0.095 ± 0.056 (−0.008) | −0.267 | −0.340 |
| churn: 10 of top 10 × 8 | 0.177 | +0.385 ± 0.190 (+0.073) | −0.485 | −0.243 |
| **churn: 10 of top 20 × 8 (chosen)** | **0.223** | **+0.349 ± 0.076 (+0.274)** | **−0.430** | **−0.257** |
| churn: 10 of top 16 × 8, history 2 d | 0.230 | +0.372 ± 0.072 (+0.271) | −0.493 | −0.266 |

The lazy miner abstains on every prune and scores −1.000 under every rule. Picking only the
heaviest-churn subnets backfires: nearly every UID at the prune line goes within a day, the
event rate passes 55% and there is little left to forecast. The chosen rule keeps the event
rate steady at 18–30% in every week, because it follows registrations wherever they are, and
its worst week (+0.27) is the best worst week of the churn rules. Top 20 by pool TAO × 4 has
a higher mean, but its event rate depends on the richest subnets still churning, which the
live run showed they no longer do (the top 5 had 0 registrations in the last day).
