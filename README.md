# Doubao A-Share Trader

A short-term trading workbench for China's A-share market — eleven deterministic
commands, all read-only, paper-trading by default.

Ported from [Jakeschincariol/day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill)
(11 Claude skills for US day trading) and re-cut for A-share mechanics, where
most of the original's assumptions simply break:

| Assumption that breaks | What this repo does instead |
|---|---|
| Buy and sell the same day | Stocks are **T+1**. Same-day exits are refused; the time stop targets the next session. T+0 is applied only to 可转债 and 跨境/债券/黄金 ETF, decided per symbol. |
| Stops and targets fill anywhere | **±10% / ±20% / ±30% price limits** by board. Targets are capped at 涨停价, and an entry sitting at 涨停 is flagged unfillable instead of recommended. |
| Fractional / 1-share sizing | **100-share lots** (200 for 科创板), with 佣金 / 印花税 / 过户费 in the cost model. |
| Pre-market continuous trading | **集合竞价** at 09:15–09:25, continuous trading 09:30–11:30 / 13:00–15:00, closing auction 14:57–15:00. |
| Pelosi-style disclosure tracking | **龙虎榜** (dragon-tiger list) with 游资/机构 seats, 连板 height and 炸板 rate. |
| Free US data (Yahoo, SEC) | Eastmoney + Tencent public endpoints, no key, no login. |

## The eleven commands

| Command | Job | Writes |
|---|---|---|
| `scan` | Sweep ~5,500 names for setups | `trader/watchlist.json` |
| `entry` | Opening-range / level trigger, bar by bar | – |
| `exit` | Stop, target, R multiple, T+1 time stop | `trader/plan.json` |
| `time` | Monte Carlo replay + same-rule historical replay | – |
| `risk` | PASS / BLOCK against your limits | – |
| `budget` | Share count, lot rounding, all-in cost | `trader/budget.json` |
| `paper` | Simulated book with T+1 enforcement | `trader/paper.json` |
| `alerts` | Stop / target / flat-by alerts, once-only | `trader/alerts.json` |
| `news` | Price + 封板 + 龙虎榜 context, plus the tool queries to run | – |
| `smart` | 龙虎榜, 游资, 连板高度, 炸板 | – |
| `earnings` | Earnings context + query template | – |

Plus `status` and `quote`.

Setups in `scan`: 20-day breakout, MA20 pullback, volume surge, oversold bounce,
plus 首板 from the 涨停池.

## Install

This is a Doubao / Agent-Skills style skill folder — plain Python 3.8+, no
dependencies beyond the standard library (`pandas` is not needed).

```bash
git clone https://github.com/<you>/doubao-a-share-trader.git
cp -r doubao-a-share-trader/a-share-trader ~/.doubao/agent_mode/workspace/.user_skills/
```

For Claude Code or any agent that reads `SKILL.md`:

```bash
cp -r doubao-a-share-trader/a-share-trader ~/.claude/skills/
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

A cold `scan` takes about a minute; everything else is 1–3 s and cached per day
under `~/.cache/cn_trader/`. Set `CN_TRADER_DIR` to move the `trader/` state folder.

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
  "caveats": ["这是回放, 不是预测", "股票 T+1: 当日无法平仓, 已按下一交易日窗口模拟"]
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

Free, key-less public endpoints: Eastmoney for snapshots, K-lines, the universe,
涨停池 and 龙虎榜; Tencent as a quote fallback. Sina and Yahoo are blocked from the
target environment and are not used.

The scripts own prices, bars, limits, fees and disclosure data. Narrative —
公告, 新闻, 业绩, 机构观点 — is left to the agent's own search tools; `news` and
`earnings` print the exact queries to run instead of scraping a headline feed.

Known gaps: 5-minute history covers roughly 30 sessions, 北向 real-time flow no
longer exists (disclosure stopped Aug 2024), and there is no holiday calendar —
`status.latest_daily_bar` vs today is the reliable trading-day check.

## What it will not do

- Place an order. There is no broker connector; `paper` is the only book.
- Same-day round trip on a stock.
- Present a target above 涨停 or a stop below 跌停 as achievable.
- Call a coin flip a recommendation.

Nothing here is investment advice. Data comes from free public endpoints and can
be wrong, stale, or rate-limited; verify before risking money.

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
