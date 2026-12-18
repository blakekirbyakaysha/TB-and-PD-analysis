# Review the TB vs realised evidence note and propose targeted analysis

You're picking up an existing project in `c:\Dev\PD vs realised price` (Python package `src/pdreal`, not a git
repo). Read `HANDOFF.md` and `README.md` first: they describe the code, data, outputs and the decisions so far.

## What the work is for
An add-on to Akaysha's existing monthly trading metrics, read by investors and leadership via the CAMA report. It
must give clear evidence that:
1. capturing raw TB2/TB4 is impossible from a technical, trading and ramping point of view;
2. pre-dispatch (PD) prices are an unreliable signal;
3. trading performance can still be considered good despite the gap to TB2/TB4;
4. some days are particularly challenging (e.g. 4 Dec 2026: the market expected a big evening that never came).

It is built to be reported monthly, to explain the gap between TB spreads and realised spreads. Batteries: WSB
(`WTAHB1`, 850 MW / 1,680 MWh, compared with TB2) and Orana (`ORABESS1`, 415 MW / 1,660 MWh, compared with TB4),
both treated as fully merchant.

## Read
- The note: `outputs/evidence_NSW1_20260901_20261215/TB_and_PD_evidence_note.pdf` (1 Sep – 15 Dec 2026; 4 pages of
  text, then charts) and its analyst commentary, `commentary.md` in the same folder.
- The single-month version: `outputs/evidence_NSW1_20261101_20261130/TB_and_PD_evidence_note.pdf`. It has no
  commentary, so it shows what a routine monthly note looks like.
- The CSVs in each pack. `monthly.csv` is the core table; definitions are in the README.
- The user's earlier comments: `TB_and_PD_evidence_note_reviewer_comments.docx` in the Sep–Dec pack (4 Word comments,
  since addressed). Useful to see what confused the reader.
- Code: `src/pdreal/evidence.py` (all metrics) and `notes/build_evidence_note.py` (the note, templated from the CSVs).

To view PDF pages, rasterise them with PyMuPDF. Install it into your own scratchpad
(`pip install --target <scratchpad>\pylib pymupdf python-docx`) and **append** that folder to `sys.path`, never
prepend it (it pulls a newer numpy that breaks pandas). Python is `C:\Anaconda3\python.exe` with
`$env:PYTHONPATH="src"`.

## Task 1: review the document
Read it as the target reader would: an investor or executive, not a trader. For each of the four points, say:
- how convincingly the note shows it now (strong / partial / weak), and why;
- what a sceptical reader would push back on, and whether the note answers it;
- anything overstated, ambiguous or unsupported, with the page or chart number.

Also check the numbers quoted in the text against the CSVs, whether the charts are readable at print size, and
whether the November note stands on its own without commentary. Point 3 ("trading is still good") is probably the
weakest: it rests on the TB vs realised bridge and on TB being concentrated in a few days. Test it hard.

## Task 2: suggest targeted new analysis
Propose at most five additions, ranked by how much they strengthen the case for the effort. For each, give:
- which of the four points it supports;
- what it would show, with an honest view of the likely result (it may not help);
- the data: the NEMPoint MMS tables already used are DISPATCHPRICE, PREDISPATCHPRICE, DISPATCHLOAD and
  DISPATCH_UNIT_SCADA; say if anything new is needed;
- a method sketch at 5-minute interval level;
- how it fits the monthly report (one number, a table column or a chart);
- the effort.

Ideas to weigh, not a list to adopt:
- **Peer comparison:** realised value per MWh of storage against TB for other NSW (or NEM) batteries, from public
  SCADA and prices. If peers capture a similar or lower share of TB, the gap is structural, which supports point 3
  directly. Caveat: peers' contracts and FCAS roles are unknown.
- **MW-swing feasibility:** how often TB's schedule needs a swing bigger than the unit's ramp rate allows
  (RAMPUPRATE / RAMPDOWNRATE in DISPATCHLOAD), or a full charge-to-discharge flip within one interval.
- **Price persistence:** how long high and negative prices last (one 5-minute spike or a sustained period), i.e. how
  much of TB comes from intervals too brief to act on.
- **FCAS and availability** as explanations for "part of a daily cycle not used" (realised excludes FCAS revenue).
- **When PD gave up the forecast spike** on challenging days, i.e. how late the signal changed.

## Constraints (agreed with the user; don't re-propose)
- No PD-following trader exhibit and no new trading-vs-perfect-foresight benchmark: those exist in the user's other
  metrics. Keep this a simple add-on.
- Model at 5-minute interval level, not wide evening or overnight windows.
- Don't reconcile to settlement yet. Treat both batteries as fully merchant. Open question: WSB's availability
  averaged 45% (Sep) and 60% (Oct) of 850 MW, possibly a network-support reserve. Flag it; don't assume.
- Not a git repo: don't delete or overwrite outputs without asking. `C:\Dev\EM_Monthly_Report\reference\` is
  read-only and never imported.
- The NEMPoint key is in the env var `NEMPOINT_API_KEY`, sent in the POST body. Never use `verify=False`.

## Output
A short written review (Task 1, grouped by the four points, then a list of document fixes with page or chart
references) and the ranked proposals (Task 2). Don't change code or outputs: wait for the user to choose.
