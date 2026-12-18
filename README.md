# pdreal: why realised spreads sit below TB2/TB4

An add-on to the monthly trading metrics, not a performance score. For a month (or any period) it shows that PD
prices often don't come and that charging decisions made in the day can fall through, and explains the gap between
TB2/TB4 and what each battery realised, with branded PNG charts and a short Word note:

1. **Charging on PD.** For each battery and day, the PD run in force when the battery had done 90% of its daytime
   charging against the evening that actually came, and against the charge's break-even.
2. **TB vs realised, month by month.** An exact split of TB minus realised value, per MWh of storage a day, into a
   lower spread on the energy cycled, the part of a daily cycle not used, and round-trip losses, plus context
   (how concentrated TB was, availability, TB as it looked at midday).
3. **PD more broadly.** The PD run at 4pm the day before against each day's actual peak; days PD showed $300+ and
   whether prices got there, by hours ahead; TB as it looked at midday against actual TB.
4. **Challenging days.** Day cards for the days where PD most overstated the rest of the day (e.g. 4 Dec 2026):
   PD's rest-of-day peak run by run, when each battery's charging was done, and its dispatch.
5. **Appendix.** TB2/TB4 isn't a schedule a battery can run (fragmented; loses value when delivered the way NEM
   dispatch works, ramping in a straight line between 5-minute targets), and PD scored forecast by forecast.

## Run it

```powershell
setx NEMPOINT_API_KEY "your-key"          # once; open a new terminal afterwards
$env:PYTHONPATH = "src"
C:\Anaconda3\python.exe -m pdreal evidence --month 2026-11                                  # a month
C:\Anaconda3\python.exe -m pdreal evidence --start 2026-09-01 --end 2026-12-15 --days 2026-12-04   # a period
C:\Anaconda3\python.exe notes\build_evidence_note.py outputs\evidence_NSW1_20261101_20261130 # the Word note
$env:PYTHONPATH = "src;."; C:\Anaconda3\python.exe -m pytest -q   # 57 tests, no network or key needed
```

Writes `outputs/evidence_<region>_<start>_<end>/`. About 25 s a month once the cache is warm.

| Option | Default | Meaning |
|---|---|---|
| `--month YYYY-MM` | | A calendar month (instead of `--start`/`--end`) |
| `--start`, `--end` | | First and last calendar day (inclusive) |
| `--assets` | `config/assets.csv` | Batteries: `name,duid,mw,mwh,tb_hours`. Each is compared with its own TB (WSB TB2, Orana TB4). Both are treated as fully merchant; set `mw`/`mwh` to the merchant share to change that |
| `--days` | none | Extra days to draw a day card for, besides the automatic ones |
| `--top-days` | 3 | Automatic day cards: days where PD at 11am showed at least `--high` and most overstated the rest of the day |
| `--example-day` | auto | Day for the TB example chart (a typical day with fragmented TB picks) |
| `--high` | 300 | $/MWh threshold for a "high price" PD call |
| `--ramp-zoom-below` | none | Only draw a ramp close-up for a card day if a unit's ramp effect that day is below this ($). By default every card day gets one, plus the period's worst ramp day |
| `--op-start` | 9.5 | Operating day start hour, for realised figures and the ramp effect |
| `--outages` | `config/outages.csv` | Asset-days to leave out (see below) |
| `--no-charts` | | CSVs only |
| `--refresh` | | Ignore the on-disk cache |
| `--out`, `--cache` | `outputs`, `data/cache` | Folders |

**Outputs.** Charts: `0_tb_vs_realised.png` (the monthly bridge), `1_tb_example_day.png`, `2_tb_ramping.png`,
`3_pd_price_calls.png`, `4_pd_day_ahead_peaks.png`, `5_tb_at_midday.png`, `6_pd_at_charge_end.png` (PD's evening
when charging was done vs what came, every day), `7_tb_timing_at_midday.png` (where TB2/TB4's discharge landed vs
the window PD gave it at midday, one row per day), `day_YYYYMMDD.png` (day card: PD vs actual half-hours; PD's
rest-of-day peak run by run with each battery's charge-done time; dispatch), `day_YYYYMMDD_ramp.png` (ramp close-up:
the 2 hours of the day, starting on a half-hour, where the ramp cost the batteries most in total; drawn for every
card day and for the period's worst ramp day). CSVs: `monthly` (the bridge, context and charge-end summary, one row
per asset and month plus `all`), `tb_daily` (with the `mid_*` timing columns), `tb_monthly` (with pooled timing
shares), `realised_daily`, `charge_end_daily`, `ramp_daily`,
`ramp_monthly`, `pd_scores` and `pd_days` (by month and `all`), `day_ahead`, `challenging_days`, `card_pd_paths`
(PD's rest-of-day peak per run on card days), `headline`, `exclusions`.

**The written note.** `notes/build_evidence_note.py <pack_dir> [<extra_lib_dir>]` builds
`TB_and_PD_evidence_note.docx` in the pack (needs `pip install python-docx`). Every number is read from the pack's
CSVs, so it works for any month. Order: Summary; 1 charging on PD; 2 the gap to TB2/TB4; 3 PD more broadly;
4 challenging days; Appendix A (TB is not a schedule: fragmentation, discharge before charge, ramping) and B (PD
forecast by forecast); method notes. Each chart sits in the text where it is discussed (`figure()`), numbered in
order of appearance: 1 charge end, 2 bridge, 3 day ahead, 4 TB at midday, 5 TB timing at midday, then day cards; A1
example day, A2 TB ramping, then ramp cards and A-last PD price calls. Analyst commentary is optional: a `commentary.md` in the pack folder with an `## overview` section
(shown in Section 2 after the TB vs realised tables) and `## YYYY-MM-DD | Title` sections for challenging days
(replacing that day's automatic facts; the automatic "Where TB landed" line is always added). Commentary is typed by
hand, so re-check it if the pack is re-run. If a matching `outputs/peer_check_<region>_<start>_<end>/peer_bridge.csv`
exists, the note adds one market-wide line from it (how often PD was above what came at the other NSW batteries);
no other peer figure goes in the note. `notes/render_docx.ps1 -Docx ... -Pdf ...` renders the note through Word to
check the layout.

**Peer check (private apart from the market-wide PD line).** `notes/peer_check.py [--start --end]` runs the bridge
and the charge-end view for every NSW1 battery of 50 MW or more registered for the whole period (capacities from `MMS.DUDETAIL`), into
`outputs/peer_check_<region>_<start>_<end>/`. Peers are treated as fully merchant and no outage days are removed.

## Definitions

Code in `src/pdreal/evidence.py`. All prices gross $/MWh, NEM time (AEST), interval-ending timestamps.

* **TB2/TB4**: per calendar day (intervals ending 00:05 to 24:00), mean of the top N 5-minute prices minus mean
  of the bottom N (N = 24 / 48). Same as the existing spreads tool.
* **TB vs realised (the bridge)**: per asset and month, over the days with realised data. Realised = (discharge $ -
  charge $) / (storage MWh x days). With S = spread on the energy cycled (discharge-weighted minus charge-weighted
  price), u = cycles a day (discharge MWh / storage MWh-days) and pc = charge-weighted price, exactly:
  TB - realised = (TB - S) x u [lower spread] + TB x (1 - u) [cycle not used] + pc x (charge - discharge MWh) /
  storage MWh-days [round-trip losses, which also absorb any change in stored energy].
* **TB with ramping**: TB's own schedule (target +1 in its top intervals, -1 in its bottom ones, 0 otherwise,
  starting from 0 MW) delivered on the dispatch rule: each interval's energy is (previous target + target) / 2 x
  5 min. Each pick delivers half its energy in its own interval and half in the next. The ramp tail after midnight
  is priced at the next day's first interval. Because TB picks the extremes, this can only lower it.
* **TB at midday**: the day's TB computed from actual 5-minute prices to 12:00 and, for the rest of the calendar day,
  the PD run in force at 12:00 (each half-hour price repeated for its six 5-minute intervals). Compared with actual
  TB: what the afternoon and evening looked like when they had to be planned.
* **Where TB landed** (`tb_timing_at`, `mid_*` columns in `tb_daily`): on that same midday view, PD's discharge
  window = the 5-minute intervals after 12:00 whose price is at or above the N-th highest of the day (ties kept, so
  a whole price-cap plateau counts); the charge window likewise with the N-th lowest. Compared with actual TB's own
  picks after 12:00: how many of its discharge intervals came inside PD's window, before it started or after it
  ended (`mid_dis_in/before/after`; intervals between two blocks of a split window count as neither). Monthly shares
  pool intervals over the days where both exist (`mid_days_compared`); `mid_days_none_in` = days with none inside.
  Days left out: `mid_days_no_window` (PD put none of TB's discharge after 12:00: as seen at noon, the day's best
  prices had already passed) and `mid_days_no_actual_after` (actual TB did all its discharging before 12:00).
  `day_dis_before_window_share` = TB's discharge before 12:00 plus its after-12:00 discharge before PD's window, as a
  share of all its discharge.
* **Discharge before charge** (`tb_daily`): `discharge_before_noon` = share of TB's discharge intervals ending by
  12:00; `discharge_before_charge` = the largest running excess of TB's discharge over its charging in the calendar
  day, as a share of a full discharge, i.e. what a battery would need to hold at midnight to follow TB. Monthly:
  `dis_before_noon_share`, `discharge_before_charge_mean`, `days_half_before_noon` / `days_half_before_charge`.
* **PD when charging was done** (`charge_end_daily`): per asset and calendar day. Charging done = the 5-minute
  interval by which the battery had done 90% of its charging (SCADA below zero) between 9:30am and 6pm; days with no
  interval charging at 5% of MW, or less than 5% of storage charged, are left out. PD run = the latest published by
  then. Evening = the half-hours from the next half-hour boundary to midnight. `pd_best` / `actual_best` = mean of
  the best `2 x tb_hours` half-hours in that PD run / in actual half-hour prices, picked separately (so it measures
  PD, not trading). Break-even = the day's volume-weighted charge price / 0.85 (assumed round-trip efficiency).
  Margins = best hours minus break-even. Flags: `pd_above` (PD best > actual best); `half_lost` (PD margin at least
  $30 and the actual margin half of it or less); `no_payback` (PD margin > 0, actual margin <= 0).
* **PD gave up** (day cards, `headline`): the PD run from which PD's peak for the rest of the day stayed below
  $1,000, having been $1,000 or more earlier.
* **PD days** (`pd_days`): by hours ahead, days on which any PD run showed a half-hour of $300+, and whether a
  half-hour actually reached $300 at any time that day. Counting days stops a price-cap forecast repeated by many
  runs from counting many times.
* **Ramp effect on actual dispatch**: from `MMS.DISPATCHLOAD`, per operating day, sum of
  price x (previous TOTALCLEARED - TOTALCLEARED) / 2 / 12, i.e. ramping in a straight line from one target to the
  next against holding each target for the whole interval. Negative = the ramp cost money. Where the previous
  interval is missing, INITIALMW is the start. The gap between INITIALMW (measured) and the previous target is
  valued separately as `start_offset_value` (telemetry, regulation FCAS) and is not part of the ramp effect.
* **PD scores**: every PD half-hour forecast, by hours ahead (under 2, 2-6, 6-12, 12-24, 24-48).
  False alarm = share of PD calls ($300+ or below $0) that didn't happen at the actual half-hour price.
  Miss = share of actual events that PD hadn't called.
* **PD views**: the PD run in force at 4pm the day before, and same-day views at 11:00, 12:00 and 16:00. The run
  used for a time `S` is the one that started at `S - 30 min`; it is ignored if its `LASTCHANGED` is after `S`.
* **Realised** (bridge and day cards): SCADA MW x 5-minute price per operating day (9:30am-9:30am). SCADAVALUE is
  the MW at the start of each interval; interval MW is the mean of consecutive readings. Not reconciled to
  settlement; excludes FCAS and loss factors.
* **Availability**: mean `AVAILABILITY` in `DISPATCHLOAD` as a share of the asset's MW in `config/assets.csv`.
* **Outages**: `config/outages.csv` (`asset,first_op_day,last_op_day,note`, operating days, inclusive) lists
  asset-days to leave out of the realised, ramp and charge-end figures. They appear in `exclusions.csv`.

## Data

NEMPoint (`https://www.neopoint.com.au/data/query`): `MMS.PREDISPATCHPRICE` (PD, 48 runs a day),
`MMS.DISPATCHPRICE` (5-minute realised RRP, INTERVENTION=0), `MMS.DISPATCHLOAD` (INITIALMW, TOTALCLEARED target,
AVAILABILITY; the INTERVENTION=1 row is kept where both exist, as that is the dispatched one) and
`MMS.DISPATCH_UNIT_SCADA`. The API key is read from `NEMPOINT_API_KEY` and sent in the POST body. TLS uses the
Windows trust store (corporate proxy).

* `PREDISPATCHSEQNO` = trading day (starts 04:00) + run index 1..48. Run PP starts at 04:00 + (PP-1) x 30 min and
  is published about 90 s later. Runs published before about 12:30 stop at 4am the next morning.
* PD is 30-minute; a PD half-hour is compared with the mean of its six realised 5-minute prices.
* Nothing is dropped silently: unusable days go to `exclusions.csv` with a reason code.
* Cached queries live in `data/cache` and are only written for data older than two days.

## Branding

`src/pdreal/brand.py`: Akaysha palette from `brand/Compressed Brand Book - Nov 2024.pdf`; Baikal (weight 300,
width 85) instanced from `brand/Baikal VAR-VF.ttf` into `data/fonts/`; logos are extracted unaltered from
`brand/Akaysha Powerpoint Template.potx` into `data/brand/`. The Word note uses Inter.
