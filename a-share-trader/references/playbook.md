# Playbook

The setups in `scripts/indicators.py`, how they are graded, and the defaults the
scripts assume. Use this to judge a signal, not to invent one.

## Setups

| id | Definition (code) | Grade | Trade it as |
|---|---|---|---|
| `breakout_20d` | close > prior 20-day high; vol > 1.5× 5-day avg → A, else B | A / B | Continuation. Entry on strength, stop under the breakout level |
| `pullback_ma20` | MA20 > MA60 (uptrend), low tags MA20 within 1%, closes back above | B | Dip buy in an uptrend, stop under MA20 |
| `volume_surge` | vol > 2.2× 20-day avg and close in the top third of the day's range | B | Absorption / 抢筹, needs a level to trade against |
| `first_board` (首板) | 涨停 with `streak == 1`, ≤1 炸板, 封单 meaningful | B | Next-day 溢价 play, only via 次日, never at the seal |
| `oversold_bounce` | RSI(6) < 22 then first up bar | C | Mean reversion only, half size, no holding |

`scan` scores them: setup weight ×10, +8 for grade A, +5 if 换手 3–18%, +4 if
量比 ≥1.5, +4 if 成交额 ≥5亿, −4 if RSI6 > 88 (too hot to chase), −12 if already
sealed at 涨停, +1 for 20% boards. Score is a sort key, not a probability.

## Entry

Default rule: **opening range**. First 30 minutes (09:30–10:00), then the first
completed 5-minute bar that **closes** above the range high with volume ≥1.5× the
session's average bar volume. A wick through the level is not an entry.

Alternatives the user may ask for:
- A specific level (20-day high from `scan`) via `--level`.
- 回踩不破 + 缩量 → enter on the reclaim bar, not the dip.

Never enter:
- at 涨停 (unfillable),
- in the first 5 minutes (price discovery, widest spread),
- into a 一字板 (换手 <1%).

## Stops

`exit` supports four bases; default is the opening-range midpoint.

| `--stop-mode` | Level | When |
|---|---|---|
| `or` (default) | OR midpoint | Intraday breakout with a clean range |
| `range` | OR low | Wider tolerance, smaller size |
| `atr` | entry − 1.5 × ATR14 | No usable intraday range, or overnight plan |
| `pct` | entry × (1 − p%) | User insists on a fixed percent |
| `price` | explicit | Level-based (below 前低, below 缺口) |

Place the stop below entry. The target is `entry + R × risk`, with a default
R of 2. The plan gives the buy-session band for context. Reassess the band and
available liquidity on the first eligible sell session. A gap can cause a loss
larger than the planned stop.

## Time stop

For the default one-session hold, review the position by 10:00 Asia/Shanghai on
the next trading day. `time` applies T+1 before replaying the next session.

## Position sizing defaults

`budget` finds the largest valid board quantity whose fee-inclusive stop loss
and entry cost fit the risk and cash caps, and whose entry notional fits the
position cap. The defaults are 1% equity risk, 25% position notional, and a 5%
cash buffer. If the minimum allowed quantity fails a cap, it reports
`ok: false` and the minimum-size estimates.

## Risk gate defaults

| Check | Default treatment |
|---|---|
| Plan prices, share quantity, and equity | Required |
| Current continuous session and fresh quote | Required |
| Entry within today's band and below limit-up | Required |
| Estimated loss at stop including fees | At or below 1% of equity |
| Estimated reward-to-risk including fees | At least 2.0 |
| Turnover below ¥30 million | Warning |
| Risk warning, delisting or same-day exit | Block |
| Existing paper fills and realized loss | Block once daily thresholds are reached |

## Reading 涨停板 and 情绪

- **连板高度** (`smart.streak_leaders`): the tallest streak is the market's risk
  appetite. 6板 → 5板 → 3板 over days means 退潮.
- **炸板率** (`breaks` in 涨停池, `zbc` field): rising 炸板 with falling count =
  money leaving. Two 炸板 on a 首板 is a skip.
- **封单** (`seal_fund`): below ~5,000万 on a small cap is a weak seal.
- **首板 vs 连板**: 首板 is a fresh story, 连板 is 情绪 continuation with much
  higher variance. Different stop logic — 首板 stop is the 涨停价 minus one tick,
  连板 stop is the previous close.
- **龙虎榜席位**: 机构专用 + 深股通 buying = durable; 知名游资 一日游 = next-day
  exit liquidity. Read `explain` ("4家机构买入"), not only `net_buy`.

## What "good odds" means here

`time` prints target-first vs stop-first from resampled bars. A 2R plan needs
~33% target-first to break even before costs; below that the setup is a coin flip
you are paying fees to play. If `expected_R < 0.1`, say the edge is not there —
that is the honest output, not a reason to widen the target.

The historical replay is the more useful half: it applies the same rule to every
past session in the window. Under 20 sessions, treat it as anecdote.
