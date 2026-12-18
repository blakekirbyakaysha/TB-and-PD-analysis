"""Data access: PD runs, realised 5-minute prices, dispatch targets and SCADA, with an on-disk cache.

Time conventions (NEM time = AEST, UTC+10, no daylight saving; no local-timezone calls):

* All timestamps are naive AEST and **interval-ending**. A calendar day ``d`` holds the
  5-minute intervals ending ``d 00:05 .. d+1 00:00`` (288) and the half-hours ending
  ``d 00:30 .. d+1 00:00`` (48).
* ``PREDISPATCHSEQNO`` is ``YYYYMMDDPP``: the **trading day** (starts 04:00) plus a
  period index ``PP`` = 1..48. Run ``PP`` starts at ``04:00 + (PP-1) * 30 min`` and is
  published about 90 seconds later (``LASTCHANGED``). Runs before 04:00 carry the
  previous trading day's date, so the snapshots used here (>= 04:30) never cross that
  boundary.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from pdreal.client import NemPointClient, validate_region

TRADING_DAY_START = dt.timedelta(hours=4)
RUN_STEP = dt.timedelta(minutes=30)
# Do not cache data this recent: it may still be revised or incomplete.
CACHE_MIN_AGE = dt.timedelta(days=2)


@dataclass(frozen=True)
class PdRunRef:
    """The PD run that was the latest published at or before a snapshot time."""

    seqno: str
    run_start: dt.datetime  # nominal start of the run's cycle (e.g. 10:30 for an 11:00 snapshot)


def snapshot_run(day: dt.date, snapshot: dt.time) -> PdRunRef:
    """Nominal PD run for a snapshot: the run that started 30 minutes before it.

    A run starting at ``T`` publishes at about ``T + 90 s``, so at snapshot ``S`` the
    latest published run is the one starting at ``S - 30 min``. ``S`` must be on a
    half-hour boundary at or after 04:30 on the calendar day.
    """
    if snapshot.minute % 30 or snapshot.second:
        raise ValueError(f"snapshot {snapshot} must be on a half-hour boundary")
    snap = dt.datetime.combine(day, snapshot)
    run_start = snap - RUN_STEP
    period = (run_start - (dt.datetime.combine(day, dt.time()) + TRADING_DAY_START)) // RUN_STEP + 1
    if not 1 <= period <= 48:
        raise ValueError(f"snapshot {snapshot} is outside the supported 04:30-28:00 window")
    return PdRunRef(seqno=f"{day:%Y%m%d}{period:02d}", run_start=run_start)


def _cache_path(cache_dir: Path, tag: str, sql: str) -> Path:
    digest = hashlib.sha256(sql.encode()).hexdigest()[:16]
    return cache_dir / f"{tag}_{digest}.parquet"


def _query(
    client: NemPointClient,
    sql: str,
    cache_dir: Path | None,
    tag: str,
    cacheable: bool,
    refresh: bool,
) -> pd.DataFrame:
    path = _cache_path(cache_dir, tag, sql) if cache_dir and cacheable else None
    if path and path.exists() and not refresh:
        return pd.read_parquet(path)
    frame = client.query(sql)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(path, index=False)
    return frame


def _old_enough(last_day: dt.date, now: dt.datetime | None = None) -> bool:
    now = now or dt.datetime.now()
    return dt.datetime.combine(last_day + dt.timedelta(days=1), dt.time()) + CACHE_MIN_AGE <= now


def fetch_pd_trading_days(
    client: NemPointClient,
    region: str,
    first_day: dt.date,
    last_day: dt.date,
    cache_dir: Path | None = None,
    refresh: bool = False,
) -> pd.DataFrame:
    """Every PD run (all 48) of each trading day ``first_day..last_day``: columns ``seqno, target_end, rrp,
    published``.

    ``target_end`` is the interval-ending time of the half-hour each price is for; ``published`` is the run's
    earliest ``LASTCHANGED``. One query per trading day, so the cache is reused whatever date range is asked for.
    """
    region = validate_region(region)
    frames = []
    day = first_day
    while day <= last_day:
        sql = (
            "SELECT PREDISPATCHSEQNO, RUNNO, DATETIME, RRP, LASTCHANGED "
            "FROM MMS.PREDISPATCHPRICE "
            f"WHERE REGIONID='{region}' AND INTERVENTION=0 "
            f"AND PREDISPATCHSEQNO BETWEEN '{day:%Y%m%d}01' AND '{day:%Y%m%d}48'"
        )
        # Trading day D's last run is published at about 03:31 on D+1.
        frames.append(_query(client, sql, cache_dir, f"pdday_{region}", _old_enough(day + dt.timedelta(days=1)), refresh))
        day += dt.timedelta(days=1)
    return _clean_pd(pd.concat(frames, ignore_index=True))


def fetch_dispatch_targets(
    client: NemPointClient,
    duids: list[str],
    start_day: dt.date,
    end_day: dt.date,
    cache_dir: Path | None = None,
    refresh: bool = False,
    chunk_days: int = 10,
) -> pd.DataFrame:
    """``DISPATCHLOAD`` initial MW and dispatch target per DUID and 5-minute interval (interval-ending).

    Columns ``interval_end, duid, initial_mw, target_mw, availability``. INITIALMW is the unit's MW at the start
    of the interval and TOTALCLEARED the target it must reach by the end, ramping linearly in between; for a
    bidirectional battery, positive = discharge. Where an interval has both an intervention (physical) and a
    pricing run, the physical run (INTERVENTION=1) is kept, since that is what the unit was told to do.
    """
    for d in duids:
        if not _DUID_RE.match(d):
            raise ValueError(f"invalid DUID {d!r}")
    inlist = ", ".join(f"'{d}'" for d in sorted(set(duids)))
    parts = []
    day = start_day
    while day <= end_day:
        last = min(day + dt.timedelta(days=chunk_days - 1), end_day)
        lo = dt.datetime.combine(day, dt.time())
        hi = dt.datetime.combine(last + dt.timedelta(days=1), dt.time())
        sql = (
            "SELECT SETTLEMENTDATE, DUID, INTERVENTION, INITIALMW, TOTALCLEARED, AVAILABILITY FROM MMS.DISPATCHLOAD "
            f"WHERE DUID IN ({inlist}) "
            f"AND SETTLEMENTDATE > '{lo:%Y-%m-%d %H:%M:%S}' AND SETTLEMENTDATE <= '{hi:%Y-%m-%d %H:%M:%S}'"
        )
        parts.append(_query(client, sql, cache_dir, "dispatchload", _old_enough(last), refresh))
        day = last + dt.timedelta(days=1)
    raw = pd.concat(parts, ignore_index=True)
    if raw.empty:
        raise ValueError(f"no DISPATCHLOAD rows for {duids} {start_day}..{end_day}")
    raw["SETTLEMENTDATE"] = pd.to_datetime(raw["SETTLEMENTDATE"])
    raw = raw.sort_values("INTERVENTION").drop_duplicates(["SETTLEMENTDATE", "DUID"], keep="last")
    missing = set(duids) - set(raw["DUID"])
    if missing:
        raise ValueError(f"no DISPATCHLOAD for {sorted(missing)}")
    return (
        raw.rename(columns={"SETTLEMENTDATE": "interval_end", "DUID": "duid", "INITIALMW": "initial_mw",
                            "TOTALCLEARED": "target_mw", "AVAILABILITY": "availability"})
        [["interval_end", "duid", "initial_mw", "target_mw", "availability"]]
        .astype({"initial_mw": float, "target_mw": float, "availability": float})
        .sort_values(["duid", "interval_end"])
        .reset_index(drop=True)
    )


def _clean_pd(raw: pd.DataFrame) -> pd.DataFrame:
    need = {"PREDISPATCHSEQNO", "RUNNO", "DATETIME", "RRP", "LASTCHANGED"}
    missing = need - set(raw.columns)
    if missing:
        raise ValueError(f"PD response missing columns {sorted(missing)}")
    out = pd.DataFrame(
        {
            "seqno": raw["PREDISPATCHSEQNO"].astype("int64").astype(str),
            "runno": raw["RUNNO"],
            "target_end": pd.to_datetime(raw["DATETIME"]),
            "rrp": raw["RRP"].astype(float),
            "lastchanged": pd.to_datetime(raw["LASTCHANGED"]),
        }
    )
    if out.empty:
        return out.assign(published=pd.NaT).drop(columns=["runno", "lastchanged"])
    # A seqno can in principle be re-run (RUNNO > 1). Keeping both would double count,
    # and picking one silently is a judgement call, so fail loudly.
    if out.groupby("seqno")["runno"].nunique().gt(1).any():
        bad = out.groupby("seqno")["runno"].nunique()
        raise ValueError(f"multiple RUNNO for PD seqnos: {bad[bad > 1].index.tolist()[:5]}")
    if out.duplicated(["seqno", "target_end"]).any():
        raise ValueError("duplicate (seqno, target interval) rows in PD response")
    out["published"] = out.groupby("seqno")["lastchanged"].transform("min")
    return out.drop(columns=["runno", "lastchanged"]).sort_values(["seqno", "target_end"]).reset_index(drop=True)


_DUID_RE = __import__("re").compile(r"^[A-Z0-9_]{1,20}$")


def fetch_scada(
    client: NemPointClient,
    duids: list[str],
    start_day: dt.date,
    end_day: dt.date,
    cache_dir: Path | None = None,
    refresh: bool = False,
    chunk_days: int = 10,
) -> pd.DataFrame:
    """``DISPATCH_UNIT_SCADA`` MW, one column per DUID, interval-ending index.

    AEMO defines SCADAVALUE as the unit's MW at the *start* of the dispatch interval. For a
    bidirectional battery DUID, positive = discharging, negative = charging.
    """
    for d in duids:
        if not _DUID_RE.match(d):
            raise ValueError(f"invalid DUID {d!r}")
    inlist = ", ".join(f"'{d}'" for d in sorted(set(duids)))
    parts = []
    day = start_day
    while day <= end_day:
        last = min(day + dt.timedelta(days=chunk_days - 1), end_day)
        lo = dt.datetime.combine(day, dt.time())
        hi = dt.datetime.combine(last + dt.timedelta(days=1), dt.time())
        sql = (
            "SELECT SETTLEMENTDATE, DUID, SCADAVALUE FROM MMS.DISPATCH_UNIT_SCADA "
            f"WHERE DUID IN ({inlist}) "
            f"AND SETTLEMENTDATE > '{lo:%Y-%m-%d %H:%M:%S}' AND SETTLEMENTDATE <= '{hi:%Y-%m-%d %H:%M:%S}'"
        )
        parts.append(_query(client, sql, cache_dir, "scada", _old_enough(last), refresh))
        day = last + dt.timedelta(days=1)
    raw = pd.concat(parts, ignore_index=True)
    if raw.empty:
        raise ValueError(f"no SCADA rows for {duids} {start_day}..{end_day}")
    raw["SETTLEMENTDATE"] = pd.to_datetime(raw["SETTLEMENTDATE"])
    if raw.duplicated(["SETTLEMENTDATE", "DUID"]).any():
        raise ValueError("duplicate (SETTLEMENTDATE, DUID) rows in SCADA response")
    wide = raw.pivot(index="SETTLEMENTDATE", columns="DUID", values="SCADAVALUE").sort_index()
    missing = set(duids) - set(wide.columns)
    if missing:
        raise ValueError(f"no SCADA for {sorted(missing)}")
    return wide[list(duids)].astype(float)


def fetch_realised(
    client: NemPointClient,
    region: str,
    start_day: dt.date,
    end_day: dt.date,
    cache_dir: Path | None = None,
    refresh: bool = False,
    chunk_days: int = 10,
) -> pd.Series:
    """5-minute dispatch RRP (``DISPATCHPRICE``, INTERVENTION=0), interval-ending index."""
    region = validate_region(region)
    parts = []
    day = start_day
    while day <= end_day:
        last = min(day + dt.timedelta(days=chunk_days - 1), end_day)
        lo = dt.datetime.combine(day, dt.time())
        hi = dt.datetime.combine(last + dt.timedelta(days=1), dt.time())
        sql = (
            "SELECT SETTLEMENTDATE, RRP FROM MMS.DISPATCHPRICE "
            f"WHERE REGIONID='{region}' AND INTERVENTION=0 "
            f"AND SETTLEMENTDATE > '{lo:%Y-%m-%d %H:%M:%S}' AND SETTLEMENTDATE <= '{hi:%Y-%m-%d %H:%M:%S}'"
        )
        parts.append(_query(client, sql, cache_dir, f"rrp5_{region}", _old_enough(last), refresh))
        day = last + dt.timedelta(days=1)
    raw = pd.concat(parts, ignore_index=True)
    if raw.empty:
        return pd.Series(dtype=float, name="rrp")
    series = pd.Series(
        raw["RRP"].astype(float).to_numpy(),
        index=pd.to_datetime(raw["SETTLEMENTDATE"]),
        name="rrp",
    ).sort_index()
    if series.index.has_duplicates:
        raise ValueError("duplicate SETTLEMENTDATE rows in DISPATCHPRICE response")
    return series
