"""CLI: build or update the standalone volatility cache.

Usage:
    python -m volatility.refresh [--force] [--daily-only]
"""
import argparse

from . import service as SVC


def main(argv=None):
    ap = argparse.ArgumentParser(description="Refresh the Historical Volatility Analytics cache")
    ap.add_argument("--force", action="store_true", help="rebuild every symbol even if unchanged")
    ap.add_argument("--daily-only", action="store_true", help="skip 5m intraday metrics")
    args = ap.parse_args(argv)
    res = SVC.refresh(force=args.force, intraday=not args.daily_only, log=print)
    print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
