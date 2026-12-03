---
name: a-share-trader
description: A-share short-term trading workbench, ported from the day-trader-skill pack to China's market rules. Eleven deterministic commands cover market scan, entry timing, stop/target planning, Monte Carlo replay, risk gating, position sizing, paper book, price alerts, news context, 龙虎榜 follow-through and earnings context. Use when the user wants to scan A-shares for setups, time an entry, size a position, set a stop, test a trade before risking money, check 涨停/龙虎榜/游资 activity, or asks anything like "帮我扫一下A股", "这个票能不能买", "止损设哪", "仓位多少", "回测一下这笔", "今天谁在涨停", "这个位置值不值得进". Also use for T+0 instruments (可转债/跨境ETF) and for reviewing a trade plan against T+1 and 涨跌停 constraints. Not for Hong Kong/US stocks, not for long-term DCF valuation, not for placing real orders.
---

# A-Share Trader

Eleven commands, each doing one job, all printing JSON. Read-only: it cannot place an
order anywhere. Paper trading is the default and the only book it keeps.

Ported from the US `day-trader-skill` pack, re-cut for A-share mechanics: **T+1**,
**±10/20/30% price limits**, **100-share lots**, **集合竞价**, **涨停板**, **龙虎榜**.

## Hard rules (violating these makes the output wrong, not just imprecise)

1. **T+1 first.** A stock bought today cannot be sold today. Never present an
   intraday round trip on a stock. Only 可转债, 跨境/债券/黄金 ETF are T+0 —
   `instrument()` decides, not the user's wish.
2. **Price limits are walls.** A stop below 跌停价 or a target above 涨停价 cannot
   fill. `exit` caps the target at 涨停 and flags it; say so.
3. **涨停价买不到.** If price is at 涨停, the entry is unfillable. Report
   "只能次日参与", never "现价买入".
4. **Numbers come from a command.** Never type a price, an ATR or an odds figure
   that a script did not print. Quote the `as_of` timestamp.
5. **Odds are replays, not forecasts.** Always carry the caveat when quoting them.
6. **One command per question.** Do not merge scan + entry + risk into one run
   unless the user asked for the whole loop.

## Which command for which question

| User says | Command | Writes |
|---|---|---|
| "扫一下盘" "有什么机会" "找突破" | `scan` | `trader/watchlist.json` |
| "现在能进吗" "等哪个价" | `entry` | – |
| "止损设哪" "目标多少" | `exit` | optional plan JSON |
| "这笔胜率多少" "先回放一下" | `time` | – |
| "帮我看看这单能不能下" | `risk` | – |
| "买多少股" "仓位多大" | `budget` | optional order JSON |
| "记一笔" "模拟盘" "持仓" | `paper` | `trader/paper.json` |
| "到价提醒" "盯着止损" | `alerts` | `trader/alerts.json` |
| "有什么消息" "为什么涨" | `news` | – |
| "龙虎榜" "游资" "谁在涨停" | `smart` | – |
| "财报怎么样" "业绩" | `earnings` | – |
| 市场状态 / 是否开盘 | `status` | – |

## The loop

Run in this order unless the user jumps in mid-way. Each step consumes the
previous step's JSON.

```
scan ──► news ──► exit ──► time ──► budget ──► risk ──► alerts ──► paper
 │                          ▲                                      │
 └────────── entry ─────────┘                            journal / stats
```

`risk` is the gate: a BLOCK means do not proceed, and you say why in the user's
words. `budget` before `risk`, because risk needs a share count.

## Commands

All from the skill directory; `CN_TRADER_DIR` overrides the `trader/` state folder.

```bash
python3 scripts/cn_trader.py status
python3 scripts/cn_trader.py quote 600519,300750,127056,510300

python3 scripts/cn_trader.py scan --top 10 --candidates 80 --min-amount 1e8
python3 scripts/cn_trader.py entry --code 300750 --or-min 30
python3 scripts/cn_trader.py exit  --code 300750 --entry 212.7 --stop-mode or --r 2
python3 scripts/cn_trader.py time  --code 300750 --entry 212.7 --stop 210 --target 218
python3 scripts/cn_trader.py budget --plan trader/plan.json --equity 200000 --max-loss-pct 0.5
python3 scripts/cn_trader.py risk   --plan trader/plan.json --equity 200000 --shares 100
python3 scripts/cn_trader.py alerts --plan trader/plan.json
python3 scripts/cn_trader.py alerts --plan trader/plan.json --check   # cron tick
python3 scripts/cn_trader.py paper  buy --code 300750 --price 212.7 --shares 100
python3 scripts/cn_trader.py paper  list
python3 scripts/cn_trader.py news   --codes 300750,002281
python3 scripts/cn_trader.py smart  --top 15 --min-net 5e7
python3 scripts/cn_trader.py earnings --code 300750
```

Runtime: `scan` sweeps ~5,500 names in about a minute; everything else is 1–3 s
and cached per day. Endpoints are flaky — the library retries 6× with host
fallback. If a command still fails, say the data source refused, do not invent
prices.

## Reading the output

- `scan` → `watchlist[]` sorted by `score`. `best_setup` + `grade` is the thesis,
  `trigger_level` is where `entry` should watch, `distance_to_trigger_pct` tells
  you how far. Grades: A = breakout with volume expansion, B = valid but weaker,
  C = mean-reversion only.
- `entry` → `status` is `waiting`, `triggered`, `broken_no_volume`, or
  `no_session_data`. Only `triggered` is an entry. `waiting` means say the price
  and the gap, nothing else.
- `exit` → `stop`, `target`, `rr`, plus `holding.time_stop` which already encodes
  T+1 vs T+0.
- `time` → `odds.target_first_pct` vs `stop_first_pct`, `expected_R`, and
  `historical_same_rule` for the same rule on past sessions. If
  `historical_same_rule.sessions < 20`, say the sample is too thin to lean on.
- `risk` → `verdict` and `blocked_by[]`. Report every warning, not just the block.
- `budget` → `shares`, `loss_at_stop`, `decided_by` (which cap bound it).
- `paper` → T+1 refusals are the feature, not a bug. Explain 可用股数 0.

## Splitting the work with the agent's own tools

The scripts own prices, bars, limits, fees, 涨停池 and 龙虎榜. The agent owns
narrative: 公告, 新闻, 业绩, 机构观点. `news` and `earnings` print an
`agent_tasks[]` list — run those queries with `seed_finance_lookup`,
`seed_finance_search`, `general_search`, then merge, tagging each item with the
time and a −2..+2 impact. If nothing is found, write "无公开消息，属资金行为".
Never fabricate a reason for a move.

## What this skill refuses

- Real order placement. There is no broker connector; `paper` is the book.
- Same-day round trip on a stock. Say T+1 and move on.
- Targets above 涨停 or stops below 跌停 presented as achievable.
- Buy recommendations without a plan: no stop, no size, no exit = not a trade.
- Long-horizon valuation, HK/US names, options, futures.

## References

- `references/market-rules.md` — T+1, limits by board, auction windows, fees,
  lots, 临停, 龙虎榜 and 北向 disclosure timing. Read before explaining mechanics.
- `references/playbook.md` — setup definitions, grading, stop selection, R
  multiples, 涨停/退潮 reading, default risk policy. Read before judging a setup.
- `references/data-endpoints.md` — endpoint list, field maps, cache, fallbacks,
  known gaps. Read when a fetch fails or a field looks wrong.
- `references/output-formats.md` — JSON schemas for watchlist/plan/budget/paper/
  alerts, plus narration templates. Read when writing files or explaining output.
