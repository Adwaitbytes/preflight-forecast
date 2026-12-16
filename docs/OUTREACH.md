# Outreach templates

Short messages to copy, adjust and send. Keep them personal: change the greeting, add one line about why you are asking this person.

## 1. Asking a friend or Bittensor Federation India to run a miner

**Direct message to a friend**

> Hey, I am building a Bittensor subnet for the global hackathon and it is live on testnet (netuid 726). Would you run a miner for a few days? It takes about 15 minutes, needs no GPU or open port, and runs fine on a laptop. Testnet TAO only, so it costs you nothing. The guide is here: https://github.com/Adwaitbytes/preflight-forecast/blob/main/docs/MINING.md
>
> If you get stuck, message me and I will send you some testnet TAO or help you debug. Thanks a lot.

**Post for the Bittensor Federation India community**

> Hi all, Adwait here. I am building Preflight Forecast for the Bittensor Global Hackathon: a subnet where miners forecast which UIDs get pruned next, scored against the chain itself.
>
> It is live on testnet as netuid 726, and I am looking for a few people to run miners so the leaderboard is not just my own neurons. Setup is about 15 minutes, no GPU, no axon, no open ports. Guide: https://github.com/Adwaitbytes/preflight-forecast/blob/main/docs/MINING.md
>
> If you need testnet TAO, reply here or DM me with your coldkey address. If you think you can beat the reference model, even better: strategies are plain Python in `src/forecast/strategies.py`.

## 2. Asking a subnet owner or miner for a letter of intent

**To a subnet owner**

> Hi [name], I am Adwait Keshari, the builder of Preflight (a Bittensor debugger: site, API, MCP server and Telegram bot). For the global hackathon I am building Preflight Forecast, a subnet that produces calibrated odds that each UID loses its seat within 1 or 7 days. A version already runs in Prune Radar: https://preflight-lemon.vercel.app/radar
>
> A quick question: would prune-risk forecasts be useful for your subnet, for example to see which of your miners are close to the line, or to watch churn over time? If yes, would you be willing to write two or three sentences saying so, as a letter of intent for the submission? It does not commit you to anything.
>
> Happy to show you your own subnet's view first. Thanks for your time.

**To a miner or mining operator**

> Hi [name], I am Adwait Keshari. I am building a forecast of which Bittensor UIDs get pruned next, scored against the chain: https://preflight-lemon.vercel.app/radar shows today's version for any subnet.
>
> Would you use prune-risk forecasts for your own miners, for example an alert before a UID drops into danger, or a check before paying a registration burn? If so, a short note saying that (two or three sentences is plenty) would help my hackathon submission a lot. Any feedback on what would make it more useful is just as welcome.

## 3. Post for X

> Preflight Forecast: a Bittensor subnet where miners forecast which UIDs get pruned next, and the chain decides who was right.
>
> Forecasts are sealed with drand timelock, so nobody can copy them. Validators pay only for skill above free baselines.
>
> Live on testnet, netuid 726.
>
> Board: https://adwaitbytes.github.io/preflight-forecast/board/
> Prune Radar: https://preflight-lemon.vercel.app/radar
> Code: https://github.com/Adwaitbytes/preflight-forecast
>
> Built for the Bittensor Global Hackathon. Want to mine? 15 minute guide in the repo.

Attach the gallery images: `docs/img/prune-radar-sn19.png` (Prune Radar on SN19) and a screenshot of the board.
