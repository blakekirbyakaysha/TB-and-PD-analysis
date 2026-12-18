"""Private check (not in the note): the TB-to-realised bridge and the charge-end PD view for other NSW batteries.

usage: python notes/peer_check.py [--start 2026-09-01] [--end 2026-12-15]

Question: is the gap between TB2/TB4 and realised value a feature of the market, or of how WSB and Orana traded?
Every NSW1 bidirectional unit of 50 MW or more registered for the whole period is put through the same functions as
the evidence pack: SCADA x 5-minute price per operating day (9:30am-9:30am), value per MWh of storage a day against
TB2 (up to 3 hours of storage) or TB4 (longer), and PD at the end of daytime charging.

Caveats: capacities are AEMO's registered MAXCAPACITY / MAXSTORAGECAPACITY (MMS DUDETAIL, latest version); every
unit is treated as fully merchant (contracts, FCAS and network-support arrangements are invisible here); no outage
days are removed for peers (days with near-zero throughput are counted and reported instead); a unit commissioning
during the period will look poor. TB2 is a generous benchmark for a 1-hour unit and TB4 a stingy one for a 6-10 hour
unit. Uses the cache in data/cache, fetching only what is missing (needs NEMPOINT_API_KEY for that).
"""
import argparse
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from pdreal.client import NemPointClient
from pdreal.common import Asset, Excluded, OpDay, interval_mw, slice5
from pdreal.evidence import (bridge, charge_end_summary, charge_end_view, realised_day, realised_half_hours,
                             tb_day)
from pdreal.fetch import fetch_pd_trading_days, fetch_realised, fetch_scada

ROOT = Path(__file__).resolve().parents[1]
REGION = "NSW1"
MIN_MW = 50
OURS = {"WTAHB1": "WSB", "ORABESS1": "Orana"}
QUIET_MWH_SHARE = 0.02  # a day discharging less than 2% of storage counts as "near-zero throughput"


def units(client, start: dt.date, end: dt.date) -> pd.DataFrame:
    """NSW1 bidirectional DUIDs registered for the whole period, with their latest registered capacities."""
    lo, hi = f"{start:%Y-%m-%d} 00:00:00", f"{end:%Y-%m-%d} 00:00:00"
    summ = client.query(
        "SELECT DUID, START_DATE, END_DATE FROM MMS.DUDETAILSUMMARY "
        f"WHERE REGIONID = '{REGION}' AND DISPATCHTYPE = 'BIDIRECTIONAL' AND END_DATE > '{lo}'")
    summ["START_DATE"] = pd.to_datetime(summ["START_DATE"])
    first = summ.groupby("DUID")["START_DATE"].min()
    duids = sorted(first[first <= pd.Timestamp(start)].index)
    inlist = ", ".join(f"'{d}'" for d in duids)
    det = client.query("SELECT DUID, EFFECTIVEDATE, VERSIONNO, MAXCAPACITY, MAXSTORAGECAPACITY FROM MMS.DUDETAIL "
                       f"WHERE DUID IN ({inlist}) AND EFFECTIVEDATE <= '{hi}'")
    det = det.sort_values(["DUID", "EFFECTIVEDATE", "VERSIONNO"]).groupby("DUID").tail(1)
    det = det.astype({"MAXCAPACITY": float, "MAXSTORAGECAPACITY": float})
    det = det[(det["MAXCAPACITY"] >= MIN_MW) & (det["MAXSTORAGECAPACITY"] > 0)]
    det["hours"] = det["MAXSTORAGECAPACITY"] / det["MAXCAPACITY"]
    return det.reset_index(drop=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-09-01")
    ap.add_argument("--end", default="2026-12-15")
    args = ap.parse_args()
    start, end = dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end)
    out = ROOT / "outputs" / f"peer_check_{REGION}_{start:%Y%m%d}_{end:%Y%m%d}"
    out.mkdir(parents=True, exist_ok=True)
    cache = ROOT / "data" / "cache"
    client = NemPointClient()

    u = units(client, start, end)
    assets = [Asset(OURS.get(r.DUID, r.DUID), r.DUID, r.MAXCAPACITY, r.MAXSTORAGECAPACITY, 2 if r.hours <= 3 else 4)
              for r in u.itertuples()]
    u.to_csv(out / "units.csv", index=False)
    print(f"{len(assets)} units: " + ", ".join(f"{a.name} {a.mw:.0f}/{a.mwh:.0f}" for a in assets))

    days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
    real5 = fetch_realised(client, REGION, start, end + dt.timedelta(days=2), cache)
    real30 = realised_half_hours(real5)
    pd_all = fetch_pd_trading_days(client, REGION, start - dt.timedelta(days=2), end, cache)
    by_seqno = {k: g for k, g in pd_all.groupby("seqno")}
    published = pd_all.groupby("seqno")["published"].first().sort_values()
    scada = fetch_scada(client, [a.duid for a in assets], start, end + dt.timedelta(days=1), cache)
    tb = pd.DataFrame([r for d in days for r in tb_day(d, real5)])
    tb["day"] = pd.to_datetime(tb["day"])

    op = OpDay()
    rows, ce_rows = [], []
    for a in assets:
        mw5 = interval_mw(scada[a.duid])
        for d in days:
            lo, hi = op.bounds(d)
            try:
                rows.append({"asset": a.name, "duid": a.duid, "day": pd.Timestamp(d),
                             **realised_day(slice5(mw5, lo, hi, "scada").to_numpy(),
                                            slice5(real5, lo, hi, "realised").to_numpy())})
            except Excluded:
                pass
            try:
                ce_rows.append(charge_end_view(d, a, mw5, real5, real30, by_seqno, published, op.start_hour))
            except Excluded:
                pass
    daily = pd.DataFrame(rows)
    ce = pd.DataFrame(ce_rows)
    daily.to_csv(out / "realised_daily.csv", index=False)
    ce.to_csv(out / "charge_end_daily.csv", index=False)

    table = []
    for a in assets:
        x = daily[daily["asset"] == a.name].merge(tb[tb["tb_hours"] == a.tb_hours][["day", "tb"]], on="day")
        if x.empty:
            continue
        for month, g in [*x.groupby(x["day"].dt.to_period("M").astype(str)), ("all", x)]:
            b = bridge(g["tb"].mean(), g["dis_mwh"].sum(), g["chg_mwh"].sum(), g["dis_value"].sum(), g["chg_value"].sum(),
                       a.mwh * len(g))
            cm = ce[ce["asset"] == a.name] if len(ce) else ce
            if month != "all" and len(cm):
                cm = cm[pd.to_datetime(cm["day"]).dt.to_period("M").astype(str) == month]
            c = charge_end_summary(cm) if len(cm) else {}
            table.append({"asset": a.name, "duid": a.duid, "mw": a.mw, "mwh": a.mwh, "tb_label": a.tb_label,
                          "month": month, "days": len(g),
                          "quiet_days": int((g["dis_mwh"] < QUIET_MWH_SHARE * a.mwh).sum()),
                          **b, "share_of_tb": b["realised_per_storage"] / b["tb"], **c})
    t = pd.DataFrame(table)
    t.to_csv(out / "peer_bridge.csv", index=False)

    allp = t[t["month"] == "all"].sort_values(["tb_label", "realised_per_storage"], ascending=[True, False])
    cols = ["asset", "mw", "mwh", "tb_label", "days", "quiet_days", "tb", "realised_per_storage", "share_of_tb",
            "cycles_per_day", "realised_spread", "gap_lower_spread", "gap_capacity_not_cycled", "gap_losses",
            "chgend_days", "chgend_pd_above_days", "chgend_overstatement_median", "chgend_half_lost_days"]
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 30)
    print(allp[[c for c in cols if c in allp]].round(2).to_string(index=False))
    print(f"\nwritten to {out}")


if __name__ == "__main__":
    main()
