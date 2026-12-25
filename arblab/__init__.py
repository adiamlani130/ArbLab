"""ArbLab: backtest prediction-market strategies on real Kalshi and Polymarket prices, then run them live.

    arblab.rules     the price-rule engine (a faithful port of the browser's strategy builder)
    arblab.strategy  strategy files (*.arblab.json) exported by the builder
    arblab.live      GameTape (live quotes -> the backtest's game) and Decider (live decisions)
    arblab.data      the published price paths in app/data/
    arblab.scan      fee-aware arbitrage scanners across every Kalshi and Polymarket market
"""
__version__ = "1.0.0"
