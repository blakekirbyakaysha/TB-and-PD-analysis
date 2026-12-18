"""Synthetic-data builders shared by the tests."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd


def real5_from_hh(day: dt.date, hh_prices: list[float]) -> pd.Series:
    """288 5-minute prices (interval-ending) where each half-hour is constant."""
    assert len(hh_prices) == 48
    idx = pd.date_range(pd.Timestamp(day) + pd.Timedelta(minutes=5), periods=288, freq="5min")
    return pd.Series(np.repeat(np.asarray(hh_prices, dtype=float), 6), index=idx, name="rrp")
