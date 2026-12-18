"""Evidence that TB2/TB4 can't be captured and that pre-dispatch (PD) is an unreliable signal.

Everything here works at interval level, the way a battery is actually dispatched:

1. **TB as a schedule** (:func:`tb_day`). TB2/TB4 take the day's top and bottom 5-minute prices wherever they
   fall. Read as a schedule, that means discharging at full power in each top interval and charging in each
   bottom one. This measures how fragmented that schedule is and what it is worth once delivered under NEM
   dispatch, where a unit starts each 5-minute interval at its initial MW and ramps *linearly* to its dispatch
   target by the end. So an isolated interval delivers only half its energy at its own price; the other half
   lands in the next interval, at whatever that price is.
2. **The ramping effect on actual dispatch** (:func:`ramp_effect`). For a real unit: energy delivered while
   ramping from one dispatch target to the next, valued at the interval's price, relative to an instant step to the
   target. Negative = the ramp cleared energy at unfavourable prices.
3. **PD as a signal** (:func:`pd_event_scores`, :func:`day_ahead_table`). How often PD's high-price and
   negative-price calls came true, by hours ahead, and the day-before PD view of each day against what happened.
   Also TB as it looked at midday (:func:`tb_seen_at`): actual prices to 12:00, PD for the rest of the day, and
   where that view put TB's discharge after midday against where the actual TB's discharge landed
   (:func:`tb_timing_at`).
4. **TB vs realised, by month** (:func:`monthly_table`). An exact split of TB minus realised value per MWh of
   storage into a lower spread on the energy cycled, capacity not cycled, and losses (see :func:`bridge`).
5. **PD when charging was done** (:func:`charge_end_view`, :func:`pd_path`). For each battery and day: what PD
   showed for the rest of the evening once that battery had done 90% of its daytime charging, against the evening
   that came, and the margin over the cost of the charge both ways. Uses the battery's own charging times and prices,
   and the best evening hours in hindsight, so it measures PD, not trading.

Prices are gross $/MWh. Calendar day = 5-minute intervals ending 00:05 .. 24:00 (the TB convention).
"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from pdreal.common import FIVE, Excluded, slice5

HH = pd.Timedelta(minutes=30)
INTERVALS_PER_HOUR = 12

# Hours-ahead bands for scoring PD (lead = target half-hour end - run publish time).
LEAD_BANDS_H = [0, 2, 6, 12, 24, 48]
LEAD_LABELS = ["under 2h", "2-6h", "6-12h", "12-24h", "24-48h"]

# PD runs to compare each day against: (days before, time of day, label). Day-before 4pm is the last run a
# trader sees before the trading day; 11am is early in the usual charging window (about a quarter of the daytime
# charge is done by then, most of it by 3pm); 4pm is just before the evening peak.
DEFAULT_PD_VIEWS = ((1, dt.time(16, 0), "da1600"), (0, dt.time(11, 0), "1100"), (0, dt.time(16, 0), "1600"))
# "TB seen at midday" (:func:`tb_seen_at`): actual prices to this time, the PD run published by then after it.
MIDDAY = dt.time(12, 0)

# PD when charging was done (:func:`charge_end_view`). Daytime charging runs from the operating-day start to this
# hour. A day counts if the unit charged at more than CHARGE_MIN_SHARE of its MW at some point and charged at least
# CHARGE_MIN_SHARE of a cycle in the window. "Charging done" = the interval by which CHARGE_DONE_SHARE of the
# window's charging had happened: a small top-up later in the afternoon doesn't move it.
CHARGE_WINDOW_END_H = 18.0
CHARGE_MIN_SHARE = 0.05
CHARGE_DONE_SHARE = 0.9
RTE = 0.85  # assumed round-trip efficiency: the evening price a charge needs to break even = charge price / RTE
# "At least half the margin didn't arrive" is only counted where PD showed a margin of at least this ($/MWh).
HALF_LOST_MIN_MARGIN = 30.0
GAVE_UP_LEVEL = 1000.0  # $/MWh: day cards report when PD's rest-of-day peak last dropped below this


# ---------------------------------------------------------------------------------- TB as a schedule

def tb_targets(p: np.ndarray, n: int) -> np.ndarray:
    """+1 in TB's n highest intervals (discharge), -1 in its n lowest (charge), 0 elsewhere."""
    if 2 * n > len(p):
        raise ValueError(f"TB needs {2 * n} intervals, the day has {len(p)}")
    order = np.argsort(p, kind="stable")
    t = np.zeros(len(p))
    t[order[-n:]] = 1.0
    t[order[:n]] = -1.0
    return t


def ramped_value(p: np.ndarray, t: np.ndarray, p_next: float = np.nan) -> float:
    """Value of following targets ``t`` (per MW of power, in MW-intervals x $/MWh) with a linear ramp.

    Interval k delivers the average of its starting MW (the previous target) and its target. The day starts at
    0 MW; ramping back to 0 after the last interval lands in the next day's first interval, priced at
    ``p_next`` (or the last price if that isn't known).
    """
    prev = np.concatenate([[0.0], t[:-1]])
    value = float(p @ ((prev + t) / 2))
    if t[-1]:
        value += t[-1] / 2 * (p_next if np.isfinite(p_next) else p[-1])
    return value


def _blocks(mask: np.ndarray) -> int:
    return int(np.sum(np.diff(np.concatenate([[0], mask.astype(int)])) == 1))


def tb_schedule_stats(p: np.ndarray, n: int, p_next: float = np.nan) -> dict:
    """TB for one day, read as a schedule: value, value with linear ramping, and fragmentation."""
    t = tb_targets(p, n)
    top, bot = t > 0, t < 0
    tb = float(p[top].mean() - p[bot].mean())
    ramped = ramped_value(p, t, p_next) / n
    nz = t[t != 0]
    cum = np.cumsum(t)
    return {
        "tb": tb,
        "tb_ramped": ramped,
        "ramp_loss": tb - ramped,
        "top_mean": float(p[top].mean()),
        "bottom_mean": float(p[bot].mean()),
        "discharge_blocks": _blocks(top),
        "charge_blocks": _blocks(bot),
        # charge <-> discharge changes of direction, in time order, ignoring idle intervals
        "direction_changes": int(np.sum(nz[1:] != nz[:-1])),
        # adjacent intervals going straight from full discharge to full charge or back (a 2 x power swing)
        "full_swings": int(np.sum(t[1:] * t[:-1] < 0)),
        # share of the day's discharge that happens before the energy for it has been charged that day: what the
        # battery would need to hold at midnight to follow TB
        "discharge_before_charge": float(max(0.0, cum.max()) / n),
    }


def day_prices(real5: pd.Series, day: dt.date) -> tuple[np.ndarray, float]:
    """The calendar day's 288 five-minute prices and the next day's first price (NaN if unknown)."""
    lo = pd.Timestamp(day)
    hi = lo + pd.Timedelta(days=1)
    p = slice5(real5, lo, hi, "realised").to_numpy(dtype=float)
    return p, float(real5.get(hi + FIVE, np.nan))


def tb_day(day: dt.date, real5: pd.Series, hours: tuple[float, ...] = (2, 4)) -> list[dict]:
    """One row per TB duration for a calendar day. ``discharge_before_noon`` = share of TB's discharge intervals that
    end by 12pm: energy a battery could only sell if it already held charge in the morning."""
    p, p_next = day_prices(real5, day)
    k = int((MIDDAY.hour + MIDDAY.minute / 60) * INTERVALS_PER_HOUR)  # intervals ended by 12pm
    rows = []
    for h in hours:
        n = int(round(h * INTERVALS_PER_HOUR))
        rows.append({"day": day, "tb_hours": h, "tb_label": f"TB{h:g}", **tb_schedule_stats(p, n, p_next),
                     "discharge_before_noon": float((tb_targets(p, n)[:k] > 0).sum() / n)})
    return rows


def _seen_at(day: dt.date, real5: pd.Series, run: pd.DataFrame | None, at: dt.time) -> tuple[np.ndarray, np.ndarray, int]:
    """The day's actual 5-minute prices, the same day as seen at ``at`` (actual prices to ``at``, then the PD run's
    half-hour prices, each repeated for its six 5-minute intervals), and the number of intervals ended by ``at``."""
    p, _ = day_prices(real5, day)
    lo = pd.Timestamp(day)
    cut = pd.Timestamp(dt.datetime.combine(day, at))
    if (cut - lo) % HH:
        raise ValueError(f"{at} must be on a half-hour boundary")
    if run is None or run.empty or run["published"].iloc[0] > cut:
        raise Excluded(f"pd_run_missing_at_{at:%H%M}")
    ends = pd.date_range(cut + HH, lo + pd.Timedelta(days=1), freq="30min")
    pdv = run.set_index("target_end")["rrp"].reindex(ends)
    if pdv.isna().any():
        raise Excluded(f"pd_incomplete:{int(pdv.isna().sum())}_of_{len(ends)}")
    k = int((cut - lo) / FIVE)  # 5-minute intervals that have ended by `at`
    return p, np.concatenate([p[:k], np.repeat(pdv.to_numpy(dtype=float), 6)]), k


def tb_seen_at(day: dt.date, real5: pd.Series, run: pd.DataFrame | None, at: dt.time = MIDDAY,
               hours: tuple[float, ...] = (2, 4)) -> dict[float, float]:
    """TB as it looked at time ``at`` on the day: actual 5-minute prices up to ``at``, then the PD run published
    by ``at`` for the rest of the calendar day (each half-hour price repeated for its six 5-minute intervals).

    Compared with the actual TB, this shows what the rest of the day was expected to offer when the afternoon and
    evening had to be planned. ``at`` must be on a half-hour boundary. Returns ``{hours: TB}``.
    """
    _, v, _ = _seen_at(day, real5, run, at)
    v = np.sort(v)
    out = {}
    for h in hours:
        n = int(round(h * INTERVALS_PER_HOUR))
        out[h] = float(v[-n:].mean() - v[:n].mean())
    return out


def tb_timing_at(day: dt.date, real5: pd.Series, run: pd.DataFrame | None, at: dt.time = MIDDAY,
                 hours: tuple[float, ...] = (2, 4)) -> dict[float, dict[str, np.ndarray]]:
    """Where TB's picks were expected to land for the rest of the day, as seen at ``at``, and where they landed.

    As seen at ``at`` (the view behind :func:`tb_seen_at`), TB discharges in the intervals priced at or above its
    n-th highest price and charges at or below its n-th lowest. After ``at`` those intervals are PD half-hours. Ties
    are all kept, so a plateau of PD prices at the cap counts as one window rather than an arbitrary part of it.
    Returns, per TB duration, boolean masks over the day's 288 intervals: ``pd_dis`` / ``pd_chg`` (the windows the
    PD run gave TB's discharge and charge) and ``act_dis`` / ``act_chg`` (the actual TB's picks). All are False
    before ``at``, where both views use the same actual prices.
    """
    p, v, k = _seen_at(day, real5, run, at)
    later = np.arange(len(p)) >= k
    srt = np.sort(v)
    out = {}
    for h in hours:
        n = int(round(h * INTERVALS_PER_HOUR))
        t = tb_targets(p, n)
        out[h] = {"pd_dis": later & (v >= srt[-n]), "pd_chg": later & (v <= srt[n - 1]),
                  "act_dis": later & (t > 0), "act_chg": later & (t < 0)}
    return out


def _hm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def mask_blocks(mask: np.ndarray) -> str:
    """The runs of a 288-interval mask as interval start-end clock times, e.g. '15:00-16:00,17:30-19:30'."""
    idx = np.flatnonzero(mask)
    if not len(idx):
        return ""
    parts, start = [], idx[0]
    for a, b in zip(idx, [*idx[1:], None]):
        if b is None or b != a + 1:
            parts.append(f"{_hm(int(start) * 5)}-{_hm((int(a) + 1) * 5)}")
            start = b
    return ",".join(parts)


def tb_timing_stats(m: dict[str, np.ndarray]) -> dict:
    """Day summary of :func:`tb_timing_at` masks for one TB duration. Counts are 5-minute intervals after ``at``:
    the actual TB's discharge that came before PD's window, inside it, and after it (a discharge between two
    blocks of a split window is in none of the three), and the same for charging inside PD's charge window."""
    w, a = m["pd_dis"], m["act_dis"]
    idx = np.arange(len(w))
    mid_h = (idx * 5 + 2.5) / 60  # each interval's mid-point, hours after midnight
    before = after = 0
    if w.any():
        first, last = idx[w].min(), idx[w].max()
        before, after = int((a & (idx < first)).sum()), int((a & (idx > last)).sum())
    act_span = f"{_hm(int(idx[a].min()) * 5)}-{_hm((int(idx[a].max()) + 1) * 5)}" if a.any() else ""
    return {
        "mid_pd_window": mask_blocks(w),
        "mid_act_span": act_span,
        "mid_pd_dis_n": int(w.sum()),
        "mid_act_dis_n": int(a.sum()),
        "mid_dis_before": before,
        "mid_dis_in": int((a & w).sum()),
        "mid_dis_after": after,
        "mid_pd_dis_centre_h": float(mid_h[w].mean()) if w.any() else np.nan,
        "mid_act_dis_centre_h": float(mid_h[a].mean()) if a.any() else np.nan,
        "mid_pd_chg_n": int(m["pd_chg"].sum()),
        "mid_act_chg_n": int(m["act_chg"].sum()),
        "mid_chg_in": int((m["act_chg"] & m["pd_chg"]).sum()),
    }


def timing_summary(rows: pd.DataFrame) -> dict:
    """Period summary of :func:`tb_timing_stats` rows (one TB duration). Shares pool the 5-minute intervals of the
    days where PD gave a window after midday and the actual TB discharged after midday."""
    if "mid_act_dis_n" not in rows or rows["mid_act_dis_n"].isna().all():
        return {}
    r = rows.dropna(subset=["mid_act_dis_n"])
    both = r[(r["mid_pd_dis_n"] > 0) & (r["mid_act_dis_n"] > 0)]
    n = both["mid_act_dis_n"].sum()
    share = both["mid_dis_in"] / both["mid_act_dis_n"]
    chg = r[(r["mid_pd_chg_n"] > 0) & (r["mid_act_chg_n"] > 0)]
    # Whole day: TB's discharge before 12pm plus its discharge after 12pm that came before PD's window opened.
    whole = {}
    if {"tb_hours", "discharge_before_noon"} <= set(r.columns) and len(r):
        n_day = r["tb_hours"] * INTERVALS_PER_HOUR
        whole["day_dis_before_window_share"] = float(
            (r["discharge_before_noon"] * n_day + r["mid_dis_before"]).sum() / n_day.sum())
    return {
        "mid_days_compared": len(both),
        # days left out of the comparison: PD put none of TB's discharge after midday (the day's best prices, as
        # seen at noon, were already in the morning), or the actual TB did none of its discharge after midday
        "mid_days_no_window": int((r["mid_pd_dis_n"] == 0).sum()),
        "mid_days_no_actual_after": int((r["mid_act_dis_n"] == 0).sum()),
        "mid_dis_before_share": float(both["mid_dis_before"].sum() / n) if n else np.nan,
        "mid_dis_in_share": float(both["mid_dis_in"].sum() / n) if n else np.nan,
        "mid_dis_after_share": float(both["mid_dis_after"].sum() / n) if n else np.nan,
        "mid_dis_in_share_median": float(share.median()) if len(both) else np.nan,
        "mid_days_none_in": int((both["mid_dis_in"] == 0).sum()),
        "mid_days_mostly_in": int((share >= 0.5).sum()),
        "mid_days_centre_earlier": int((both["mid_act_dis_centre_h"] < both["mid_pd_dis_centre_h"]).sum()),
        "mid_days_window_none_came": int(((r["mid_pd_dis_n"] > 0) & (r["mid_act_dis_n"] == 0)).sum()),
        "mid_pd_window_h_median": float(r.loc[r["mid_pd_dis_n"] > 0, "mid_pd_dis_n"].median() / INTERVALS_PER_HOUR),
        "mid_chg_in_share": float(chg["mid_chg_in"].sum() / chg["mid_act_chg_n"].sum()) if len(chg) else np.nan,
        **whole,
    }


def tb_picks(real5: pd.Series, day: dt.date, hours: float) -> pd.DataFrame:
    """The day's 5-minute prices with TB's pick for each interval (+1 discharge, -1 charge, 0 idle)."""
    p, _ = day_prices(real5, day)
    lo = pd.Timestamp(day)
    idx = pd.date_range(lo + FIVE, lo + pd.Timedelta(days=1), freq="5min")
    return pd.DataFrame({"price": p, "pick": tb_targets(p, int(round(hours * INTERVALS_PER_HOUR)))}, index=idx)


def summarise_tb(tb_rows: pd.DataFrame) -> pd.DataFrame:
    """Per month and TB duration: averages and how often the schedule is unworkable."""
    d = tb_rows.assign(month=pd.to_datetime(tb_rows["day"]).dt.to_period("M").astype(str))
    g = d.groupby(["tb_label", "month"])
    out = pd.DataFrame({
        "days": g.size(),
        "tb_mean": g["tb"].mean(),
        "tb_ramped_mean": g["tb_ramped"].mean(),
        "ramp_loss_mean": g["ramp_loss"].mean(),
        "ramp_loss_max": g["ramp_loss"].max(),
        "discharge_blocks_median": g["discharge_blocks"].median(),
        "direction_changes_median": g["direction_changes"].median(),
        "days_with_full_swing": g["full_swings"].apply(lambda s: int((s > 0).sum())),
        "days_discharge_before_charge": g["discharge_before_charge"].apply(lambda s: int((s > 0).sum())),
        "discharge_before_charge_mean": g["discharge_before_charge"].mean(),
        "days_half_before_charge": g["discharge_before_charge"].apply(lambda s: int((s >= 0.5).sum())),
    })
    if "discharge_before_noon" in d:
        out["dis_before_noon_share"] = g["discharge_before_noon"].mean()  # every day has the same n: pooled share
        out["days_half_before_noon"] = g["discharge_before_noon"].apply(lambda s: int((s >= 0.5).sum()))
        out["days_all_before_noon"] = g["discharge_before_noon"].apply(lambda s: int((s == 1).sum()))
    if "tb_midday" in d:
        out["tb_midday_mean"] = g["tb_midday"].mean()
        out["days_midday"] = g["tb_midday"].count()
        out["days_midday_above"] = g.apply(lambda x: int((x["tb_midday"] > x["tb"]).sum()), include_groups=False)
    if "mid_act_dis_n" in d:
        timing = {k: s for k, x in g if (s := timing_summary(x))}
        if timing:
            t = pd.DataFrame(timing).T
            t.index = pd.MultiIndex.from_tuples(t.index, names=["tb_label", "month"])
            out = out.join(t)
    return out.reset_index()


# ---------------------------------------------------------------------------------- ramping on actual dispatch

def add_ramp_start(dispatch: pd.DataFrame) -> pd.DataFrame:
    """Add ``start_mw``: the MW each interval ramps from under the dispatch rule, i.e. the unit's previous target.

    Where the previous interval is missing (first row, or a gap), the measured INITIALMW is used instead.
    """
    d = dispatch.sort_values(["duid", "interval_end"]).copy()
    g = d.groupby("duid")
    ok = (d["interval_end"] - g["interval_end"].shift(1)) == FIVE
    d["start_mw"] = g["target_mw"].shift(1).where(ok, d["initial_mw"])
    return d.reset_index(drop=True)


def ramp_effect(targets: pd.DataFrame, real5: pd.Series) -> dict:
    """Value of the linear ramp for one unit over a set of intervals.

    ``targets``: rows with ``interval_end, initial_mw, target_mw`` and ideally ``start_mw`` (the previous target; see
    :func:`add_ramp_start`, otherwise INITIALMW is used). Under the dispatch rule a unit ramps in a straight line
    from one target to the next, so each interval delivers the mean of its start and target MW over 5 minutes. The
    comparison is the target held for the whole interval. Returns:

    * ``ramp_value``: $ difference from ramping between targets (negative = cost);
    * ``start_offset_value``: $ value of the unit starting the interval at its measured INITIALMW rather than its
      previous target (telemetry, regulation FCAS or non-conformance; not ramping, reported separately);
    * discharge MWh on the ramp path, the MWh discharged in negative-price intervals, and mean availability.
    """
    if targets.empty:
        raise Excluded("no_dispatch_targets")
    price = real5.reindex(pd.DatetimeIndex(targets["interval_end"])).to_numpy(dtype=float)
    if np.isnan(price).any():
        raise Excluded(f"price_missing_for_dispatch:{int(np.isnan(price).sum())}")
    init = targets["initial_mw"].to_numpy(dtype=float)
    start = targets["start_mw"].to_numpy(dtype=float) if "start_mw" in targets else init
    tgt = targets["target_mw"].to_numpy(dtype=float)
    e = (start + tgt) / 2 / INTERVALS_PER_HOUR
    value = float(price @ ((start - tgt) / 2 / INTERVALS_PER_HOUR))
    dis = np.clip(e, 0, None)
    out = {
        "ramp_value": value,
        "start_offset_value": float(price @ ((init - start) / 2 / INTERVALS_PER_HOUR)),
        "dispatch_dis_mwh": float(dis.sum()),
        "ramp_value_per_dis_mwh": value / dis.sum() if dis.sum() > 0 else np.nan,
        "dis_mwh_at_negative_price": float(dis[price < 0].sum()),
        "intervals": len(targets),
    }
    if "availability" in targets:
        out["availability_mw"] = float(targets["availability"].mean())
    return out


def realised_day(mw5: np.ndarray, p5: np.ndarray) -> dict:
    """Realised energy, $ and spread for one operating day from interval MW (SCADA) and 5-minute prices."""
    from pdreal.common import captured

    c = captured(mw5, p5)
    return {"dis_mwh": c["dis_mwh"], "chg_mwh": c["chg_mwh"], "dis_value": c["dis_value"], "chg_value": c["chg_value"],
            "captured": c["actual_captured"]}


def summarise_ramp(rows: pd.DataFrame) -> pd.DataFrame:
    d = rows.assign(month=pd.to_datetime(rows["day"]).dt.to_period("M").astype(str))
    g = d.groupby(["asset", "month"])
    out = pd.DataFrame({
        "days": g.size(),
        "ramp_value": g["ramp_value"].sum(),
        "start_offset_value": g["start_offset_value"].sum(),
        "dispatch_dis_mwh": g["dispatch_dis_mwh"].sum(),
        "dis_mwh_at_negative_price": g["dis_mwh_at_negative_price"].sum(),
        "days_ramp_gain": g["ramp_value"].apply(lambda s: int((s > 0).sum())),
        "worst_day_ramp_value": g["ramp_value"].min(),
        "worst_day": g.apply(lambda x: x.loc[x["ramp_value"].idxmin(), "day"], include_groups=False),
    })
    out["ramp_value_per_dis_mwh"] = out["ramp_value"] / out["dispatch_dis_mwh"]
    return out.reset_index()


# ---------------------------------------------------------------------------------- TB vs realised, by month

def bridge(tb: float, dis_mwh: float, chg_mwh: float, dis_value: float, chg_value: float, storage_mwh_days: float) -> dict:
    """Exact split of TB minus realised value per MWh of storage per day.

    TB is worth one full cycle a day at TB's prices, so it is compared with the realised arbitrage value per MWh of
    storage per day, ``(discharge $ - charge $) / (storage MWh x days)``. Writing ``S`` for the realised spread on
    the energy cycled (discharge-weighted minus charge-weighted price), ``u`` for cycles per day (discharge MWh /
    storage MWh-days) and ``pc`` for the charge-weighted price:

        TB - realised = (TB - S) x u            lower spread on the energy that was cycled
                      + TB x (1 - u)            capacity not cycled (negative if more than one cycle a day)
                      + pc x (charge - discharge MWh) / storage MWh-days
                                                round-trip losses and any change in stored energy
    """
    u = dis_mwh / storage_mwh_days
    p_dis = dis_value / dis_mwh if dis_mwh > 0 else 0.0
    p_chg = chg_value / chg_mwh if chg_mwh > 0 else 0.0
    spread = p_dis - p_chg
    realised = (dis_value - chg_value) / storage_mwh_days
    return {
        "tb": tb,
        "realised_spread": spread if dis_mwh > 0 and chg_mwh > 0 else np.nan,
        "discharge_price": p_dis if dis_mwh > 0 else np.nan,
        "charge_price": p_chg if chg_mwh > 0 else np.nan,
        "cycles_per_day": u,
        "realised_per_storage": realised,
        "gap": tb - realised,
        "gap_lower_spread": (tb - spread) * u if dis_mwh > 0 else 0.0,
        "gap_capacity_not_cycled": tb * (1 - u),
        "gap_losses": p_chg * (chg_mwh - dis_mwh) / storage_mwh_days,
    }


def monthly_table(tb_daily: pd.DataFrame, realised_daily: pd.DataFrame, ramp_daily: pd.DataFrame, assets: list,
                  day_ahead: pd.DataFrame | None = None, pd_scores: pd.DataFrame | None = None,
                  charge_end: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per asset and month (plus ``month = "all"`` for the whole run): the TB-to-realised bridge and context.

    Each asset is compared with its own TB (``asset.tb_hours``) over the days it has realised data for (outage days
    and days with incomplete SCADA are left out of both). Realised figures use operating days, TB calendar days.
    ``charge_end``: rows of :func:`charge_end_view`, summarised per month as ``chgend_*`` columns.
    """
    tb = tb_daily.assign(day=pd.to_datetime(tb_daily["day"]))
    rd = realised_daily.assign(day=pd.to_datetime(realised_daily["day"]))
    rp = ramp_daily.assign(day=pd.to_datetime(ramp_daily["day"])) if len(ramp_daily) else ramp_daily
    ce = (charge_end.assign(day=pd.to_datetime(charge_end["day"]))
          if charge_end is not None and len(charge_end) else None)
    rows = []
    for a in assets:
        r_a = rd[rd["asset"] == a.name]
        t_a = tb[tb["tb_label"] == a.tb_label].set_index("day")
        months = [(m, g) for m, g in r_a.groupby(r_a["day"].dt.to_period("M"))] + [("all", r_a)]
        for month, g in months:
            days = g["day"][g["day"].isin(t_a.index)]
            if days.empty:
                continue
            g = g[g["day"].isin(days)]
            t = t_a.loc[days]
            n = len(days)
            row = {"asset": a.name, "duid": a.duid, "tb_label": a.tb_label, "month": str(month), "days": n,
                   **bridge(float(t["tb"].mean()), g["dis_mwh"].sum(), g["chg_mwh"].sum(), g["dis_value"].sum(),
                            g["chg_value"].sum(), a.mwh * n)}
            top = t["tb"].nlargest(min(3, n))
            row.update({
                "dis_mwh": float(g["dis_mwh"].sum()),
                "chg_mwh": float(g["chg_mwh"].sum()),
                "tb_ramped": float(t["tb_ramped"].mean()),
                "tb_ramp_loss": float(t["ramp_loss"].mean()),
                "tb_top3_days": ", ".join(f"{d:%Y-%m-%d}" for d in top.index),
                "tb_top3_share": float(top.sum() / t["tb"].sum()) if t["tb"].sum() else np.nan,
                "tb_excl_top3": float(t["tb"].drop(top.index).mean()) if n > 3 else np.nan,
            })
            if "tb_midday" in t:
                m = t.dropna(subset=["tb_midday"])
                row.update({"tb_midday": float(m["tb_midday"].mean()) if len(m) else np.nan,
                            "tb_midday_actual": float(m["tb"].mean()) if len(m) else np.nan,
                            "tb_midday_days": len(m), "tb_midday_days_above": int((m["tb_midday"] > m["tb"]).sum())})
            if len(rp):
                r = rp[(rp["asset"] == a.name) & rp["day"].isin(days)]
                row["dispatch_ramp_value"] = float(r["ramp_value"].sum())
                row["dispatch_ramp_per_storage"] = float(r["ramp_value"].sum() / (a.mwh * n))
                row["start_offset_value"] = float(r["start_offset_value"].sum())
                row["days_ramp_gain"] = int((r["ramp_value"] > 0).sum())
                if "availability_mw" in r:
                    row["availability_pct"] = float(r["availability_mw"].mean() / a.mw)
            if day_ahead is not None and len(day_ahead):
                da = day_ahead.assign(day=pd.to_datetime(day_ahead["day"]))
                da = da[da["day"].isin(days)]
                for level in (1000, 5000):
                    c = da["pd_peak_da1600"] >= level
                    row[f"pd_dayahead_{level}_days"] = int(c.sum())
                    row[f"pd_dayahead_{level}_happened"] = int((c & (da["real_peak_da1600"] >= level)).sum())
            if pd_scores is not None and "month" in pd_scores:
                s = pd_scores[(pd_scores["month"] == str(month)) & (pd_scores["event"] == "high")].set_index("lead")
                for lead, tag in (("12-24h", "12_24h"), ("under 2h", "under_2h")):
                    row[f"pd_high_false_alarm_{tag}"] = float(s.loc[lead, "false_alarm_rate"]) if lead in s.index else np.nan
            if ce is not None:
                row.update(charge_end_summary(ce[(ce["asset"] == a.name) & ce["day"].isin(days)]))
            rows.append(row)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------------- PD as a signal

def realised_half_hours(real5: pd.Series) -> pd.Series:
    """Half-hour means keyed by half-hour end; half-hours without all six 5-minute prices are dropped."""
    g = real5.groupby(real5.index.ceil("30min"))
    m, c = g.mean(), g.count()
    return m[c == 6]


def pd_vs_actual(pd_all: pd.DataFrame, real30: pd.Series, first_target: pd.Timestamp, last_target: pd.Timestamp) -> pd.DataFrame:
    """One row per (PD run, target half-hour) in (first_target, last_target]: PD price ``rrp``, actual half-hour
    mean ``realised`` and hours ahead ``lead_h`` (target end minus run publish time). Targets with no complete
    actual, and any run published after its target, are dropped."""
    d = pd_all[(pd_all["target_end"] > first_target) & (pd_all["target_end"] <= last_target)].copy()
    d["realised"] = real30.reindex(d["target_end"]).to_numpy()
    d = d.dropna(subset=["realised"])
    d["lead_h"] = (d["target_end"] - d["published"]) / pd.Timedelta(hours=1)
    return d[d["lead_h"] > 0]


def pd_event_scores(errors: pd.DataFrame, high: float = 300.0, low: float = 0.0) -> pd.DataFrame:
    """How often PD's calls came true, by hours ahead.

    ``errors``: one row per (PD run, target half-hour) with ``rrp`` (PD), ``realised`` (half-hour mean) and
    ``lead_h``. For high prices (>= ``high``) and negative prices (< ``low``):
    false alarm rate = share of PD's calls that didn't happen; miss rate = share of actual events PD didn't call.
    """
    d = errors.dropna(subset=["rrp", "realised", "lead_h"]).copy()
    d["band"] = pd.cut(d["lead_h"], LEAD_BANDS_H, labels=LEAD_LABELS)
    d = d.dropna(subset=["band"])
    rows = []
    for event, fc, ac in (
        ("high", d["rrp"] >= high, d["realised"] >= high),
        ("negative", d["rrp"] < low, d["realised"] < low),
    ):
        for band in LEAD_LABELS:
            m = (d["band"] == band).to_numpy()
            f, a = fc.to_numpy()[m], ac.to_numpy()[m]
            rows.append({
                "event": event,
                "threshold": high if event == "high" else low,
                "lead": band,
                "forecasts": int(m.sum()),
                "pd_called": int(f.sum()),
                "happened": int(a.sum()),
                "called_and_happened": int((f & a).sum()),
                "false_alarm_rate": float(1 - (f & a).sum() / f.sum()) if f.sum() else np.nan,
                "miss_rate": float(1 - (f & a).sum() / a.sum()) if a.sum() else np.nan,
            })
    return pd.DataFrame(rows)


def _hh_day(real5: pd.Series, day: dt.date) -> pd.Series:
    lo = pd.Timestamp(day)
    s = slice5(real5, lo, lo + pd.Timedelta(days=1), "realised")
    return s.groupby(s.index.ceil("30min")).mean()


def _tb30(v: np.ndarray, hours: float) -> float:
    n = int(round(hours * 2))
    s = np.sort(v)
    return float(s[-n:].mean() - s[:n].mean())


def day_ahead_table(
    days: list[dt.date],
    real5: pd.Series,
    runs_by_seqno: dict[str, pd.DataFrame],
    views=DEFAULT_PD_VIEWS,
) -> pd.DataFrame:
    """Per calendar day: what selected PD runs said against what happened.

    For each run: the highest half-hour price PD showed for the rest of the day (``pd_peak_<tag>``) against the
    actual highest over the same half-hours (``real_peak_<tag>``). For the day-before run, which covers the whole
    day, also PD's implied TB2/TB4 at half-hour grain against the actual (half-hour and 5-minute).
    """
    from pdreal.fetch import snapshot_run

    rows = []
    for day in days:
        try:
            real30 = _hh_day(real5, day)
            p5, _ = day_prices(real5, day)
        except Excluded:
            continue
        row = {"day": day, "real_peak": float(real30.max()), "real_trough": float(real30.min())}
        for h in (2, 4):
            row[f"real_tb{h}_30"] = _tb30(real30.to_numpy(), h)
            s = np.sort(p5)
            n = h * INTERVALS_PER_HOUR
            row[f"real_tb{h}_5"] = float(s[-n:].mean() - s[:n].mean())
        for days_before, at, tag in views:
            ref = snapshot_run(day - dt.timedelta(days=days_before), at)
            run = runs_by_seqno.get(ref.seqno)
            row[f"pd_seqno_{tag}"] = ref.seqno
            cutoff = pd.Timestamp(dt.datetime.combine(day - dt.timedelta(days=days_before), at))
            if run is None or run.empty or run["published"].iloc[0] > cutoff:
                row[f"pd_peak_{tag}"] = row[f"real_peak_{tag}"] = np.nan
                continue
            ahead = real30.index[real30.index > cutoff]
            pdv = run.set_index("target_end")["rrp"].reindex(ahead)
            if pdv.isna().any() or len(ahead) == 0:
                row[f"pd_peak_{tag}"] = row[f"real_peak_{tag}"] = np.nan
                continue
            row[f"pd_peak_{tag}"] = float(pdv.max())
            row[f"pd_peak_time_{tag}"] = pdv.idxmax()
            row[f"real_peak_{tag}"] = float(real30.reindex(ahead).max())
            row[f"real_peak_time_{tag}"] = real30.reindex(ahead).idxmax()
            if len(ahead) == len(real30):
                for h in (2, 4):
                    row[f"pd_tb{h}_30_{tag}"] = _tb30(pdv.to_numpy(), h)
        rows.append(row)
    return pd.DataFrame(rows)


def challenging_days(table: pd.DataFrame, tag: str = "da1600", top: int = 3, min_pd_peak: float = 0.0) -> pd.DataFrame:
    """Days where PD most overstated the day, ranked by (PD peak - actual peak) for the chosen run. Only days where
    PD's peak reached ``min_pd_peak`` qualify, so a quiet month doesn't fill the list with ordinary days."""
    d = table.dropna(subset=[f"pd_peak_{tag}", f"real_peak_{tag}"]).copy()
    d = d[d[f"pd_peak_{tag}"] >= min_pd_peak]
    d["overstatement"] = d[f"pd_peak_{tag}"] - d[f"real_peak_{tag}"]
    d = d[d["overstatement"] > 0]
    return d.sort_values("overstatement", ascending=False).head(top)


def pd_event_days(errors: pd.DataFrame, high: float = 300.0) -> pd.DataFrame:
    """Day counts by hours ahead, for high prices: days on which a PD run in that band showed a half-hour at ``high``
    or more, and on how many of them a half-hour actually reached it (at any time that day).

    Counting days rather than (run, half-hour) forecasts stops a price-cap forecast repeated by many runs from
    counting many times. ``errors`` as for :func:`pd_event_scores`, plus ``target_end``."""
    d = errors.dropna(subset=["rrp", "realised", "lead_h"]).copy()
    d["band"] = pd.cut(d["lead_h"], LEAD_BANDS_H, labels=LEAD_LABELS)
    d["day"] = (d["target_end"] - pd.Timedelta(minutes=1)).dt.normalize()  # a half-hour ending at midnight: day before
    rows = []
    for band in LEAD_LABELS:
        g = d[d["band"] == band]
        called = set(g.loc[g["rrp"] >= high, "day"])
        happened = set(g.loc[g["realised"] >= high, "day"])
        rows.append({"lead": band, "threshold": high, "days": g["day"].nunique(), "days_pd_called": len(called),
                     "days_called_and_happened": len(called & happened), "days_happened": len(happened),
                     "days_happened_not_called": len(happened - called)})
    return pd.DataFrame(rows)


def false_alarm_days(table: pd.DataFrame, tag: str = "da1600", level: float = 1000.0) -> dict:
    """Day counts: PD showed a half-hour at or above ``level``; it happened; it happened without PD showing it."""
    d = table.dropna(subset=[f"pd_peak_{tag}", f"real_peak_{tag}"])
    called = d[f"pd_peak_{tag}"] >= level
    happened = d[f"real_peak_{tag}"] >= level
    return {
        "run": tag, "level": level, "days": len(d),
        "days_pd_called": int(called.sum()),
        "days_called_and_happened": int((called & happened).sum()),
        "days_happened_not_called": int((happened & ~called).sum()),
    }


# ---------------------------------------------------------------------------------- PD when charging finished

def latest_run(by_seqno: dict, published: pd.Series, t: pd.Timestamp) -> pd.DataFrame | None:
    """The PD run most recently published at or before ``t``. ``published``: seqno -> publish time, sorted by time."""
    i = int(published.searchsorted(t, side="right"))
    return by_seqno.get(published.index[i - 1]) if i else None


def _ends_after(t: pd.Timestamp, day_end: pd.Timestamp) -> pd.DatetimeIndex:
    """Half-hours (by end time) starting at or after the first half-hour boundary at or after ``t``, to ``day_end``."""
    return pd.date_range(t.ceil("30min") + HH, day_end, freq="30min")


def _best(v: np.ndarray, k: int) -> float:
    return float(np.sort(v)[-k:].mean())


def charge_end_view(day: dt.date, asset, mw5: pd.Series, real5: pd.Series, real30: pd.Series, by_seqno: dict,
                    published: pd.Series, op_start_h: float = 9.5, rte: float = RTE) -> dict:
    """What PD showed for the evening when a battery had done its daytime charging, against what came.

    * Daytime charging: from the operating-day start to 6pm (``mw5``: interval MW, + discharging). "Charging done"
      is the 5-minute interval by which 90% of that charging had happened.
    * The PD run is the one most recently published at that moment. Its "evening" is the best ``tb_hours`` of
      half-hours (2 for WSB, 4 for Orana) from the next half-hour boundary to midnight; the actual evening is the same
      measure on realised half-hour prices over the same half-hours, i.e. the best the battery could have done in
      hindsight. This measures PD, not trading.
    * The day's charge (all of the window) breaks even at ``charge price / rte``. Margin = evening price minus
      break-even, for PD and actual.

    Raises :class:`Excluded` for days without meaningful daytime charging or without complete data.
    """
    lo = pd.Timestamp(day) + pd.Timedelta(hours=op_start_h)
    cut = pd.Timestamp(day) + pd.Timedelta(hours=CHARGE_WINDOW_END_H)
    noon = pd.Timestamp(day) + pd.Timedelta(hours=12)
    day_end = pd.Timestamp(day) + pd.Timedelta(days=1)
    m = slice5(mw5, lo, cut, "scada")
    p = slice5(real5, lo, cut, "realised")
    if not (m < -CHARGE_MIN_SHARE * asset.mw).any():
        raise Excluded("no_daytime_charging")
    chg = (-m).clip(lower=0)
    chg_mwh = float(chg.sum() / INTERVALS_PER_HOUR)
    if chg_mwh < CHARGE_MIN_SHARE * asset.mwh:
        raise Excluded("little_daytime_charging")
    cum = chg.cumsum() / INTERVALS_PER_HOUR
    end = cum.index[(cum >= CHARGE_DONE_SHARE * chg_mwh - 1e-9).to_numpy()][0]
    chg_price = float((chg * p).sum() / chg.sum())
    run = latest_run(by_seqno, published, end)
    if run is None or run.empty:
        raise Excluded("pd_run_missing")
    ends = _ends_after(end, day_end)
    pdv = run.set_index("target_end")["rrp"].reindex(ends)
    act = real30.reindex(ends)
    if pdv.isna().any():
        raise Excluded(f"pd_incomplete:{int(pdv.isna().sum())}_of_{len(ends)}")
    if act.isna().any():
        raise Excluded(f"realised_incomplete:{int(act.isna().sum())}_of_{len(ends)}")
    k = min(len(ends), int(round(asset.tb_hours * 2)))
    pd_best, act_best = _best(pdv.to_numpy(dtype=float), k), _best(act.to_numpy(dtype=float), k)
    breakeven = chg_price / rte
    pd_margin, act_margin = pd_best - breakeven, act_best - breakeven
    # What the battery itself did with the rest of the day (for the day cards; this part reflects trading).
    rest = mw5[(mw5.index > end) & (mw5.index <= day_end)].fillna(0.0)
    dis = rest.clip(lower=0)
    rp = real5.reindex(rest.index)
    return {
        "asset": asset.name, "duid": asset.duid, "day": day,
        "charge_end": end, "charge_end_h": (end - pd.Timestamp(day)) / pd.Timedelta(hours=1),
        "chg_mwh": chg_mwh, "chg_mwh_by_noon": float(chg[chg.index <= noon].sum() / INTERVALS_PER_HOUR),
        "chg_price": chg_price, "breakeven": breakeven,
        "pd_seqno": str(run["seqno"].iloc[0]) if "seqno" in run else "", "pd_published": run["published"].iloc[0],
        "evening_hours": k / 2, "pd_best": pd_best, "pd_peak": float(pdv.max()),
        "actual_best": act_best, "actual_peak": float(act.max()),
        "overstatement": pd_best - act_best, "pd_margin": pd_margin, "actual_margin": act_margin,
        "pd_above": bool(pd_best > act_best),
        "half_lost": bool(pd_margin >= HALF_LOST_MIN_MARGIN and act_margin <= pd_margin / 2),
        "no_payback": bool(pd_margin > 0 and act_margin <= 0),
        "dis_mwh_after": float(dis.sum() / INTERVALS_PER_HOUR),
        "dis_price_after": float((dis * rp).sum() / dis.sum()) if dis.sum() > 0 else np.nan,
    }


def charge_end_summary(rows: pd.DataFrame) -> dict:
    """Monthly (or period) summary of :func:`charge_end_view` rows for one battery."""
    if rows.empty:
        return {"chgend_days": 0}
    over = rows["overstatement"]
    hrs = rows["charge_end_h"]
    tot = rows["chg_mwh"].sum()
    return {
        "chgend_days": len(rows),
        "chgend_time_median_h": float(hrs.median()),
        "chgend_share_charged_by_noon": float(rows["chg_mwh_by_noon"].sum() / tot) if tot else np.nan,
        "chgend_pd_above_days": int(rows["pd_above"].sum()),
        "chgend_pd_below_50_days": int((over < -50).sum()),
        "chgend_overstatement_median": float(over.median()),
        "chgend_overstatement_mean": float(over.mean()),
        "chgend_pd_margin_median": float(rows["pd_margin"].median()),
        "chgend_actual_margin_median": float(rows["actual_margin"].median()),
        "chgend_half_lost_eligible": int((rows["pd_margin"] >= HALF_LOST_MIN_MARGIN).sum()),
        "chgend_half_lost_days": int(rows["half_lost"].sum()),
        "chgend_no_payback_days": int(rows["no_payback"].sum()),
        "chgend_charge_price_mean": float((rows["chg_price"] * rows["chg_mwh"]).sum() / tot) if tot else np.nan,
    }


def pd_path(day: dt.date, by_seqno: dict, published: pd.Series, real30: pd.Series,
            first: dt.time = dt.time(4, 0), last: dt.time = dt.time(22, 0)) -> pd.DataFrame:
    """Run by run through the day: the highest half-hour PD showed for the rest of the day (from the next half-hour
    boundary to midnight) in each run published between ``first`` and ``last``, and the highest that actually came
    over the same half-hours. Columns ``published, seqno, pd_peak, actual_peak``."""
    lo = pd.Timestamp(day)
    day_end = lo + pd.Timedelta(days=1)
    pubs = published[(published >= lo + pd.Timedelta(hours=first.hour, minutes=first.minute))
                     & (published <= lo + pd.Timedelta(hours=last.hour, minutes=last.minute))]
    rows = []
    for seq, t in pubs.items():
        run = by_seqno.get(seq)
        ends = _ends_after(t, day_end)
        if run is None or run.empty or len(ends) == 0:
            continue
        pdv = run.set_index("target_end")["rrp"].reindex(ends)
        act = real30.reindex(ends)
        if pdv.isna().any() or act.isna().any():
            continue
        rows.append({"published": t, "seqno": seq, "pd_peak": float(pdv.max()), "actual_peak": float(act.max())})
    return pd.DataFrame(rows, columns=["published", "seqno", "pd_peak", "actual_peak"])


def pd_gave_up(path: pd.DataFrame, level: float = GAVE_UP_LEVEL) -> pd.Timestamp | None:
    """Publish time of the run from which PD's rest-of-day peak stayed below ``level``, if an earlier run that day had
    shown ``level`` or more; None if PD never showed it, or still showed it in the last run."""
    if path.empty:
        return None
    high = (path["pd_peak"] >= level).to_numpy()
    if not high.any() or high[-1]:
        return None
    return path["published"].iloc[int(np.flatnonzero(high)[-1]) + 1]
