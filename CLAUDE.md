# Working on ArbLab

- **Library and API docs:** look them up with Context7 (`resolve-library-id`, then `query-docs`) before writing
  code that depends on a library or external API (pandas, numpy, scikit-learn, Playwright, GitHub Actions, the
  Kalshi API, ...).
- **Strategy design and multi-step problems:** think them through step by step before coding: the hypothesis,
  what information exists at the decision moment, the fill price and fees, how it is split and graded, and
  what would make it a leak. Use a sequential-thinking tool when one is connected.
- **Web UI:** after changing anything under `app/`, load the changed pages with Playwright (Chromium is
  pre-installed in cloud sessions): no console errors, and the changed content actually renders.
- **No leakage:** a decision may use only what was known at that moment, and anything chosen by looking at results
  is graded on data it was not chosen on. Read `docs/LEAKAGE.md` before adding a strategy.
- **Tests:** `python -m unittest discover tests` must pass before committing.
