import datetime as dt

import numpy as np
import pandas as pd
import pytest

from tests.helpers import real5_from_hh
from pdreal.evidence import (
    RTE, add_ramp_start, bridge, challenging_days, charge_end_summary, charge_end_view, day_ahead_table,
    false_alarm_days, pd_event_days, pd_event_scores, pd_gave_up, pd_path, ramp_effect, ramped_value,
    mask_blocks, realised_half_hours, tb_day, tb_schedule_stats, tb_seen_at, tb_targets, tb_timing_at,
    tb_timing_stats, timing_summary,
)
from pdreal.common import Asset, Excluded
from pdreal.fetch import fetch_dispatch_targets, snapshot_run


# ---------- TB as a schedule -------------------------------------------------------------------

def test_flip_flop_tb_mostly_vanishes_under_linear_ramping():
    # Alternating high/low intervals: TB picks them all, but ramping between +P and -P delivers ~nothing.
    p = np.array([0.0, 100, -50, 100, -50, 0])
    s = tb_schedule_stats(p, 2)
    assert s["tb"] == pytest.approx(150)
    # energy per interval = mean of previous and current target: [0, .5, 0, 0, 0, -.5] -> 100 x .5 = 50; /2
    assert s["tb_ramped"] == pytest.approx(25)
    assert s["direction_changes"] == 3
    assert s["full_swings"] == 3
    assert s["discharge_blocks"] == 2 and s["charge_blocks"] == 2
    assert s["discharge_before_charge"] == pytest.approx(0.5)  # one of the two discharges precedes any charge


def test_contiguous_blocks_lose_only_half_an_interval_at_each_edge():
    p = np.array([0.0, 0, 10, 10, 0, 0, -5, -5])
    s = tb_schedule_stats(p, 2)
    assert s["tb"] == pytest.approx(15)
    # discharge: .5x10 + 1x10 + .5x0 ; charge: -.5x-5 - 1x-5 ; tail -.5 x p_next (= last price -5)
    assert s["tb_ramped"] == pytest.approx((5 + 10 + 2.5 + 5 + 2.5) / 2)
    assert s["discharge_before_charge"] == pytest.approx(1.0)
    assert s["full_swings"] == 0


def test_ramped_value_uses_next_days_first_price_for_the_tail():
    p = np.array([0.0, 0, 50])
    t = np.array([0.0, 0, 1])
    assert ramped_value(p, t, p_next=20.0) == pytest.approx(50 * 0.5 + 20 * 0.5)


def test_tb_ramp_loss_is_never_negative_on_random_days():
    rng = np.random.default_rng(1)
    for _ in range(200):
        p = rng.normal(100, 300, 288)
        s = tb_schedule_stats(p, 24, p_next=float(rng.normal(100, 300)))
        assert s["ramp_loss"] >= -1e-9


def _midday_case(published="2026-09-15 11:31", drop=None):
    day = dt.date(2026, 9, 15)
    lo = pd.Timestamp(day)
    real5 = pd.Series(100.0, index=pd.date_range(lo + pd.Timedelta(minutes=5), lo + pd.Timedelta(days=1, minutes=5), freq="5min"))
    ends = pd.date_range(lo + pd.Timedelta(hours=12, minutes=30), lo + pd.Timedelta(days=1), freq="30min")
    rrp = np.where((ends > lo + pd.Timedelta(hours=18)) & (ends <= lo + pd.Timedelta(hours=20)), 1000.0, 0.0)
    run = pd.DataFrame({"target_end": ends, "rrp": rrp, "published": pd.Timestamp(published)})
    if drop is not None:
        run = run.drop(index=drop)
    return day, real5, run


def test_tb_seen_at_midday_uses_actuals_to_noon_and_pd_after():
    day, real5, run = _midday_case()
    seen = tb_seen_at(day, real5, run)
    # Actual is a flat $100 (TB 0). At noon PD shows 4 half-hours at $1,000 (24 five-minute intervals) and $0 for the
    # rest of the afternoon, so TB2 = 1000 - 0 and TB4 = (24 x 1000 + 24 x 100) / 48 - 0.
    assert seen[2] == pytest.approx(1000.0)
    assert seen[4] == pytest.approx(550.0)
    assert tb_day(day, real5)[0]["tb"] == pytest.approx(0.0)


@pytest.mark.parametrize("kw", [{"published": "2026-09-15 12:01"}, {"drop": 3}])
def test_tb_seen_at_midday_needs_a_complete_run_published_by_noon(kw):
    day, real5, run = _midday_case(**kw)
    with pytest.raises(Excluded):
        tb_seen_at(day, real5, run)


def _timing_case(pd_high_from=18, pd_high_hours=2):
    """Actual: $100 all day except $5,000 at 3-4pm and $2,000 at 4-5pm (so TB2 discharges 3-5pm). PD at noon: $1,000
    for ``pd_high_hours`` from ``pd_high_from`` o'clock, $0 otherwise."""
    day = dt.date(2026, 9, 15)
    lo = pd.Timestamp(day)
    idx = pd.date_range(lo + pd.Timedelta(minutes=5), lo + pd.Timedelta(days=1, minutes=5), freq="5min")
    h = (idx - lo) / pd.Timedelta(hours=1)
    real5 = pd.Series(np.select([(h > 15) & (h <= 16), (h > 16) & (h <= 17)], [5000.0, 2000.0], 100.0), index=idx)
    ends = pd.date_range(lo + pd.Timedelta(hours=12, minutes=30), lo + pd.Timedelta(days=1), freq="30min")
    eh = (ends - lo) / pd.Timedelta(hours=1)
    rrp = np.where((eh > pd_high_from) & (eh <= pd_high_from + pd_high_hours), 1000.0, 0.0)
    return day, real5, pd.DataFrame({"target_end": ends, "rrp": rrp, "published": pd.Timestamp("2026-09-15 11:31")})


def test_tb_timing_compares_where_pd_put_tb_at_noon_with_where_it_landed():
    day, real5, run = _timing_case()
    m = tb_timing_at(day, real5, run)
    s = tb_timing_stats(m[2])
    # At noon PD's best 2 hours are 6-8pm; the actual TB2 discharged 3-5pm, all of it before PD's window.
    assert s["mid_pd_window"] == "18:00-20:00"
    assert s["mid_act_span"] == "15:00-17:00"
    assert (s["mid_pd_dis_n"], s["mid_act_dis_n"]) == (24, 24)
    assert (s["mid_dis_before"], s["mid_dis_in"], s["mid_dis_after"]) == (24, 0, 0)
    assert s["mid_act_dis_centre_h"] < s["mid_pd_dis_centre_h"]
    # Nothing before noon is compared: the actual TB2 charges at the (flat $100) start of the day.
    assert not m[2]["act_chg"].any() and not m[2]["pd_dis"][:144].any()


def test_tb_timing_keeps_a_whole_plateau_of_equal_pd_prices():
    day, real5, run = _timing_case(pd_high_from=17, pd_high_hours=3)
    s = tb_timing_stats(tb_timing_at(day, real5, run)[2])
    assert s["mid_pd_window"] == "17:00-20:00"  # 36 intervals tie at $1,000, not an arbitrary 24 of them
    assert s["mid_pd_dis_n"] == 36


def test_mask_blocks_and_timing_summary():
    mask = np.zeros(288, bool)
    mask[180:192] = mask[210:216] = True  # 3-4pm and 5:30-6pm
    assert mask_blocks(mask) == "15:00-16:00,17:30-18:00"
    rows = pd.DataFrame({"mid_pd_dis_n": [24, 24, 24], "mid_act_dis_n": [24, 12, 0], "mid_dis_before": [24, 0, 0],
                         "mid_dis_in": [0, 12, 0], "mid_dis_after": [0, 0, 0], "mid_act_dis_centre_h": [15.5, 19.0, np.nan],
                         "mid_pd_dis_centre_h": [19.0, 19.0, 19.0], "mid_pd_chg_n": [0, 0, 0], "mid_act_chg_n": [0, 0, 0],
                         "mid_chg_in": [0, 0, 0]})
    s = timing_summary(rows)
    assert s["mid_days_compared"] == 2 and s["mid_days_window_none_came"] == 1
    assert s["mid_dis_before_share"] == pytest.approx(24 / 36) and s["mid_dis_in_share"] == pytest.approx(12 / 36)
    assert s["mid_days_none_in"] == 1 and s["mid_days_centre_earlier"] == 1
    assert s["mid_days_no_window"] == 0 and s["mid_days_no_actual_after"] == 1
    assert "day_dis_before_window_share" not in s
    # Day 3's 24 discharge intervals were all before noon; days 1 and 2 had 0 and 12.
    s = timing_summary(rows.assign(tb_hours=2, discharge_before_noon=[0, 0.5, 1]))
    assert s["day_dis_before_window_share"] == pytest.approx((24 + 12 + 24) / 72)


def test_tb_targets_match_the_spreads_tool_definition():
    rng = np.random.default_rng(2)
    p = rng.normal(80, 50, 288)
    t = tb_targets(p, 24)
    srt = np.sort(p)
    assert p[t > 0].mean() - p[t < 0].mean() == pytest.approx(srt[-24:].mean() - srt[:24].mean())


def test_tb_day_reads_the_calendar_day_and_reports_both_durations():
    day = dt.date(2026, 12, 4)
    real5 = real5_from_hh(day, [100.0] * 32 + [500.0] * 4 + [-200.0] * 4 + [100.0] * 8)
    rows = tb_day(day, real5)
    assert [r["tb_label"] for r in rows] == ["TB2", "TB4"]
    assert rows[0]["tb"] == pytest.approx(700)
    # TB2 discharges 4-6pm, before its 6-8pm charge: all of it needs charge held from the start of the day.
    assert rows[0]["discharge_before_noon"] == 0 and rows[0]["discharge_before_charge"] == 1


def test_tb_day_counts_the_discharge_that_falls_before_noon():
    day = dt.date(2026, 12, 4)
    # $500 at 7-8am and 6-7pm, -$200 at 11am-1pm: half of TB2's discharge comes before 12pm, ahead of any charging.
    hh = [100.0] * 48
    hh[14:16] = hh[36:38] = [500.0, 500.0]
    hh[22:26] = [-200.0] * 4
    tb2 = tb_day(day, real5_from_hh(day, hh))[0]
    assert tb2["discharge_before_noon"] == pytest.approx(0.5)
    assert tb2["discharge_before_charge"] == pytest.approx(0.5)


# ---------- ramping on actual dispatch ----------------------------------------------------------

def test_ramp_effect_counts_energy_cleared_while_ramping_down_into_a_negative_price():
    ends = pd.to_datetime(["2026-12-04 16:40", "2026-12-04 16:45"])
    targets = pd.DataFrame({"interval_end": ends, "initial_mw": [0.0, 100.0], "target_mw": [100.0, 0.0]})
    real5 = pd.Series([50.0, -1000.0], index=ends)
    r = ramp_effect(targets, real5)
    # (init - target)/2/12 x price: 50 x -50/12 + -1000 x 50/12
    assert r["ramp_value"] == pytest.approx((50 * -50 - 1000 * 50) / 12)
    assert r["dispatch_dis_mwh"] == pytest.approx(100 / 12)
    assert r["dis_mwh_at_negative_price"] == pytest.approx(50 / 12)


def test_ramp_runs_from_the_previous_target_and_reports_the_measured_offset_separately():
    ends = pd.date_range("2026-12-04 16:35", periods=3, freq="5min")
    disp = pd.DataFrame({"interval_end": ends, "duid": "X", "initial_mw": [0.0, 90.0, 110.0],
                         "target_mw": [100.0, 100.0, 0.0]})
    d = add_ramp_start(disp)
    assert list(d["start_mw"]) == [0.0, 100.0, 100.0]  # first row has no previous target: INITIALMW
    real5 = pd.Series([50.0, 60.0, -1000.0], index=ends)
    r = ramp_effect(d, real5)
    assert r["ramp_value"] == pytest.approx((50 * -100 + 0 + -1000 * 100) / 24)
    # the unit started 10 MW below its target in interval 2 and 10 MW above in interval 3
    assert r["start_offset_value"] == pytest.approx((60 * -10 + -1000 * 10) / 24)
    gap = add_ramp_start(disp.drop(index=1))  # a missing interval: fall back to INITIALMW
    assert list(gap["start_mw"]) == [0.0, 110.0]


@pytest.mark.parametrize("dis,chg,dv,cv", [(800, 950, 80_000, 30_000), (100, 120, 700_000, 6_000), (0, 50, 0, 2_000),
                                           (2400, 2700, 300_000, 120_000)])
def test_bridge_parts_add_up_to_the_gap(dis, chg, dv, cv):
    b = bridge(150.0, dis, chg, dv, cv, 1000.0)
    assert b["gap"] == pytest.approx(b["gap_lower_spread"] + b["gap_capacity_not_cycled"] + b["gap_losses"])
    assert b["realised_per_storage"] == pytest.approx((dv - cv) / 1000.0)


def test_bridge_shows_a_high_spread_on_little_volume_is_still_a_large_gap():
    # 12 Oct-like: 110 MWh discharged at $7,477 into a spike, against a TB2 of $6,182 on 1,680 MWh of storage.
    b = bridge(6182.0, 110.0, 91.0, 110 * 7477.0, 91 * 251.0, 1680.0)
    assert b["realised_spread"] > b["tb"]
    assert b["gap_lower_spread"] < 0  # the spread on the energy cycled beat TB...
    assert b["gap_capacity_not_cycled"] > 5000  # ...but 93% of a cycle went unused
    assert b["realised_per_storage"] == pytest.approx((110 * 7477 - 91 * 251) / 1680)


def test_dispatch_targets_keep_the_physical_run_in_intervention_intervals():
    class FakeClient:
        def query(self, sql):
            return pd.DataFrame({
                "SETTLEMENTDATE": ["2026-12-04 16:05:00", "2026-12-04 16:05:00", "2026-12-04 16:10:00"],
                "DUID": ["WTAHB1"] * 3, "INTERVENTION": [0, 1, 0],
                "INITIALMW": [10, 10, 20], "TOTALCLEARED": [50, 30, 0], "AVAILABILITY": [850, 850, 850],
            })

    d = fetch_dispatch_targets(FakeClient(), ["WTAHB1"], dt.date(2026, 12, 4), dt.date(2026, 12, 4))
    assert len(d) == 2
    assert d.loc[d["interval_end"] == pd.Timestamp("2026-12-04 16:05"), "target_mw"].item() == 30


# ---------- PD as a signal ----------------------------------------------------------------------

def test_pd_event_scores_false_alarm_and_miss_rates():
    errors = pd.DataFrame({
        "rrp":      [500, 500, 500, 100, 100, -10, 50],
        "realised": [400, 100, 100, 350, 100, -5, -20],
        "lead_h":   [13, 13, 13, 13, 13, 13, 13],
    })
    s = pd_event_scores(errors, high=300).set_index(["event", "lead"])
    hi = s.loc[("high", "12-24h")]
    assert hi["pd_called"] == 3 and hi["happened"] == 2 and hi["called_and_happened"] == 1
    assert hi["false_alarm_rate"] == pytest.approx(2 / 3)
    assert hi["miss_rate"] == pytest.approx(1 / 2)
    neg = s.loc[("negative", "12-24h")]
    assert neg["false_alarm_rate"] == pytest.approx(0) and neg["miss_rate"] == pytest.approx(1 / 2)


def test_day_ahead_table_compares_pd_peak_with_actual_and_ranks_challenging_days():
    day = dt.date(2026, 12, 4)
    real5 = pd.concat([real5_from_hh(day, [100.0] * 48), real5_from_hh(day + dt.timedelta(days=1), [100.0] * 48)])
    ends = pd.date_range(pd.Timestamp(day) + pd.Timedelta(minutes=30), periods=48, freq="30min")
    runs = {}
    for days_before, at, peak in ((1, dt.time(16), 23000.0), (0, dt.time(11), 4000.0), (0, dt.time(16), 400.0)):
        ref = snapshot_run(day - dt.timedelta(days=days_before), at)
        prices = np.full(48, 100.0)
        prices[36] = peak  # 6:30pm
        runs[ref.seqno] = pd.DataFrame({"seqno": ref.seqno, "target_end": ends, "rrp": prices,
                                        "published": ref.run_start + pd.Timedelta(seconds=90)})
    t = day_ahead_table([day], real5, runs)
    row = t.iloc[0]
    assert row["pd_peak_da1600"] == 23000 and row["real_peak"] == 100
    assert row["pd_peak_1100"] == 4000 and row["pd_peak_1600"] == 400
    assert row["pd_tb2_30_da1600"] == pytest.approx((23000 + 300) / 4 - 100)
    assert challenging_days(t, tag="1100", top=1)["day"].item() == day
    assert challenging_days(t, tag="1600", top=1, min_pd_peak=300)["day"].item() == day
    assert challenging_days(t, tag="1600", top=1, min_pd_peak=500).empty  # PD at 4pm only showed $400
    assert false_alarm_days(t, level=5000)["days_pd_called"] == 1


def test_pd_event_days_counts_days_not_repeated_forecasts():
    t = pd.to_datetime(["2026-12-03 18:00", "2026-12-03 18:00", "2026-12-03 18:30", "2026-12-04 18:00", "2026-12-04 19:00"])
    errors = pd.DataFrame({
        "target_end": t,
        "rrp":      [15000, 14000, 13000, 500, 100],   # 3 Dec: one day of cap forecasts, from several runs
        "realised": [200, 200, 250, 100, 400],         # 4 Dec: PD's $500 half-hour didn't happen, another did
        "lead_h":   [13, 14, 13, 13, 13],
    })
    s = pd_event_days(errors, high=300).set_index("lead").loc["12-24h"]
    assert s["days_pd_called"] == 2 and s["days_called_and_happened"] == 1 and s["days_happened"] == 1
    assert s["days_happened_not_called"] == 0


def _charge_day(evening_actual=200.0):
    """Synthetic 15 Sep: a 100 MW / 400 MWh battery charges at 100 MW from 10am to 2pm at $50; the evening (5-7pm)
    is `evening_actual`. Three PD runs: 12:31 (evening $9,999), 13:31 ($500) and 14:31 ($100)."""
    day = dt.date(2026, 9, 15)
    lo = pd.Timestamp(day)
    idx = pd.date_range(lo + pd.Timedelta(minutes=5), lo + pd.Timedelta(days=1, hours=10), freq="5min")
    h = (idx - pd.Timedelta(minutes=5) - lo) / pd.Timedelta(hours=1)
    real5 = pd.Series(np.where((h >= 17) & (h < 19), evening_actual, 50.0), index=idx)
    mw5 = pd.Series(np.where((h >= 10) & (h < 14), -100.0, 0.0), index=idx)
    ends = pd.date_range(lo + pd.Timedelta(hours=12, minutes=30), lo + pd.Timedelta(days=1, hours=4), freq="30min")
    eh = (ends - lo) / pd.Timedelta(hours=1)
    runs, pubs = {}, {}
    for seq, pub, peak in (("A", "12:31", 9999.0), ("B", "13:31", 500.0), ("C", "14:31", 100.0)):
        runs[seq] = pd.DataFrame({"seqno": seq, "target_end": ends, "rrp": np.where((eh > 17) & (eh <= 19), peak, 50.0),
                                  "published": pd.Timestamp(f"2026-09-15 {pub}")})
        pubs[seq] = pd.Timestamp(f"2026-09-15 {pub}")
    return day, mw5, real5, runs, pd.Series(pubs).sort_values()


def test_charge_end_view_uses_the_pd_run_in_force_when_charging_was_done():
    day, mw5, real5, runs, pubs = _charge_day()
    a = Asset("X", "X1", 100.0, 400.0, 2)
    r = charge_end_view(day, a, mw5, real5, realised_half_hours(real5), runs, pubs)
    # 90% of the 400 MWh (360 MWh at 100 MW from 10am) is reached in the interval ending 1:40pm
    assert r["charge_end"] == pd.Timestamp("2026-09-15 13:40")
    assert r["chg_mwh"] == pytest.approx(400.0) and r["chg_price"] == pytest.approx(50.0)
    assert r["chg_mwh_by_noon"] == pytest.approx(200.0)
    assert r["pd_seqno"] == "B"  # 13:31 is the latest run published by 1:40pm (not the 12:31 or 14:31 runs)
    assert r["pd_best"] == pytest.approx(500.0) and r["actual_best"] == pytest.approx(200.0)  # best 2h of the evening
    assert r["breakeven"] == pytest.approx(50.0 / RTE)
    assert r["pd_above"] and r["half_lost"] and not r["no_payback"]
    assert r["dis_mwh_after"] == 0.0


def test_charge_end_view_flags_a_charge_the_evening_could_not_pay_back():
    day, mw5, real5, runs, pubs = _charge_day(evening_actual=55.0)
    r = charge_end_view(day, Asset("X", "X1", 100.0, 400.0, 2), mw5, real5, realised_half_hours(real5), runs, pubs)
    assert r["actual_best"] == pytest.approx(55.0) and r["no_payback"]  # $55 < $50 / 0.85
    s = charge_end_summary(pd.DataFrame([r]))
    assert s["chgend_days"] == 1 and s["chgend_no_payback_days"] == 1 and s["chgend_half_lost_days"] == 1


def test_charge_end_view_needs_daytime_charging():
    day, mw5, real5, runs, pubs = _charge_day()
    with pytest.raises(Excluded, match="no_daytime_charging"):
        charge_end_view(day, Asset("X", "X1", 100.0, 400.0, 2), mw5 * 0, real5, realised_half_hours(real5), runs, pubs)


def test_pd_path_and_when_pd_gave_up():
    day, _, real5, runs, pubs = _charge_day()
    path = pd_path(day, runs, pubs, realised_half_hours(real5))
    assert list(path["pd_peak"]) == [9999.0, 500.0, 100.0] and (path["actual_peak"] == 200.0).all()
    assert pd_gave_up(path) == pd.Timestamp("2026-09-15 13:31")
    assert pd_gave_up(path.iloc[:1]) is None  # still at $9,999 in the last run
    assert pd_gave_up(path.iloc[1:]) is None  # never showed $1,000


def test_day_ahead_table_ignores_a_run_published_after_its_snapshot():
    day = dt.date(2026, 12, 4)
    real5 = pd.concat([real5_from_hh(day, [100.0] * 48), real5_from_hh(day + dt.timedelta(days=1), [100.0] * 48)])
    ref = snapshot_run(day, dt.time(11))
    ends = pd.date_range(pd.Timestamp(day) + pd.Timedelta(minutes=30), periods=48, freq="30min")
    late = pd.DataFrame({"seqno": ref.seqno, "target_end": ends, "rrp": 999.0, "published": pd.Timestamp(day) + pd.Timedelta(hours=11, minutes=5)})
    t = day_ahead_table([day], real5, {ref.seqno: late})
    assert np.isnan(t.iloc[0]["pd_peak_1100"])
