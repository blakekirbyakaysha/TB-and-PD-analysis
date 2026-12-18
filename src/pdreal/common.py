"""Shared building blocks: assets, the operating day, outages, 5-minute slicing and captured spread."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

FIVE = pd.Timedelta(minutes=5)


class Excluded(Exception):
    """A day (or asset-day) that cannot be evaluated; ``args[0]`` is the reason code."""


@dataclass(frozen=True)
class Asset:
    """A battery: ``mw``/``mwh`` is the capacity the comparison with TB uses; ``tb_hours`` picks TB2 or TB4."""

    name: str
    duid: str
    mw: float
    mwh: float
    tb_hours: float

    @property
    def tb_label(self) -> str:
        return f"TB{self.tb_hours:g}"


ASSET_COLUMNS = ("name", "duid", "mw", "mwh", "tb_hours")


def load_assets(path) -> list[Asset]:
    """Assets from a CSV with columns name, duid, mw, mwh, tb_hours (extra columns such as a note are ignored)."""
    t = pd.read_csv(path)
    missing = [c for c in ASSET_COLUMNS if c not in t.columns]
    if missing:
        raise ValueError(f"{path}: missing columns {missing}")
    assets = [Asset(str(r.name), str(r.duid), float(r.mw), float(r.mwh), float(r.tb_hours)) for r in t.itertuples()]
    for a in assets:
        if a.mw <= 0 or a.mwh <= 0 or a.tb_hours not in (2, 4):
            raise ValueError(f"{path}: {a.name} needs positive mw/mwh and tb_hours 2 or 4")
    return assets


@dataclass(frozen=True)
class OpDay:
    """Operating day: (day + start_hour, day + 1 + start_hour], interval-ending."""

    start_hour: float = 9.5

    def bounds(self, day: dt.date) -> tuple[pd.Timestamp, pd.Timestamp]:
        lo = pd.Timestamp(day) + pd.Timedelta(hours=self.start_hour)
        return lo, lo + pd.Timedelta(days=1)


OUTAGE_COLUMNS = ("asset", "first_op_day", "last_op_day", "note")


def outage_days(outages: pd.DataFrame | None, asset_name: str) -> dict[dt.date, str]:
    """Operating days to leave out for one asset -> reason. Raises on a malformed outage table."""
    if outages is None or outages.empty:
        return {}
    missing = [c for c in OUTAGE_COLUMNS if c not in outages.columns]
    if missing:
        raise ValueError(f"outages table is missing columns {missing}")
    out: dict[dt.date, str] = {}
    for o in outages[outages["asset"] == asset_name].itertuples():
        first, last = pd.Timestamp(o.first_op_day).date(), pd.Timestamp(o.last_op_day).date()
        if last < first:
            raise ValueError(f"outage for {asset_name} ends ({last}) before it starts ({first})")
        d = first
        while d <= last:
            out[d] = f"outage: {o.note}"
            d += dt.timedelta(days=1)
    return out


def slice5(series: pd.Series, lo: pd.Timestamp, hi: pd.Timestamp, what: str) -> pd.Series:
    """The 5-minute values in (lo, hi], requiring a complete, null-free grid."""
    s = series[(series.index > lo) & (series.index <= hi)]
    expected = int((hi - lo) / FIVE)
    if len(s) != expected or s.isna().any():
        raise Excluded(f"{what}_incomplete:{len(s)}_of_{expected}")
    return s


def interval_mw(scada: pd.Series) -> pd.Series:
    """Average MW over each 5-minute interval from start-of-interval SCADA readings.

    SCADAVALUE at interval-ending time t is the reading at t - 5 min; the next row's value is
    the reading at t. The interval average is taken as the mean of the two (trapezoid).
    """
    full = pd.date_range(scada.index.min(), scada.index.max(), freq="5min")
    s = scada.reindex(full)
    return ((s + s.shift(-1)) / 2).rename(scada.name)


def captured(mw5: np.ndarray, price5: np.ndarray) -> dict:
    """Energy, $ value and volume-weighted discharge and charge prices over a run of 5-minute intervals.

    ``actual_captured`` is the spread on the energy actually cycled. It ignores how much was cycled, so a battery
    that discharges a little at the very top of a spike can show a spread above TB.
    """
    dis = np.clip(mw5, 0, None)
    chg = np.clip(-mw5, 0, None)
    out = {"dis_mwh": float(dis.sum() / 12), "chg_mwh": float(chg.sum() / 12),
           "dis_value": float(dis @ price5 / 12), "chg_value": float(chg @ price5 / 12)}
    if dis.sum() <= 1e-9 or chg.sum() <= 1e-9:
        out.update(actual_dis_vwap=np.nan, actual_chg_vwap=np.nan, actual_captured=np.nan)
        return out
    d = float((dis * price5).sum() / dis.sum())
    c = float((chg * price5).sum() / chg.sum())
    out.update(actual_dis_vwap=d, actual_chg_vwap=c, actual_captured=d - c)
    return out
