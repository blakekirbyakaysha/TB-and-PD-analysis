"""Glue: fetch prices, PD runs and dispatch targets, and compute the evidence tables."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pandas as pd

from pdreal.client import NemPointClient
from pdreal.common import Excluded, OpDay, outage_days
from pdreal.fetch import fetch_dispatch_targets, fetch_pd_trading_days, fetch_realised


def run_evidence(
    client: NemPointClient,
    region: str,
    assets: list,
    start: dt.date,
    end: dt.date,
    op: OpDay | None = None,
    cache_dir: Path | None = None,
    refresh: bool = False,
    outages: pd.DataFrame | None = None,
    high: float = 300.0,
) -> dict:
    """Tables for the evidence pack (see :mod:`pdreal.evidence`) over calendar days ``start..end``.

    Returns DataFrames ``tb_daily``, ``tb_monthly``, ``ramp_daily``, ``ramp_monthly``, ``realised_daily``,
    ``charge_end_daily``, ``monthly``, ``pd_scores``, ``pd_days``, ``day_ahead``, ``exclusions`` plus the raw data
    the charts need (``real5``, ``real30``, ``pd_by_seqno``, ``pd_published``, ``dispatch``, ``mw5``, and
    ``tb_timing``: per day, the :func:`pdreal.evidence.tb_timing_at` masks). ``outages``
    (columns asset, first_op_day, last_op_day, note): those operating days are left out of that asset's ramp,
    realised and charge-end figures and listed as exclusions.
    """
    from pdreal.common import interval_mw, slice5
    from pdreal.evidence import (
        MIDDAY, add_ramp_start, charge_end_view, day_ahead_table, monthly_table, pd_event_days, pd_event_scores,
        pd_vs_actual, ramp_effect, realised_day, realised_half_hours, summarise_ramp, summarise_tb, tb_day, tb_seen_at,
        tb_timing_at, tb_timing_stats,
    )
    from pdreal.fetch import fetch_scada, snapshot_run

    op = op or OpDay()
    days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
    duids = [a.duid for a in assets]
    # +2 days: operating days run to 9:30am the next day, and the ramp tail needs the next interval.
    real5 = fetch_realised(client, region, start, end + dt.timedelta(days=2), cache_dir, refresh)
    # Runs from two trading days earlier still forecast the first days of the period.
    pd_all = fetch_pd_trading_days(client, region, start - dt.timedelta(days=2), end, cache_dir, refresh)
    by_seqno = {k: g for k, g in pd_all.groupby("seqno")}
    published = pd_all.groupby("seqno")["published"].first().sort_values()
    real30 = realised_half_hours(real5)
    dispatch = add_ramp_start(fetch_dispatch_targets(client, duids, start, end + dt.timedelta(days=1), cache_dir, refresh))
    scada = fetch_scada(client, duids, start, end + dt.timedelta(days=1), cache_dir, refresh)

    excluded: list[dict] = []
    tb_rows: list[dict] = []
    tb_timing: dict[dt.date, dict] = {}
    for d in days:
        try:
            rows = tb_day(d, real5)
        except Excluded as exc:
            excluded.append({"what": "tb", "asset": "", "day": d, "reason": str(exc)})
            continue
        try:  # TB as it looked at midday: actual prices to 12:00, then the PD run published by 12:00
            run = by_seqno.get(snapshot_run(d, MIDDAY).seqno)
            seen = tb_seen_at(d, real5, run, MIDDAY)
            timing = tb_timing[d] = tb_timing_at(d, real5, run, MIDDAY)
        except Excluded as exc:
            seen, timing = {}, {}
            excluded.append({"what": "tb_midday", "asset": "", "day": d, "reason": str(exc)})
        for r in rows:
            r["tb_midday"] = seen.get(r["tb_hours"], float("nan"))
            if r["tb_hours"] in timing:
                r.update(tb_timing_stats(timing[r["tb_hours"]]))
        tb_rows.extend(rows)

    ramp_rows: list[dict] = []
    realised_rows: list[dict] = []
    charge_end_rows: list[dict] = []
    mw5_by_asset: dict[str, pd.Series] = {}
    for asset in assets:
        out_days = outage_days(outages, asset.name)
        unit = dispatch[dispatch["duid"] == asset.duid]
        mw5 = mw5_by_asset[asset.name] = interval_mw(scada[asset.duid])
        for d in days:
            if d in out_days:
                for what in ("ramp", "realised", "charge_end"):
                    excluded.append({"what": what, "asset": asset.name, "day": d, "reason": out_days[d]})
                continue
            lo, hi = op.bounds(d)
            try:
                realised_rows.append({"asset": asset.name, "duid": asset.duid, "day": d,
                                      **realised_day(slice5(mw5, lo, hi, "scada").to_numpy(),
                                                     slice5(real5, lo, hi, "realised_op").to_numpy())})
            except Excluded as exc:
                excluded.append({"what": "realised", "asset": asset.name, "day": d, "reason": str(exc)})
            try:
                charge_end_rows.append(charge_end_view(d, asset, mw5, real5, real30, by_seqno, published, op.start_hour))
            except Excluded as exc:
                excluded.append({"what": "charge_end", "asset": asset.name, "day": d, "reason": str(exc)})
            day_targets = unit[(unit["interval_end"] > lo) & (unit["interval_end"] <= hi)]
            if len(day_targets) != 288:
                excluded.append({"what": "ramp", "asset": asset.name, "day": d,
                                 "reason": f"dispatch_incomplete:{len(day_targets)}_of_288"})
                continue
            try:
                ramp_rows.append({"asset": asset.name, "duid": asset.duid, "day": d, **ramp_effect(day_targets, real5)})
            except Excluded as exc:
                excluded.append({"what": "ramp", "asset": asset.name, "day": d, "reason": str(exc)})

    tb_daily = pd.DataFrame(tb_rows)
    ramp_daily = pd.DataFrame(ramp_rows)
    realised_daily = pd.DataFrame(realised_rows)
    charge_end_daily = pd.DataFrame(charge_end_rows)
    errors = pd_vs_actual(pd_all, real30, pd.Timestamp(start), pd.Timestamp(end) + pd.Timedelta(days=1))
    # Month of the half-hour each forecast is for (a half-hour ending at midnight belongs to the day before).
    month = (errors["target_end"] - pd.Timedelta(minutes=1)).dt.to_period("M").astype(str)
    pd_scores = pd.concat([pd_event_scores(errors, high=high).assign(month="all")]
                          + [pd_event_scores(g, high=high).assign(month=m) for m, g in errors.groupby(month)],
                          ignore_index=True)
    pd_days = pd.concat([pd_event_days(errors, high=high).assign(month="all")]
                        + [pd_event_days(g, high=high).assign(month=m) for m, g in errors.groupby(month)],
                        ignore_index=True)
    day_ahead = day_ahead_table(days, real5, by_seqno)
    monthly = (monthly_table(tb_daily, realised_daily, ramp_daily, assets, day_ahead, pd_scores, charge_end_daily)
               if len(tb_daily) and len(realised_daily) else pd.DataFrame())
    return {
        "tb_daily": tb_daily,
        "tb_monthly": summarise_tb(tb_daily) if len(tb_daily) else pd.DataFrame(),
        "ramp_daily": ramp_daily,
        "ramp_monthly": summarise_ramp(ramp_daily) if len(ramp_daily) else pd.DataFrame(),
        "realised_daily": realised_daily,
        "charge_end_daily": charge_end_daily,
        "monthly": monthly,
        "pd_scores": pd_scores,
        "pd_days": pd_days,
        "day_ahead": day_ahead,
        "exclusions": pd.DataFrame(excluded, columns=["what", "asset", "day", "reason"]),
        "real5": real5,
        "real30": real30,
        "pd_by_seqno": by_seqno,
        "pd_published": published,
        "dispatch": dispatch,
        "mw5": mw5_by_asset,
        "tb_timing": tb_timing,
    }
