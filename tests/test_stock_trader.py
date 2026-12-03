import contextlib
import datetime as dt
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "a-share-trader" / "scripts"))
import cn_trader as trader
import cnlib as market

CODE = "600519"
PLAN = ("--code", CODE, "--entry", "100", "--stop", "99", "--target", "105")


def clock(day, hour=10, minute=10):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=market.CN_TZ)


def bar(day, time, close, high=None, low=None, opening=None, volume=100):
    return market.Bar(f"2026-12-{day:02d} {time}", opening if opening is not None else close,
                      close, high if high is not None else close,
                      low if low is not None else close, volume, 10000)


class StockTraderTests(unittest.TestCase):
    def setUp(self):
        self.now = clock(3)
        self.quote = market.Quote(CODE, "示例股票", 100, 0, 100, 102, 98, 100,
                                  100, 1e8, 0, 0, 0, 0)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        now_patch = patch.object(market, "cn_now", side_effect=lambda: self.now)
        quote_patch = patch.object(market, "quote", side_effect=self.get_quotes)
        self.addCleanup(now_patch.stop)
        self.addCleanup(quote_patch.stop)
        now_patch.start()
        self.fetch = quote_patch.start()

    def get_quotes(self, codes):
        return {CODE: self.quote} if CODE in codes else {}

    def fresh(self):
        self.quote.source_timestamp = self.now.isoformat()

    def cli(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            trader.main(args)
        return json.loads(output.getvalue())

    def reject(self, *args):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            self.cli(*args)
        self.assertEqual(exc.exception.code, 2)

    def paper(self, side, quantity):
        return self.cli("paper", side, "--dir", self.directory, "--code", CODE,
                        "--shares", str(quantity), "--price", "100")

    def test_scope_and_lots(self):
        for code in ("159915", "518880", "127056", "00700", "AAPL", "900901",
                     "689009", "000001.SH", "830799"):
            self.reject("entry", "--code", code)
        self.fetch.assert_not_called()
        self.assertEqual(market.instrument("SZ.300750").board, "chinext")
        self.assertEqual(market.round_lot("688001.SH", 201), 201)
        self.assertEqual(market.round_lot("920001.BJ", 101), 101)
        self.assertEqual(market.round_lot("600519", 199), 100)

    def test_paper_scale_in_preserves_t_plus_one(self):
        self.now = clock(2)
        self.paper("buy", 100)
        with self.assertRaises(SystemExit):
            self.paper("sell", 100)
        self.now = clock(3)
        self.paper("buy", 100)
        result = self.cli("paper", "list", "--dir", self.directory)
        self.assertEqual(result["positions"][CODE]["sellable_shares"], 100)
        with self.assertRaises(SystemExit):
            self.paper("sell", 200)
        sale = self.paper("sell", 100)
        self.assertEqual(sale["realized"], -15.20)
        result = self.cli("paper", "list", "--dir", self.directory)
        self.assertEqual(result["positions"][CODE]["sellable_shares"], 0)

    def test_legacy_paper_book_rebuilds_lots(self):
        path = Path(self.directory) / "paper.json"
        legacy = {"cash": 79989.8, "start_cash": 100000, "positions": {
            CODE: {"shares": 200, "avg_cost": 100, "opened_on": "2026-12-02"}},
            "trades": [{"ts": f"2026-12-{day:02d} 10:10:00", "side": "buy",
                        "code": CODE, "shares": 100, "price": 100, "fee": 5.1}
                       for day in (2, 3)]}
        path.write_text(json.dumps(legacy), encoding="utf-8")
        result = self.cli("paper", "list", "--dir", self.directory)
        self.assertEqual(result["positions"][CODE]["sellable_shares"], 100)
        self.paper("sell", 100)
        book = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(book["positions"][CODE]["lots"][0]["session"], "2026-12-03")

    def test_budget_counts_fees_before_returning_quantity(self):
        blocked = self.cli("budget", *PLAN, "--max-loss", "100")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["minimum"]["loss"], 115.15)
        sized = self.cli("budget", *PLAN, "--max-loss", "116")
        self.assertEqual(sized["shares"], 100)
        self.assertLessEqual(sized["loss_at_stop"], 116)
        cash_blocked = self.cli("budget", *PLAN, "--cash", "10000", "--buffer-pct", "0")
        self.assertFalse(cash_blocked["ok"])

    def test_risk_blocks_missing_inputs_limit_up_and_stale_quotes(self):
        self.fresh()
        missing = self.cli("risk", "--dir", self.directory, "--code", CODE,
                           "--entry", "100", "--stop", "99")
        self.assertEqual(missing["verdict"], "BLOCK")
        self.assertIn("plan_prices", missing["blocked_by"])
        args = ("risk", "--dir", self.directory, *PLAN, "--equity", "100000", "--shares", "100")
        self.assertEqual(self.cli(*args)["verdict"], "PASS")
        self.quote.price = 110
        self.assertIn("not_limit_up_now", self.cli(*args)["blocked_by"])
        self.quote.price = 100
        self.quote.source_timestamp = clock(2).isoformat()
        self.assertIn("quote_fresh", self.cli(*args)["blocked_by"])

    def test_alerts_fire_once_and_exit_alert_waits_for_t_plus_one(self):
        self.fresh()
        self.quote.price = 105
        args = ("alerts", "--dir", self.directory, *PLAN, "--check")
        first = self.cli(*args)
        self.assertEqual([a["id"] for a in first["new_alerts"]], [f"{CODE}-entry"])
        self.assertEqual(self.cli(*args)["new_alerts"], [])
        self.now = clock(4, 10, 1)
        self.fresh()
        self.assertEqual({a["id"] for a in self.cli(*args)["new_alerts"]},
                         {f"{CODE}-target", f"{CODE}-flatby"})
        self.assertEqual(self.cli(*args)["new_alerts"], [])

    def test_shanghai_calendar_and_stale_entry(self):
        result = market.market_status(dt.datetime(2026, 4, 6, 2, tzinfo=dt.timezone.utc))
        self.assertEqual(result["phase"], "holiday")
        self.assertEqual(result["next_session"], "2026-04-07")
        self.now = clock(3, 8, 0)
        with patch.object(market, "kline", return_value=[bar(2, "10:30", 105)]) as kline:
            result = self.cli("entry", "--code", CODE)
        kline.assert_not_called()
        self.assertEqual(result["status"], "no_session_data")

    def test_entry_uses_only_volume_available_at_signal_time(self):
        self.now = clock(3, 10, 30)
        self.fresh()
        self.quote.price = 103
        bars = [bar(3, minute, 99, high=100) for minute in
                ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00")]
        bars.extend([bar(3, "10:05", 102, volume=200), bar(3, "10:10", 103, volume=10000),
                     bar(3, "10:15", 103)])
        with patch.object(market, "kline", return_value=bars):
            result = self.cli("entry", "--code", CODE)
        self.assertEqual(result["status"], "triggered")
        self.assertEqual(result["trigger_bar"]["t"], "2026-12-03 10:05")

    def test_replay_uses_next_session_and_gap_price(self):
        bars = [bar(1, "15:00", 100)]
        bars.extend(bar(2, time, 99, high=100) for time in
                    ("09:35", "09:40", "09:45", "09:50", "09:55", "10:00"))
        bars.extend([bar(2, "10:05", 101, volume=200),
                     bar(2, "10:10", 104, opening=101, high=108), bar(2, "15:00", 103)])
        args = ("time", *PLAN, "--sims", "20")
        with patch.object(market, "kline", return_value=bars):
            result = self.cli(*args)
        self.assertEqual(result["historical_same_rule"]["incomplete"], 1)
        self.assertIsNone(result["odds"])
        bars.append(bar(3, "09:35", 97, opening=96, high=97, low=96))
        with patch.object(market, "kline", return_value=bars):
            result = self.cli(*args)
        self.assertEqual(result["historical_same_rule"]["stop_first"], 1)
        self.assertLess(result["odds"]["expected_R"], -4)

    def test_replay_marks_locked_limit_down_incomplete(self):
        bars = [bar(3, "09:35", 90), bar(3, "09:40", 90)]
        result = trader._replay_outcome(CODE, "", bars, 100, 99, 105, 2)
        self.assertEqual(result, ("incomplete", None))


if __name__ == "__main__":
    unittest.main()
