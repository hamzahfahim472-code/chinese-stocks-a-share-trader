---
name: a-share-trader
description: A-share short-term trading workbench, ported from the day-trader-skill pack to China's market rules. Eleven deterministic commands cover market scan, entry timing, stop/target planning, Monte Carlo replay, risk gating, position sizing, paper book, price alerts, news context, 龙虎榜 follow-through and earnings context. Use when the user wants to scan A-shares for setups, time an entry, size a position, set a stop, test a trade before risking money, check 涨停/龙虎榜/游资 activity, or asks anything like "帮我扫一下A股", "这个票能不能买", "止损设哪", "仓位多少", "回测一下这笔", "今天谁在涨停", "这个位置值不值得进". Use for mainland Chinese A-share stocks on Shanghai, Shenzhen, and Beijing exchanges and for reviewing T+1 and 涨跌停 constraints. Paper-trading workflows only.
---

# Chinese Stocks A-Share Trader

Eleven commands, each doing one job, all printing JSON. Read-only: it cannot place an
order anywhere. Paper trading is the default and the only book it keeps.

Ported from the US `day-trader-skill` pack, re-cut for A-share mechanics: **T+1**,
**±10/20/30% price limits**, **100-share lots**, **集合竞价**, **涨停板**, **龙虎榜**.

## Hard rules (violating these makes the output wrong, not just imprecise)

1. **T+1.** Today's purchases become sellable next trading session.
   Use the paper ledger's `sellable_shares` when discussing an existing position.
2. **Session-specific bands.** Treat the current price band as an estimate for
   regular sessions. A planned stop or target is conditional on the next eligible
   session's band and on available liquidity.
3. **Entry and risk.** Treat limit-up, stale data, missing position size or missing
   equity as unavailable for a definitive entry. Honor every `risk` block.
4. **Data provenance.** Use numbers printed by the commands. Give the provider
   and `source_timestamp` where available. If it is absent or stale, say so.
5. **Replay.** Report eligible fills, incomplete outcomes, and the historical
   session count alongside any sample percentages. Treat the results as historical.
6. **One command per question.** Combine commands when the user asks for the
   full workflow. Start a simulated fill only after the user asks to record it.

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
python3 scripts/cn_trader.py quote 600519,300750,920001

python3 scripts/cn_trader.py scan --top 10 --candidates 80 --min-amount 1e8
python3 scripts/cn_trader.py entry --code 300750 --or-min 30
python3 scripts/cn_trader.py exit  --code 300750 --entry 212.7 --stop-mode or --r 2 --out trader/plan.json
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

Check `coverage` on scans and disclose missing data. If a source request
fails, report the failure. The exchange calendar covers 2026.

## Reading the output

- `scan` → `watchlist[]` sorted by `score`. `best_setup` + `grade` is the thesis,
  `trigger_level` is where `entry` should watch, `distance_to_trigger_pct` tells
  you how far. Grades: A = breakout with volume expansion, B = valid but weaker,
  C = mean-reversion only.
- `entry` reports a current `triggered` result, or a status explaining why
  the signal is waiting, historical, at limit-up, or observation-only.
- `exit` gives the planned `stop`, `target`, `rr` and T+1 `holding.time_stop`.
- `time` reports `historical_same_rule.completed` and `incomplete`. Use
  `odds` only when present and flag fewer than 20 completed observations.
- `risk` reports `verdict` and `blocked_by`. Report material warnings.
- `budget` reports fee-inclusive `loss_at_stop` and valid `shares`. When
  `ok` is false, show the minimum quantity and its estimated cost.
- `paper` reports `sellable_shares` for each position and uses acquisition
  sessions to enforce T+1.

## Splitting the work with the agent's own tools

The scripts own prices, bars, limits, fees, 涨停池 and 龙虎榜. The agent owns
narrative: 公告, 新闻, 业绩, 机构观点. `news` and `earnings` print an
`agent_tasks[]` list — run those queries with `seed_finance_lookup`,
`seed_finance_search`, `general_search`, then merge, tagging each item with the
time and a −2..+2 impact. If nothing can be verified, write "未找到可核实的公开消息，异动原因未知".
Never fabricate a reason for a move.

## What this skill refuses

- Real order placement. There is no broker connector; `paper` is the book.
- Same-day round trip on a stock. Say T+1 and move on.
- Guaranteed fills at price limits or at a planned stop.
- Buy recommendations without a plan: no stop, no size, no exit = not a trade.
- Long-horizon valuation and instruments outside mainland A-share stocks.

## References

- `references/market-rules.md` — T+1, limits by board, auction windows, fees,
  lots, 临停, 龙虎榜 and 北向 disclosure timing. Read before explaining mechanics.
- `references/playbook.md` — setup definitions, grading, stop selection, R
  multiples, 涨停/退潮 reading, default risk policy. Read before judging a setup.
- `references/data-endpoints.md` — endpoint list, field maps, cache, fallbacks,
  known gaps. Read when a fetch fails or a field looks wrong.
- `references/output-formats.md` — JSON schemas for watchlist/plan/budget/paper/
  alerts, plus narration templates. Read when writing files or explaining output.
