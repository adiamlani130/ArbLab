# Runbook

How to set the system up, take it live, watch it, and what to do when something goes wrong.

## 1. Install

```bash
git clone <this repository> && cd ArbLab/trading
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
arb init           # creates ~/.arbtrade (private folder: config, secrets, pairs)
arb doctor
```

`~/.arbtrade` is the only place settings, keys, ledgers and journals live. Nothing personal
goes in the repository. To keep several setups apart, point `ARBTRADE_HOME` at another folder.

## 2. API keys

Keys only need trading permission. The program has no code that moves money in or out.

**Kalshi**
1. kalshi.com → Account / Profile settings → **API Keys** → **Create key**.
2. Save the private key file it gives you (shown once) as `~/.arbtrade/kalshi.pem`.
3. `chmod 600 ~/.arbtrade/kalshi.pem`
4. In `~/.arbtrade/secrets.toml`:
   ```toml
   [kalshi]
   key_id = "the key id Kalshi showed"
   private_key_path = "kalshi.pem"
   ```
   RSA and Ed25519 keys both work.

**Polymarket US**
1. Finish identity verification in the Polymarket US app.
2. Go to polymarket.us/developer (sign in the same way as in the app) → create an API key.
   You get a **Key ID** and a **Secret Key** (the secret is shown once).
3. In `~/.arbtrade/secrets.toml`:
   ```toml
   [polymarket_us]
   key_id = "the key id"
   secret_key = "the secret key"
   ```

Then `chmod 600 ~/.arbtrade/secrets.toml` and `arb doctor`. Each key is checked with a
read-only balance request. If a key ever ends up anywhere else (a chat, a screenshot, a
repository), revoke it on the exchange and make a new one.

## 3. Pairs

```bash
arb pairs discover --league nba nhl nfl ncaab
arb pairs list
arb pairs verify nba-2026-12-25-nyk-sas
```

Verify reads you both venues' rules and the sets the pair makes. Confirm the game, the date,
which team YES backs on Polymarket US, and how each venue settles a postponement, a
cancellation or a tie. Only then type `yes`. Run discover daily; old pairs simply stop
matching open events.

## 4. Paper first

```bash
arb scan strategies/cross-venue-taker.arblab.json     # what it would do; sends nothing
arb run  strategies/cross-venue-taker.arblab.json     # paper fills, live books, dashboard
arb run  my-export.arblab.json --headless --minutes 240 --record ~/.arbtrade/tapes/tonight.jsonl.gz
arb status
```

Read the session summary and `arb journal tail`. A strategy that only makes money on paper
because of optimistic fills is not ready: paper resting orders fill only when the market
trades *through* them, and taker orders pay the full fee, so paper should be no rosier than
live. Replay a recorded night with different settings in seconds:

```bash
arb replay ~/.arbtrade/tapes/tonight.jsonl.gz strategies/cross-venue-maker.arblab.json
```

## 5. Going live

1. In `~/.arbtrade/config.toml`:
   ```toml
   [general]
   mode = "live"

   [risk.daily_loss_limit_usd]
   kalshi = 5
   polymarket_us = 5

   [risk.allowed_markets]
   kalshi = ["KXNBAGAME-*", "KXNHLGAME-*"]
   polymarket_us = ["aec-nba-*", "aec-nhl-*"]
   ```
2. Set `max_contracts` to 1 in the strategy for the first sessions.
3. `arb run my-strategy.arblab.json --live` → read the checklist it prints → type `yes`.

Anything missing (a limit, an allow-list, a key, an unverified pair) is listed and the run
stops before connecting.

## 6. Watching it

The default screen is short on purpose. The top line says practice or real money, whether each
site's prices are live, and whether trading is allowed. Below it: the five best chances right
now, each with a plain verdict ("worth it", "not worth it after fees", "waiting for prices"),
your money on each site, and the last six things that happened.

`arb run ... --detail` (or `arb scan ... --detail`) shows the full trader's screen instead:
every set's cost and edge, working orders with latency, accounts and risk against the loss
limit, and the full event log.

Other terminals, while it runs:

```bash
arb status            # ledger and last journal records
arb positions         # straight from the venues (read-only)
arb journal tail -n 50
arb kill on "going to bed"
```

## 7. When something goes wrong

| You see | Do |
|---|---|
| `KILL ON` in the header | `arb status` and `arb journal tail` to see why. Fix the cause, then `arb kill off` (asks you to type `yes`). |
| `SET NAKED` event | One leg is held without its partner. `arb positions` shows it. Close it in the exchange's app or let it settle; then reset the kill switch. |
| `ORDER_UNKNOWN` | A send got no answer. The OMS is asking the venue; it resolves on its own or trips the kill switch. Check `arb positions`. |
| A feed dot is amber or red | Data is stale; nothing trades on it. Network or exchange issue; it reconnects by itself. |
| `REJECTED … max_risk` | Working as intended: the trade was over 2% of that venue's bankroll. |
| `SYNC_CASH` / `SYNC_POSITION` | The venue's numbers differed from ours (a manual trade, a settlement). The system adopted the venue's. |
| Anything else odd | `arb kill on`, then `arb cancel-all`, then investigate. Both are safe at any time. |

`arb journal verify` proves the journal is complete and unedited; include its output if you
ask anyone to look at a session.

## 8. Files in `~/.arbtrade`

| File | |
|---|---|
| `config.toml` | settings and limits |
| `secrets.toml`, `kalshi.pem` | keys (chmod 600) |
| `pairs.toml` | cross-venue pairs and whether each is verified |
| `journal-paper.jsonl`, `journal-live.jsonl` | hash-chained audit trail |
| `paper.json` | paper ledger (`arb paper reset` starts over, keeping the old one) |
| `state.json` | start-of-day equity for the daily loss limit |
| `KILL` | exists while the kill switch is on |
| `tapes/` | recorded order books |
| `arbtrade.log` | errors with tracebacks |
