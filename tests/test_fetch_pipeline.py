import datetime as dt
import re

import numpy as np
import pandas as pd
import pytest

from pdreal.client import (
    NemPointAuthError,
    NemPointClient,
    NemPointQueryError,
    parse_csv_response,
    validate_region,
)
from pdreal.common import Asset
from pdreal.fetch import fetch_pd_trading_days, fetch_realised, snapshot_run
from pdreal.pipeline import run_evidence


# ---------- client -----------------------------------------------------------------------

def test_html_login_page_is_an_auth_error():
    with pytest.raises(NemPointAuthError):
        parse_csv_response("<!DOCTYPE html><html>Login</html>")


def test_equals_prefixed_body_is_a_query_error():
    with pytest.raises(NemPointQueryError):
        parse_csv_response("=Table 'MMS.NOPE' doesn't exist")


def test_csv_parses_and_strips_header_whitespace():
    df = parse_csv_response("A , B\n1,2\n")
    assert list(df.columns) == ["A", "B"]


@pytest.mark.parametrize("bad", ["nsw1", "NSW", "NSW1' OR 1=1 --", "NSW12"])
def test_region_validation_rejects_anything_that_is_not_a_region_id(bad):
    with pytest.raises(ValueError):
        validate_region(bad)


def test_client_does_not_reveal_key_in_repr(monkeypatch):
    c = NemPointClient(api_key="SECRET123", session=object())
    assert "SECRET123" not in repr(c)


def test_missing_key_fails_loudly(monkeypatch):
    monkeypatch.delenv("NEMPOINT_API_KEY", raising=False)
    with pytest.raises(NemPointAuthError):
        NemPointClient(session=object())


# ---------- snapshot -> run mapping ---------------------------------------------------------

@pytest.mark.parametrize(
    "snap,seqno,run_start",
    [
        (dt.time(8, 0), "2026091508", dt.datetime(2026, 9, 15, 7, 30)),
        (dt.time(11, 0), "2026091514", dt.datetime(2026, 9, 15, 10, 30)),
        (dt.time(14, 0), "2026091520", dt.datetime(2026, 9, 15, 13, 30)),  # run 20 published 13:31 on 26 Nov (probe)
    ],
)
def test_snapshot_run_mapping(snap, seqno, run_start):
    ref = snapshot_run(dt.date(2026, 9, 15), snap)
    assert ref.seqno == seqno and ref.run_start == run_start


def test_snapshot_must_be_on_half_hour():
    with pytest.raises(ValueError):
        snapshot_run(dt.date(2026, 9, 15), dt.time(11, 15))


def test_snapshot_before_trading_day_start_is_rejected():
    with pytest.raises(ValueError):
        snapshot_run(dt.date(2026, 9, 15), dt.time(3, 30))


# ---------- end to end with a fake API ------------------------------------------------------

def _price(t: pd.Timestamp) -> float:
    """5-minute price by the hour the interval starts in: morning 200, midday -10, evening 300, else 50."""
    h = (t - pd.Timedelta(minutes=5)).hour
    if 6 <= h < 9:
        return 200.0
    if 11 <= h < 14:
        return -10.0
    if 17 <= h < 19:
        return 300.0
    return 50.0


def _target(t: pd.Timestamp) -> float:
    """Dispatch target: charge 100 MW over midday, discharge 100 MW over the evening."""
    h = (t - pd.Timedelta(minutes=5)).hour
    return -100.0 if 11 <= h < 14 else 100.0 if 17 <= h < 19 else 0.0


class FakeMarket:
    """Answers the SQL the evidence pipeline issues. PD always shows twice the actual half-hour price."""

    TS = r"'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)'"

    def __init__(self):
        self.sql = []

    def _grid(self, sql):
        lo, hi = re.findall(self.TS, sql)
        return pd.date_range(pd.Timestamp(lo) + pd.Timedelta(minutes=5), pd.Timestamp(hi), freq="5min")

    def query(self, sql):
        self.sql.append(sql)
        if "MMS.DISPATCHPRICE" in sql:
            idx = self._grid(sql)
            return pd.DataFrame({"SETTLEMENTDATE": idx.strftime("%Y-%m-%d %H:%M:%S"), "RRP": [_price(t) for t in idx]})
        if "MMS.DISPATCHLOAD" in sql or "MMS.DISPATCH_UNIT_SCADA" in sql:
            idx = self._grid(sql)
            tgt = np.array([_target(t) for t in idx])
            init = np.concatenate([[0.0], tgt[:-1]])  # each interval starts where the last target left it
            duids = re.findall(r"'([A-Z][A-Z0-9_]*)'", sql)
            stamps = idx.strftime("%Y-%m-%d %H:%M:%S")
            if "MMS.DISPATCH_UNIT_SCADA" in sql:  # SCADA = MW at the start of each interval
                return pd.concat([pd.DataFrame({"SETTLEMENTDATE": stamps, "DUID": d, "SCADAVALUE": init}) for d in duids],
                                 ignore_index=True)
            return pd.concat([pd.DataFrame({
                "SETTLEMENTDATE": stamps, "DUID": d, "INTERVENTION": 0,
                "INITIALMW": init, "TOTALCLEARED": tgt, "AVAILABILITY": 100.0}) for d in duids], ignore_index=True)
        assert "MMS.PREDISPATCHPRICE" in sql
        first, _ = re.findall(r"'(\d{10})'", sql)
        trading_day = pd.Timestamp(dt.datetime.strptime(first[:8], "%Y%m%d"))
        frames = []
        for pp in range(1, 49):
            run_start = trading_day + pd.Timedelta(hours=4) + (pp - 1) * pd.Timedelta(minutes=30)
            ends = pd.date_range(run_start + pd.Timedelta(minutes=30), periods=80, freq="30min")
            hh = [2 * np.mean([_price(e - pd.Timedelta(minutes=5 * k)) for k in range(6)]) for e in ends]
            frames.append(pd.DataFrame({
                "PREDISPATCHSEQNO": int(f"{trading_day:%Y%m%d}{pp:02d}"), "RUNNO": 1,
                "DATETIME": ends.strftime("%Y-%m-%d %H:%M:%S"), "RRP": hh,
                "LASTCHANGED": (run_start + pd.Timedelta(seconds=90)).strftime("%Y-%m-%d %H:%M:%S")}))
        return pd.concat(frames, ignore_index=True)


def test_run_evidence_end_to_end():
    d1, d3 = dt.date(2026, 9, 1), dt.date(2026, 9, 3)
    client = FakeMarket()
    assets = [Asset("WSB", "WTAHB1", 100.0, 400.0, 2), Asset("Orana", "ORABESS1", 100.0, 400.0, 4)]
    res = run_evidence(client, "NSW1", assets, d1, d3)

    assert res["exclusions"].empty
    tb = res["tb_daily"].set_index(["day", "tb_label"])
    # TB2: the 24 evening intervals at 300 against 24 of the midday intervals at -10.
    assert tb.loc[(d1, "TB2"), "tb"] == pytest.approx(310.0)
    # TB4: 24 x 300 + 24 x 200 against 36 x -10 + 12 x 50.
    assert tb.loc[(d1, "TB4"), "tb"] == pytest.approx(250.0 - 5.0)
    # Ramped TB2: the discharge block loses half an interval at 300 and gains half at 50; the charge block's
    # half-interval spill lands on another -10 interval, so it is unchanged.
    assert tb.loc[(d1, "TB2"), "tb_ramped"] == pytest.approx((300 * 23.5 + 50 * 0.5 + 240) / 24)
    # TB at midday: actual prices to 12:00, then the 11:30 PD run (twice the actual): evening 600, 12-2pm -20.
    assert tb.loc[(d1, "TB2"), "tb_midday"] == pytest.approx(600.0 + 20.0)
    # TB4: 24 x 600 + 24 x 200 (actual morning) against 24 x -20 + 12 x -10 + 12 x 50.
    assert tb.loc[(d1, "TB4"), "tb_midday"] == pytest.approx(400.0 - 0.0)
    # Timing: PD (twice actual) puts TB's discharge where it lands, 5-7pm; TB4's morning picks are before noon.
    for lab in ("TB2", "TB4"):
        r = tb.loc[(d1, lab)]
        assert r["mid_pd_window"] == "17:00-19:00" and r["mid_act_span"] == "17:00-19:00"
        assert (r["mid_dis_in"], r["mid_dis_before"], r["mid_dis_after"]) == (24, 0, 0)
    assert set(res["tb_timing"]) == {d1, dt.date(2026, 9, 2), d3}

    ramp = res["ramp_daily"]
    assert len(ramp) == 6
    # Each day: start charging at -10, stop at 50, start discharging at 300, stop at 50; 100 MW, 1/24 h each.
    assert ramp["ramp_value"].to_numpy() == pytest.approx(np.full(6, (-10 * 100 - 50 * 100 - 300 * 100 + 50 * 100) / 24))
    assert ramp["start_offset_value"].to_numpy() == pytest.approx(np.zeros(6))  # the fake unit always hits its target

    # Realised (SCADA): 2 h of discharge and 3 h of charge at 100 MW, each with a half-interval ramp at both ends.
    real = res["realised_daily"]
    assert real["dis_mwh"].to_numpy() == pytest.approx(np.full(6, 200.0))
    assert real["chg_mwh"].to_numpy() == pytest.approx(np.full(6, 300.0))
    m = res["monthly"].set_index(["asset", "month"])
    wsb = m.loc[("WSB", "2026-09")]
    assert wsb["days"] == 3 and wsb["tb"] == pytest.approx(310.0) and wsb["cycles_per_day"] == pytest.approx(0.5)
    assert wsb["gap"] == pytest.approx(wsb["gap_lower_spread"] + wsb["gap_capacity_not_cycled"] + wsb["gap_losses"])
    assert m.loc[("Orana", "all"), "tb"] == pytest.approx(245.0)
    assert wsb["tb_midday"] == pytest.approx(620.0) and wsb["tb_midday_days_above"] == 3

    # 300 MWh charged 11:00-14:05; 90% of it is done in the interval ending 13:45. The run in force then (13:30, PD =
    # twice actual) shows the evening at $600 against an actual $300; the charge cost about -$9.17 (mostly at -$10).
    ce = res["charge_end_daily"].set_index(["asset", "day"])
    assert len(ce) == 6
    w = ce.loc[("WSB", d1)]
    assert w["charge_end"] == pd.Timestamp("2026-09-01 13:45") and w["chg_mwh"] == pytest.approx(300.0)
    assert w["chg_price"] == pytest.approx((50 * -10 + 3500 * -10 + 50 * 50) / 3600)
    assert w["pd_best"] == pytest.approx(600.0) and w["actual_best"] == pytest.approx(300.0)
    # Orana's best 4 hours: four half-hours at 300 and four at 50.
    assert ce.loc[("Orana", d1), "actual_best"] == pytest.approx(175.0)
    assert wsb["chgend_days"] == 3 and wsb["chgend_pd_above_days"] == 3
    days = res["pd_days"].query("month == 'all'").set_index("lead")
    assert (days["days_called_and_happened"] == days["days_pd_called"]).all()  # the $300 evenings always come

    da = res["day_ahead"].set_index("day")
    assert list(da["pd_peak_da1600"]) == [600.0] * 3
    assert list(da["real_peak_da1600"]) == [300.0] * 3

    high = res["pd_scores"][res["pd_scores"]["event"] == "high"].dropna(subset=["miss_rate"])
    assert len(high) and (high["miss_rate"] == 0).all()  # PD doubles every price, so it never misses a $300 half-hour
    assert (high["false_alarm_rate"] > 0).all()  # ...but calls the $200 mornings as $400
    assert any("MMS.DISPATCHLOAD" in s and "'WTAHB1'" in s and "'ORABESS1'" in s for s in client.sql)


def test_fetchers_validate_region_before_building_sql():
    c = FakeMarket()
    with pytest.raises(ValueError):
        fetch_realised(c, "NSW1'; DROP", dt.date(2026, 9, 1), dt.date(2026, 9, 2))
    with pytest.raises(ValueError):
        fetch_pd_trading_days(c, "bad", dt.date(2026, 9, 1), dt.date(2026, 9, 1))
    assert c.sql == []


def test_duplicate_runno_fails_loudly():
    class Dup(FakeMarket):
        def query(self, sql):
            return pd.DataFrame(
                {"PREDISPATCHSEQNO": [2026090114] * 2, "RUNNO": [1, 2],
                 "DATETIME": ["2026-09-01 11:30:00"] * 2, "RRP": [1.0, 2.0],
                 "LASTCHANGED": ["2026-09-01 10:31:00"] * 2}
            )

    with pytest.raises(ValueError, match="RUNNO"):
        fetch_pd_trading_days(Dup(), "NSW1", dt.date(2026, 9, 1), dt.date(2026, 9, 1))
