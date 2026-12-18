import datetime as dt

import numpy as np
import pandas as pd

from pdreal.evidence_charts import ramp_window

DAY = dt.date(2026, 9, 15)


def _case():
    lo = pd.Timestamp(DAY)
    ends = pd.date_range(lo + pd.Timedelta(minutes=5), lo + pd.Timedelta(days=1), freq="5min")
    target = np.zeros(len(ends))
    price = np.zeros(len(ends))
    # 2pm-4pm: the unit steps 0 -> 100 MW every other interval at $100 (12 x a $10,000-weighted cost) and back at $0.
    block = (ends > lo + pd.Timedelta(hours=14)) & (ends <= lo + pd.Timedelta(hours=16))
    idx = np.flatnonzero(block)
    target[idx[::2]] = 100.0
    price[idx[::2]] = 100.0
    # 8pm: one bigger single step, 0 -> 100 MW at $1,000 (a $100,000-weighted cost), but less in total than the block.
    k = int(np.flatnonzero(ends == lo + pd.Timedelta(hours=20, minutes=5))[0])
    target[k], price[k] = 100.0, 1000.0
    start = np.concatenate([[0.0], target[:-1]])
    dispatch = pd.DataFrame({"duid": "U1", "interval_end": ends, "initial_mw": start, "start_mw": start, "target_mw": target})
    return pd.Series(price, index=ends), dispatch


def test_ramp_window_is_the_two_hours_that_cost_most_in_total_not_the_worst_single_interval():
    real5, dispatch = _case()
    s, e = ramp_window(DAY, real5, dispatch, ["U1"])
    assert (s, e) == (pd.Timestamp("2026-09-15 14:00"), pd.Timestamp("2026-09-15 16:00"))


def test_ramp_window_shows_where_the_ramp_helped_most_when_it_never_cost():
    real5, dispatch = _case()
    s, e = ramp_window(DAY, -real5, dispatch, ["U1"])  # flip prices: every move now helps
    assert (s, e) == (pd.Timestamp("2026-09-15 14:00"), pd.Timestamp("2026-09-15 16:00"))
