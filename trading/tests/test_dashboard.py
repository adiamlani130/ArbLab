"""The live screens render from a real engine snapshot: the simple default stays short and plain, and the full
trader's screen (--detail) still works."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from rich.console import Console

from arbtrade.config import Config
from arbtrade.core.clock import SimClock
from arbtrade.engine import Engine
from arbtrade.marketdata.feeds import MarketData
from arbtrade.strategy.loader import parse_arb
from arbtrade.ui.dashboard import SIMPLE_ROWS, render, render_detail

from .test_strategies_and_engine import arb_doc, books, settle


def screen(layout, width=140, height=40) -> str:
    c = Console(width=width, height=height, record=True, color_system=None)
    c.print(layout)
    return c.export_text()


class Dashboards(unittest.TestCase):
    def snapshot(self):
        async def go():
            clock = SimClock()
            md = MarketData(clock)
            e = Engine(Config(mode="paper"), [parse_arb(arb_doc())], home=Path(tempfile.mkdtemp()), clock=clock, md=md, feeds=False)
            await e.start_strategies()
            books(md, 45, 50)
            for b in list(md.books.values()):
                await md.publish(b)
            await settle(e)
            return e.snapshot()
        return asyncio.run(go())

    def test_simple_screen_is_plain(self):
        text = screen(render(self.snapshot()))
        for words in ("PRACTICE (no real money)", "BEST CHANCES RIGHT NOW", "YOUR MONEY", "WHAT JUST HAPPENED", "--detail"):
            self.assertIn(words, text)
        self.assertNotIn("intents", text)           # trader jargon stays on the detail screen

    def test_simple_screen_caps_rows(self):
        self.assertLessEqual(SIMPLE_ROWS, 6)

    def test_detail_screen_still_renders(self):
        text = screen(render_detail(self.snapshot()))
        self.assertIn("OPPORTUNITIES", text)
        self.assertIn("ORDERS", text)


if __name__ == "__main__":
    unittest.main()
