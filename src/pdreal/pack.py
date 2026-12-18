"""Build the evidence pack: CSVs, charts and a headline table from :func:`pdreal.pipeline.run_evidence` output."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from pdreal.evidence import RTE, challenging_days, false_alarm_days, pd_gave_up, pd_path, tb_picks, timing_summary


def pick_example_day(tb_daily: pd.DataFrame, label: str = "TB2") -> dt.date:
    """A typical day for the TB example chart: in the last full month of the period (else the whole period),
    the day with the median number of discharge blocks whose TB is closest to that month's median."""
    d = tb_daily[tb_daily["tb_label"] == label].copy()
    d["month"] = pd.to_datetime(d["day"]).dt.to_period("M")
    full = [m for m, g in d.groupby("month") if len(g) == m.days_in_month]
    if full:
        d = d[d["month"] == max(full)]
    med_blocks = d["discharge_blocks"].median()
    cand = d[(d["discharge_blocks"] - med_blocks).abs() == (d["discharge_blocks"] - med_blocks).abs().min()]
    return cand.loc[(cand["tb"] - d["tb"].median()).abs().idxmin(), "day"]


def _pd_series(by_seqno: dict, day: dt.date, days_before: int, at: dt.time) -> pd.Series:
    from pdreal.fetch import snapshot_run

    ref = snapshot_run(day - dt.timedelta(days=days_before), at)
    run = by_seqno.get(ref.seqno)
    cutoff = pd.Timestamp(dt.datetime.combine(day - dt.timedelta(days=days_before), at))
    if run is None or run.empty or run["published"].iloc[0] > cutoff:
        return pd.Series(dtype=float)
    lo, hi = pd.Timestamp(day), pd.Timestamp(day) + pd.Timedelta(days=1)
    s = run.set_index("target_end")["rrp"]
    return s[(s.index > max(lo, cutoff)) & (s.index <= hi)]


def realised_on(realised_daily: pd.DataFrame, assets: list, day: dt.date) -> dict[str, dict]:
    """Per asset for one operating day: realised spread on the energy cycled, MWh discharged and cycles."""
    out = {}
    for a in assets:
        r = realised_daily[(realised_daily["asset"] == a.name) & (realised_daily["day"] == day)]
        if r.empty:
            out[a.name] = {"captured": np.nan, "dis_mwh": np.nan, "cycles": np.nan}
        else:
            r = r.iloc[0]
            out[a.name] = {"captured": float(r["captured"]), "dis_mwh": float(r["dis_mwh"]),
                           "cycles": float(r["dis_mwh"] / a.mwh)}
    return out


def _ramp_zoom(C, res: dict, assets: list, d: dt.date, out_dir: Path, headline: dict) -> Path:
    """Draw the 2-hour ramp close-up for day ``d`` and record its window and per-unit values in ``headline``."""
    s, e = C.ramp_window(d, res["real5"], res["dispatch"], [a.duid for a in assets])
    png, values = C.plot_ramp_zoom(d, s, e, res["real5"], res["dispatch"], assets, out_dir / f"day_{d:%Y%m%d}_ramp.png")
    for a, v in values.items():
        headline[f"ramp_window_{d:%Y%m%d}_{a}"] = v
    headline[f"ramp_window_{d:%Y%m%d}"] = f"{s:%H:%M}-{e:%H:%M}"
    return png


CSV_TABLES = ("monthly", "tb_daily", "tb_monthly", "realised_daily", "charge_end_daily", "ramp_daily", "ramp_monthly",
              "pd_scores", "pd_days", "day_ahead", "exclusions")


def build_pack(res: dict, assets: list, start: dt.date, end: dt.date, out_dir: Path, card_days: list[dt.date],
               top_days: int = 3, ramp_zoom_below: float | None = None, example_day: dt.date | None = None,
               charts: bool = True, high: float = 300.0) -> dict:
    from pdreal import evidence_charts as C

    out_dir.mkdir(parents=True, exist_ok=True)
    period = C.period_label(start, end)
    tb, da, ramp = res["tb_daily"], res["day_ahead"], res["ramp_daily"]

    # Automatic day cards: where PD at 11am showed at least a high price (`high`) and most overstated the rest of the day.
    auto = challenging_days(da, tag="1100", top=top_days, min_pd_peak=high)
    days = list(dict.fromkeys([*card_days, *auto["day"].tolist()]))
    chosen = da[da["day"].isin(days)].assign(
        why=lambda x: np.where(x["day"].isin(card_days), "requested", "PD overstatement at 11am"))
    for name in CSV_TABLES:
        res[name].to_csv(out_dir / f"{name}.csv", index=False)
    chosen.to_csv(out_dir / "challenging_days.csv", index=False)
    ce = res["charge_end_daily"]

    tb2 = tb[tb["tb_label"] == "TB2"]
    counts = {lvl: false_alarm_days(da, level=lvl) for lvl in (1000.0, 5000.0)}
    scores_all = res["pd_scores"][res["pd_scores"]["month"] == "all"]
    hi = scores_all.query("event == 'high'").set_index("lead")
    worst_tb = tb2.loc[tb2["ramp_loss"].idxmax()]
    headline = {
        "period": period,
        "days": len(tb2),
        "tb2_median_discharge_blocks": float(tb2["discharge_blocks"].median()),
        "tb2_days_discharge_before_charge": int((tb2["discharge_before_charge"] > 0).sum()),
        "tb2_mean": float(tb2["tb"].mean()),
        "tb2_ramped_mean": float(tb2["tb_ramped"].mean()),
        "tb2_worst_ramp_day": worst_tb["day"],
        "tb2_worst_ramp_day_tb": float(worst_tb["tb"]),
        "tb2_worst_ramp_day_ramped": float(worst_tb["tb_ramped"]),
        "pd_high_false_alarm_12_24h": float(hi.loc["12-24h", "false_alarm_rate"]),
        "pd_high_false_alarm_under_2h": float(hi.loc["under 2h", "false_alarm_rate"]),
        "pd_high_miss_under_2h": float(hi.loc["under 2h", "miss_rate"]),
        **{f"days_pd_dayahead_{int(k)}plus": v["days_pd_called"] for k, v in counts.items()},
        **{f"days_pd_dayahead_{int(k)}plus_happened": v["days_called_and_happened"] for k, v in counts.items()},
        **{f"ramp_value_total_{a}": float(ramp.loc[ramp["asset"] == a, "ramp_value"].sum()) for a in ramp["asset"].unique()},
    }
    if "tb_midday" in tb:
        for label, g in tb.dropna(subset=["tb_midday"]).groupby("tb_label"):
            k = label.lower()
            headline.update({f"{k}_midday_days": len(g), f"{k}_midday_mean": float(g["tb_midday"].mean()),
                             f"{k}_midday_actual_mean": float(g["tb"].mean()),
                             f"{k}_midday_median": float(g["tb_midday"].median()),
                             f"{k}_midday_actual_median": float(g["tb"].median()),
                             f"{k}_midday_days_above": int((g["tb_midday"] > g["tb"]).sum())})
    for label, g in tb.groupby("tb_label"):
        k = label.lower()
        headline.update({f"{k}_discharge_before_charge_mean": float(g["discharge_before_charge"].mean()),
                         f"{k}_days_half_before_charge": int((g["discharge_before_charge"] >= 0.5).sum())})
        if "discharge_before_noon" in g:
            headline.update({f"{k}_dis_before_noon_share": float(g["discharge_before_noon"].mean()),
                             f"{k}_days_half_before_noon": int((g["discharge_before_noon"] >= 0.5).sum()),
                             f"{k}_days_all_before_noon": int((g["discharge_before_noon"] == 1).sum())})
    if "mid_act_dis_n" in tb:
        for label, g in tb.groupby("tb_label"):
            headline.update({f"{label.lower()}_{k}": v for k, v in timing_summary(g).items()})
    if len(ce):
        headline["rte_assumed"] = RTE
        headline["share_charged_by_noon"] = float(ce["chg_mwh_by_noon"].sum() / ce["chg_mwh"].sum())
    paths: list[Path] = []
    if charts and len(ce):
        paths.append(C.plot_charge_end_view(ce, assets, out_dir / "6_pd_at_charge_end.png", period, RTE))
    if charts and len(res["monthly"]):
        paths.append(C.plot_tb_vs_realised(res["monthly"], assets, out_dir / "0_tb_vs_realised.png", period))
    if charts:
        ex_day = example_day or pick_example_day(tb)
        ex_row = tb2[tb2["day"] == ex_day].iloc[0].to_dict()
        paths.append(C.plot_tb_example(tb_picks(res["real5"], ex_day, 2), ex_day, 2, ex_row,
                                       {"days": len(tb2), "period": period,
                                        "median_blocks": headline["tb2_median_discharge_blocks"]},
                                       out_dir / "1_tb_example_day.png"))
        paths.append(C.plot_tb_ramped(res["tb_monthly"], out_dir / "2_tb_ramping.png", period,
                                      {"day": worst_tb["day"], "tb": worst_tb["tb"], "tb_ramped": worst_tb["tb_ramped"]}))
        paths.append(C.plot_pd_calls(scores_all, out_dir / "3_pd_price_calls.png", period))
        paths.append(C.plot_day_ahead_peaks(da, out_dir / "4_pd_day_ahead_peaks.png", period, days, counts[5000.0]))
        if "tb_midday" in tb and tb["tb_midday"].notna().any():
            paths.append(C.plot_tb_midday(tb, out_dir / "5_tb_at_midday.png", period))
        if res.get("tb_timing"):
            paths.append(C.plot_tb_timing(res["tb_timing"], tb, out_dir / "7_tb_timing_at_midday.png", period, days))
        headline["example_day"] = ex_day

    paths_by_day = []
    for d in days:
        row = da[da["day"] == d]
        t = tb[tb["day"] == d].set_index("tb_label")
        if row.empty or t.empty:
            continue
        row = row.iloc[0]
        cap = realised_on(res["realised_daily"], assets, d)
        path = pd_path(d, res["pd_by_seqno"], res["pd_published"], res["real30"])
        paths_by_day.append(path.assign(day=d))
        gave = pd_gave_up(path)
        kpi = {"tb_hours": 2, "tb2": t.loc["TB2", "tb"], "tb2_ramped": t.loc["TB2", "tb_ramped"],
               "tb4": t.loc["TB4", "tb"], "tb4_ramped": t.loc["TB4", "tb_ramped"],
               "tb2_midday": t["tb_midday"].get("TB2", np.nan) if "tb_midday" in t else np.nan,
               "tb4_midday": t["tb_midday"].get("TB4", np.nan) if "tb_midday" in t else np.nan,
               "pd_peak_da": row["pd_peak_da1600"], "real_peak": row["real_peak"],
               "pd_peak_1100": row["pd_peak_1100"], "pd_peak_1600": row["pd_peak_1600"], "captured": cap,
               "pd_gave_up": gave}
        for k in ("tb2_midday", "tb4_midday"):
            headline[f"{k}_{d:%Y%m%d}"] = float(kpi[k])
        if gave is not None:
            headline[f"pd_gave_up_{d:%Y%m%d}"] = gave
        day_ce = ce[ce["day"] == d] if len(ce) else ce
        for a, v in cap.items():
            headline[f"captured_{d:%Y%m%d}_{a}"] = v["captured"]
            headline[f"dis_mwh_{d:%Y%m%d}_{a}"] = v["dis_mwh"]
            r = ramp[(ramp["asset"] == a) & (ramp["day"] == d)]
            if len(r):
                headline[f"ramp_day_{d:%Y%m%d}_{a}"] = float(r["ramp_value"].iloc[0])
        if not charts:
            continue
        views = {"PD at 4pm the day before": _pd_series(res["pd_by_seqno"], d, 1, dt.time(16, 0)),
                 "PD at 11am on the day": _pd_series(res["pd_by_seqno"], d, 0, dt.time(11, 0))}
        paths.append(C.plot_day_card(d, res["real5"], views, path, day_ce, res["dispatch"], assets, kpi,
                                     out_dir / f"day_{d:%Y%m%d}.png"))
        day_ramp = ramp[ramp["day"] == d]
        if len(day_ramp) and (ramp_zoom_below is None or day_ramp["ramp_value"].min() < ramp_zoom_below):
            paths.append(_ramp_zoom(C, res, assets, d, out_dir, headline))

    # The period's worst day for the ramp on actual dispatch always gets a close-up, even if it isn't a card day.
    if len(ramp):
        worst = ramp.loc[ramp["ramp_value"].idxmin()]
        headline.update({"ramp_worst_day": worst["day"], "ramp_worst_day_asset": worst["asset"],
                         "ramp_worst_day_value": float(worst["ramp_value"])})
        if charts and worst["day"] not in days:
            paths.append(_ramp_zoom(C, res, assets, worst["day"], out_dir, headline))

    if paths_by_day:  # the data behind each day card's "as the day went on" panel
        pd.concat(paths_by_day, ignore_index=True)[["day", "published", "seqno", "pd_peak", "actual_peak"]].to_csv(
            out_dir / "card_pd_paths.csv", index=False)
    pd.Series(headline, name="value").rename_axis("metric").reset_index().to_csv(out_dir / "headline.csv", index=False)
    return {"headline": headline, "charts": paths, "card_days": days}
