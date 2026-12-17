"""Standalone Historical Volatility Analytics layer.

This package is intentionally independent of Smart Money, Market Leaders and
Vishal's intraday ranking engines.  It only reads cached market bars through
``lab.bars.load`` and writes its own cache under ``data/volatility/``.

No production ranking module imports from here, and nothing here imports their
ranking logic.
"""

SCHEMA_VERSION = 1
PACKAGE = "volatility"
