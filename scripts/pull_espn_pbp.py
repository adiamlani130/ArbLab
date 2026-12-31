"""Pull ESPN play-by-play (with wallclock times) for the games in the swing study, into data/pbp/<league>.jsonl.

    python scripts/pull_espn_pbp.py nhl nfl nba mlb        # resumable; ~10-20 minutes for all four

One line per ESPN event: id, start, home/away abbreviation and location, final winner, and a compact list of plays.
Play fields kept: wallclock, period, clock, home/away score, type, team id, plus per sport:
NHL strength; NFL possession team, yards to end zone and text; MLB outs, runners, half inning; NBA participants.
"""
import json, os, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "pbp")
SPORT = dict(nhl="hockey", nfl="football", nba="basketball", mlb="baseball")
RANGE = dict(nhl=("2025-12-01", "2026-12-31"), nfl=("2025-12-01", "2026-12-31"), nba=("2025-12-01", "2026-12-31"),
             mlb=("2026-04-25", "2026-11-05"))
_local = threading.local()


def get(url, **p):
    s = getattr(_local, "s", None) or requests.Session()
    _local.s = s
    for k in range(5):
        try:
            r = s.get(url, params=p, timeout=30)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        time.sleep(1 + 2 * k)
    return None


def events(lg):
    a, b = (date.fromisoformat(x) for x in RANGE[lg])
    days = [a + timedelta(d) for d in range((b - a).days + 1)]
    base = f"https://site.api.espn.com/apis/site/v2/sports/{SPORT[lg]}/{lg}/scoreboard"
    out = {}
    with ThreadPoolExecutor(8) as ex:
        for j in ex.map(lambda d: get(base, dates=d.strftime("%Y%m%d"), limit=200), days):
            for e in (j or {}).get("events", []):
                c = e["competitions"][0]
                if not c.get("status", {}).get("type", {}).get("completed"):
                    continue
                t = {x["homeAway"]: x for x in c["competitors"]}
                out[e["id"]] = dict(id=e["id"], start=e["date"], home=t["home"]["team"]["abbreviation"],
                                    away=t["away"]["team"]["abbreviation"],
                                    home_loc=t["home"]["team"].get("location"), away_loc=t["away"]["team"].get("location"),
                                    home_name=t["home"]["team"].get("displayName"), away_name=t["away"]["team"].get("displayName"),
                                    home_id=t["home"]["team"]["id"], away_id=t["away"]["team"]["id"],
                                    home_won=bool(t["home"].get("winner")))
    return out


def compact(lg, p):
    d = dict(w=p.get("wallclock"), per=(p.get("period") or {}).get("number"), clk=(p.get("clock") or {}).get("displayValue"),
             h=p.get("homeScore"), a=p.get("awayScore"), ty=(p.get("type") or {}).get("text"),
             tm=(p.get("team") or {}).get("id"), sc=p.get("scoringPlay"))
    if lg == "nhl":
        d["st"] = (p.get("strength") or {}).get("abbreviation")
    elif lg == "nfl":
        st = p.get("start") or {}
        d["pos"] = (st.get("team") or {}).get("id")
        d["yte"] = st.get("yardsToEndzone")
        d["tx"] = (p.get("text") or "")[:160]
    elif lg == "mlb":
        d["half"] = (p.get("period") or {}).get("type")
        d["outs"] = p.get("outs")
        d["on"] = "".join(str(i + 1) for i, k in enumerate(("onFirst", "onSecond", "onThird")) if p.get(k))
        d["pr"] = (p.get("type") or {}).get("type") == "play-result"
    elif lg == "nba":
        d["pp"] = [x["athlete"]["id"] for x in p.get("participants") or [] if "athlete" in x]
        d["sv"] = p.get("scoreValue")
    return d


def plays(lg, e):
    j = get(f"https://site.api.espn.com/apis/site/v2/sports/{SPORT[lg]}/{lg}/summary", event=e["id"])
    if not j:
        return None
    ps = j.get("plays") or []
    if not ps and "drives" in j:
        ps = [p for d in j["drives"].get("previous", []) for p in d.get("plays", [])]
    e = dict(e, plays=[compact(lg, p) for p in ps if p.get("wallclock")])
    return e if e["plays"] else None


def main(leagues):
    os.makedirs(OUT, exist_ok=True)
    for lg in leagues:
        path = os.path.join(OUT, lg + ".jsonl")
        done = set()
        if os.path.exists(path):
            done = {json.loads(l)["id"] for l in open(path)}
        ev = events(lg)
        todo = [e for k, e in ev.items() if k not in done]
        print(lg, len(ev), "events,", len(todo), "to pull", flush=True)
        with open(path, "a") as f, ThreadPoolExecutor(8) as ex:
            for i, r in enumerate(ex.map(lambda e: plays(lg, e), todo)):
                if r:
                    f.write(json.dumps(r, separators=(",", ":")) + "\n")
                if i % 300 == 0:
                    print(lg, i, flush=True)


if __name__ == "__main__":
    main(sys.argv[1:] or list(SPORT))
