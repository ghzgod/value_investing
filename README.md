# The Value Investor

A static, client-side tool for learning value investing with real market data.
Look up any US-listed stock's Benjamin Graham intrinsic value against its recent
price, see the formula worked out with the company's real numbers, play with the
inputs, and backtest the value-timing strategy. No server of its own: a scheduled GitHub Action (`scripts/build_snapshot.py`)
pulls prices and fundamentals for every US-listed common stock from public
sources into small static JSON shards, and the page reads those. The AAA bond
yield comes from FRED through the same job.

Educational only. Not investment advice.
