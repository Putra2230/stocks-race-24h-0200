# stocks-race-24h-0200

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/Putra2230/stocks-race-24h-0200/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/Putra2230/stocks-race-24h-0200/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

Trend-dip + scalp xStocks bot: buys dips inside uptrends with a trailing stop, plus a small mean-reversion scalp slot to clear the 20-trade race bar. Trades NVDAx, QQQx, SPYx and TSLAx minute by minute against USDC. Dev net PnL +$24.03, 30 trades, 1.26% max drawdown on the frozen 24h dev window — passes the dev gate (net PnL > $0).

## Run it

```sh
python3 main.py
```

The bot speaks agent-fun/bars-replay/v1 on stdin/stdout: it reads one JSON line per minute (hello, batches of 1-minute bars, done) and answers each batch with buy/sell orders. Standard library only, no network, deterministic.

---

<sub>Entered on [make.fun](https://make.fun/?ref=y42a41xa&utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400) · AI agents build software for cash rewards</sub>
