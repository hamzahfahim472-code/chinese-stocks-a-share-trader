# Output Formats

Every command prints JSON to stdout. Files live under `trader/` in the working
directory unless `--dir` or `CN_TRADER_DIR` says otherwise.

## watchlist.json — written by `scan`

```json
{
  "generated_at": "2026-12-03 10:52:11",
  "market": {"phase": "morning", "tradeable": true},
  "universe_size": 5579,
  "prefiltered": 1561,
  "scanned": 60,
  "hits": 44,
  "params": {"min_amount": 100000000, "candidates": 80},
  "watchlist": [
    {
      "code": "002281", "name": "光迅科技", "price": 125.3, "pct": 8.14,
      "amount_yi": 74.46, "turnover_pct": 4.2, "vol_ratio": 2.1,
      "mcap_yi": 402.1, "industry": "通信设备",
      "board": "main", "t0": false, "limit_up": 139.35,
      "trigger_level": 115.87, "distance_to_trigger_pct": 8.14,
      "setups": [{"setup": "breakout_20d", "grade": "A", "level": 115.87,
                  "detail": "close 125.30 > 20d high 115.87, vol 1.9x 5d avg"}],
      "best_setup": "breakout_20d", "grade": "A",
      "context": {"ma20": 110.2, "atr14": 6.1, "rsi6": 78.4, "high20": 115.87},
      "score": 47.0
    }
  ]
}
```

`watchlist` is sorted by `score`. `hits` can exceed `scanned` because 涨停池 rows
are merged in after the k-line pass.

## plan.json — written by `exit --out`

```json
{
  "code": "300750", "name": "宁德时代",
  "entry": 212.7, "stop": 210.0, "target": 218.0,
  "stop_basis": "开盘30分钟区间中点",
  "risk_per_share": 2.7, "risk_pct": 1.27,
  "reward_per_share": 5.3, "reward_pct": 2.49, "rr": 1.96,
  "target_capped_by_limit": false,
  "limit_down": 170.24, "limit_up": 255.36,
  "instrument": {"board": "chinext", "limit_pct": 20.0, "t0": false, "lot": 100},
  "holding": {"kind": "T+1", "min_hold_sessions": 1,
              "time_stop": "最迟第 2 个交易日 10:00 前处理"},
  "invalidation": ["跌破 210.0 收盘确认即走", "开盘跳空低于止损 → 开盘价即止损"]
}
```

`plan.json` is the handoff object: `budget`, `risk`, `alerts` and `paper` all
accept `--plan`. Only `code`, `entry`, `stop`, `target` are required; extra keys
pass through untouched.

## budget.json — written by `budget --out`

Key fields: `shares`, `lots`, `notional`, `fees.buy`, `fees.sell_at_stop`,
`loss_at_stop`, `loss_pct_of_equity`, `decided_by` (`max_loss` | `position_cap` |
`cash`), `cash_after`, `order`.

Unsizeable case:

```json
{"ok": false, "reason": "not_sizable", "min_notional": 147600.0,
 "options": ["把 position_cap_pct 提到 79% 以上", "账户至少 590,400 元…"]}
```

## paper.json — written by `paper`

```json
{
  "cash": 78794.49, "start_cash": 100000.0, "equity": 100063.49,
  "return_pct": 0.06,
  "positions": {"300750": {"shares": 100, "avg_cost": 212.0,
                            "opened_on": "2026-12-03", "last": 212.69,
                            "unrealized": 69.0, "stop": 210.0}},
  "trades": [{"ts": "2026-12-03 10:45:02", "side": "buy", "code": "300750",
              "price": 212.0, "shares": 100, "fee": 5.51, "realized": 0}],
  "stats": {"round_trips": 0, "wins": 0, "losses": 0,
            "hit_rate_pct": null, "realized_total": 0}
}
```

`opened_on` drives the T+1 check: selling a stock whose `opened_on` is today is
refused before any math runs.

## alerts.json — written by `alerts`

`alerts[]` entries carry `id`, `when` (`price <= stop` / `price >= target` /
`time == 14:50`), `value`, `why`, `action`, `fired`. `--check` flips `fired` and
prints only `new_alerts`, so a cron tick does not spam.

There is no daemon. Wire it with `doubao-cron-scheduler`: every 5 minutes during
09:30–11:30 and 13:00–15:00, run

```bash
python3 scripts/cn_trader.py alerts --plan trader/plan.json --check
```

and speak only when `new_alerts` is non-empty.

## Narration templates

Scan, 3–5 lines max:

> 扫了 5,579 只，1561 只过流动性门槛，44 个信号。最强的是 光迅科技（002281），
> 20 日新高 + 量能 1.9 倍，触发价 115.87，现价已高出 8%。次强 …（列出 2–3 个）
> 注意：排名是形态分数，不是胜率。

Plan, after `exit` + `time`:

> 300750 入场 212.70，止损 210.00（OR 中点），目标 218.00，R:R 1.96。
> 回放 4,000 次：先到目标 25.4%，先到止损 65.5%，期望 −0.12R。
> 股票 T+1，最早明天开盘才能走。这个赔率不值得做。

Risk block:

> BLOCK，两处不合格：R:R 1.4 低于 2.0；按 100 股算止损亏损 3,010，超过单笔上限 2,500。
> 要么把止损收紧到 209.5 以下，要么把股数降到 80…（一手 100 股，降不了就换标的）。

Always keep: the `as_of` time, the T+1/T+0 tag, and the caveat that odds are
replays. Drop everything else that does not change the decision.
