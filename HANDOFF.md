# Handoff: 2026-12-17, late evening (not a git repo, nothing committed)

## Goal
Monthly add-on to the trading metrics (for investors and leadership via the CAMA report). Priority set by the user on
17 Dec: show clearly that **PD prices are often not realised and charging decisions made in the day can fall
through** when later prices differ from PD. Also: the TB2/TB4 gap explained; TB isn't a runnable schedule; challenging
days (e.g. 4 Dec). WSB `WTAHB1` (850 MW / 1,680 MWh, vs TB2) and Orana `ORABESS1` (415 MW / 1,660 MWh, vs TB4), both
fully merchant (`config/assets.csv`).

## Done (all run; 58 tests pass: `$env:PYTHONPATH="src;."; C:\Anaconda3\python.exe -m pytest -q`)
- **Discharge before charge / morning discharge** (user asked to fold in, 17 Dec): `discharge_before_noon` in
  `tb_day`; monthly + headline `dis_before_noon_share`, `discharge_before_charge_mean`, `days_half_*`; timing summary
  `mid_days_no_window`, `mid_days_no_actual_after`, `day_dis_before_window_share`. Sep-15 Dec: 39% of TB2's discharge
  before 12pm, 37% needed in battery at midnight, 61% before PD's midday window (Nov: 40% / 38% / 58%). In the note:
  Summary bullet, Section 3 "days left out" bullet, Appendix A "Out of order" bullet + monthly table, method note,
  and day cards say when TB's discharge was all morning.
- **Charts interspersed** (user, 17 Dec): `figure()` places each chart after the text that discusses it; no more
  chart pages at the back. PD price calls chart moved to last appendix number (Appendix B).
- **PD when charging was done** (`evidence.charge_end_view`, `charge_end_daily.csv`, chart `6_pd_at_charge_end.png`).
  Sep-15 Dec: PD's evening above what came on 82/101 days (WSB) and 80/97 (Orana), median +$16 / +$14.
- **Where TB landed vs PD's midday window** (new this round): `evidence.tb_timing_at`, `tb_timing_stats`,
  `timing_summary`; `mid_*` columns in `tb_daily`/`tb_monthly`; chart `7_tb_timing_at_midday.png` (one row per day,
  green = PD's window, black = actual TB picks). Sep-15 Dec: TB2 26% inside / 39% before / 19% after, none inside on
  25 of 88 days, PD's window median 2 h from 6:30pm; TB4 54% / 23% / 11%, none inside on 7 of 95. Charge side: 56%
  (TB2) / 77% (TB4) inside PD's window. 4 Dec: 1 of 24 TB2 intervals inside (23 earlier); 3 Dec: 22 of 24 inside.
- Note (`notes/build_evidence_note.py`): summary bullet "Where prices came differed from where PD put them"; Section 3
  bullet + monthly table; automatic "Where TB landed" line on every challenging day; method note. Charts now:
  1 charge end, 2 bridge, 3 day ahead, 4 TB at midday, 5 TB timing (full width), 6-8 day cards (4 Dec, 3 Dec,
  12 Oct), A1-A6.
- **Market-wide PD line in the note** (user approved): read from the matching `outputs/peer_check_*/peer_bridge.csv`.
  13 other NSW batteries >= 50 MW: PD above what came on 78-88% of days (Nov: 80-93%), median $14-21. Peer check run
  for Sep-15 Dec and Nov.
- 4 Dec commentary: Orana's discharge through the -$1,000 intervals reflects "the combined difficulty of managing
  constraints and virtual toll nominations" (user's wording).
- Both packs re-run; both notes built and rendered (Sep-Dec 17 pages, Nov 15). README updated.

## Decisions and rejected options
- **Rejected: a PD-following trader exhibit / new trading-vs-perfect-foresight benchmark** (exists elsewhere).
- **Rejected: a perfect-foresight line** in the note (user, 17 Dec).
- **Rejected: wide evening/overnight windows.** Model at 5-minute interval level.
- WSB's low availability: **note it without assigning cause**. Stated automatically for any asset-month below 80%.
- Charging done = 90% of the 9:30am-6pm charge. RTE 0.85 assumed. Best hours picked separately in PD and actual.
- Timing: PD's window keeps ties at the N-th price (a price-cap plateau counts whole), so it can be wider than N.
- Peer results stay private except the one market-wide PD line. Don't reconcile to settlement yet.

## Open points (to raise with the user)
- "Virtual toll nominations" (Orana, 4 Dec) sits awkwardly with treating Orana as fully merchant; user's call.
- Suggestions offered, not built: (a) value of TB at PD's midday timing (close to the rejected PD-following exhibit);
  (b) PD's midday window + actual TB marks on day-card panel A; (c) the timing view at other publication times.
- WSB 10 Oct 07:20 charging 199 MW at $23,200 with availability 0 (ramp +$203k). Not in the note.
- `commentary.md` numbers are hand-typed; re-check if the Sep-Dec pack is re-run.

## Next step
User reviews `outputs/evidence_NSW1_20260901_20261215/TB_and_PD_evidence_note.pdf`. Rebuild after changes:
`C:\Anaconda3\python.exe -m pdreal evidence --start 2026-09-01 --end 2026-12-15 --days 2026-12-04`, then
`C:\Anaconda3\python.exe notes\build_evidence_note.py <pack_dir> <python-docx dir>` and `notes\render_docx.ps1`.

## Gotchas
- Python: `C:\Anaconda3\python.exe` with `$env:PYTHONPATH="src"` (tests need `"src;."`). Bare `python` is the
  Windows Store stub. PowerShell 5.1: inline `python -c` with quotes breaks; pipe a here-string to `python -` instead.
- python-docx/pymupdf aren't in Anaconda: `pip install --target <folder>` (pulls numpy 2.5) and **append** that
  folder to sys.path, never prepend. No node/pandoc/LibreOffice: render via Word COM (`notes/render_docx.ps1`).
- matplotlib: `text.parse_math` is off (titles use `$`). Fonts: Baikal static instances in `data/fonts/`; Word needs
  the Inter font-table entry (the builder adds it) or it falls back to a serif.
- NEMPoint: `NEMPOINT_API_KEY` env var, sent in the POST body; TLS via `truststore` (Netskope). Never `verify=False`.
  A bad key returns HTML with status 200. Cache in `data/cache` holds only data at least 2 days old, so the last
  days of a recent range are refetched each run. `MMS.DUDETAIL` has MAXCAPACITY/MAXSTORAGECAPACITY.
- PD run PP starts at 04:00 + (PP-1)x30min and publishes about 90s later. Runs before about 12:30 end at 04:00 the
  next day. DISPATCHLOAD: keep the INTERVENTION=1 row where both exist.
- SCADAVALUE is the MW at the interval start; positive = discharge. `C:\Dev\EM_Monthly_Report\reference\` is
  read-only and never imported.
