"""Endpoints and the sports the scanners know about. All public, read-only endpoints."""

KALSHI_API = "https://api.elections.kalshi.com/trade-api/v2"
POLY_GAMMA = "https://gamma-api.polymarket.com"
POLY_CLOB = "https://clob.polymarket.com"
POLY_DATA = "https://data-api.polymarket.com/v2"

# Kalshi series per sport: game winner, and where they exist, spread and total.
SPORTS = {
    "nba":    {"game": "KXNBAGAME",    "spread": "KXNBASPREAD",    "total": "KXNBATOTAL"},
    "nfl":    {"game": "KXNFLGAME",    "spread": "KXNFLSPREAD",    "total": "KXNFLTOTAL"},
    "nhl":    {"game": "KXNHLGAME",    "spread": "KXNHLSPREAD",    "total": "KXNHLTOTAL"},
    "ncaaf":  {"game": "KXNCAAFGAME",  "spread": "KXNCAAFSPREAD",  "total": "KXNCAAFTOTAL"},
    "ncaamb": {"game": "KXNCAAMBGAME", "spread": "KXNCAAMBSPREAD", "total": "KXNCAAMBTOTAL"},
    "mlb":    {"game": "KXMLBGAME",    "spread": "KXMLBSPREAD",    "total": "KXMLBTOTAL"},
    "epl":    {"game": "KXEPLGAME"},
    "laliga": {"game": "KXLALIGAGAME"},
    "ucl":    {"game": "KXUCLGAME"},
    "atp":    {"game": "KXATPMATCH"},
    "wta":    {"game": "KXWTAMATCH"},
    "atpch":  {"game": "KXATPCHALLENGERMATCH"},
    "ufc":    {"game": "KXUFCFIGHT"},
}
