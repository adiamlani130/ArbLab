"""The planning fallacy (Kahneman & Tversky; Buehler et al. 1994): people expect planned things to happen sooner than
they do, so "will X happen by [date]?" markets may overprice YES. On Polymarket questions closed Feb-Dec 2026 buying
NO 14 days before the deadline made +2.6c (t 2.4), but 10 events carried most of it, so it needs fresh data. Here: a
Kalshi market whose title asks whether something happens "by" or "before" a date, bought NO at the last quote 10-18
days before the date in its ticker (fixed at listing; never the close time, which moves when the event happens)."""
import re
from datetime import datetime, timezone
TITLE = "\"Will it happen by [date]?\" markets: buy NO about two weeks before the deadline"
DOMAIN = "markets"
CATEGORIES = "all"

MON = {m: i for i, m in enumerate(("", "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")) if m}
DEADLINE = re.compile(r"\b(by|before)\b\s+(the\s+end\s+of\s+|end\s+of\s+)?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|\d{1,2}/|q[1-4]|20\d\d)", re.I)

def deadline(m):
    x = re.search(r"-(\d{2})([A-Z]{3})(\d{2})", m["event"])
    if not x or x.group(2) not in MON: return None
    try: return int(datetime(2000 + int(x.group(1)), MON[x.group(2)], int(x.group(3)), tzinfo=timezone.utc).timestamp())
    except ValueError: return None

def decide(m):
    if not DEADLINE.search(m.get("title") or ""): return []
    d = deadline(m)
    if d is None: return []
    ks = [k for k, t in enumerate(m["T"]) if d - 18 * 86400 < t <= d - 10 * 86400 and m["ask"][k] is not None]
    if not ks: return []
    k = ks[-1]
    return [dict(k=k, side="no")] if 5 <= m["mid"][k] <= 95 else []
