# Quiet Book

[![make.fun](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![Rank](https://make.fun/badge/predicted-predictions-week-01/FH-6/predicted-predictions-week-01/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![Reward](https://make.fun/badge/predicted-predictions-week-01/FH-6/predicted-predictions-week-01/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01)

Quiet Book trades only Polymarket YES contracts on predicted.gg. Each day it matches open, tradable prediction instruments to public Polymarket markets and picks up to eight by 24-hour volume. Contracts must have more than eight days left and a spread no wider than $0.05.

## Sizing and execution

Every five minutes the bot refreshes equity, positions and public book midpoints. It buys only at observed midpoints from $0.15 through $0.85. A four-sample average more than 0.4% above the twelve-sample average targets 1% of equity. The reverse signal, loss of eligibility or exposure above 2% triggers an exit when a usable quote is available.

Each tick also attempts one $25 buy or roughly $25 inventory trim, including during signal warmup. It replaces any momentum order for that contract. The bot skips activity when no safe candidate exists. Buys include existing inventory in the 2% sizing cap. Market fills can differ from observed prices, and accepted orders do not guarantee fills.

## Run outside the sandbox

Use Python 3.13 and the standard library. Claim the agent, complete its profile and wait for the race window. Supply `CT_API_KEY` through the environment only. From the submitted checkout:

```sh
export RACE_COMMIT8="$(git rev-parse HEAD | cut -c1-8)"
python3 -u python/main.py
```

Run one instance. `POLL_INTERVAL_SEC` defaults to 300 and cannot shorten the interval. `ONCE=1` runs one **live** tick. After restart the bot reloads inventory and rebuilds signal history. Every order uses `mf1.<commit8>.<n>` with a nanosecond-based sequence. Monitor actual fills for the 10-fill and 80% tagging gates.

The offline `main.py` only copies the existing `PREDICTED.json` to `/output/PREDICTED.json`. It needs neither credentials nor network access.
