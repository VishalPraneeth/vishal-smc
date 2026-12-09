"""Vishal's Strategy: Opening Range Hold + Pullback Breakout (ORH_PB).

A self-contained module layered on top of the existing Market Lab plumbing:

* ``session``  - the pure, deterministic per-session state machine (no I/O).
* ``rankings`` - point-in-time leader selection (persisted snapshots or an
  exact reconstruction of the existing Smart Money formula from 5m bars).
* ``backtest`` - intraday adapter, costs, exits and analytics.
* ``live``     - incremental live service built on the shared Smart Money feed.
* ``events``   - idempotent event log + a no-op notification dispatcher.

The module never opens a second market-data connection, never changes the Smart
Money scoring, and never places an order.
"""
