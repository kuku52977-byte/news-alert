"""Run with: python -m unittest"""
import base64
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import numpy as np

import app

PRAGUE = ZoneInfo("Europe/Prague")
RULES = {"max_per_day": 6, "summary_time": "08:00", "quiet_from": "22:00", "quiet_until": "07:30"}
NEWS = {"group_similarity": 0.6, "repeat_similarity": 0.5, "notify_outlets": 4, "remember_days": 3}
STOCKS = {"watchlist": ["AAPL", "NVDA", "SPY"], "custom_move_percent": {"SPY": 2}, "watchlist_move_percent": 5, "other_move_percent": 10,
          "watchlist_event_move_percent": 2, "event_move_percent": 5, "remember_event_days": 5, "min_company_value_usd": 2e9, "list_length": 8}


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=PRAGUE).astimezone(timezone.utc)


def alert(name="A"):
    return {"title": name, "recap": name, "url": "https://example.com", "body": "Body."}


def route(state, alerts, when):
    app.route(state, alerts, at(when), RULES, PRAGUE, "")


def fake_embed(texts):
    """Headlines that share a first word point the same way."""
    words = ["quake", "vote", "flood"]
    return np.array([[float(t.split()[0] == w) for w in words] for t in texts]).reshape(-1, 3)


def articles(word, outlets, url=""):
    return [{"outlet": o, "lang": "en", "title": f"{word} {o}", "url": f"https://{o}/{word}{url}", "text": "",
             "time": ""} for o in outlets]


class Rules(unittest.TestCase):
    def test_quiet_hours_edges(self):
        for clock, quiet in (("07:29", True), ("07:30", False), ("21:59", False), ("22:00", True), ("03:00", True)):
            self.assertEqual(app.is_quiet(datetime.fromisoformat(f"2026-07-01T{clock}"), RULES), quiet, clock)

    def test_summary_is_at_eight_in_summer_and_winter(self):
        for utc_before, utc_after in (("2026-07-01T05:59", "2026-07-01T06:00"), ("2026-12-01T06:59", "2026-12-01T07:00"),
                                      ("2026-03-29T05:59", "2026-03-29T06:00"), ("2026-10-25T06:59", "2026-10-25T07:00")):
            state = app.new_state()
            state["missed"] = [alert()]
            for stamp, expected in ((utc_before, 0), (utc_after, 1), (utc_after, 1)):
                now = datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc)
                app.route(state, [], now, RULES, PRAGUE, "")
                self.assertEqual(len(state["outbox"]), expected, stamp)

    def test_cap_and_night_go_to_next_summary(self):
        state = app.new_state()
        state["summary_day"] = "2026-07-01"
        route(state, [alert(str(i)) for i in range(8)], "2026-07-01T12:00")
        self.assertEqual((len(state["outbox"]), len(state["missed"])), (6, 2))
        route(state, [alert("night")], "2026-07-01T23:00")
        state["outbox"] = []
        route(state, [alert("new day")], "2026-07-02T08:10")
        summary, fresh = state["outbox"]
        self.assertEqual(summary["body"], "• 6\n• 7\n• night")
        self.assertEqual((fresh["title"], state["missed"]), ("new day", []))

    def test_only_certain_failures_are_retried(self):
        for result, retried in (("sent", 0), ("unknown", 0), ("failed", 1)):
            state = app.new_state()
            state["summary_day"] = "2026-07-01"
            route(state, [alert()], "2026-07-01T12:00")
            app.deliver(state, at("2026-07-01T12:00"), post=lambda *a: result)
            self.assertEqual((len(state["retry"]), state["outbox"]), (retried, []))
            self.assertEqual(state["count"]["2026-07-01"], 1 - retried)

    def test_failed_summary_keeps_missed_items(self):
        state = app.new_state()
        state["missed"] = [alert()]
        route(state, [], "2026-07-01T08:00")
        app.deliver(state, at("2026-07-01T08:00"), post=lambda *a: "failed")
        self.assertEqual((state["missed"], state["summary_day"]), ([alert()], ""))


class News(unittest.TestCase):
    def test_counts_outlets_not_articles(self):
        found = app.find_stories(articles("quake", "abc") + articles("quake", "a", "2") + articles("vote", "ab"),
                                 NEWS, fake_embed)
        self.assertEqual([len(s["outlets"]) for s in found], [3, 2])

    def test_same_story_is_never_sent_twice(self):
        state, now = app.new_state(), at("2026-07-01T12:00")

        def run(items, when):
            return app.news_alerts(app.find_stories(items, NEWS, fake_embed), state, NEWS, when, fake_embed)
        self.assertEqual(len(run(articles("quake", "abc"), now)), 0)
        self.assertEqual(len(run(articles("quake", "abcd"), now)), 1)
        for days in (0, 2, 4, 6):  # new links, still covered: stays remembered past remember_days
            self.assertEqual(run(articles("quake", "abcd", str(days)), now + timedelta(days=days)), [])
        self.assertEqual(len(run(articles("vote", "abcd"), now)), 1)

    def test_text_helpers(self):
        self.assertLess(len(app.shorten("word " * 40, 58)), 60)
        self.assertEqual(app.clean("<p>A &amp; B</p>"), "A & B")
        self.assertEqual(app.first_sentence("The U.S. acted today. More follows."), "The U.S. acted today.")


class Stocks(unittest.TestCase):
    def row(self, symbol, percent):
        return {"symbol": symbol, "price": 10, "percent": percent, "traded": 1e9, "date": "2026-07-01", "name": symbol}

    def test_small_companies_and_funds_are_dropped(self):
        values = {"AAPL": 3e6, "BIG": 5e3, "TINY": 100}

        def fake(path, symbol):
            return {"name": symbol, "marketCapitalization": values[symbol], "currency": "USD"} if symbol in values else {}
        rows = [self.row("AAPL", 6), self.row("BIG", -12), self.row("TINY", 40), self.row("FUND", 30)]
        with patch.object(app, "finnhub", fake):
            picked = app.pick_stocks(rows, STOCKS, {}, at("2026-07-01T18:00"))
        self.assertEqual({r["symbol"] for r in picked["check"]}, {"AAPL", "BIG"})

    def alerts(self, state, symbol, percent, quote, headlines=(), days=0):
        stamp = datetime(2026, 7, 1, 18, tzinfo=timezone.utc)

        def fake(path, **kw):
            if path == "stock/recommendation":
                return [{"strongBuy": 10, "buy": 20, "hold": 5, "sell": 1, "strongSell": 1}]
            if path == "quote":
                return {"dp": quote, "t": stamp.timestamp()}
            return [{"headline": h, "url": "https://x.y", "source": "S"} for h in headlines]
        with patch.object(app, "finnhub", fake):
            return list(app.stock_alerts([self.row(symbol, percent)], state, STOCKS, "2026-07-01",
                                         stamp + timedelta(days=days), "2026-07-01"))

    def test_move_is_sent_once(self):
        state = app.new_state()
        first = self.alerts(state, "NVDA", 6.2, 6.2)
        self.assertEqual(first[0]["title"], "NVDA up 6.2% today")
        self.assertEqual(first[0]["body"], "No clear reason found.\nAnalysts: 30 buy, 5 hold, 2 sell.")
        self.assertEqual(self.alerts(state, "NVDA", 9, 9), [])

    def test_custom_limit(self):
        self.assertEqual(self.alerts(app.new_state(), "SPY", -1.9, -1.9), [])
        self.assertEqual(self.alerts(app.new_state(), "SPY", -2.1, -2.1)[0]["title"], "SPY down 2.1% today")
        self.assertEqual(self.alerts(app.new_state(), "NVDA", -2.1, -2.1), [])

    def test_split_or_small_move_is_not_sent(self):
        self.assertEqual(self.alerts(app.new_state(), "NVDA", -90, 0.4), [])
        self.assertEqual(self.alerts(app.new_state(), "BIG", 9, 9), [])

    def test_event_is_sent_once_with_plain_info(self):
        state, news = app.new_state(), ["NVDA loses $2 billion contract with the army"]
        first = self.alerts(state, "NVDA", -2.4, -2.4, news)
        self.assertEqual(first[0]["title"], "NVDA: contract lost or ended, down 2.4% today")
        self.assertIn("usually pushes a price down", first[0]["body"])
        self.assertEqual(self.alerts(app.new_state(), "NVDA", -0.4, -0.4, news), [])  # price not affected
        for days in (0, 4, 8):  # still in the news: stays quiet past remember_event_days
            self.assertEqual(self.alerts(state, "NVDA", -2.4, -2.4, news, days), [])
        self.assertEqual(len(self.alerts(state, "NVDA", -2.4, -2.4, ["NVDA CEO resigns"], 8)), 1)

    def test_event_and_big_move_are_one_alert(self):
        state = app.new_state()
        self.assertEqual(len(self.alerts(state, "NVDA", -7, -7, ["NVDA cuts full-year outlook"])), 1)
        self.assertEqual(self.alerts(state, "NVDA", -8, -8), [])

    def test_other_stocks_need_event_and_move(self):
        news = ["BIG CEO steps down"]
        self.assertEqual(self.alerts(app.new_state(), "BIG", -2, -2, news), [])
        self.assertEqual(len(self.alerts(app.new_state(), "BIG", -6, -6, news)), 1)

    def test_event_headlines(self):
        def labels(headline, symbol="NVDA", name="NVIDIA Corp"):
            return [e["label"] for e in app.find_events(symbol, name, [{"headline": headline, "url": "https://x.y"}])]
        for headline, label in (
                ("Nvidia CEO Jensen Huang to step down", "top boss leaving"), ("Nvidia CEO Jensen Huang steps down", "top boss leaving"),
                ("Nvidia wins $5 billion Pentagon contract", "contract won"),
                ("Nvidia shares fall after losing key contract", "contract lost or ended"),
                ("Nvidia stock slides after CEO resigns", "top boss leaving"),
                ("Nvidia beats quarterly earnings estimates", "results beat forecasts"),
                ("Nvidia sued over patents", "legal trouble"), ("Nvidia to acquire chip startup", "takeover news"),
                ("Nvidia rises after Intel CEO resigns", None), ("Intel CEO resigns as Nvidia gains", None),
                ("Nvidia could lose a big contract", None), ("Will Nvidia win the contract?", None),
                ("Nvidia class action lawsuit: investors who lost money", None), ("Nvidia unveils new chip", None),
                ("Nvidia issues soft 2027 outlook", "weak outlook"), ("Batteries sold on Nvidia recalled over fires", None),
                ("New nvidia recalls", None)):
            self.assertEqual(labels(headline), [label] if label else [], headline)
        self.assertEqual(labels("General Motors recalls 100,000 trucks", "GM", "General Motors Co"), ["product recall"])
        self.assertEqual(labels("General Electric recalls ovens", "GM", "General Motors Co"), [])
        self.assertEqual(labels("GE wins engine contract", "GEV", "GE Vernova Inc"), [])
        self.assertEqual(labels("GE Vernova wins turbine contract", "GEV", "GE Vernova Inc"), ["contract won"])
        self.assertEqual(labels("F-35 maker wins contract", "F", "Ford Motor Co"), [])

    def test_reason_needs_company_direction_and_cause(self):
        def reason(headline, percent=6):
            return app.find_reason("NVDA", "NVIDIA Corp", percent, [{"headline": headline, "url": "https://x.y", "source": "S"}])
        self.assertTrue(reason("Nvidia shares rise after quarterly results beat forecasts"))
        for headline in ("Nvidia shares fall after results", "Nvidia shares rise", "Apple rises after results",
                         "5 stocks to buy on Monday"):
            self.assertIsNone(reason(headline), headline)


class Storage(unittest.TestCase):
    def test_round_trip_and_wrong_key(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s" / "state.enc"
            keys = [base64.urlsafe_b64encode(bytes([n]) * 32).decode().rstrip("=") for n in (1, 2)]
            with patch.dict(os.environ, DASHBOARD_KEY=keys[0]):
                app.save({"a": "č"}, path)
                self.assertEqual(app.load(path)["a"], "č")
            with patch.dict(os.environ, DASHBOARD_KEY=keys[1]), self.assertRaises(Exception):
                app.load(path)


if __name__ == "__main__":
    unittest.main()
