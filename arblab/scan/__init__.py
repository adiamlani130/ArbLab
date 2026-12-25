"""Live arbitrage scanners for Kalshi and Polymarket (read-only: nothing here places an order).

  arblab scan            sweep every open market on both venues for locked arbitrage after fees
  arblab watch           poll today's games every few seconds and log cross-venue locks
  arblab watch-report    what the watcher would have made
  arblab catalog         every arbitrage pattern checked, why it must hold, and its source

Modules: scan (one sweep), report (sweeps -> markdown), live (in-game watcher),
catalog (the pattern list), relations (linked game markets), fees, bankroll (2% sizing).
"""
