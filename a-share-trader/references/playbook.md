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

A stop must sit below entry (script errors otherwise) and above 跌停价. If the
stop is wider than ~2× ATR, the position is too big for the account, not "safer".

Target: `entry + R × risk`. Default R = 2. `exit` caps the target at 涨停 and sets
`target_capped_by_limit: true` — say the ceiling is the limit, not the plan.

## Time stops

| Instrument | Rule printed in `holding.time_stop` |
|---|---|
| Stock (T+1) | 最迟第 2 个交易日 10:00 前处理 — the first session where selling is legal |
| T+0 (可转债/跨境ETF) | 当日 14:50 前必须处理 |

Rationale: a 打板/突破 entry either gets 溢价 at the next open or it does not.
Holding a failed breakout for a week is how a 2% risk becomes a 12% loss.

## Position sizing defaults

`budget` takes the minimum of four caps and reports which one bound:

| Cap | Default |
|---|---|
| Max loss per trade | 0.5–1.0% of equity (user sets `--max-loss-pct`) |
| Position size | 25% of equity (`--position-cap-pct`) |
| Cash buffer | 5% kept back (`--buffer-pct`) |
| Lot constraint | 100 shares (200 for 科创板), rounded **down** |

High-priced names often cannot be sized: 贵州茅台 at ~1,470 needs ¥147,000 for one
lot. `budget` returns `ok: false` with the equity required — relay that instead of
quietly sizing a fraction.

## Risk gate defaults

| Check | Default | Blocks? |
|---|---|---|
| Stop present | required | yes |
| Stop below entry | required | yes |
| Loss at stop ≤ cap | 1% equity | yes |
| R:R | ≥ 2.0 | yes |
| Target ≤ 涨停 | required | yes |
| Not at 涨停 now | required | warn |
| Tradable (volume > 0) | required | yes |
| Liquidity ≥ 3,000万 | warn only | warn |
| ST/*ST | warn only | warn |
| T+1 conflict | blocks same-day exit | yes |
| Trades per day ≤ 3 | yes | yes |
| Daily realized loss ≥ 3% | stop for the day | yes |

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
