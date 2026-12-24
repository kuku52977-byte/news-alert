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
