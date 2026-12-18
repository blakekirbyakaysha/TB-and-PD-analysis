"""Command line: ``python -m pdreal evidence --month 2026-11`` or ``--start 2026-09-01 --end 2026-12-15``."""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

import pandas as pd

from pdreal.client import NemPointClient
from pdreal.common import OpDay, load_assets


def _date(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def _dates(s: str) -> list[dt.date]:
    return [dt.date.fromisoformat(p.strip()) for p in s.split(",") if p.strip()]


def _month(s: str) -> tuple[dt.date, dt.date]:
    try:
        first = dt.datetime.strptime(s, "%Y-%m").date()
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM, got {s!r}") from None
    nxt = (first.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return first, nxt - dt.timedelta(days=1)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pdreal", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("evidence", help="TB vs realised, PD reliability and challenging days, for a month or a period")
    e.add_argument("--region", default="NSW1")
    e.add_argument("--month", type=_month, default=None, help="a calendar month, e.g. 2026-11 (instead of --start/--end)")
    e.add_argument("--start", type=_date, default=None, help="first calendar day")
    e.add_argument("--end", type=_date, default=None, help="last calendar day (inclusive)")
    e.add_argument("--assets", type=Path, default=Path("config/assets.csv"),
                   help="CSV of batteries: name, duid, mw, mwh, tb_hours (capacity used for the comparison with TB)")
    e.add_argument("--days", type=_dates, default=[], help="days to draw a day card for, e.g. 2026-12-04 (added to the automatic picks)")
    e.add_argument("--top-days", type=int, default=3, help="automatic day cards: days where PD most overstated the rest of the day at 11am")
    e.add_argument("--example-day", type=_date, default=None, help="day for the TB example chart (default: a typical day)")
    e.add_argument("--high", type=float, default=300.0, help="$/MWh level counted as a high-price call")
    e.add_argument("--ramp-zoom-below", type=float, default=None,
                   help="only draw a ramp close-up for a card day if a unit's ramp effect that day is below this ($); "
                        "default: every card day, plus the period's worst ramp day")
    e.add_argument("--op-start", type=float, default=9.5, help="operating day start for captured spread and ramp, hours")
    e.add_argument("--outages", type=Path, default=Path("config/outages.csv"),
                   help="CSV of asset outages to leave out (asset, first_op_day, last_op_day, note)")
    e.add_argument("--out", type=Path, default=Path("outputs"))
    e.add_argument("--cache", type=Path, default=Path("data/cache"))
    e.add_argument("--refresh", action="store_true", help="ignore the on-disk cache")
    e.add_argument("--no-charts", action="store_true", help="CSVs only")
    return p


def _run_evidence(args: argparse.Namespace) -> int:
    from pdreal.pack import build_pack
    from pdreal.pipeline import run_evidence

    if args.month:
        if args.start or args.end:
            raise SystemExit("use --month or --start/--end, not both")
        args.start, args.end = args.month
    if not (args.start and args.end):
        raise SystemExit("give --month, or both --start and --end")
    if args.end < args.start:
        raise SystemExit("--end is before --start")
    assets = load_assets(args.assets)
    outages = pd.read_csv(args.outages) if args.outages and args.outages.exists() else None
    if args.outages and outages is None:
        print(f"note: no outages file at {args.outages}; no days excluded for outages")
    client = NemPointClient()
    op = OpDay(args.op_start)
    res = run_evidence(client, args.region, assets, args.start, args.end, op, args.cache, args.refresh, outages, args.high)
    out = args.out / f"evidence_{args.region}_{args.start:%Y%m%d}_{args.end:%Y%m%d}"
    pack = build_pack(res, assets, args.start, args.end, out, args.days, args.top_days, args.ramp_zoom_below,
                      args.example_day, charts=not args.no_charts, high=args.high)
    print(f"Wrote {out}")
    for pth in pack["charts"]:
        print("Chart:", pth)
    print("Day cards:", ", ".join(f"{d}" for d in pack["card_days"]))
    with pd.option_context("display.width", 200, "display.max_rows", 200):
        print("\nHeadline numbers (also in headline.csv):")
        for k, v in pack["headline"].items():
            print(f"  {k:45} {v:,.2f}" if isinstance(v, float) else f"  {k:45} {v}")
    if len(res["monthly"]):
        cols = ["asset", "month", "days", "tb", "realised_spread", "cycles_per_day", "realised_per_storage", "gap",
                "gap_lower_spread", "gap_capacity_not_cycled", "gap_losses"]
        with pd.option_context("display.width", 200, "display.float_format", "{:,.2f}".format):
            print("\nTB vs realised, $/MWh of storage a day (also in monthly.csv):")
            print(res["monthly"][cols].to_string(index=False))
            ce_cols = ["asset", "month", "chgend_days", "chgend_pd_above_days", "chgend_overstatement_median",
                       "chgend_pd_margin_median", "chgend_actual_margin_median", "chgend_half_lost_days",
                       "chgend_no_payback_days"]
            if set(ce_cols) <= set(res["monthly"].columns):
                print("\nPD when charging finished (also in charge_end_daily.csv):")
                print(res["monthly"][ce_cols].to_string(index=False))
    if len(res["exclusions"]):
        print("\nExclusions:")
        print(res["exclusions"].groupby(["what", "asset", "reason"]).size().to_string())
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "evidence":
        return _run_evidence(args)
    raise SystemExit(f"unknown command {args.cmd}")


if __name__ == "__main__":
    raise SystemExit(main())
