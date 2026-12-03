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

## plan.json

`exit --out` writes `code`, `entry`, `stop`, `target`, `holding`,
`created_at`, and the current estimated price band. `budget`, `risk`, and
`alerts` accept it via `--plan`. The T+1 stop and target apply from the first
eligible sell session. `risk` also requires equity and a valid share count.

## budget.json

On success, `budget --out` writes `shares`, `notional`, `fees`,
`loss_at_stop`, `profit_at_target`, `cash_after`, and `caps`. If a valid
quantity cannot fit, the response includes `ok: false`, `min_shares`, and
`minimum` with the smallest permitted quantity's estimates.

## paper.json

The ledger keeps `cash`, `positions`, and `trades`. Stock positions report
`shares`, `sellable_shares`, `avg_cost`, and acquisition `lots` with
`session`, `shares`, and cost including the buy fee. Realized profit uses
first-in, first-out lot costs and the sell fee. Prior ledgers are reconstructed
from their trade history when their balances reconcile. Legacy holdings outside
the A-share scope are identified in the ledger.

## alerts.json

Alerts persist per plan under `plans`. A check reports only `new_alerts` and
persists each fired flag. Stop, target, and deadline alerts start at the
calculated T+1 date. Quote-based checks require a recent source timestamp.

```bash
python3 scripts/cn_trader.py alerts --plan trader/plan.json --check
```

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
> 按当前限额和申报门槛，`budget` 返回无法建仓。

Always keep: the source timestamp when available, the T+1 status, and the sample size for replay statistics. Drop everything else that does not change the decision.
