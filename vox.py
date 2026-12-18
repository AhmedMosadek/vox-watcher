#!/usr/bin/env python3
"""
VOX Cinemas Egypt watcher -> Telegram alerts.

Alerts you when:
  1. A new movie is listed (Coming Soon or Now Showing)
  2. Booking opens for a movie (showtimes appear on its page)
  3. A movie you were alerted about gets showtimes at a new cinema

Send /filters to the configured Telegram chat to manage movie and cinema keywords.

Usage:
  python vox.py --get-chat-id   # find your Telegram chat id (after messaging your bot)
  python vox.py --test          # check the site + send a test Telegram message
  python vox.py                 # normal run (cron runs this every 5 minutes)
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE = "https://egy.voxcinemas.com"
COMING_SOON_URL = BASE + "/movies/comingsoon"
NOW_SHOWING_URL = BASE + "/movies/whatson"

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "state.json"
ENV_FILE = HERE / ".env"
LOCK_FILE = HERE / ".lock"

TIME_RE = re.compile(r"\b\d{1,2}:\d{2}\s*(?:am|pm)\b", re.I)
SKIP_SLUGS = {"whatson", "comingsoon", "coming-soon", "now-showing"}
GENERIC_LINK_TEXT = {"showtimes", "view showtimes", "info", "book", "book now",
                     "trailer", "watch trailer", "more info"}
FAILS_BEFORE_WARNING = 6          # 6 failed runs x 5 min = 30 min
FORGET_AFTER_DAYS = 30            # forget movies unlisted for this long


# ---------- config ----------
def load_env():
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def parse_filter(value):
    return [term.strip() for term in value.split(",") if term.strip()]


load_env()
TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
WATCH_MOVIES = parse_filter(os.getenv("WATCH_MOVIES", "")) or ["Dune", "Doomsday"]
WATCH_CINEMAS = parse_filter(os.getenv("WATCH_CINEMAS", "")) or ["Almaza"]

BROWSER_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
try:
    # curl_cffi makes the connection look like a real Chrome browser
    from curl_cffi import requests as browser_requests
    session = browser_requests.Session(impersonate="chrome")
    CLIENT = "curl_cffi (Chrome)"
except ImportError:
    session = requests.Session()
    session.headers["User-Agent"] = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                     "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
    CLIENT = "requests"
session.headers.update(BROWSER_HEADERS)


# ---------- helpers ----------
def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(msg):
    print(f"[{now_iso()}] {msg}", flush=True)


def send(text):
    if not TOKEN or not CHAT_ID:
        log("Telegram not configured; message was: " + text)
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                          json={"chat_id": CHAT_ID, "text": text}, timeout=20)
        if not r.ok:
            log(f"Telegram error {r.status_code}: {r.text}")
    except Exception as e:  # never crash because of Telegram
        log(f"Telegram send failed: {e}")


def fetch(url):
    r = session.get(url, timeout=30)
    r.raise_for_status()
    return r.text


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}


def save_state(state):
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_FILE)


# ---------- parsing ----------
def list_movies(html):
    """Return {slug: title} for every /movies/<slug> link on a listing page."""
    soup = BeautifulSoup(html, "html.parser")
    movies = {}
    for a in soup.find_all("a", href=True):
        path = urlparse(urljoin(BASE, a["href"])).path.rstrip("/")
        m = re.fullmatch(r"/movies/([A-Za-z0-9][A-Za-z0-9\-]*)", path)
        if not m:
            continue
        slug = m.group(1).lower()
        if slug in SKIP_SLUGS:
            continue
        title = a.get_text(" ", strip=True)
        if not title:
            img = a.find("img")
            title = (img.get("alt", "") if img else "")
            title = re.sub(r"^movie poster for\s+", "", title, flags=re.I).strip()
        if title.lower() in GENERIC_LINK_TEXT:
            title = ""
        if title or slug not in movies:
            if not movies.get(slug):
                movies[slug] = title
    return {s: (t or s.replace("-", " ").title()) for s, t in movies.items()}


def booking_status(html):
    """Return (is_open, [cinema names]) based on showtimes on a movie page."""
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    found = False
    cinemas = set()
    for node in soup.find_all(string=TIME_RE):
        found = True
        h = node.find_previous(["h2", "h3", "h4"])
        name = h.get_text(" ", strip=True) if h else ""
        if name and "showtime" not in name.lower() and len(name) < 60:
            cinemas.add(name)
    return found, sorted(cinemas)


def matches(name, terms):
    return not terms or any(term.casefold() in name.casefold() for term in terms)


# ---------- commands ----------
def active_filters(state):
    filters = state.get("filters", {})
    return filters.get("movies", WATCH_MOVIES), filters.get("cinemas", WATCH_CINEMAS)


def handle_command(state, text):
    parts = text.strip().split(maxsplit=1)
    if not parts:
        return
    command = parts[0].lower()
    if command not in ("/movies", "/cinemas", "/start", "/help", "/filters"):
        return
    if command in ("/movies", "/cinemas") and len(parts) == 2:
        value = parts[1]
        terms = parse_filter(value)
        if not terms or len(value) > 500:
            send("Use comma-separated keywords (up to 500 characters). Filters unchanged.")
            return
        state.setdefault("filters", {})[command[1:]] = [] if value.casefold() == "all" else terms

    movies, cinemas = active_filters(state)
    send(f"🎬 Movies: {', '.join(movies) or 'all'}\n"
         f"📍 Cinemas: {', '.join(cinemas) or 'all'}\n\n"
         "Replace either list with keywords, for example:\n"
         "/movies Dune, Doomsday\n"
         "/cinemas Almaza\n"
         "Use /movies all or /cinemas all to remove a filter.\n"
         "With a cinema filter, alerts wait for matching showtimes.")


def poll_commands(state):
    if not TOKEN or not CHAT_ID:
        return
    try:
        response = requests.get(
            f"https://api.telegram.org/bot{TOKEN}/getUpdates",
            params={"offset": state.get("telegram_offset", 0), "timeout": 0},
            timeout=15,
        )
        response.raise_for_status()
        updates = response.json()["result"]
    except (requests.RequestException, ValueError, KeyError) as exc:
        # Request errors can contain the bot token in the URL.
        log(f"Could not read Telegram commands ({type(exc).__name__}). Keeping existing filters.")
        return

    for update in updates:
        state["telegram_offset"] = update["update_id"] + 1
        message = update.get("message", {})
        if str(message.get("chat", {}).get("id")) == CHAT_ID:
            handle_command(state, message.get("text", ""))


def get_chat_id():
    if not TOKEN:
        print("Put TELEGRAM_TOKEN in .env first.")
        return
    r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getUpdates", timeout=20).json()
    ids = {u["message"]["chat"]["id"] for u in r.get("result", []) if "message" in u}
    if ids:
        print("Your chat id:", ", ".join(map(str, ids)))
    else:
        print("No messages found. Send any message to your bot in Telegram, then run this again.")


def test():
    print(f"Using: {CLIENT}")
    print("Fetching Coming Soon...")
    soon = list_movies(fetch(COMING_SOON_URL))
    print(f"  {len(soon)} movies: {', '.join(list(soon.values())[:8])}{' ...' if len(soon) > 8 else ''}")
    print("Fetching Now Showing...")
    showing = list_movies(fetch(NOW_SHOWING_URL))
    print(f"  {len(showing)} movies")
    print("Checking booking status of a few movies:")
    for slug, title in list(soon.items())[:3] + list(showing.items())[:2]:
        is_open, cinemas = booking_status(fetch(f"{BASE}/movies/{slug}"))
        print(f"  {title}: {'OPEN ' + str(cinemas) if is_open else 'not open'}")
        time.sleep(1)
    send(f"✅ VOX watcher connected!\nComing Soon: {len(soon)} movies\nNow Showing: {len(showing)} movies")
    print("Test message sent to Telegram (check your phone).")


def run():
    state = load_state()
    baseline = not state.get("initialized")
    movies = state.setdefault("movies", {})
    poll_commands(state)
    movie_terms, cinema_terms = active_filters(state)
    try:
        soon = list_movies(fetch(COMING_SOON_URL))
        showing = list_movies(fetch(NOW_SHOWING_URL))
        listed = {**showing, **soon}
        if not listed:
            raise RuntimeError("No movies found. VOX may have changed its site layout.")

        # Keep the full listing history so changing filters won't replay old listings.
        watched = {}
        for slug, title in listed.items():
            is_new = slug not in movies
            info = movies.setdefault(slug, {"alerted": False, "cinemas": []})
            info["title"] = title
            info["last_seen"] = now_iso()[:10]
            if not matches(title, movie_terms):
                continue
            watched[slug] = info
            # Listings don't identify cinemas. Wait for a matching booking instead.
            if is_new and not baseline and not cinema_terms:
                where = "Coming Soon" if slug in soon else "Now Showing"
                send(f"🎬 New on VOX Egypt ({where}): {title}\n{BASE}/movies/{slug}")
                log(f"New listing: {title}")

        for slug, info in watched.items():
            if info.get("alerted") and slug in showing and not cinema_terms:
                continue
            is_open, cinemas = booking_status(fetch(f"{BASE}/movies/{slug}"))
            time.sleep(1)
            if not is_open:
                continue
            relevant = [c for c in cinemas if matches(c, cinema_terms)]
            if cinema_terms and not relevant:
                continue
            known = set(info.get("cinemas", []))
            new = [c for c in relevant if c not in known]
            info["cinemas"] = sorted(known.union(relevant))
            was_alerted = info.get("alerted")
            info["alerted"] = True
            if baseline:
                continue
            if not was_alerted:
                where = ", ".join(relevant) or "see page"
                send(f"🎟️ BOOKING OPEN: {info['title']}\nCinemas: {where}\n{BASE}/movies/{slug}")
                log(f"Booking open: {info['title']}")
            elif new:
                send(f"➕ More showtimes for {info['title']}: {', '.join(new)}\n{BASE}/movies/{slug}")

        # Forget movies unlisted for a long time
        cutoff = time.time() - FORGET_AFTER_DAYS * 86400
        for slug in [s for s, i in movies.items()
                     if datetime.fromisoformat(i.get("last_seen", now_iso())[:10]).replace(tzinfo=timezone.utc).timestamp() < cutoff]:
            del movies[slug]

        if baseline:
            state["initialized"] = True
            send(f"👀 VOX watcher is running. Tracking {len(watched)} movies.")
        if state.get("fail_alerted"):
            send("✅ VOX watcher is working again.")
        state.pop("fail_count", None)
        state.pop("fail_alerted", None)
        log(f"OK: {len(soon)} coming soon, {len(showing)} now showing")
    except Exception as e:
        state["fail_count"] = state.get("fail_count", 0) + 1
        log(f"ERROR ({state['fail_count']}): {e}")
        if state["fail_count"] >= FAILS_BEFORE_WARNING and not state.get("fail_alerted"):
            send(f"⚠️ VOX watcher has failed for ~30 minutes.\nLast error: {e}")
            state["fail_alerted"] = True
    save_state(state)


if __name__ == "__main__":
    lock = open(LOCK_FILE, "w")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        sys.exit(0)  # previous run still going
    if "--get-chat-id" in sys.argv:
        get_chat_id()
    elif "--test" in sys.argv:
        test()
    else:
        run()
