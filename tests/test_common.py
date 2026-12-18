import argparse
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from pdreal.cli import _month
from pdreal.common import Asset, Excluded, OpDay, captured, interval_mw, load_assets, outage_days, slice5
from pdreal.evidence import pd_vs_actual, realised_half_hours
from tests.helpers import real5_from_hh


def _outages(**over):
    row = {"asset": "WSB", "first_op_day": "2026-09-01", "last_op_day": "2026-09-02", "note": "unavailable"}
    row.update(over)
    return pd.DataFrame([row, {"asset": "Orana", "first_op_day": "2026-11-16", "last_op_day": "2026-11-16", "note": "x"}])


def test_outage_days_expands_inclusive_range_per_asset():
    got = outage_days(_outages(), "WSB")
    assert sorted(got) == [dt.date(2026, 9, 1), dt.date(2026, 9, 2)]
    assert got[dt.date(2026, 9, 1)] == "outage: unavailable"
    assert list(outage_days(_outages(), "Orana")) == [dt.date(2026, 11, 16)]
    assert outage_days(_outages(), "Other") == {}
    assert outage_days(None, "WSB") == {}


def test_outage_days_rejects_bad_tables():
    with pytest.raises(ValueError, match="before it starts"):
        outage_days(_outages(last_op_day="2026-08-30"), "WSB")
    with pytest.raises(ValueError, match="missing columns"):
        outage_days(_outages().drop(columns="note"), "WSB")


def test_op_day_bounds_run_930_to_930():
    lo, hi = OpDay(9.5).bounds(dt.date(2026, 12, 4))
    assert (lo, hi) == (pd.Timestamp("2026-12-04 09:30"), pd.Timestamp("2026-12-05 09:30"))


def test_slice5_requires_a_complete_grid():
    s = real5_from_hh(dt.date(2026, 9, 1), [50.0] * 48)
    lo = pd.Timestamp("2026-09-01")
    assert len(slice5(s, lo, lo + pd.Timedelta(days=1), "realised")) == 288
    with pytest.raises(Excluded, match="realised_incomplete:287_of_288"):
        slice5(s.drop(s.index[10]), lo, lo + pd.Timedelta(days=1), "realised")


def test_interval_mw_is_trapezoid_of_start_readings():
    idx = pd.date_range("2026-11-10 00:05", periods=4, freq="5min")
    s = pd.Series([0.0, 100.0, 100.0, 0.0], index=idx, name="X")
    mw = interval_mw(s)
    assert list(mw.iloc[:3]) == [50.0, 100.0, 50.0]
    assert np.isnan(mw.iloc[3])  # no closing reading for the last interval


def test_captured_is_volume_weighted():
    mw = np.array([-100.0, -50.0, 100.0, 50.0])
    p = np.array([10.0, 40.0, 200.0, 50.0])
    out = captured(mw, p)
    assert out["actual_chg_vwap"] == pytest.approx((100 * 10 + 50 * 40) / 150)
    assert out["actual_dis_vwap"] == pytest.approx((100 * 200 + 50 * 50) / 150)
    assert out["dis_mwh"] == pytest.approx(150 / 12)
    assert out["dis_value"] == pytest.approx((100 * 200 + 50 * 50) / 12)
    assert out["chg_value"] == pytest.approx((100 * 10 + 50 * 40) / 12)


def test_pd_vs_actual_measures_hours_ahead_and_drops_late_runs():
    day = dt.date(2026, 9, 1)
    real30 = realised_half_hours(real5_from_hh(day, [float(i) for i in range(48)]))
    t = pd.Timestamp("2026-09-01 18:00")
    pd_all = pd.DataFrame({
        "seqno": ["a", "b"], "target_end": [t, t], "rrp": [500.0, 20.0],
        "published": [pd.Timestamp("2026-09-01 06:00"), pd.Timestamp("2026-09-01 18:10")],  # b: after the target
    })
    got = pd_vs_actual(pd_all, real30, pd.Timestamp(day), pd.Timestamp(day) + pd.Timedelta(days=1))
    assert list(got["seqno"]) == ["a"]
    assert got["lead_h"].iloc[0] == pytest.approx(12.0)
    assert got["realised"].iloc[0] == pytest.approx(35.0)  # the half-hour ending 18:00 is index 35


def test_assets_load_from_config_and_are_validated(tmp_path):
    good = tmp_path / "assets.csv"
    good.write_text("name,duid,mw,mwh,tb_hours,note\nWSB,WTAHB1,850,1680,2,x\nOrana,ORABESS1,415,1660,4,y\n")
    assets = load_assets(good)
    assert assets[0] == Asset("WSB", "WTAHB1", 850.0, 1680.0, 2.0) and assets[1].tb_label == "TB4"
    bad = tmp_path / "bad.csv"
    bad.write_text("name,duid,mw,mwh,tb_hours\nX,X1,100,200,3\n")
    with pytest.raises(ValueError, match="tb_hours"):
        load_assets(bad)


def test_repo_asset_config_loads():
    from pathlib import Path

    names = [a.name for a in load_assets(Path(__file__).resolve().parents[1] / "config" / "assets.csv")]
    assert names == ["WSB", "Orana"]


def test_month_argument_gives_first_and_last_day():
    assert _month("2026-11") == (dt.date(2026, 11, 1), dt.date(2026, 11, 30))
    with pytest.raises(argparse.ArgumentTypeError):
        _month("Nov")
