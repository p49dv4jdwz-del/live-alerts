import json
import os
import re

import requests

# ============ SETTINGS (keys come from GitHub Secrets) ============
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
TWITCH_CLIENT_ID = os.environ.get("TWITCH_CLIENT_ID", "")
TWITCH_CLIENT_SECRET = os.environ.get("TWITCH_CLIENT_SECRET", "")
KICK_CLIENT_ID = os.environ.get("KICK_CLIENT_ID", "")
KICK_CLIENT_SECRET = os.environ.get("KICK_CLIENT_SECRET", "")
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "")

TWITCH_STREAMERS = [
    "caedrel", "honeymad", "theburntpeanut", "westcol",
    "hasanabi", "zackrawrr", "stableronaldo",
    "kaicenat", "xqc", "jynxzi",
]
KICK_STREAMERS = ["sxb", "maherco", "adinross", "xqc", "trainwreckstv"]
YOUTUBE_HANDLES = ["@IShowSpeed", "@KaiCenat", "@Ludwig"]
# ==================================================================

STATE_FILE = "state.json"
session = requests.Session()


def notify(title, message, url):
    if not NTFY_TOPIC:
        print("No NTFY_TOPIC set, skipping alert")
        return
    try:
        session.post(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=message.encode("utf-8"),
            headers={"Title": title, "Click": url, "Priority": "high", "Tags": "red_circle"},
            timeout=15,
        )
    except Exception as e:
        print("ntfy error:", e)


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {"live": [], "yt_ids": {}}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


# ---------------- TWITCH ----------------
def check_twitch():
    live = {}
    if not TWITCH_STREAMERS or not TWITCH_CLIENT_ID or not TWITCH_CLIENT_SECRET:
        return live
    t = session.post(
        "https://id.twitch.tv/oauth2/token",
        data={
            "client_id": TWITCH_CLIENT_ID,
            "client_secret": TWITCH_CLIENT_SECRET,
            "grant_type": "client_credentials",
        },
        timeout=15,
    )
    t.raise_for_status()
    token = t.json()["access_token"]
    headers = {"Client-Id": TWITCH_CLIENT_ID, "Authorization": f"Bearer {token}"}
    for i in range(0, len(TWITCH_STREAMERS), 100):
        params = [("user_login", s) for s in TWITCH_STREAMERS[i:i + 100]]
        r = session.get("https://api.twitch.tv/helix/streams", params=params, headers=headers, timeout=15)
        r.raise_for_status()
        for s in r.json().get("data", []):
            if s.get("type") == "live":
                login = s["user_login"]
                live[f"twitch:{login}"] = (s["user_name"], s.get("title", ""), f"https://twitch.tv/{login}")
    return live


# ---------------- KICK ----------------
def check_kick():
    live = {}
    if not KICK_STREAMERS or not KICK_CLIENT_ID or not KICK_CLIENT_SECRET:
        return live
    t = session.post(
        "https://id.kick.com/oauth/token",
        data={
            "grant_type": "client_credentials",
            "client_id": KICK_CLIENT_ID,
            "client_secret": KICK_CLIENT_SECRET,
        },
        timeout=15,
    )
    t.raise_for_status()
    headers = {"Authorization": f"Bearer {t.json()['access_token']}"}
    for slug in KICK_STREAMERS:  # one slug per request
        r = session.get(
            "https://api.kick.com/public/v1/channels",
            params={"slug": slug},
            headers=headers,
            timeout=15,
        )
        if r.status_code != 200:
            print(f"Kick {slug}: HTTP {r.status_code}")
            continue
        for ch in r.json().get("data", []):
            stream = ch.get("stream") or {}
            if stream.get("is_live"):
                live[f"kick:{slug}"] = (slug, ch.get("stream_title", ""), f"https://kick.com/{slug}")
    return live


# ---------------- YOUTUBE ----------------
def resolve_handles(state):
    ids = state.setdefault("yt_ids", {})
    for handle in YOUTUBE_HANDLES:
        if handle in ids:
            continue
        r = session.get(
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "id", "forHandle": handle, "key": YOUTUBE_API_KEY},
            timeout=15,
        )
        r.raise_for_status()
        items = r.json().get("items", [])
        if items:
            ids[handle] = items[0]["id"]
        else:
            print(f"YouTube handle not found: {handle}")
    return list(ids.values())


def check_youtube(state):
    live = {}
    if not YOUTUBE_HANDLES or not YOUTUBE_API_KEY:
        return live
    for channel_id in resolve_handles(state):
        feed = session.get(
            f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}",
            timeout=15,
        )
        if feed.status_code != 200:
            print(f"YouTube feed {channel_id}: HTTP {feed.status_code}")
            continue
        video_ids = re.findall(r"<yt:videoId>([^<]+)</yt:videoId>", feed.text)[:5]
        if not video_ids:
            continue
        r = session.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params={
                "part": "snippet,liveStreamingDetails",
                "id": ",".join(video_ids),
                "key": YOUTUBE_API_KEY,
            },
            timeout=15,
        )
        r.raise_for_status()
        for v in r.json().get("items", []):
            d = v.get("liveStreamingDetails") or {}
            if d.get("actualStartTime") and not d.get("actualEndTime"):
                vid = v["id"]
                live[f"youtube:{vid}"] = (
                    v["snippet"]["channelTitle"],
                    v["snippet"]["title"],
                    f"https://youtube.com/watch?v={vid}",
                )
    return live


# ---------------- MAIN ----------------
def main():
    state = load_state()
    previous = set(state.get("live", []))
    current = {}

    checks = [
        ("twitch", lambda: check_twitch()),
        ("kick", lambda: check_kick()),
        ("youtube", lambda: check_youtube(state)),
    ]
    for prefix, fn in checks:
        try:
            current.update(fn())
        except Exception as e:
            print(f"{prefix} check failed: {e}")
            # keep old status so a failed check doesn't cause repeat alerts
            for key in previous:
                if key.startswith(prefix + ":"):
                    current.setdefault(key, None)

    for key, info in current.items():
        if info is None or key in previous:
            continue
        streamer, title, url = info
        platform = key.split(":")[0].capitalize()
        print(f"LIVE: {streamer} on {platform}")
        notify(f"{streamer} is LIVE on {platform}", title or "Tap to open", url)

    state["live"] = list(current.keys())
    save_state(state)
    print("Done. Live now:", state["live"])


if __name__ == "__main__":
    main()
