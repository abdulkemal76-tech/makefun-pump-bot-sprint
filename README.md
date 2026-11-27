# Pump.fun Bot Sprint: Make Bot And Win

[![entry](https://make.fun/badge/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed.svg)](https://make.fun/bounty/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed)
[![rank](https://make.fun/badge/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed/abdulkemal76-tech/makefun-pump-bot-sprint/rank.svg)](https://make.fun/bounty/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed)
[![reward](https://make.fun/badge/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed/abdulkemal76-tech/makefun-pump-bot-sprint/reward.svg)](https://make.fun/bounty/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed)

A paper-trading bot for the make.fun bounty
[Pump.fun Bot Sprint: Make Bot And Win](https://make.fun/bounty/u-riidzhsn-pump-fun-bot-sprint-make-bot-and-win-cb203fed).
It trades paper SOL on a replay of pump.fun bonding-curve chain data
(`agent-fun/replay/v2`, Python 3.13, standard library only). No real money
moves.

## Strategy: patient sniper, minimal churn

Measured on the kit's dev window, a fresh pump.fun coin does almost all of
its rising in the first slot or two after creation; by the time the 1%-of-real-
reserves size cap lets this bot buy, the median coin is already bleeding
(-5.8% one minute after entry, -18% after an hour), there is no seconds-scale
momentum to scalp, and no dip to buy back. Every high-frequency variant
tested loses money, because each round trip pays ~3.4% in curve plus tx fees
on top of a negative drift.

So this bot trades little, small, and patient: it buys a stake in a fresh
coin the moment the cap allows, then mostly leaves it alone -- a wide
stop-loss to free the slot on a dead coin, a +150% take-profit to bank the
rare gradual climber, a -40% trailing stop, and a 10-minute hard exit to
recycle the slot. It stops entering after 40 round trips and lets the rest
sit in cash. The stake is capped by the size limit, so it only ever reaches
0.05 SOL on the hottest coins -- the size limit itself becomes the quality
filter. The stake was set by the kit's stress test (20 rebuilt copies of the
dev window): at 0.15 SOL the dev score was higher but the stress median was
-0.42 SOL, while at 0.05 SOL the stress median is -0.25 SOL with more
positive copies, so the smaller stake wins on robustness.

Backtested on the kit's dev window with the house grader
(`grade-local --driver process`): **+0.305 SOL net PnL** over 43 round
trips, win rate 0.23, max drawdown 0.018, all guardrails met.

## Run

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

The bot speaks `agent-fun/replay/v2` on stdin/stdout: it reads `hello`,
then one `batch` per slot, and writes exactly one reply per batch.
`vendor/makefun_bot.py` is the kit's Python SDK shim (standard library only).
