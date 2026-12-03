# Chinese Stocks A-Share Trader

A short-term research and paper-trading workbench for mainland Chinese A-share
stocks. It adapts the eleven workflows in
[Jakeschincariol/day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill)
to Shanghai and Shenzhen stocks, with optional Beijing Exchange scan coverage.

| Market rule | How the workbench handles it |
|---|---|
| T+1 stock sales | The ledger tracks each acquisition separately. Shares bought during a session become sellable in the next trading session. |
| Daily price bands | Regular board limits are ±10%, ±20% or ±30%. The risk check blocks limit-up entries. Replay accounts for next-session gaps and treats locked limit-down bars as unfilled. |
| Stock quantities | Main Board and ChiNext buys use 100-share lots. STAR and Beijing use minimums of 200 and 100 shares respectively, with one-share increments. |
| Session clock | Asia/Shanghai time and the published exchange closure calendar. |
| Market context | Eastmoney provides quotes, K-lines, 涨停池 and 龙虎榜. |

## The eleven commands

| Upstream skill | A-share command | Job | Writes |
|---|---|---|---|
| `trader-scanner` | `scan` | Filter the A-share universe and evaluate the top liquidity candidates | `trader/watchlist.json` |
| `trader-entry` | `entry` | Opening-range / level trigger, bar by bar | – |
| `trader-exit` | `exit` | Stop, target, R multiple, T+1 time stop | `trader/plan.json` with `--out` |
| `trader-timemachine` | `time` | Historical T+1 replay and resampling of completed outcomes | – |
| `trader-risk` | `risk` | PASS / BLOCK against your limits | – |
| `trader-budget` | `budget` | Share count, lot rounding, all-in cost | `trader/budget.json` with `--out` |
| `trader-broker` | `paper` | Simulated book with T+1 enforcement | `trader/paper.json` |
| `trader-alerts` | `alerts` | Stop / target / flat-by alerts, once-only | `trader/alerts.json` |
| `trader-news` | `news` | Price + 封板 + 龙虎榜 context, plus the tool queries to run | – |
| `trader-pelosi` | `smart` | 龙虎榜, 游资, 连板高度, 炸板 | – |
| `trader-analyst` | `earnings` | Earnings context + query template | – |

`paper` is the simulated ledger for the broker workflow. `smart` uses
龙虎榜 and 涨停池 as China-market disclosure context. `earnings` produces
filings and earnings search tasks. `status` and `quote` are additional
diagnostic commands.

Setups in `scan`: 20-day breakout, MA20 pullback, volume surge, oversold bounce,
plus 首板 from the 涨停池.

## Install

This is a Doubao / Agent-Skills style skill folder — plain Python 3.8+, no
dependencies beyond the standard library (`pandas` is not needed).

```bash
git clone https://github.com/hamzahfahim472-code/chinese-stocks-a-share-trader.git chinese-stocks-a-share-trader
cp -r chinese-stocks-a-share-trader/a-share-trader ~/.doubao/agent_mode/workspace/.user_skills/
```

For Claude Code or any agent that reads `SKILL.md`:

```bash
cp -r chinese-stocks-a-share-trader/a-share-trader ~/.claude/skills/
```

## Quickstart

```bash
cd a-share-trader

python3 scripts/cn_trader.py status
python3 scripts/cn_trader.py scan --candidates 80 --top 10

python3 scripts/cn_trader.py entry --code 300750 --or-min 30
python3 scripts/cn_trader.py exit  --code 300750 --entry 212.7 --r 2 --out trader/plan.json
python3 scripts/cn_trader.py time  --code 300750 --entry 212.7 --stop 210 --target 218

python3 scripts/cn_trader.py budget --plan trader/plan.json --equity 200000 --max-loss-pct 0.5
python3 scripts/cn_trader.py risk   --plan trader/plan.json --equity 200000 --shares 100

python3 scripts/cn_trader.py paper buy --code 300750 --price 212.7 --shares 100
python3 scripts/cn_trader.py smart --top 15 --min-net 5e7
```

Market data is cached under `~/.cache/cn_trader/`. Set `CN_TRADER_DIR` to move
the `trader/` state folder. `budget` is usable offline with a complete plan.
For `risk --plan`, pass `--equity` and the `--shares` returned by `budget`.

## What the output looks like

```json
{
  "code": "300750", "entry": 212.7, "stop": 210.0, "target": 218.0,
  "rr": 1.96,
  "instrument": {"board": "chinext", "limit_pct": 20.0, "t0": false},
  "holding": {"kind": "T+1", "time_stop": "最迟第 2 个交易日 10:00 前处理"}
}
```

```json
{
  "odds": {"target_first_pct": 25.4, "stop_first_pct": 65.5, "expected_R": -0.12},
  "historical_same_rule": {"sessions": 20, "completed": 18, "incomplete": 2},
  "caveats": ["历史回放，不是预测；比例仅针对完成的样本，应同时报告未完成数"]
}
```

The risk gate answers in one word plus reasons:

```json
{
  "verdict": "BLOCK",
  "blocked_by": ["reward_risk", "max_loss_per_trade"],
  "checks": [{"check": "reward_risk", "ok": false, "detail": "R:R 1.40 vs 最低 2.0"}]
}
```

## Where the numbers come from

Eastmoney provides public market data. Outputs distinguish command time
(`as_of`) from the provider's `source_timestamp`. `risk` requires a current
quote and blocks when the timestamp is unavailable. `scan` reports data
coverage, and `news` and `earnings` produce search queries for filings.

The exchange closure calendar currently covers **2026**. Outside that year the
program reports an unavailable calendar for session-dependent checks. The
replay uses the available five-minute bars and reports how many signals
completed. Its fill model estimates fees and does not model order queues,
slippage or corporate actions. Stops are estimates and can be exceeded after
an overnight gap or a locked limit-down session.

Run the offline checks from the repository root.

```bash
python3 -m unittest discover -s tests -v
```

## Repo layout

```
a-share-trader/
├── SKILL.md                  # router: which command for which question
├── scripts/
│   ├── cn_trader.py          # CLI, one job per subcommand
│   ├── cnlib.py              # data layer, market mechanics, fees
│   └── indicators.py         # setups and indicators
└── references/
    ├── market-rules.md       # T+1, limits, auction, fees, 临停
    ├── playbook.md           # setups, grading, stops, risk policy
    ├── data-endpoints.md     # endpoints, field maps, fallbacks, gaps
    └── output-formats.md     # JSON schemas and narration templates
```

## Credits

Command structure, the "one job per command, paper by default, never place an
order without a yes" discipline, and the Monte Carlo time-machine idea come from
Jakeschincariol's day-trader-skill (MIT). The A-share mechanics, data layer,
scoring and market-specific playbook are this repo's.

## License

MIT — see [LICENSE](LICENSE).
