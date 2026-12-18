"""Charts for the evidence pack, in Akaysha brand style (see :mod:`pdreal.brand`). Each function writes one PNG.

Titles state the finding, computed from the data passed in, so the charts stay correct when re-run for another
period. Every chart has a CSV twin written by the CLI.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from pdreal import brand as B

SOURCE = "Source: AEMO MMS via NEMPoint. NEM time (AEST). Prices are gross $/MWh."
LEAD_ORDER = ["24-48h", "12-24h", "6-12h", "2-6h", "under 2h"]  # time running down, left to right


# ---------------------------------------------------------------------------------- helpers

def _plt():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    B.apply_style()
    return plt


def money(v: float, signed: bool = False) -> str:
    if v is None or not np.isfinite(v):
        return "n/a"
    s = f"${abs(v):,.0f}"
    if v < 0:
        return "−" + s
    return ("+" + s) if signed and v > 0 else s


def day_label(d: dt.date) -> str:
    return f"{d:%a} {d.day} {d:%b %Y}"


def period_label(start: dt.date, end: dt.date) -> str:
    return f"{start.day} {start:%b} – {end.day} {end:%b %Y}"


def _clock(h: float) -> str:
    h = h % 24
    hh, mm = int(h), int(round((h - int(h)) * 60))
    suffix = "am" if hh < 12 else "pm"
    h12 = hh % 12 or 12
    return f"{h12}{suffix}" if mm == 0 else f"{h12}:{mm:02d}{suffix}"


def _hours(ts, day: dt.date) -> np.ndarray:
    return ((pd.DatetimeIndex(ts) - pd.Timestamp(day)) / pd.Timedelta(hours=1)).to_numpy(dtype=float)


def _hours_axis(ax, lo: float = 0, hi: float = 24, step: float = 3) -> None:
    ticks = np.arange(lo, hi + 1e-9, step)
    ax.set_xticks(ticks)
    ax.set_xticklabels([_clock(t) for t in ticks])
    ax.set_xlim(lo, hi)


def _header(fig, title: str, subtitle: str, size: float = 10.5) -> None:
    w, h = fig.get_size_inches()
    fig.text(0.45 / w, 1 - 0.32 / h, title, fontsize=17, family=B.title_family(), color=B.INK, va="top")
    fig.text(0.45 / w, 1 - 0.78 / h, subtitle, fontsize=size, color=B.INK_2, va="top", linespacing=1.55)


def _footer(fig, text: str = SOURCE) -> None:
    w, h = fig.get_size_inches()
    fig.text(0.45 / w, 0.22 / h, text, fontsize=8.5, color=B.INK_3, va="bottom")


def _brandmark(fig) -> None:
    path = B.logo("brandmark_black")
    if path is None:
        return
    import matplotlib.image as mpimg

    w, h = fig.get_size_inches()
    size = 0.42
    ax = fig.add_axes([1 - (0.4 + size) / w, 1 - (0.3 + size) / h, size / w, size / h])
    ax.imshow(mpimg.imread(path))
    ax.axis("off")


def _save(fig, out: Path, dpi: int = 200) -> Path:
    import matplotlib.pyplot as plt

    _brandmark(fig)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=dpi)
    plt.close(fig)
    return out


def _panel_title(ax, text: str) -> None:
    ax.set_title(text, loc="left", fontsize=11.5, color=B.INK, pad=8, family=B.title_family())


def _money_axis(ax, axis: str = "y") -> None:
    from matplotlib.ticker import FuncFormatter

    fmt = FuncFormatter(lambda v, _: money(v))
    (ax.yaxis if axis == "y" else ax.xaxis).set_major_formatter(fmt)


def _hh_step(ax, ends_h: np.ndarray, values: np.ndarray, **kw):
    """Half-hour values as a step line: each value spans the half-hour ending at its timestamp."""
    x = np.concatenate([[ends_h[0] - 0.5], ends_h])
    y = np.concatenate([[values[0]], values])
    return ax.step(x, y, where="pre", **kw)


# ---------------------------------------------------------------------------------- exhibit 1: TB as a schedule

def plot_tb_example(picks: pd.DataFrame, day: dt.date, hours: float, stats: dict, period_stats: dict, out: Path) -> Path:
    """One day's 5-minute prices with the intervals TB picked."""
    plt = _plt()
    n = int(round(hours * 12))
    fig, ax = plt.subplots(figsize=(12.5, 6.2))
    fig.subplots_adjust(left=0.07, right=0.97, top=0.70, bottom=0.12)
    x = _hours(picks.index, day) - 2.5 / 60
    p = picks["price"].to_numpy()
    ax.plot(x, p, color=B.INK_3, lw=1.3, zorder=2, label="5-minute price")
    for sel, colour, label in ((picks["pick"] > 0, B.DISCHARGE, f"Discharge: the {n} highest intervals"),
                               (picks["pick"] < 0, B.CHARGE, f"Charge: the {n} lowest intervals")):
        ax.scatter(x[sel], p[sel], s=34, color=colour, edgecolor="white", linewidth=1.2, zorder=3, label=label)
    _hours_axis(ax)
    _money_axis(ax)
    ax.set_ylabel("$/MWh")
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.01), ncol=3, fontsize=10, handletextpad=0.4, columnspacing=1.6)
    tb = f"TB{hours:g}"
    _header(fig, f"{tb} on a typical day ({day_label(day)}): {n} intervals in {stats['discharge_blocks']} separate discharge blocks",
            f"{tb} assumes a battery discharges in the day's {n} highest-priced 5-minute intervals and charges in the {n} lowest, "
            f"wherever they fall.\nFollowing it on this day means starting discharge {stats['discharge_blocks']} times and "
            f"charging {stats['charge_blocks']} times.\n"
            f"Over {period_stats['days']} days ({period_stats['period']}): a median of {period_stats['median_blocks']:.0f} "
            "separate discharge blocks a day.")
    _footer(fig)
    return _save(fig, out)


def plot_tb_ramped(tb_monthly: pd.DataFrame, out: Path, period: str, worst: dict) -> Path:
    """By month: TB as reported vs the same schedule delivered under linear ramping."""
    plt = _plt()
    labels = sorted(tb_monthly["tb_label"].unique(), key=lambda s: float(s[2:]))
    fig, axes = plt.subplots(1, len(labels), figsize=(12.5, 6.2), sharey=False)
    axes = np.atleast_1d(axes)
    fig.subplots_adjust(left=0.07, right=0.97, top=0.66, bottom=0.13, wspace=0.18)
    for ax, lab in zip(axes, labels):
        g = tb_monthly[tb_monthly["tb_label"] == lab].sort_values("month")
        xs = np.arange(len(g))
        w = 0.2
        for off, col, colour, name in ((-w / 2 - 0.01, "tb_mean", B.MOSS, f"{lab} as reported"),
                                       (w / 2 + 0.01, "tb_ramped_mean", B.SPRING, "Same schedule, delivered with dispatch ramping")):
            bars = ax.bar(xs + off, g[col], width=w, color=colour, label=name, zorder=2)
            for b, v in zip(bars, g[col]):
                ax.annotate(money(v), (b.get_x() + b.get_width() / 2, v), xytext=(0, 3), textcoords="offset points",
                            ha="center", va="bottom", fontsize=9.5, color=B.INK)
        ticks = []
        for m, d in zip(g["month"], g["days"]):
            mt = pd.Period(m)
            full = mt.days_in_month == d
            ticks.append(mt.strftime("%b %Y") + ("" if full else f"\n({d} days)"))
        ax.set_xticks(xs)
        ax.set_xticklabels(ticks)
        ax.grid(axis="x", visible=False)
        _money_axis(ax)
        ax.set_ylim(0, g["tb_mean"].max() * 1.15)
        _panel_title(ax, lab)
    axes[0].set_ylabel("$/MWh, mean of daily values")
    axes[0].legend(loc="lower left", bbox_to_anchor=(0, 1.09), ncol=2, fontsize=10)
    lab0 = labels[0]
    g0 = tb_monthly[tb_monthly["tb_label"] == lab0]
    lo, hi = g0["ramp_loss_mean"].min(), g0["ramp_loss_mean"].max()
    _header(fig, f"Delivered the way NEM dispatch works, {lab0} loses ${lo:,.0f}–{hi:,.0f}/MWh a month to ramping alone",
            "In each 5-minute interval a unit starts at its initial MW and ramps in a straight line to its dispatch target. "
            "So an isolated interval delivers only half\nits energy at its own price, and the rest lands in the next interval "
            f"at whatever that price is. {period}.\nWorst day: {day_label(worst['day'])}, when {lab0} was {money(worst['tb'])} "
            f"but the same schedule delivered {money(worst['tb_ramped'])}.")
    _footer(fig, SOURCE + " TB = top-N minus bottom-N 5-minute prices of each calendar day, as in the spreads tool.")
    return _save(fig, out)


# ---------------------------------------------------------------------------------- TB vs realised, by month

# Bottom to top: the parts that add up to TB exactly (see evidence.bridge). Colour pairs checked for separation
# (OKLab, normal and simulated colour-blind vision).
BRIDGE_STACK = [
    ("realised_per_storage", "Realised", B.SPRING),
    ("gap_losses", "Round-trip losses", B.INK_3),
    ("gap_capacity_not_cycled", "Part of a daily cycle not used", B.AQUA),
    ("gap_lower_spread", "Lower spread on the energy cycled", B.AMARANTH),
]


def month_label(m: str) -> str:
    return "Whole period" if m == "all" else pd.Period(m).strftime("%b %Y")


def plot_tb_vs_realised(monthly: pd.DataFrame, assets: list, out: Path, period: str) -> Path:
    """Per asset (panels) and month (bars): TB per MWh of storage a day, split exactly into what each battery realised
    and the three parts of the gap."""
    plt = _plt()
    from matplotlib.patches import Patch

    months = [m for m in monthly["month"].unique() if m != "all"]
    cols = months + (["all"] if len(months) > 1 else [])
    fig, axes = plt.subplots(1, len(assets), figsize=(12.5, 7.0), squeeze=False, sharey=True)
    axes = axes[0]
    fig.subplots_adjust(left=0.08, right=0.97, top=0.70, bottom=0.15, wspace=0.08)
    top = float(monthly.loc[monthly["month"].isin(cols), "tb"].max())
    bottom = min(0.0, *[float(monthly.loc[monthly["month"].isin(cols), c].clip(upper=0).min()) for c, _, _ in BRIDGE_STACK])
    for ax, a in zip(axes, assets):
        m_a = monthly[monthly["asset"] == a.name].set_index("month")
        present = [c for c in cols if c in m_a.index]
        # a little air before the whole-period bar
        xs = np.array([i + (0.5 if c == "all" else 0.0) for i, c in enumerate(present)])
        for x, c in zip(xs, present):
            r = m_a.loc[c]
            pos = neg = 0.0
            for col, _, colour in BRIDGE_STACK:
                v = float(r[col])
                base = pos if v >= 0 else neg
                ax.bar(x, v, bottom=base, width=0.56, color=colour, edgecolor="white", linewidth=1.5, zorder=2)
                if abs(v) >= 0.075 * (top - bottom):  # label inside only where it fits
                    ax.text(x, base + v / 2, money(v), ha="center", va="center", fontsize=10, color=B.INK, zorder=3)
                if v >= 0:
                    pos += v
                else:
                    neg += v
            ax.annotate(f"TB {money(r['tb'])}", (x, max(pos, float(r["tb"]))), xytext=(0, 4), textcoords="offset points",
                        ha="center", va="bottom", fontsize=10.5, color=B.INK, family=B.title_family())
        ax.set_xticks(xs)
        ax.set_xticklabels([f"{month_label(c)}\n{m_a.loc[c, 'cycles_per_day']:.2f} cycles" for c in present],
                           fontsize=9.5)
        ax.set_xlim(xs.min() - 0.6, xs.max() + 0.6)
        ax.set_ylim(bottom * 1.15, top * 1.12)
        ax.axhline(0, color=B.AXIS, lw=0.8, zorder=1)
        ax.grid(axis="x", visible=False)
        _money_axis(ax)
        _panel_title(ax, f"{a.name} vs {a.tb_label}")
    axes[0].set_ylabel("$ per MWh of storage a day")
    handles = [Patch(facecolor=colour, label=label) for _, label, colour in reversed(BRIDGE_STACK)]
    axes[0].legend(handles=handles, loc="lower left", bbox_to_anchor=(0, 1.09), ncol=4, fontsize=10)
    head = monthly[monthly["month"] == cols[-1]].set_index("asset")
    parts = [f"{a.name} realised {money(head.loc[a.name, 'realised_per_storage'])} against {a.tb_label}'s "
             f"{money(head.loc[a.name, 'tb'])}" for a in assets if a.name in head.index]
    _header(fig, f"Per MWh of storage a day, {'; '.join(parts)}",
            "TB assumes one full cycle a day at the day's best prices. Each bar is TB, split exactly into what the battery "
            "realised and the three parts of the gap:\na lower spread on the energy it cycled, the part of a daily cycle it "
            f"didn't use (cycles a day under each bar), and round-trip losses. $ per MWh of storage per day. {period}.")
    _footer(fig, SOURCE + " Realised = SCADA MW x 5-minute price, operating day 9:30am–9:30am; not reconciled to settlement; "
            "excludes FCAS.")
    return _save(fig, out)


# ---------------------------------------------------------------------------------- exhibit 2: PD as a signal

def plot_pd_calls(scores: pd.DataFrame, out: Path, period: str) -> Path:
    plt = _plt()
    from matplotlib.ticker import PercentFormatter

    fig, axes = plt.subplots(1, 2, figsize=(12.5, 6.2), sharey=True)
    fig.subplots_adjust(left=0.07, right=0.97, top=0.67, bottom=0.14, wspace=0.08)
    high = scores[scores["event"] == "high"].set_index("lead")
    thr = high["threshold"].iloc[0]
    for ax, event, name in ((axes[0], "high", f"PD forecast ${thr:,.0f}/MWh or more"),
                            (axes[1], "negative", "PD forecast a negative price")):
        g = scores[scores["event"] == event].set_index("lead").reindex(LEAD_ORDER)
        xs = np.arange(len(g))
        w = 0.2
        for off, col, colour, label in ((-w / 2 - 0.01, "false_alarm_rate", B.MOSS, "PD called it, it didn't happen"),
                                        (w / 2 + 0.01, "miss_rate", B.SPRING, "It happened, PD hadn't called it")):
            vals = g[col].to_numpy(dtype=float)
            bars = ax.bar(xs + off, np.nan_to_num(vals), width=w, color=colour, label=label, zorder=2)
            for b, v in zip(bars, vals):
                if np.isfinite(v):
                    ax.annotate(f"{v:.0%}", (b.get_x() + b.get_width() / 2, v), xytext=(0, 3), textcoords="offset points",
                                ha="center", va="bottom", fontsize=9.5, color=B.INK)
        ax.set_xticks(xs)
        ax.set_xticklabels([f"{b}\nahead" if b != "under 2h" else "under 2h\nahead" for b in LEAD_ORDER])
        ax.grid(axis="x", visible=False)
        ax.set_ylim(0, 1.08)
        ax.yaxis.set_major_formatter(PercentFormatter(1.0))
        _panel_title(ax, name)
    axes[0].legend(loc="lower left", bbox_to_anchor=(0, 1.09), ncol=2, fontsize=10)
    fa = high.loc["12-24h", "false_alarm_rate"]
    fa_near = high.loc["under 2h", "false_alarm_rate"]
    _header(fig, f"12–24 hours ahead, {fa:.0%} of pre-dispatch's ${thr:,.0f}+ price calls didn't happen",
            f"Every PD run's forecast for every half-hour, {period}, scored against the actual half-hour price. "
            f"Even inside two hours, {fa_near:.0%} of its ${thr:,.0f}+ calls\ndidn't happen. "
            "A battery that holds charge for a forecast spike, or charges into a forecast negative price, is acting on these calls.")
    _footer(fig, SOURCE + " Hours ahead = half-hour end minus the PD run's publish time. Counts in pd_scores.csv.")
    return _save(fig, out)


def plot_tb_midday(tb_daily: pd.DataFrame, out: Path, period: str) -> Path:
    """By month: actual TB vs TB as it looked at midday (actual prices to 12pm, PD for the rest of the day)."""
    plt = _plt()
    d = tb_daily.dropna(subset=["tb_midday"]).assign(month=lambda x: pd.to_datetime(x["day"]).dt.to_period("M").astype(str))
    labels = sorted(d["tb_label"].unique(), key=lambda s: float(s[2:]))
    fig, axes = plt.subplots(1, len(labels), figsize=(12.5, 6.6), sharey=False)
    axes = np.atleast_1d(axes)
    fig.subplots_adjust(left=0.07, right=0.97, top=0.71, bottom=0.19, wspace=0.18)
    for ax, lab in zip(axes, labels):
        g = d[d["tb_label"] == lab]
        groups = [(m, x) for m, x in g.groupby("month")]
        if len(groups) > 1:
            groups.append(("all", g))
        xs = np.arange(len(groups))
        w = 0.34
        top = 0.0
        for off, col, colour, name in ((-w / 2 - 0.01, "tb", B.MOSS, "Actual TB"),
                                       (w / 2 + 0.01, "tb_midday", B.SPRING, "TB as it looked at midday")):
            vals = [float(x[col].mean()) for _, x in groups]
            top = max(top, *vals)
            bars = ax.bar(xs + off, vals, width=w, color=colour, label=name, zorder=2)
            for b, v in zip(bars, vals):
                ax.annotate(money(v), (b.get_x() + b.get_width() / 2, v), xytext=(0, 3), textcoords="offset points",
                            ha="center", va="bottom", fontsize=8.5, color=B.INK)
        ax.set_xticks(xs)
        ax.set_xticklabels([f"{month_label(m)}\nmidday higher on\n{int((x['tb_midday'] > x['tb']).sum())} of {len(x)} days"
                            for m, x in groups], fontsize=8.5)
        ax.grid(axis="x", visible=False)
        _money_axis(ax)
        ax.set_ylim(0, top * 1.15)
        _panel_title(ax, lab)
    axes[0].set_ylabel("$/MWh, mean of daily values")
    axes[0].legend(loc="lower left", bbox_to_anchor=(0, 1.09), ncol=2, fontsize=10)
    g0 = d[d["tb_label"] == labels[0]]
    above = int((g0["tb_midday"] > g0["tb"]).sum())
    _header(fig, f"At midday, the day's {labels[0]} looked bigger than it turned out on {above} of {len(g0)} days",
            "TB as it looked at midday = the morning's actual 5-minute prices to 12pm, then the last PD run published before "
            "12pm for the rest of the calendar day.\nThat is the information a battery plans its afternoon and evening on. "
            f"Median day: {labels[0]} {money(g0['tb_midday'].median())} at midday against {money(g0['tb'].median())} "
            f"actual. {period}.")
    _footer(fig, SOURCE + " Each PD half-hour price stands for its six 5-minute intervals. Daily values in tb_daily.csv.")
    return _save(fig, out)


def _spans(mask: np.ndarray) -> list[tuple[float, float]]:
    """(start hour, width in hours) of each run of a 288-interval mask (interval i covers minutes 5i to 5i+5)."""
    idx = np.flatnonzero(mask)
    if not len(idx):
        return []
    breaks = np.flatnonzero(np.diff(idx) > 1)
    starts = np.concatenate([[idx[0]], idx[breaks + 1]])
    ends = np.concatenate([idx[breaks], [idx[-1]]]) + 1
    return [(s * 5 / 60, (e - s) * 5 / 60) for s, e in zip(starts, ends)]


def plot_tb_timing(timing: dict, tb_daily: pd.DataFrame, out: Path, period: str, highlight: list[dt.date]) -> Path:
    """Every day, 12pm to midnight: where the midday view (actual prices to 12pm, then the PD run published by 12pm)
    put TB's discharge, and where the actual TB discharged. ``timing``: day -> :func:`pdreal.evidence.tb_timing_at`."""
    plt = _plt()
    from matplotlib.colors import to_rgba
    from matplotlib.patches import Patch

    from pdreal.evidence import timing_summary

    days = sorted(timing)
    hours = sorted({h for d in days for h in timing[d]})
    n = len(days)
    row_h = min(0.2, 8.0 / n)
    head_h, foot_h = 2.4, 0.75
    fig_h = head_h + n * row_h + foot_h
    fig, axes = plt.subplots(1, len(hours), figsize=(12.5, fig_h), sharey=True, squeeze=False)
    axes = axes[0]
    fig.subplots_adjust(left=0.075, right=0.93, top=1 - head_h / fig_h, bottom=foot_h / fig_h, wspace=0.17)
    band = to_rgba(B.SPRING, 0.45)
    pos = {d: i for i, d in enumerate(days)}
    if n > 45:
        ticks = [d for d in days if d.day == 1]
    else:
        ticks = [d for d in days if d.day in (1, 8, 15, 22, 29)]
    stats = {}
    for ax, h in zip(axes, hours):
        lab = f"TB{h:g}"
        for d in days:
            m = timing[d].get(h)
            if m is None:
                continue
            i = pos[d]
            for mask, colour, height in ((m["pd_dis"], band, 0.92), (m["act_dis"], B.ACTUAL, 0.56)):
                spans = _spans(mask)
                if spans:
                    ax.broken_barh(spans, (i - height / 2, height), facecolors=colour, linewidth=0, zorder=2)
        for d in days:
            if d.day == 1 and pos[d] > 0:
                ax.axhline(pos[d] - 0.5, color=B.AXIS, lw=0.8, zorder=1)
        marks = sorted(d for d in highlight if d in pos)
        groups = []  # consecutive days share one label ("3–4 Dec") so they don't overprint
        for d in marks:
            if groups and pos[d] - pos[groups[-1][-1]] == 1:
                groups[-1].append(d)
            else:
                groups.append([d])
        for g in groups:
            text = f"{g[0].day}–{g[-1].day} {g[-1]:%b}" if len(g) > 1 else f"{g[0].day} {g[0]:%b}"
            ax.text(24.15, (pos[g[0]] + pos[g[-1]]) / 2, text, fontsize=8.5, color=B.INK_2, va="center", ha="left",
                    clip_on=False)
        _hours_axis(ax, 12, 24, 2)
        ax.set_ylim(n - 0.5, -0.5)
        ax.set_yticks([pos[d] for d in ticks])
        ax.set_yticklabels([f"{d.day} {d:%b}" for d in ticks])
        ax.grid(axis="y", visible=False)
        s = stats[lab] = timing_summary(tb_daily[tb_daily["tb_label"] == lab])
        ax.set_title(lab, loc="left", fontsize=11.5, color=B.INK, pad=34, family=B.title_family())
        ax.text(0.0, 1.01, f"Of its actual discharge after midday, {s['mid_dis_in_share']:.0%} landed inside PD's window, "
                f"{s['mid_dis_before_share']:.0%} before\nit started and {s['mid_dis_after_share']:.0%} after it ended. "
                f"None landed inside on {s['mid_days_none_in']} of {s['mid_days_compared']} days.",
                transform=ax.transAxes, ha="left", va="bottom", fontsize=9.5, color=B.INK_2, linespacing=1.4)
    handles = [Patch(facecolor=band, label="Where TB's discharge should land, as seen at midday with PD"),
               Patch(facecolor=B.ACTUAL, label="Where TB's discharge actually landed (5-minute intervals)")]
    axes[0].legend(handles=handles, loc="lower left", bbox_to_anchor=(0, 1 + 0.72 / (n * row_h)), ncol=2, fontsize=10)
    s2 = stats[f"TB{hours[0]:g}"]
    _header(fig, f"Only {s2['mid_dis_in_share']:.0%} of TB{hours[0]:g}'s afternoon and evening discharge landed where PD "
                 "put it at midday",
            "Each row is a day, from 12pm to midnight. Green: where TB's discharge would fall, judged at midday from the "
            "morning's actual prices and the last PD run\npublished before 12pm (a run of PD half-hours at the same price "
            "counts whole). Black: the 5-minute intervals the actual TB discharged in. "
            f"{period}.", size=11)
    _footer(fig, SOURCE + " Before 12pm both views use actual prices, so only the rest of the day is compared. "
            "Daily values in tb_daily.csv (mid_* columns).")
    return _save(fig, out)


def plot_day_ahead_peaks(table: pd.DataFrame, out: Path, period: str, highlight: list[dt.date], counts: dict) -> Path:
    plt = _plt()
    from matplotlib.ticker import FixedLocator, NullLocator

    d = table.dropna(subset=["pd_peak_da1600", "real_peak"]).sort_values("day")
    fig, ax = plt.subplots(figsize=(12.5, 6.2))
    fig.subplots_adjust(left=0.08, right=0.97, top=0.71, bottom=0.12)
    x = pd.to_datetime(d["day"])
    floor = 30.0
    pdv = d["pd_peak_da1600"].clip(lower=floor)
    act = d["real_peak"].clip(lower=floor)
    ax.vlines(x, np.minimum(pdv, act), np.maximum(pdv, act), color=B.AXIS, lw=1.6, zorder=1)
    ax.scatter(x, pdv, s=36, color=B.PD_DAY_BEFORE, edgecolor="white", linewidth=1.2, zorder=3,
               label="Highest half-hour in the PD run published by 4pm the day before")
    ax.scatter(x, act, s=36, color=B.ACTUAL, edgecolor="white", linewidth=1.2, zorder=4, label="Highest half-hour that actually happened")
    ax.set_yscale("log")
    ticks = [50, 100, 300, 1000, 3000, 10000, 30000]
    ax.yaxis.set_major_locator(FixedLocator(ticks))
    ax.yaxis.set_minor_locator(NullLocator())
    _money_axis(ax)
    ax.set_ylim(floor, 40000)
    ax.set_ylabel("$/MWh (log scale)")
    marks = sorted(h for h in highlight if not d[d["day"] == h].empty)
    for i, hd in enumerate(marks):
        r = d[d["day"] == hd]
        # neighbours within 3 days: push the earlier label left and the later one right so they don't collide
        near_next = i + 1 < len(marks) and (marks[i + 1] - hd).days <= 3
        near_prev = i > 0 and (hd - marks[i - 1]).days <= 3
        ha, dx = ("right", -5) if near_next else ("left", 5) if near_prev else ("center", 0)
        ax.annotate(f"{hd.day} {hd:%b}", (pd.Timestamp(hd), float(pdv[r.index[0]])), xytext=(dx, 9), textcoords="offset points",
                    ha=ha, fontsize=9.5, color=B.INK)
    import matplotlib.dates as mdates

    ax.xaxis.set_major_locator(mdates.MonthLocator())
    ax.xaxis.set_minor_locator(mdates.WeekdayLocator(byweekday=0))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
    ax.grid(axis="x", which="major", visible=False)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.01), ncol=2, fontsize=10)
    lvl = counts["level"]
    _header(fig, f"The day before, PD showed a half-hour of ${lvl:,.0f}+ on {counts['days_pd_called']} days. "
                 f"It happened on {counts['days_called_and_happened']}.",
            f"Each day's highest half-hour price as PD saw it at 4pm the day before, and as it turned out. {period}.\n"
            "PD regularly shows prices at the market cap for the next day. Traders have to plan charging around that signal, "
            "and most of the time it doesn't eventuate.")
    _footer(fig)
    return _save(fig, out)


def _date_axis(ax, days: pd.Series) -> None:
    import matplotlib.dates as mdates
    from matplotlib.ticker import FuncFormatter

    span = (days.max() - days.min()).days + 1
    if span > 45:
        ax.xaxis.set_major_locator(mdates.MonthLocator())
        ax.xaxis.set_minor_locator(mdates.WeekdayLocator(byweekday=0))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
    else:
        ax.xaxis.set_major_locator(mdates.DayLocator(bymonthday=[1, 8, 15, 22, 29]))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{mdates.num2date(v).day} {mdates.num2date(v):%b}"))
    ax.set_xlim(days.min() - pd.Timedelta(days=1), days.max() + pd.Timedelta(days=1))
    ax.grid(axis="x", which="major", visible=False)


def plot_charge_end_view(ce: pd.DataFrame, assets: list, out: Path, period: str, rte: float) -> Path:
    """Per battery and day: PD's best evening hours in the run published when charging finished, the best evening
    hours that came, and the evening price the charge needed to break even."""
    plt = _plt()
    from matplotlib.lines import Line2D
    from matplotlib.ticker import FixedLocator, NullLocator

    have = [a for a in assets if (ce["asset"] == a.name).any()]
    fig_h = 2.75 + 3.4 * len(have)
    fig, axes = plt.subplots(len(have), 1, figsize=(12.5, fig_h), squeeze=False, sharex=True)
    axes = axes[:, 0]
    fig.subplots_adjust(left=0.08, right=0.97, top=1 - 2.75 / fig_h, bottom=0.75 / fig_h, hspace=0.3)
    floor, ceil = 20.0, 40000.0
    all_days = pd.to_datetime(ce["day"])
    be_all = ce["breakeven"][ce["breakeven"] > floor]
    lo = max(floor, min(float(ce[["pd_best", "actual_best"]].min().min()), float(be_all.min()) if len(be_all) else ceil) * 0.85)
    head = []
    for ax, a in zip(axes, have):
        g = ce[ce["asset"] == a.name].assign(day=lambda x: pd.to_datetime(x["day"])).sort_values("day")
        x = g["day"]
        pdv, act = g["pd_best"].clip(floor, ceil), g["actual_best"].clip(floor, ceil)
        lost = g["half_lost"].astype(bool).to_numpy()
        for sel, colour, lw in ((~lost, B.AXIS, 1.6), (lost, B.AMARANTH, 2.4)):
            ax.vlines(x[sel], np.minimum(pdv, act)[sel], np.maximum(pdv, act)[sel], color=colour, lw=lw, zorder=1)
        be = g["breakeven"].where(g["breakeven"] > floor)
        ax.scatter(x, be, marker="_", s=90, color=B.INK_3, linewidths=1.8, zorder=2)
        ax.scatter(x, pdv, s=40, color=B.PD_ON_DAY, edgecolor="white", linewidth=1.2, zorder=3)
        ax.scatter(x, act, s=40, color=B.ACTUAL, edgecolor="white", linewidth=1.2, zorder=4)
        ax.set_yscale("log")
        ticks = [t for t in (20, 50, 100, 300, 1000, 3000, 10000, 30000) if lo * 0.9 <= t <= ceil]
        ax.yaxis.set_major_locator(FixedLocator(ticks))
        ax.yaxis.set_minor_locator(NullLocator())
        _money_axis(ax)
        ax.set_ylim(lo * 0.9, max(1000.0, float(pdv.max()) * 1.6))
        ax.set_ylabel("$/MWh (log scale)")
        _date_axis(ax, all_days)
        n, above = len(g), int(g["pd_above"].sum())
        med = float(g["charge_end_h"].median())
        ax.set_title(f"{a.name}: its best {a.tb_hours:g} hours of the evening", loc="left", fontsize=11.5, color=B.INK,
                     pad=26, family=B.title_family())
        ax.text(0.0, 1.02, f"90% of charging done by {_clock(round(med * 12) / 12)} on the median day · PD higher than "
                f"what came on {above} of {n} days, by a median of {money(g['overstatement'].median())}/MWh · at least "
                f"half the margin didn't arrive on {int(lost.sum())} days (red)", transform=ax.transAxes, ha="left",
                va="bottom", fontsize=9.5, color=B.INK_2)
        head.append(f"{above} of {n} days ({a.name})")
    handles = [
        Line2D([], [], marker="o", ls="", markersize=7, markerfacecolor=B.PD_ON_DAY, markeredgecolor="white",
               label="PD's best hours of the evening, in the run published when charging was done"),
        Line2D([], [], marker="o", ls="", markersize=7, markerfacecolor=B.ACTUAL, markeredgecolor="white",
               label="The best hours that came (hindsight)"),
        Line2D([], [], marker="_", ls="", markersize=12, markeredgewidth=1.8, color=B.INK_3,
               label=f"Break-even for the charge (charge price ÷ {rte:.0%})"),
        Line2D([], [], color=B.AMARANTH, lw=2.4, label="At least half of PD's margin over break-even didn't arrive"),
    ]
    axes[0].legend(handles=handles, loc="lower left", bbox_to_anchor=(0, 1.2), ncol=2, fontsize=10)
    _header(fig, f"When charging was done, PD overstated the evening on {', '.join(head)}",
            "Each day, for each battery: the PD run published when it had done 90% of its daytime charging, and PD's best "
            "hours (2 for WSB, 4 for Orana) from then to\nmidnight, against the same hours of actual prices: the best the "
            f"battery could have done in hindsight. So this measures PD, not trading. {period}.", size=11)
    _footer(fig, SOURCE + " Charging from SCADA, 9:30am–6pm. Values below $20 drawn at $20; break-even below $20 not drawn. "
            "Daily values in charge_end_daily.csv.")
    return _save(fig, out)


# ---------------------------------------------------------------------------------- exhibit 3: challenging days

def _start(unit: pd.DataFrame) -> np.ndarray:
    """MW each interval ramps from: the previous target (``start_mw``), else the measured INITIALMW."""
    return (unit["start_mw"] if "start_mw" in unit else unit["initial_mw"]).to_numpy(dtype=float)


def _segments(unit: pd.DataFrame, day: dt.date) -> tuple[np.ndarray, np.ndarray]:
    """Linear-ramp MW path: (interval start, start MW) -> (interval end, target MW) for every interval."""
    end = _hours(unit["interval_end"], day)
    xs = np.column_stack([end - 5 / 60, end]).ravel()
    ys = np.column_stack([_start(unit), unit["target_mw"].to_numpy()]).ravel()
    return xs, ys


def plot_day_card(day: dt.date, real5: pd.Series, pd_views: dict[str, pd.Series], path: pd.DataFrame,
                  charge_end: pd.DataFrame, dispatch: pd.DataFrame, assets: list, kpi: dict, out: Path) -> Path:
    """One page per day: what PD expected vs what happened, how PD's view of the rest of the day moved run by run
    against when each battery finished charging, and what the batteries were dispatched to do.

    ``pd_views``: label -> half-hour PD prices (index = half-hour end) for the part of the day each run covered.
    ``path``: :func:`pdreal.evidence.pd_path` for the day. ``charge_end``: that day's
    :func:`pdreal.evidence.charge_end_view` rows (one per battery; may be empty).
    """
    plt = _plt()
    from matplotlib.lines import Line2D
    from matplotlib.ticker import FixedLocator, NullLocator

    lo = pd.Timestamp(day)
    hi = lo + pd.Timedelta(days=1)
    s5 = real5[(real5.index > lo) & (real5.index <= hi)]
    real30 = s5.groupby(s5.index.ceil("30min")).mean()
    ends = {r["asset"]: r for _, r in charge_end.iterrows()} if len(charge_end) else {}

    fig, axes = plt.subplots(3, 1, figsize=(12.5, 13.5), sharex=True, gridspec_kw={"height_ratios": [1.15, 1, 0.9]})
    fig.subplots_adjust(left=0.08, right=0.97, top=0.80, bottom=0.06, hspace=0.38)

    # A: PD vs actual, half-hourly, with a capped axis so the actual stays readable.
    ax = axes[0]
    cap_top = max(300.0, 1.6 * float(real30.max()))
    cap_top = float(np.ceil(cap_top / 100) * 100)
    lows = [float(real30.min())] + [float(v.min()) for v in pd_views.values() if len(v)]
    cap_bot = min(0.0, max(-1100.0, 1.15 * min(lows)))
    colours = [B.PD_DAY_BEFORE, B.PD_ON_DAY, B.JADE]
    any_over = False
    for (label, ser), colour in zip(pd_views.items(), colours):
        if ser.empty:
            continue
        xh = _hours(ser.index, day)
        over = ser.to_numpy() > cap_top
        if over.any():
            any_over = True
            label = f"{label} (peaks at {money(ser.max())}, off the scale)"
            ax.scatter(xh[over] - 0.25, np.full(over.sum(), cap_top), marker="^", s=22, color=colour, zorder=3, clip_on=False)
        _hh_step(ax, xh, np.clip(ser.to_numpy(), cap_bot, cap_top), color=colour, lw=2, label=label, zorder=2)
    _hh_step(ax, _hours(real30.index, day), real30.to_numpy(), color=B.ACTUAL, lw=2.4, label="Actual (half-hour average)", zorder=4)
    ax.set_ylim(cap_bot, cap_top * 1.04)
    ax.axhline(0, color=B.AXIS, lw=0.8, zorder=1)
    _money_axis(ax)
    ax.set_ylabel("$/MWh")
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), fontsize=9.5, ncol=3 if not any_over else 2)
    if any_over:
        ax.text(1.0, 1.01, "Triangles: PD half-hours above the axis", transform=ax.transAxes, ha="right", va="bottom",
                fontsize=9, color=B.INK_2)
    ax.set_title("What pre-dispatch expected vs what happened (half-hourly)", loc="left", fontsize=11.5, color=B.INK,
                 pad=48, family=B.title_family())

    # B: as the day went on, run by run: PD's highest half-hour still to come vs what actually came, and when each
    # battery finished charging.
    ax = axes[1]
    floor = 30.0
    end_handles = []
    if len(path):
        xh = _hours(path["published"], day)
        pdp, act = path["pd_peak"].clip(lower=floor).to_numpy(), path["actual_peak"].clip(lower=floor).to_numpy()
        ax.step(xh, pdp, where="post", color=B.PD_ON_DAY, lw=2, zorder=3)
        ax.step(xh, act, where="post", color=B.ACTUAL, lw=2.2, zorder=4)
        ax.set_yscale("log")
        top = max(1000.0, float(pdp.max()) * 1.8)
        ticks = [t for t in (30, 100, 300, 1000, 3000, 10000, 30000) if t <= top]
        ax.yaxis.set_major_locator(FixedLocator(ticks))
        ax.yaxis.set_minor_locator(NullLocator())
        ax.set_ylim(floor * 0.9, top)
        _money_axis(ax)
    for a in assets:
        r = ends.get(a.name)
        if r is None:
            continue
        colour = B.ASSET_COLOURS.get(a.name, B.JADE)
        x_end = float(r["charge_end_h"])
        for a_ in (axes[1], axes[2]):
            a_.axvline(x_end, color=colour, ls=(0, (6, 4)), lw=1.5, zorder=2)
        end_handles.append(Line2D([], [], color=colour, ls=(0, (6, 4)), lw=1.5,
                                  label=f"{a.name}: 90% of its charging done ({_clock(x_end)})"))
    ax.set_ylabel("$/MWh (log scale)")
    handles = [Line2D([], [], color=B.PD_ON_DAY, lw=2, label="Highest half-hour still to come, in each PD run"),
               Line2D([], [], color=B.ACTUAL, lw=2.2, label="Highest half-hour still to come, as it turned out"),
               *end_handles]
    ax.legend(handles=handles, loc="lower left", bbox_to_anchor=(0, 1.0), fontsize=9.5, ncol=2)
    ax.set_title("As the day went on: the rest of the day as each PD run showed it (by publish time), and as it came",
                 loc="left", fontsize=11.5, color=B.INK, pad=44, family=B.title_family())

    # C: dispatch path (linear ramp from initial MW to target)
    ax = axes[2]
    for a in assets:
        unit = dispatch[(dispatch["duid"] == a.duid) & (dispatch["interval_end"] > lo) & (dispatch["interval_end"] <= hi)]
        if unit.empty:
            continue
        xs, ys = _segments(unit, day)
        ax.plot(xs, ys, color=B.ASSET_COLOURS.get(a.name, B.JADE), lw=1.6, label=f"{a.name} ({a.duid})", zorder=3)
    ax.axhline(0, color=B.AXIS, lw=0.8, zorder=1)
    ax.set_ylabel("MW (+ discharging, − charging)")
    ax.legend(loc="upper left", fontsize=9.5, ncol=2)
    _panel_title(ax, "What the batteries were dispatched to do (dashed: 90% of the day's charging done)")
    _hours_axis(ax)

    cap = kpi.get("captured", {})
    cap_txt = ", ".join(f"{k} {money(v['captured'])} on {v['dis_mwh']:,.0f} MWh discharged" for k, v in cap.items())
    title = (f"{day_label(day)}: PD showed up to {money(kpi['pd_peak_da'])} the day before. "
             f"The highest half-hour was {money(kpi['real_peak'])}.")
    gave = kpi.get("pd_gave_up")
    gave_txt = (f" It fell below $1,000 for good in the run published at {_clock(_hours([gave], day)[0])}."
                if gave is not None and pd.notna(gave) else "")
    end_txt = "; ".join(
        f"{a.name} ({_clock(float(r['charge_end_h']))}, best {a.tb_hours:g}h) {money(r['pd_best'])} in PD, "
        f"{money(r['actual_best'])} came" for a in assets if (r := ends.get(a.name)) is not None)
    sub = (f"PD's highest half-hour for the rest of the day: {money(kpi['pd_peak_1100'])} at 11am, "
           f"{money(kpi['pd_peak_1600'])} at 4pm.{gave_txt}\n"
           + (f"The evening when charging was done: {end_txt}.\n" if end_txt else "")
           + f"TB2 {money(kpi['tb2'])}, TB4 {money(kpi['tb4'])}. Realised spread on the energy cycled (SCADA, 9:30am–"
           f"9:30am): {cap_txt}.")
    _header(fig, title, sub, size=12)
    _footer(fig)
    return _save(fig, out)


def ramp_window(day: dt.date, real5: pd.Series, dispatch: pd.DataFrame, duids: list[str], width_h: float = 2.0) -> tuple[pd.Timestamp, pd.Timestamp]:
    """The ``width_h`` window (starting on a half-hour, within the calendar day) where the ramp cost the batteries in
    ``duids`` most in total; if the ramp only helped that day, the window where it helped most.

    Summing over the whole window (rather than centring on the single worst interval) keeps the choice stable: a
    small change to one interval can't move the window."""
    lo = pd.Timestamp(day)
    hi = lo + pd.Timedelta(days=1)
    d = dispatch[dispatch["duid"].isin(duids) & (dispatch["interval_end"] > lo) & (dispatch["interval_end"] <= hi)].copy()
    d["price"] = real5.reindex(pd.DatetimeIndex(d["interval_end"])).to_numpy()
    d["value"] = d["price"] * (_start(d) - d["target_mw"])  # negative = cost (x 24 = $)
    v = d.groupby("interval_end")["value"].sum()
    width = pd.Timedelta(hours=width_h)
    starts = pd.date_range(lo, hi - width, freq="30min")
    totals = pd.Series([v[(v.index > s) & (v.index <= s + width)].sum() for s in starts], index=starts)
    start = totals.idxmin() if totals.min() < 0 else totals.idxmax()
    return start, start + width


def plot_ramp_zoom(day: dt.date, start: pd.Timestamp, end: pd.Timestamp, real5: pd.Series, dispatch: pd.DataFrame,
                   assets: list, out: Path) -> tuple[Path, dict]:
    """Close-up: 5-minute prices and each unit's linear-ramp path, shading energy the ramp cleared against the unit."""
    plt = _plt()
    from matplotlib.patches import Polygon

    p5 = real5[(real5.index > start) & (real5.index <= end)]
    fig, axes = plt.subplots(2, 1, figsize=(12.5, 10.5), sharex=True, gridspec_kw={"height_ratios": [1, 1.3]})
    fig.subplots_adjust(left=0.09, right=0.97, top=0.82, bottom=0.07, hspace=0.5)
    xh = _hours(p5.index, day)
    neg = p5.to_numpy() < 0
    for a_ in axes:  # light bands mark the negative-price intervals in both panels
        for x1 in xh[neg]:
            a_.axvspan(x1 - 5 / 60, x1, color=B.AZURE, alpha=0.10, lw=0, zorder=0)
    ax = axes[0]
    ax.bar(xh - 2.5 / 60, p5.to_numpy(), width=4.2 / 60, color=B.INK_3, zorder=2)
    ax.axhline(0, color=B.AXIS, lw=0.8)
    _money_axis(ax)
    ax.set_ylabel("$/MWh")
    ax.grid(axis="x", visible=False)
    _panel_title(ax, "5-minute price (blue bands: negative-price intervals)")

    ax = axes[1]
    costs = {}
    styles = {  # how each interval's gap between the ramp and the target is shaded
        "missed": dict(facecolor=B.AMARANTH, alpha=0.5, edgecolor="none"),
        "extra": dict(facecolor="none", hatch="////", edgecolor=B.AMARANTH, linewidth=0),
        "helped": dict(facecolor=B.AXIS, alpha=0.8, edgecolor="none"),
    }
    for a in assets:
        unit = dispatch[(dispatch["duid"] == a.duid) & (dispatch["interval_end"] > start) & (dispatch["interval_end"] <= end)]
        if unit.empty:
            continue
        colour = B.ASSET_COLOURS.get(a.name, B.JADE)
        xs, ys = _segments(unit, day)
        ax.plot(xs, ys, color=colour, lw=2, label=f"{a.name} ({a.duid})", zorder=3)
        price = real5.reindex(pd.DatetimeIndex(unit["interval_end"])).to_numpy()
        s0, tgt = _start(unit), unit["target_mw"].to_numpy()
        e = _hours(unit["interval_end"], day)
        value = price * (s0 - tgt) / 2 / 12
        costs[a.name] = float(value.sum())
        for x1, i0, t1, v in zip(e, s0, tgt, value):
            if abs(v) <= 1:
                continue
            # "missed": the ramp delivered less than the target in the target's direction (ramping up, or through
            # zero); "extra": it delivered more (ramping down towards a smaller target).
            missed = abs(t1) > abs(i0) or i0 * t1 < 0
            kind = "helped" if v > 0 else ("missed" if missed else "extra")
            ax.add_patch(Polygon([(x1 - 5 / 60, i0), (x1, t1), (x1 - 5 / 60, t1)], closed=True, zorder=2, **styles[kind]))
    for kind, label in (("missed", "Cost: energy missed while ramping, at a good price"),
                        ("extra", "Cost: extra energy delivered while ramping, at a bad price"),
                        ("helped", "Ramping helped (missed at a bad price, or extra at a good price)")):
        ax.add_patch(Polygon([(0, 0)], label=label, **styles[kind]))
    ax.axhline(0, color=B.AXIS, lw=0.8)
    ax.set_ylabel("MW (+ discharging, − charging)")
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), fontsize=9.5, ncol=2)
    ax.set_title("Dispatch path: each interval ramps in a straight line from the previous target to the new one", loc="left",
                 fontsize=11.5, color=B.INK, pad=56, family=B.title_family())
    h0, h1 = _hours([start], day)[0], _hours([end], day)[0]
    _hours_axis(ax, h0, h1, 0.25)
    ax.set_xticklabels([_clock(t) for t in ax.get_xticks()], fontsize=9)

    cost_txt = " and ".join(f"{k} {money(v)}" for k, v in costs.items())
    lost = [f"{k} {money(-v)}" for k, v in costs.items() if v < 0]
    when = f"{day_label(day)}, {_clock(h0)}–{_clock(h1)}"
    _header(fig, f"{when}: the 5-minute ramp cost {' and '.join(lost)}" if lost else f"{when}: what the 5-minute ramp was worth",
            "Each 5 minutes a unit ramps in a straight line from its previous dispatch target to the new one, so part of every "
            "change of output lands\nin an interval at a price the unit didn't plan for. Shaded triangles: the energy between "
            "the ramp and the target in each interval.\n"
            f"Over this window the ramp was worth {cost_txt} (negative = cost).")
    _footer(fig, SOURCE + " Dispatch targets from DISPATCHLOAD (TOTALCLEARED).")
    return _save(fig, out), costs
