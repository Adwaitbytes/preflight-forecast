# Preflight Forecast: pitch and go-to-market

Adwait Keshari, adwaitkeshari288@gmail.com, [@Adwaitbytes](https://github.com/Adwaitbytes). Track 1, Build a Subnet.

## In one line

A subnet that pays miners to forecast which Bittensor UIDs get pruned next, scored against the chain, and sold through a developer tool people already use.

## The problem

Once its immunity ends, any UID on a full subnet can be replaced by a new registration. On mainnet, 15.3% of UIDs changed hands within a 7-day window over our 41-day backtest ([backtest/REPORT.md](../backtest/REPORT.md)). Every one of those is a lost burn and lost earnings for someone, and no one publishes a calibrated probability that it will happen.

## Why it works as a subnet

- **There is real room to compete.** On held-out mainnet data, 7-day prune risk goes from Brier skill 0.16 for the chain's own rule, to 0.31 for logistic regression, to 0.41 [0.40, 0.43] for gradient boosting (AUC 0.917). Better models earn visibly more.
- **The truth is free and public.** Validators read the outcome from the chain. No labelling, no trusted oracle, no private data.
- **It is cheap to run.** No axon, no servers. A miner sends one commitment per round; a validator does archive reads and one weight transaction per tempo.
- **Copying does not pay.** Forecasts are timelock-sealed and bound to the hotkey. In the end-to-end simulation on 41 days of replayed mainnet, the reference model scores +0.22 and takes all the weight, while the copier, replayer, sybils, baseline submitter and lazy miner all score below zero and end at weight 0.
- **Weights follow the backtest.** Softmax with BETA 15 over a 7-day window: a real 0.19 skill gap is about a 17x weight ratio, while one standard deviation of noise moves weights only about 1.25x ([backtest/REPORT.md](../backtest/REPORT.md) answer (d)).

## Customers

| Segment | What they buy | Why now |
|---|---|---|
| Miners and mining operators | Per-UID prune risk; "is this subnet worth a registration?" | Each wrong registration burns TAO |
| Stakers | Subnet churn as a health signal | 128+ subnets to choose between |
| Validators | Where seats are turning over | Planning where to run |
| Incubators and funds | A data feed on which subnets keep their miners | Due diligence at portfolio scale |
| Agents and integrators | Machine-readable answers over API and MCP | Already calling Preflight today |

## Monetisation beyond emissions

Pricing below is a hypothesis to test, taken from [MECHANISM.md](MECHANISM.md) section 8.3.

| Tier | Price | Includes |
|---|---|---|
| Free | 0 | Median forecasts for the top 10 subnets, one round delayed; the public skill leaderboard |
| Pro | $29 a month, or paid in TAO | Every subnet and family, full forecasts at reveal time, Telegram prune-risk alerts |
| Fund / API | $299+ a month | Bulk API, the historical archive of forecasts and outcomes, webhooks, an SLA; an incubator and fund data feed |

Half of revenue buys the subnet's alpha and burns it on chain; half funds operations (MECHANISM.md 8.4). Better forecasts sell more, which raises the value of what miners earn. When no miner beats the baseline, the owner burns the miner share, so emission only pays for measured skill.

## How we reach customers

1. **Preflight's existing users.** Preflight ([site](https://preflight-lemon.vercel.app)) already serves a site, a `/v1` API, an MCP server for Claude and a Telegram bot. Forecast fields go into the endpoints people already call. One outside integration has called the "should I mine this subnet?" endpoint about 2,000 times since 9 November 2026.
2. **Telegram.** "Your UID's 7-day prune risk crossed 40%" is the first paid alert.
3. **Discord.** The public skill leaderboard and weekly calibration reports in subnet and mining channels.
4. **Incubators.** A churn and prune-risk feed for Bitstarter's pipeline, as the first fund customer.

## Roadmap to mainnet

| When | Milestone |
|---|---|
| By 10 Jan 2027 | Testnet subnet live with the prune-first registry already in the repo; 2 validators and 3 miners; demo video; submission |
| Jan to Feb 2027 | Public testnet season with Preflight users; weekly leaderboard; tune BETA on live rounds; revalidate the 7-day backtest on a longer window |
| Mar 2027 | Mainnet registration (τ258.23 on 15 Dec 2026); at least 2 external validators |
| Q2 2027 | Paid tiers; Telegram alerts; MCP tools for agent builders |

## Honest risks

- The 7-day backtest rests on about one to two independent test weeks. We will revalidate before mainnet.
- Prune forecasts cover the UIDs nearest the prune line on the 10 largest full subnets, up to 160 a round, not every UID.
- Folding Preflight's next-epoch projection into the baseline, and a faster burn-in family, are planned, not built.
- Testnet emission has no value, so the hackathon proves the mechanism works, not that the incentives hold at scale.
- About 2,000 API calls from one integration is a signal of use, not of revenue.

## The ask

**Bitstarter incubation.** Specifically: help funding the mainnet registration, introductions to validators willing to run the subnet from day one, and a first fund customer for the prune-risk feed. In return, the incubator gets a churn and prune-risk feed across every subnet it looks at.
