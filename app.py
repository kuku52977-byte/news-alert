"""News and stock alerts. Commands: collect, send, site, preview, test, keys."""
import base64
import calendar
import html
import json
import os
import re
import secrets
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import feedparser
import numpy as np
import requests
import yaml
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).parent
STATE = ROOT / "state" / "state.enc"
SITE = ROOT / "site"
AGENT = {"User-Agent": "personal-news-reader/1.0"}


# ---------- text ----------

def clean(text):
    text = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(text or "")))
    return re.sub(r"\s+", " ", text).strip()


def shorten(text, limit):
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-–") + "…"


def first_sentence(text):
    return re.split(r"(?<=[^\W\dA-Z_]{2}[.!?])\s+(?=[^\Wa-z\d_]|[“\"‘])", text, maxsplit=1)[0]


# ---------- news ----------

def embed(texts):
    """Turn headlines into vectors whose closeness means similar meaning, in any language."""
    if not texts:
        return np.zeros((0, 1))
    if not hasattr(embed, "model"):
        from fastembed import TextEmbedding
        embed.model = TextEmbedding(
            "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
            cache_dir=os.environ.get("MODEL_CACHE"),
        )
    vectors = np.array(list(embed.model.embed(texts)))
    return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def fetch_articles(cfg, now, problems):
    articles = []
    oldest = now - timedelta(hours=cfg["window_hours"])
    for feed in cfg["feeds"]:
        try:
            reply = requests.get(feed["url"], headers=AGENT, timeout=20)
            reply.raise_for_status()
            entries = feedparser.parse(reply.content).entries
            if not entries:
                raise ValueError("empty feed")
        except (requests.RequestException, ValueError) as error:
            problems.append(f"{feed['name']} could not be read ({type(error).__name__}).")
            continue
        for entry in entries:
            stamp = entry.get("published_parsed") or entry.get("updated_parsed")
            title, url = clean(entry.get("title")), entry.get("link", "")
            if not stamp or not title or not url.startswith(("https://", "http://")):
                continue
            published = datetime.fromtimestamp(calendar.timegm(stamp), timezone.utc)
            if oldest <= published <= now:
                articles.append({
                    "outlet": feed["name"], "lang": feed.get("lang", "en"), "title": title, "url": url,
                    "text": clean(entry.get("summary")), "time": published.isoformat(),
                })
    return articles


def group(vectors, threshold):
    """Average-linkage clustering: keep merging the two most alike groups."""
    similarity = vectors @ vectors.T
    np.fill_diagonal(similarity, -1)
    groups = [[i] for i in range(len(vectors))]
    while len(groups) > 1:
        a, b = sorted(np.unravel_index(similarity.argmax(), similarity.shape))
        if similarity[a, b] < threshold:
            break
        na, nb = len(groups[a]), len(groups[b])
        merged = (similarity[a] * na + similarity[b] * nb) / (na + nb)
        similarity[a], similarity[:, a] = merged, merged
        similarity[a, a] = -1
        groups[a] += groups.pop(b)
        similarity = np.delete(np.delete(similarity, b, 0), b, 1)
    return groups


def find_stories(articles, cfg, embed=embed):
    vectors = embed([a["title"] for a in articles])
    stories = []
    for members in group(vectors, cfg["group_similarity"]):
        centre = vectors[members].mean(axis=0)
        # Lead with the most typical headline, English first because the alerts are in English.
        members.sort(key=lambda i: (articles[i]["lang"] != "en", -float(vectors[i] @ centre)))
        found = [articles[i] for i in members]
        stories.append({"articles": found, "outlets": sorted({a["outlet"] for a in found})})
    return sorted(stories, key=lambda s: -len(s["outlets"]))


def news_alerts(stories, state, cfg, now, embed=embed):
    """Alerts for popular stories that were never handled before."""
    cutoff = (now - timedelta(days=cfg["remember_days"])).isoformat()
    known = state["stories"] = [s for s in state["stories"] if s["last"] > cutoff]
    for old in known:
        old["vectors"] = embed(old["titles"])
    alerts = []
    for story in stories:
        if len(story["outlets"]) < cfg["notify_outlets"]:
            continue
        titles = [a["title"] for a in story["articles"]][:10]
        urls = {a["url"] for a in story["articles"]}
        vectors = embed(titles)
        repeat = next((old for old in known if urls & set(old["urls"])
                       or float((vectors @ old["vectors"].T).mean()) >= cfg["repeat_similarity"]), None)
        if repeat:
            repeat["last"] = now.isoformat()
            repeat["urls"] = sorted(urls | set(repeat["urls"]))
            continue
        known.append({"titles": titles, "urls": sorted(urls), "last": now.isoformat(), "vectors": vectors})
        lead = story["articles"][0]
        title = shorten(lead["title"], 58)
        alerts.append({
            "title": title, "recap": title, "url": lead["url"],
            "body": shorten(first_sentence(lead["text"]) or lead["title"], 240),
        })
    for old in known:
        del old["vectors"]
    return alerts


# ---------- stocks ----------

NEW_YORK = ZoneInfo("America/New_York")
UP = r"(?:up|higher|ris\w+|rose|jump\w*|surg\w+|soar\w*|climb\w*|gain\w*|rall(?:y|ies|ied)\w*|pop(?:s|ped)?|spik\w+)"
DOWN = r"(?:down|lower|fall\w*|fell|drop\w*|slump\w*|plung\w+|slid\w*|tumbl\w+|sink\w*|sank|plummet\w*|crash\w*)"
CAUSE = r"(?:after|as|on|following|amid|because)"
CAP_DAYS = 7
MAX_CHECKS = 30
CAP_LOOKUPS = 40  # shortcut: stays inside Finnhub's 60 calls a minute; the rest wait for the next run


def alpaca(url, **params):
    headers = {"APCA-API-KEY-ID": os.environ["ALPACA_KEY"], "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET"]}
    reply = requests.get(url, params=params, headers=headers, timeout=30)
    reply.raise_for_status()
    return reply.json()


def finnhub(path, **params):
    time.sleep(1.1)
    headers = {"X-Finnhub-Token": os.environ["FINNHUB_KEY"]}
    reply = requests.get(f"https://finnhub.io/api/v1/{path}", params=params, headers=headers, timeout=20)
    reply.raise_for_status()
    return reply.json()


def market_rows(watchlist):
    """Every US-listed stock with its move on the latest trading day (15 minutes delayed)."""
    assets = alpaca("https://paper-api.alpaca.markets/v2/assets", status="active", asset_class="us_equity")
    symbols = {a["symbol"] for a in assets if a.get("tradable") and a.get("exchange") != "OTC"
               and re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", a["symbol"])}
    symbols = sorted(symbols | set(watchlist))
    rows = {}
    for start in range(0, len(symbols), 400):
        batch = alpaca("https://data.alpaca.markets/v2/stocks/snapshots",
                       symbols=",".join(symbols[start:start + 400]), feed="delayed_sip")
        for symbol, snap in batch.items():
            today, before = (snap or {}).get("dailyBar"), (snap or {}).get("prevDailyBar")
            if today and before and before["c"]:
                rows[symbol] = {"symbol": symbol, "price": today["c"], "date": today["t"][:10],
                                "percent": (today["c"] / before["c"] - 1) * 100,
                                "traded": today["c"] * today["v"]}
    if not rows:
        raise ValueError("no prices returned")
    latest = max(row["date"] for row in rows.values())
    return [row for row in rows.values() if row["date"] == latest], latest


def usd_rate(currency):
    if currency in ("USD", "", None):
        return 1
    if not hasattr(usd_rate, "rates"):
        reply = requests.get("https://open.er-api.com/v6/latest/USD", timeout=20)
        reply.raise_for_status()
        usd_rate.rates = reply.json()["rates"]
    return usd_rate.rates[currency]


def company(symbol, companies, now, budget):
    """Company name and value in USD, remembered for a week. Funds have no profile, so their value is 0."""
    known = companies.get(symbol)
    if known and known["until"] > now.isoformat():
        return known
    if budget[0] <= 0:
        return None
    budget[0] -= 1
    profile = finnhub("stock/profile2", symbol=symbol)
    value = (profile.get("marketCapitalization") or 0) * 1e6 / usd_rate(profile.get("currency"))
    companies[symbol] = {"name": profile.get("name", symbol), "value": value,
                         "until": (now + timedelta(days=CAP_DAYS)).isoformat()}
    return companies[symbol]


def pick_stocks(rows, cfg, companies, now, budget=None):
    """Drop funds and small companies, then build the three lists and the alert candidates."""
    budget = budget or [CAP_LOOKUPS]
    watchlist = cfg["watchlist"]
    # Big companies trade the most money, so checking in that order finds them first.
    by_traded = sorted(rows, key=lambda r: -r["traded"])
    big_moves = [r for r in by_traded if abs(r["percent"]) >= cfg["other_move_percent"]]
    some_moves = [r for r in by_traded if 4 <= abs(r["percent"]) < cfg["other_move_percent"]]
    queue = [r for r in rows if r["symbol"] in watchlist] + big_moves[:60] + by_traded[:40] + some_moves[:60]
    kept = {}
    for row in queue:
        info = company(row["symbol"], companies, now, budget)
        if row["symbol"] in watchlist or (info and info["value"] >= cfg["min_company_value_usd"]):
            kept[row["symbol"]] = row | {"name": info["name"] if info else row["symbol"]}
    kept = list(kept.values())
    n = cfg["list_length"]
    return {
        "watchlist": sorted((r for r in kept if r["symbol"] in watchlist), key=lambda r: watchlist.index(r["symbol"])),
        "gainers": [r for r in sorted(kept, key=lambda r: -r["percent"]) if r["percent"] > 0][:n],
        "losers": [r for r in sorted(kept, key=lambda r: r["percent"]) if r["percent"] < 0][:n],
        "active": sorted(kept, key=lambda r: -r["traded"])[:n],
        # Watchlist first, then the biggest names that moved enough to matter.
        "check": sorted((r for r in kept if r["symbol"] in watchlist or abs(r["percent"]) >= cfg["event_move_percent"]),
                        key=lambda r: (r["symbol"] not in watchlist, -r["traded"]))[:MAX_CHECKS],
    }


def limit(symbol, cfg):
    usual = cfg["watchlist_move_percent"] if symbol in cfg["watchlist"] else cfg["other_move_percent"]
    return cfg["custom_move_percent"].get(symbol, usual)


BAD, GOOD, MIXED = ("This kind of news usually pushes a price down.", "This kind of news usually pushes a price up.",
                    "This kind of news can push a price either way.")
# The words between the company name and the event may not switch to another company
# ("Nvidia rises after Intel CEO resigns"), so a linking word must lead back to the same one.
GAP = r"(?:(?!\b(?:after|as|on|following|amid|because|while|and|but)\b(?! (?:its|the company|CEO|\w+ing)\b)).){0,45}?"
RESULTS = r"\b.{0,40}\b(?:estimates?|expectations|forecasts?)\b"
OUTLOOK = r"\b.{0,30}\b(?:guidance|forecasts?|outlook)\b"
CONTRACT = r"\b.{0,45}\b(?:contracts?|deals?|orders?)\b"
EVENTS = (
    ("top boss leaving", MIXED, r"\b(?:CEO|CFO|chief executive|chief financial officer|chair(?:man|woman)?)\b.{0,40}"
     r"\b(?:resign\w*|step(?:s|ping)? down|depart\w*|fired|ousted|quits?|retir\w+|leav(?:es|ing)|to leave)\b"),
    ("bankruptcy", BAD, r"\b(?:bankruptcy|chapter 11|insolven\w+)\b"),
    ("contract lost or ended", BAD, r"\b(?:los(?:es|t|ing)|cancel\w*|terminat\w+|end(?:s|ed))" + CONTRACT),
    ("contract won", GOOD, r"\b(?:win(?:s|ning)?|won|secur\w+|award\w*|land(?:s|ed|ing)|sign(?:s|ed|ing)|gets|receives)" + CONTRACT),
    ("weak outlook", BAD, r"\bprofit warning\b|\b(?:cut(?:s|ting)?|lower\w*|slash\w*|withdr\w+|soft|weak\w*|downbeat|dull)" + OUTLOOK
     + r"|\b(?:guidance|forecast|outlook)\b.{0,20}\b(?:disappoints|misses|trails)\b"),
    ("outlook raised", GOOD, r"\b(?:rais\w+|lift\w*|boost\w*|hik\w+)" + OUTLOOK),
    ("results missed forecasts", BAD, r"\bmiss(?:es|ed|ing)?" + RESULTS),
    ("results beat forecasts", GOOD, r"\b(?:beat(?:s|ing)?|top(?:s|ped|ping)|exceed\w*)" + RESULTS),
    ("legal trouble", BAD, r"\b(?:sued|fined|charged with|(?:fac(?:es|ing)|hit with|under)\b.{0,40}"
     r"\b(?:lawsuit|probe|investigation|charges))\b"),
    ("product recall", BAD, r"\b(?:recalls|recalling|to recall|issues\b.{0,20}\brecall)\b"),
    ("data breach", BAD, r"\b(?:data breach|hacked|(?:hit by|suffers)\b.{0,20}\bcyber ?attack)\b"),
    ("job cuts", MIXED, r"\b(?:layoffs?|lay(?:s|ing)? off|job cuts|(?:cut|cuts|cutting|slash\w*)\b.{0,25}\bjobs)\b"),
    ("takeover news", MIXED, r"\b(?:acquir\w+|acquisition|merg(?:er|es|ing)|takeover|buyout)\b"),
    ("regulator approval", GOOD, r"\b(?:(?:FDA|EU|regulat\w+)\b.{0,25}\bapprov\w+|(?:wins|gets|receives)\b.{0,25}\bapproval)\b"),
    ("share buyback", GOOD, r"\b(?:buybacks?|share repurchase)\b"),
)
# Guesses, opinion pieces and law-firm adverts are not events.
NOT_EVENTS = re.compile(r"\?|\b(?:could|may|might|would|should|if|why|rumou?r\w*|reportedly|denies|denied|law firm|"
                        r"class action|investor alert|shareholder alert|deadline|investors who)\b", re.I)
VAGUE_NAMES = {"the", "general", "american", "united", "first", "national", "international", "bank", "southern", "global", "ge"}


def name_pattern(symbol, name):
    words = re.split(r"[\s,.]+", name)
    word = " ".join(words[:2] if words[0].lower() in VAGUE_NAMES else words[:1])
    # Capitals matter: "Intel" is a company, "intel" is not. One-letter symbols are ordinary letters too.
    options = {re.escape(w) for w in (word, word.title(), word.upper())}
    ticker = rf"\b{re.escape(symbol)}\b" if len(symbol) > 1 else rf"\({symbol}\)"
    return rf"(?:\b(?:{'|'.join(sorted(options))})\b|{ticker})"


def source(article):
    return {"text": f"{shorten(clean(article.get('headline')), 200)} ({article.get('source') or 'source'})",
            "url": article["url"]}


def find_reason(symbol, name, percent, articles):
    """A headline counts only if it names the company, the right direction and a cause, in that order."""
    pattern = name_pattern(symbol, name) + rf".*\b(?i:{UP if percent > 0 else DOWN})\b.*\b(?i:{CAUSE})\b"
    return next((source(a) for a in articles if re.search(pattern, clean(a.get("headline")))), None)


def find_events(symbol, name, articles):
    """Things that happened to this company, from headlines that say so plainly. One article per kind."""
    company_name = name_pattern(symbol, name)
    found = {}
    for article in articles:
        headline = clean(article.get("headline"))
        if NOT_EVENTS.search(headline):
            continue
        for label, effect, pattern in EVENTS:
            if re.search(rf"{company_name}(?i:{GAP}(?:{pattern}))", headline):
                found.setdefault(label, source(article) | {"label": label, "effect": effect})
                break
    return list(found.values())


def analysts(symbol):
    try:
        latest = finnhub("stock/recommendation", symbol=symbol)[0]
        return (f"Analysts: {latest['strongBuy'] + latest['buy']} buy, {latest['hold']} hold, "
                f"{latest['sell'] + latest['strongSell']} sell.")
    except (requests.RequestException, ValueError, LookupError, TypeError):
        return ""


def stock_alerts(rows, state, cfg, date, now, today):
    """At most one alert per stock and run: a new event, a big move, or both together."""
    day = datetime.fromisoformat(date)
    seen_limit = (now - timedelta(days=cfg["remember_event_days"])).isoformat()
    for row in rows:
        symbol, watched = row["symbol"], row["symbol"] in cfg["watchlist"]
        # The second quote also filters out share splits, which look like huge moves in raw prices.
        quote = finnhub("quote", symbol=symbol)
        percent = quote.get("dp") or 0
        quoted = datetime.fromtimestamp(quote.get("t") or 0, NEW_YORK).date().isoformat()
        confirmed = quoted == date and percent * row["percent"] > 0
        move = f"{symbol}:{date}:{'up' if percent > 0 else 'down'}"
        big = confirmed and abs(percent) >= limit(symbol, cfg) and move not in state["moves"]

        news = [a for a in finnhub("company-news", symbol=symbol, to=now.date().isoformat(),
                                   **{"from": (day - timedelta(days=1)).date().isoformat()})
                if a.get("url", "").startswith("https://")]
        event = None
        affected = confirmed and abs(percent) >= cfg["watchlist_event_move_percent" if watched else "event_move_percent"]
        for found in find_events(symbol, row["name"], news):
            key = f"{symbol}:{found['label']}"
            if state["events"].get(key, "") > seen_limit:
                state["events"][key] = now.isoformat()  # still in the news, so still the same event
            elif affected and not event:
                event = found
                state["events"][key] = now.isoformat()
        if not big and not event:
            continue
        if confirmed and abs(percent) >= limit(symbol, cfg):
            state["moves"][move] = date

        reason = event or find_reason(symbol, row["name"], percent, news)
        when = "today" if date == today else f"on {day:%a}"
        change = f"{'up' if percent > 0 else 'down'} {abs(percent):.1f}%" if abs(percent) >= 0.05 else "unchanged"
        title = f"{symbol}: {event['label']}, {change} {when}" if event else f"{symbol} {change} {when}"
        lines = [reason["text"] if reason else "No clear reason found.", event["effect"] if event else "", analysts(symbol)]
        yield {
            "title": title, "recap": title.replace("today", f"on {day:%a}"),
            "url": reason["url"] if reason else f"https://finance.yahoo.com/quote/{symbol.replace('.', '-')}",
            "body": "\n".join(line for line in lines if line),
        }


# ---------- notification rules ----------

def is_quiet(local, cfg):
    return not cfg["quiet_until"] <= f"{local:%H:%M}" < cfg["quiet_from"]


def route(state, alerts, now, cfg, zone, dashboard):
    """Decide what goes out now and what waits for the morning summary."""
    local = now.astimezone(zone)
    today, quiet = local.date().isoformat(), is_quiet(local, cfg)
    if not quiet and f"{local:%H:%M}" >= cfg["summary_time"] and state["summary_day"] != today:
        missed, previous = state["missed"], state["summary_day"]
        state["missed"], state["summary_day"] = [], today
        lines = [f"• {a['recap']}" for a in missed[:25]]
        if len(missed) > 25:
            lines.append(f"…and {len(missed) - 25} more on the dashboard.")
        # Nothing held back means nothing to say, so no message.
        if missed:
            state["outbox"].append({
                "kind": "summary", "title": f"Morning summary: {len(missed)} missed",
                "body": "\n".join(lines), "url": dashboard, "missed": missed, "previous": previous,
            })
    for alert in alerts:
        if quiet or state["count"].get(today, 0) >= cfg["max_per_day"]:
            state["missed"].append(alert)
        else:
            state["count"] = {today: state["count"].get(today, 0) + 1}
            state["outbox"].append(alert | {"kind": "alert", "day": today})


def post(title, body, url):
    """Return 'sent', 'failed' (certainly not delivered) or 'unknown'."""
    message = {"topic": os.environ["NTFY_TOPIC"], "title": title, "message": body}
    if url:
        message["click"] = url
    try:
        reply = requests.post("https://ntfy.sh", json=message, timeout=20)
    except requests.ConnectTimeout:
        return "failed"
    except requests.RequestException as error:
        reason = getattr(error.args[0], "reason", None) if error.args else None
        # DNS and refused connections never reached ntfy. Anything else might have.
        return "failed" if "NewConnection" in type(reason).__name__ or "NameResolution" in type(reason).__name__ \
            else "unknown"
    return "sent" if reply.ok else "failed" if reply.status_code < 500 else "unknown"


def deliver(state, now, post=post):
    """Send the outbox. Only a certain failure is retried, so nothing can arrive twice."""
    for item in state["outbox"]:
        result = post(item["title"], item["body"], item["url"])
        if result == "failed" and item["kind"] == "summary":
            state["missed"] = item["missed"] + state["missed"]
            state["summary_day"] = item["previous"]
        elif result == "failed":
            state["count"][item["day"]] = max(0, state["count"].get(item["day"], 0) - 1)
            state["retry"].append({k: item[k] for k in ("title", "recap", "url", "body")})
        state["log"].insert(0, {"time": now.isoformat(), "title": item["title"], "body": item["body"],
                                "url": item["url"], "result": result})
    state["outbox"], state["log"] = [], state["log"][:20]


# ---------- saved state ----------

def new_state():
    return {"stories": [], "moves": {}, "events": {}, "companies": {}, "missed": [], "outbox": [], "retry": [],
            "count": {}, "summary_day": "", "log": [], "view": {}}


def cipher():
    return AESGCM(base64.urlsafe_b64decode(os.environ["DASHBOARD_KEY"].strip() + "="))


def save(data, path):
    path.parent.mkdir(exist_ok=True)
    nonce = secrets.token_bytes(12)
    path.write_bytes(nonce + cipher().encrypt(nonce, json.dumps(data).encode(), None))


def load(path=STATE):
    if not path.exists():
        return new_state()
    raw = path.read_bytes()
    return new_state() | json.loads(cipher().decrypt(raw[:12], raw[12:], None))


# ---------- commands ----------

def collect(state, cfg, now):
    zone = ZoneInfo(cfg["timezone"])
    today = now.astimezone(zone).date().isoformat()
    problems = []
    # Anything still here means the last run died while sending. It may have arrived, so never resend it.
    for item in state["outbox"]:
        state["log"].insert(0, {"time": now.isoformat(), "title": item["title"], "body": item["body"],
                                "url": item["url"], "result": "unknown"})
    state["outbox"] = []
    alerts, state["retry"] = state["retry"], []

    stories = find_stories(fetch_articles(cfg["news"], now, problems), cfg["news"])
    if cfg["news"]["notify"]:
        alerts += news_alerts(stories, state, cfg["news"], now)

    stocks = {}
    if all(os.environ.get(k) for k in ("ALPACA_KEY", "ALPACA_SECRET", "FINNHUB_KEY")):
        try:
            rows, date = market_rows(cfg["stocks"]["watchlist"])
            stocks = pick_stocks(rows, cfg["stocks"], state["companies"], now) | {"date": date}
            old = (now - timedelta(days=30)).date().isoformat()
            for memory in ("moves", "events"):
                state[memory] = {k: d for k, d in state[memory].items() if d > old}
            # One at a time, so an error halfway keeps the alerts already found.
            for alert in stock_alerts(stocks.pop("check"), state, cfg["stocks"], date, now, today):
                alerts.append(alert)
        except (requests.RequestException, ValueError, KeyError) as error:
            problems.append(f"Stock data could not be read ({type(error).__name__}).")
    else:
        problems.append("Stock tracking is off until the Alpaca and Finnhub keys are added.")

    route(state, alerts, now, cfg["notifications"], zone, os.environ.get("DASHBOARD_URL", ""))
    state["view"] = {
        "updated": now.isoformat(), "problems": problems, "stocks": stocks,
        "stories": [{"title": s["articles"][0]["title"], "outlets": len(s["outlets"]),
                     "links": list({a["outlet"]: {"outlet": a["outlet"], "url": a["url"]}
                                    for a in reversed(s["articles"])}.values())}
                    for s in stories if len(s["outlets"]) >= 2][:15],
    }
    # The log of a public repo is public too, so print counts only.
    print(f"{len(stories)} stories, {len(alerts)} new alerts, {len(state['outbox'])} to send, "
          f"{len(problems)} problems")


def main(command):
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    if command == "collect":
        state = load()
        collect(state, cfg, now)
        save(state, STATE)
    elif command == "send":
        state = load()
        deliver(state, now)
        save(state, STATE)
    elif command == "site":
        state = load()
        SITE.mkdir(exist_ok=True)
        (SITE / "index.html").write_bytes((ROOT / "index.html").read_bytes())
        save(state["view"] | {"log": state["log"], "missed": state["missed"]}, SITE / "data.enc")
    elif command == "preview":
        state = new_state()
        collect(state, cfg, now)
        for item in state["outbox"] + state["missed"]:
            print(f"\n{item['title']}\n{item['body']}\n{item['url']}")
        for problem in state["view"]["problems"]:
            print(f"\nProblem: {problem}")
    elif command == "test":
        result = post("Test from your news app", "If you can read this, notifications work.",
                      os.environ.get("DASHBOARD_URL", ""))
        print(f"Test notification: {result}")
        if result != "sent":
            sys.exit(1)
    elif command == "keys":
        print("NTFY_TOPIC    news-" + secrets.token_hex(12))
        print("DASHBOARD_KEY " + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("="))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1] if len(sys.argv) > 1 else "")
