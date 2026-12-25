"""Order lifecycle: paper fills, rejections, timeouts, reconciliation, duplicate fills."""
import asyncio
import unittest
from decimal import Decimal as D

from arbtrade.core.types import Fill, Liquidity, OrderRequest, OrderStatus, Side, TimeInForce
from arbtrade.journal import Journal
from arbtrade.venues.base import OrderAck, SendTimeout

from .helpers import K, ScriptedVenue, World, inst

NYK = "kalshi:KXNBAGAME-X-NYK"


def buy(market=NYK, outcome="yes", price="0.45", qty=1, tif=TimeInForce.IOC, **kw):
    return OrderRequest(inst(f"{market}:{outcome}"), Side.BUY, D(price), D(qty), tif, strategy="t", **kw)


class PaperVenueTest(unittest.TestCase):
    def test_ioc_buy_sweeps_the_book_and_pays_taker_fees(self):
        async def go():
            w = World()
            w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(55, 3), (54, 10)])    # YES asks 45x3, 46x10
            st = await w.oms.submit(buy(price="0.46", qty=4))   # 4 x 46 + fee = 1.91, under the $2 cap
            return w, st
        w, st = asyncio.run(go())
        self.assertEqual(st.status, OrderStatus.FILLED)
        self.assertEqual(st.filled, D(4))
        self.assertEqual(st.avg_price, (D("0.45") * 3 + D("0.46")) / 4)
        self.assertEqual(st.fees, D("0.06") + D("0.02"))        # each level's fee rounds up on its own
        self.assertEqual(w.accounts[K].cash, D(100) - D("1.81") - D("0.08"))

    def test_ioc_takes_only_what_is_there_at_the_limit(self):
        async def go():
            w = World()
            w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(55, 2)])
            return await w.oms.submit(buy(qty=3))
        st = asyncio.run(go())
        self.assertEqual(st.filled, D(2))
        self.assertEqual(st.status, OrderStatus.CANCELED)

    def test_resting_bid_fills_only_when_the_market_trades_through_it(self):
        async def go():
            w = World()
            w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(55, 100)])            # YES 40 / 45
            st = await w.oms.submit(buy(price="0.42", qty=2, tif=TimeInForce.GTC, post_only=True))
            self.assertEqual(st.status, OrderStatus.OPEN)
            b = w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(58, 1)])           # offer 42: touches, no trade-through
            await w.gateways[K].on_book(b)
            self.assertEqual(st.filled, 0)
            b = w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(59, 5)])           # offer 41: through our 42
            await w.gateways[K].on_book(b)
            await asyncio.sleep(0)
            return w, st
        w, st = asyncio.run(go())
        self.assertEqual(st.filled, D(2))
        self.assertEqual(st.status, OrderStatus.FILLED)
        self.assertTrue(all(f.liquidity is Liquidity.MAKER for f in st.fills))

    def test_post_only_that_would_cross_is_rejected(self):
        async def go():
            w = World()
            w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(55, 100)])
            return await w.oms.submit(buy(price="0.45", tif=TimeInForce.GTC, post_only=True))
        self.assertEqual(asyncio.run(go()).status, OrderStatus.REJECTED)


class OrderManagerTest(unittest.TestCase):
    def test_risk_rejection_is_journaled_and_never_sent(self):
        async def go():
            venue = ScriptedVenue(K, lambda r: r.quantity)
            w = World(bankroll=70, venues=(K,), gateways={K: venue})
            w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(55, 100)])
            st = await w.oms.submit(buy(qty=10))
            return w, venue, st
        w, venue, st = asyncio.run(go())
        self.assertEqual(st.status, OrderStatus.REJECTED)
        self.assertEqual(venue.sent, [])
        self.assertIn("order_rejected", [r["kind"] for r in w.journal.tail(5)])

    def test_send_timeout_goes_unknown_then_reconciles_from_the_venue(self):
        async def go():
            venue = ScriptedVenue(K, lambda r: 0, raise_on=lambda r: SendTimeout("no answer"))
            w = World(venues=(K,), gateways={K: venue})
            w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(55, 100)])
            r = buy()
            venue.status_answers[r.client_id] = OrderAck(r.client_id, "v9", OrderStatus.FILLED, D(1), [
                Fill(r.client_id, r.instrument, Side.BUY, D("0.45"), D(1), D("0.02"), trade_id="t9")])
            st = await w.oms.submit(r)
            self.assertEqual(st.status, OrderStatus.UNKNOWN)       # never assume it didn't go through
            for _ in range(5):
                await asyncio.sleep(0)
            return w, st
        w, st = asyncio.run(go())
        self.assertEqual(st.status, OrderStatus.FILLED)
        self.assertEqual(w.accounts[K].exposure(), D("0.45"))

    def test_unreconcilable_order_trips_the_kill_switch(self):
        class Broken(ScriptedVenue):
            async def order_status(self, order):
                raise RuntimeError("venue down")

        async def go():
            venue = Broken(K, lambda r: 0, raise_on=lambda r: SendTimeout("no answer"))
            w = World(venues=(K,), gateways={K: venue})
            w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(55, 100)])
            st = await w.oms.submit(buy())
            await w.oms.reconcile_order(st)
            return w
        w = asyncio.run(go())
        self.assertTrue(w.kill.is_on())

    def test_a_fill_reported_twice_is_booked_once(self):
        async def go():
            venue = ScriptedVenue(K, lambda r: r.quantity)
            w = World(venues=(K,), gateways={K: venue})
            w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(55, 100)])
            st = await w.oms.submit(buy(qty=2))
            await w.oms.on_fill(st.fills[0])                      # the websocket repeats it
            return w, st
        w, st = asyncio.run(go())
        self.assertEqual(st.booked, D(2))
        self.assertEqual(w.accounts[K].position(st.request.instrument.key).net_yes, D(2))

    def test_unknown_fill_is_booked_as_external(self):
        async def go():
            w = World(venues=(K,))
            f = Fill("", inst(f"{NYK}:yes"), Side.BUY, D("0.30"), D(1), D(0), trade_id="manual-1")
            await w.oms.on_fill(f)
            return w
        w = asyncio.run(go())
        self.assertEqual(w.accounts[K].exposure(), D("0.30"))
        self.assertIn("fill_external", [r["kind"] for r in w.journal.tail(3)])

    def test_daily_pnl_is_measured_from_the_start_of_the_day(self):
        async def go():
            w = World(venues=(K,))
            w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(55, 100)])
            start = w.oms.day_pnl(K)
            await w.oms.submit(buy(qty=1))
            return start, w.oms.day_pnl(K)
        start, after = asyncio.run(go())
        self.assertEqual(start, 0)
        self.assertEqual(after, D("-0.02"))          # bought at cost: only the fee is lost so far


class JournalTest(unittest.TestCase):
    def test_hash_chain_detects_edits(self):
        w = World()
        for i in range(5):
            w.journal.record("note", i=i)
        self.assertTrue(Journal.verify(w.journal.path).ok)
        lines = w.journal.path.read_text().splitlines()
        self.assertIn('"i":2', lines[2])
        lines[2] = lines[2].replace('"i":2', '"i":7')
        w.journal.path.write_text("\n".join(lines) + "\n")
        res = Journal.verify(w.journal.path)
        self.assertFalse(res.ok)
        self.assertEqual(res.first_bad_line, 3)


if __name__ == "__main__":
    unittest.main()
