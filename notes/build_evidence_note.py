"""Build the branded Word note for an evidence pack (outputs/evidence_*).

usage: python notes/build_evidence_note.py <pack_dir> [<extra_lib_dir>]

Every number in the note is read from the pack's CSVs, so the same script builds the note for any month or
period, e.g.

    python -m pdreal evidence --month 2026-11
    python notes/build_evidence_note.py outputs/evidence_NSW1_20261101_20261130

The note runs: Summary; 1 charging on PD (the PD run in force when charging was done vs the evening that came);
2 the gap to TB2/TB4 month by month; 3 PD more broadly (day ahead, high prices counted by day, TB at midday, and
where TB's discharge landed against where PD put it at midday);
4 challenging days; Appendix A (TB is not a schedule: fragmentation, discharge before charge, ramping); Appendix B (PD
scored forecast by forecast); method notes. Charts sit in the text where they are discussed, numbered 1, 2, ... in
the main sections and A1, A2, ... in the appendices.

Analyst commentary is optional. Put a ``commentary.md`` in the pack folder with sections like

    ## overview
    Why this month's gap is what it is. Shown in Section 2 after the TB vs realised tables.

    ## 2026-12-04 | The evening everyone expected, and what came instead
    Narrative for a challenging day. Replaces the automatic facts for that day.

Paragraphs are separated by blank lines and **bold** works. Text before the first section is ignored.

Needs python-docx (pip install python-docx). If it is installed into a side folder with pip --target, pass that
folder as <extra_lib_dir>: it is appended to sys.path so the main environment's numpy/pandas still win. Render to
PDF with notes/render_docx.ps1 (Word COM) to check the layout.
"""
import re
import sys
import zipfile
from pathlib import Path

if len(sys.argv) > 2:
    sys.path.append(sys.argv[2])

import numpy as np
import pandas as pd
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image

PACK = Path(sys.argv[1])
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pdreal.brand import logo as brand_logo  # noqa: E402  (extracts the official logo from the brand template)
from pdreal.common import load_assets  # noqa: E402
from pdreal.evidence import (CHARGE_DONE_SHARE, CHARGE_MIN_SHARE, GAVE_UP_LEVEL,  # noqa: E402
                             HALF_LOST_MIN_MARGIN, timing_summary)

PINE, INK2, OFF, TINT = "003723", "5A655F", "F2F3F0", "DCEBE1"
FONT = "Inter"  # the brand fallback font and the PowerPoint template's theme font
CONTENT_W = 17.0  # cm
PAGE_H = 24.6  # cm of usable height for charts on a page


# ====================================================================================== data

def read(name, **kw):
    p = PACK / f"{name}.csv"
    return pd.read_csv(p, **kw) if p.exists() else pd.DataFrame()


monthly = read("monthly")
tb = read("tb_daily", parse_dates=["day"])
tbm = read("tb_monthly")
scores = read("pd_scores")
pdd = read("pd_days")
da = read("day_ahead", parse_dates=["day"])
rd = read("realised_daily", parse_dates=["day"])
rp = read("ramp_daily", parse_dates=["day"])
ce = read("charge_end_daily", parse_dates=["day", "charge_end", "pd_published"])
cd = read("challenging_days", parse_dates=["day"])
excl = read("exclusions", parse_dates=["day"])
H = read("headline").set_index("metric")["value"]
if monthly.empty or "chgend_days" not in monthly or "mid_act_dis_n" not in tb:
    raise SystemExit(f"{PACK} is missing monthly.csv or its charge-end / timing columns: re-run "
                     "`python -m pdreal evidence` with the current code")

# Private peer check for the same period (notes/peer_check.py), if it has been run: used for one market-wide fact.
PEER_DIR = PACK.parent / PACK.name.replace("evidence_", "peer_check_", 1)
peer = pd.read_csv(PEER_DIR / "peer_bridge.csv") if (PEER_DIR / "peer_bridge.csv").exists() else pd.DataFrame()


def h(key, default=np.nan):
    try:
        return float(H[key])
    except (KeyError, TypeError, ValueError):
        return default


REGION = PACK.name.split("_")[1] if PACK.name.startswith("evidence_") else ""
PERIOD = str(H.get("period", ""))
config = {a.name: a for a in load_assets(ROOT / "config" / "assets.csv")}
ASSETS = [config[n] for n in dict.fromkeys(monthly["asset"]) if n in config]
BY_NAME = {a.name: a for a in ASSETS}
MONTHS = [m for m in dict.fromkeys(monthly["month"]) if m != "all"]
ROWS = MONTHS + (["all"] if len(MONTHS) > 1 else [])
if "month" in scores:
    scores = scores[scores["month"] == "all"]
if "month" in pdd:
    pdd = pdd[pdd["month"] == "all"]
pdd = pdd.set_index("lead") if len(pdd) else pdd


def mrow(asset, month):
    return monthly[(monthly["asset"] == asset) & (monthly["month"] == month)].iloc[0]


def money(v, signed=False):
    if v is None or not np.isfinite(v):
        return "n/a"
    s = f"${abs(v):,.0f}"
    return "−" + s if v < 0 else ("+" + s if signed and v > 0 else s)


def pct(v):
    return f"{v:.0%}" if v is not None and np.isfinite(v) else "n/a"


def kmoney(v):
    return "n/a" if not np.isfinite(v) else ("−" if v < 0 else "+") + f"${abs(v) / 1000:,.0f}k"


def dlong(d):
    return f"{d.day} {d:%B}"


def mlabel(m):
    if m == "all":
        return "Whole period"
    p = pd.Period(m)
    days = int(tbm.loc[(tbm["tb_label"] == "TB2") & (tbm["month"] == m), "days"].max()) if len(tbm) else p.days_in_month
    return p.strftime("%b %Y") + ("" if days == p.days_in_month else f" ({days} days)")


def mname(m):
    return pd.Period(m).strftime("%B")


def clock(hhmm):
    hh, mm = (int(x) for x in hhmm.split(":"))
    suffix = "am" if hh < 12 else "pm"
    return f"{hh % 12 or 12}" + (f":{mm:02d}" if mm else "") + suffix


def tclock(ts):
    """A timestamp as '1:40pm', to the nearest minute."""
    return clock(f"{pd.Timestamp(ts).round('min'):%H:%M}")


def hclock(hours):
    """Hours after midnight (e.g. a median of 13.92) as '1:55pm', to the nearest 5 minutes."""
    return tclock((pd.Timestamp("2000-01-01") + pd.Timedelta(hours=float(hours))).round("5min"))


def and_join(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def dlist(days):
    """'12, 10 and 9 October' when the days share a month, else '30 September and 2 October'."""
    days = list(days)
    if len({(d.year, d.month) for d in days}) == 1:
        return and_join([str(d.day) for d in days]) + f" {days[0]:%B}"
    return and_join([dlong(d) for d in days])


def words(n):
    return {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine"}.get(n, str(n))


def ndays(n):
    return "no days" if n == 0 else f"{n:.0f} {'day' if n == 1 else 'days'}"


def window_text(s):
    """'17:30-19:00,20:00-20:30' -> '5:30–7pm and 8–8:30pm'."""
    parts = []
    for block in str(s).split(","):
        a, b = (clock(x if x != "24:00" else "00:00") for x in block.split("-"))
        same = a[-2:] == b[-2:]
        parts.append(f"{a[:-2] if same else a}–{'midnight' if block.endswith('24:00') else b}")
    return and_join(parts)


def got_there(called, hit):
    """'prices got there on 5 of them' / 'prices did not get there on any of them'."""
    if hit > 0:
        return f"prices got there on {hit:.0f}" + (" of them" if called > 1 else "")
    return "prices did not get there" + (" on any of them" if called > 1 else "")


def hours(a):
    """'two hours' for a TB2 battery: the length of a full discharge at rated power, as the charge-end view uses."""
    return f"{words(int(a.tb_hours))} hours"


def lead_label(lead):
    return lead.replace("under ", "Under ").replace("-", "–").replace("h", " hours")


def read_commentary():
    p = PACK / "commentary.md"
    out = {}
    if not p.exists():
        return out
    key = None
    for line in p.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            k, _, title = m.group(1).partition("|")
            key = k.strip().lower()
            out[key] = {"title": title.strip(), "lines": []}
        elif key:
            out[key]["lines"].append(line)
    for v in out.values():
        v["paras"] = [" ".join(t.split()) for t in re.split(r"\n\s*\n", "\n".join(v["lines"])) if t.strip()]
    return out


NOTES = read_commentary()

# Day cards, in the order the pack drew them (requested days first).
CARD_DAYS = list(dict.fromkeys(pd.Timestamp(m.group(1)) for k in H.index if (m := re.match(r"captured_(\d{8})_", k))))
REQUESTED = set(cd.loc[cd["why"] == "requested", "day"]) if "why" in cd else set()


def window(d):
    w = H.get(f"ramp_window_{d:%Y%m%d}")
    return f", {clock(w.split('-')[0])}–{clock(w.split('-')[1])}" if isinstance(w, str) and "-" in w else ""


# Charts sit in the text next to where they are discussed (figure()). The main run is numbered 1, 2, ...; the appendix
# A1, A2, ...; both lists are in the order the charts appear. Numbers come from what exists in the pack.
MAIN = [
    ("6_pd_at_charge_end.png", "PD's evening when charging was done vs the evening that came, every day"),
    ("0_tb_vs_realised.png", "TB vs realised per MWh of storage a day, by month"),
    ("4_pd_day_ahead_peaks.png", "Day-before PD peak vs actual peak, every day"),
    ("5_tb_at_midday.png", "TB2/TB4 as it looked at midday vs actual, by month"),
    ("7_tb_timing_at_midday.png", "Where TB2/TB4's discharge landed vs where PD put it at midday, every day"),
    *[(f"day_{d:%Y%m%d}.png", f"{d:%a} {dlong(d)}") for d in CARD_DAYS],
]
APPX = [
    ("1_tb_example_day.png", "TB2's picks on a typical day"),
    ("2_tb_ramping.png", "TB2/TB4 as reported and delivered with dispatch ramping, by month"),
    *[(f"day_{d:%Y%m%d}_ramp.png", f"{dlong(d)}{window(d)}: what the 5-minute ramp cost or gained") for d in CARD_DAYS],
]
RAMP_WORST = pd.Timestamp(H["ramp_worst_day"]) if "ramp_worst_day" in H else None
if RAMP_WORST is not None and RAMP_WORST not in CARD_DAYS:
    APPX.append((f"day_{RAMP_WORST:%Y%m%d}_ramp.png",
                 f"{dlong(RAMP_WORST)}{window(RAMP_WORST)}: the period's worst day for the 5-minute ramp"))
APPX.append(("3_pd_price_calls.png", "How often PD's high and negative price forecasts came true, forecast by forecast"))
MAIN = [(f, c) for f, c in MAIN if (PACK / f).exists()]
APPX = [(f, c) for f, c in APPX if (PACK / f).exists()]
NO = {**{f: str(i + 1) for i, (f, _) in enumerate(MAIN)}, **{f: f"A{i + 1}" for i, (f, _) in enumerate(APPX)}}


def chn(*files):
    """'Chart 2' / 'Charts 7 and A4' for the charts that exist, else ''."""
    n = [NO[f] for f in files if f in NO]
    if not n:
        return ""
    return f"Chart {n[0]}" if len(n) == 1 else f"Charts {and_join(n)}"


def ch(*files):
    return f" ({chn(*files)})" if chn(*files) else ""


# ====================================================================================== document

doc = Document()
sec = doc.sections[0]
sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
for side in ("left_margin", "right_margin"):
    setattr(sec, side, Cm(2.0))
sec.top_margin, sec.bottom_margin = Cm(1.6), Cm(1.8)


def set_font(style, size, bold=False, colour="000000"):
    style.font.name = FONT
    style.font.size = Pt(size)
    style.font.bold = bold
    style.font.color.rgb = RGBColor.from_string(colour)
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), FONT)


st = doc.styles
set_font(st["Normal"], 10.5)
st["Normal"].paragraph_format.space_after = Pt(6)
st["Normal"].paragraph_format.line_spacing = 1.15
for name, size, before in (("Heading 1", 13.5, 14), ("Heading 2", 11.5, 10)):
    set_font(st[name], size, bold=True, colour=PINE)
    pf = st[name].paragraph_format
    pf.space_before, pf.space_after, pf.keep_with_next = Pt(before), Pt(4), True
set_font(st["List Bullet"], 10.5)
st["List Bullet"].paragraph_format.space_after = Pt(4)


def shade(cell, fill):
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcpr.append(shd)


def cell_margins(table, top=120, bottom=120, left=200, right=200):
    mar = OxmlElement("w:tblCellMar")
    for side, v in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        e = OxmlElement(f"w:{side}")
        e.set(qn("w:w"), str(v))
        e.set(qn("w:type"), "dxa")
        mar.append(e)
    table._tbl.tblPr.append(mar)


def no_borders(table):
    b = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{side}")
        e.set(qn("w:val"), "nil")
        b.append(e)
    table._tbl.tblPr.append(b)


def add_runs(p, text, size=None, colour=None, bold=False, italic=False):
    """Text with **bold** spans."""
    for i, part in enumerate(text.split("**")):
        if not part:
            continue
        r = p.add_run(part)
        r.bold = bold or (i % 2 == 1)
        r.italic = italic
        if size:
            r.font.size = Pt(size)
        if colour:
            r.font.color.rgb = RGBColor.from_string(colour)
    return p


def para(text="", size=None, colour=None, bold=False, after=None):
    p = doc.add_paragraph()
    if text:
        add_runs(p, text, size, colour, bold)
    if after is not None:
        p.paragraph_format.space_after = Pt(after)
    return p


def bullet(text, size=None, colour=None):
    return add_runs(doc.add_paragraph(style="List Bullet"), text, size, colour)


def caption(text):
    return para(text, size=8.5, colour=INK2, after=8)


PLACED = set()
TITLES = dict(MAIN + APPX)


def figure(*files):
    """Put each chart (title + picture) here in the text, once. A chart that doesn't exist is skipped. The title is
    kept with the picture, so Word moves both to the next page together rather than splitting them."""
    for fname in files:
        if fname not in NO or fname in PLACED:
            continue
        PLACED.add(fname)
        w, hgt = Image.open(PACK / fname).size
        ratio = hgt / w
        # Full width for the wide charts and the monthly bridge (dense small multiples); 15.5 cm for the rest; never
        # taller than a page.
        width = CONTENT_W if ratio < 0.7 or fname.startswith(("0_", "7_")) else 15.5
        width = min(width, (PAGE_H - 1.5) / ratio)
        cp = add_runs(doc.add_paragraph(), f"Chart {NO[fname]}. {TITLES[fname]}", size=10, bold=True,
                      colour=PINE).paragraph_format
        cp.keep_with_next = True
        cp.space_before = Pt(6)
        pic = doc.add_paragraph()
        pic.add_run().add_picture(str(PACK / fname), width=Cm(width))
        pic.alignment = WD_ALIGN_PARAGRAPH.CENTER
        pic.paragraph_format.space_after = Pt(10)


def _write_cell(cl, text, size, colour, bold, left):
    cl.paragraphs[0].text = ""
    for j, line in enumerate(str(text).split("\n")):
        p = cl.paragraphs[0] if j == 0 else cl.add_paragraph()
        add_runs(p, line, size=size, colour=colour, bold=bold)
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.keep_with_next = True  # keep each table on one page
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT if left else WD_ALIGN_PARAGRAPH.RIGHT


def table(header, rows, widths, size=8.5):
    """Brand table. A row given as a string is a group heading spanning the table; a row given as
    ("bold", [cells]) is a total row."""
    t = doc.add_table(rows=1, cols=len(header))
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    no_borders(t)
    cell_margins(t, 60, 60, 80, 80)
    for i, (hd, w) in enumerate(zip(header, widths)):
        cl = t.rows[0].cells[i]
        cl.width = Cm(w)
        shade(cl, PINE)
        _write_cell(cl, hd, size, "FFFFFF", True, i == 0)
    stripe = 0
    for r in rows:
        row = t.add_row()
        for i, w in enumerate(widths):
            row.cells[i].width = Cm(w)
        if isinstance(r, str):
            cl = row.cells[0].merge(row.cells[-1])
            shade(cl, TINT)
            _write_cell(cl, r, size, PINE, True, True)
            stripe = 0
            continue
        bold, cells = r if isinstance(r, tuple) else (False, r)
        for i, v in enumerate(cells):
            cl = row.cells[i]
            if stripe % 2 == 0:
                shade(cl, OFF)
            _write_cell(cl, v, size, None, bold, i == 0)
        stripe += 1
    # Each group stays on one page, but the table may break before a group heading; the header row repeats.
    for i, r in enumerate(rows):
        if isinstance(r, str) and i > 0:
            for cl in t.rows[i].cells:  # t.rows[i] is the row just before this heading (row 0 is the header)
                for p in cl.paragraphs:
                    p.paragraph_format.keep_with_next = False
    el = OxmlElement("w:tblHeader")
    el.set(qn("w:val"), "true")
    t.rows[0]._tr.get_or_add_trPr().append(el)
    return t


# ------------------------------------------------------------------ header band (white Linear logo on Pine)
band = doc.add_table(rows=1, cols=1)
band.alignment = WD_TABLE_ALIGNMENT.CENTER
no_borders(band)
cell_margins(band, 260, 260, 320, 320)
c = band.cell(0, 0)
c.width = Cm(CONTENT_W)
shade(c, PINE)
p = c.paragraphs[0]
logo = brand_logo("linear_white")
if logo is not None:
    p.add_run().add_picture(str(logo), height=Cm(0.75))
p.paragraph_format.space_after = Pt(10)
add_runs(c.add_paragraph(), "Charging on pre-dispatch, and the gap to TB2/TB4",
         size=17, colour="FFFFFF", bold=True).paragraph_format.space_after = Pt(4)
add_runs(c.add_paragraph(), f"{REGION} · {PERIOD} · A supplement to the monthly trading metrics",
         size=10, colour="FFFFFF").paragraph_format.space_after = Pt(0)
para(after=2)

# ====================================================================================== facts used in several places

ALL = {a.name: mrow(a.name, "all") for a in ASSETS}
tb2 = tb[tb["tb_label"] == "TB2"]
hi = scores[scores["event"] == "high"].set_index("lead")
neg = scores[scores["event"] == "negative"].set_index("lead")
THR = float(hi["threshold"].iloc[0]) if len(hi) else 300.0
mid2 = tb2.dropna(subset=["tb_midday"]) if "tb_midday" in tb2 else tb2.iloc[0:0]
mid4 = tb[tb["tb_label"] == "TB4"].dropna(subset=["tb_midday"]) if "tb_midday" in tb else tb.iloc[0:0]
worst_day = pd.Timestamp(H["tb2_worst_ramp_day"]) if "tb2_worst_ramp_day" in H else None
ramp_gap = h("tb2_mean") - h("tb2_ramped_mean")
CE_ASSETS = [a for a in ASSETS if ALL[a.name]["chgend_days"] > 0]


def ce_row(a, d):
    x = ce[(ce["asset"] == a.name) & (ce["day"] == d)]
    return x.iloc[0] if len(x) else None


tbt = tb.dropna(subset=["mid_act_dis_n"]).assign(month=lambda x: x["day"].dt.to_period("M").astype(str))
TIM = {lab: timing_summary(g) for lab, g in tbt.groupby("tb_label")}
TIM_M = {(lab, m): timing_summary(g) for (lab, m), g in tbt.groupby(["tb_label", "month"])}
TLABS = [lab for lab in ("TB2", "TB4") if TIM.get(lab, {}).get("mid_days_compared", 0) > 0]


def window_start_h(s):
    return float(str(s)[:2]) + float(str(s)[3:5]) / 60 if isinstance(s, str) and s else np.nan


# Peers: every other NSW battery of 50 MW or more in the private peer check, with enough charge-end days.
ours = {a.duid for a in ASSETS}
PEERS = (peer[(peer["month"] == "all") & ~peer["duid"].isin(ours) & (peer["chgend_days"] >= 20)]
         if len(peer) and "chgend_days" in peer else pd.DataFrame())
if len(PEERS):
    PEERS = PEERS.assign(above=PEERS["chgend_pd_above_days"] / PEERS["chgend_days"])


def per_asset(fmt, assets=None):
    """'82 of 101 days for WSB and 80 of 97 for Orana' style lists: fmt(asset, monthly 'all' row) -> text."""
    return and_join([fmt(a, ALL[a.name]) for a in (assets or CE_ASSETS)])


# ====================================================================================== summary
doc.add_heading("Summary", level=1)

if CE_ASSETS:
    above = per_asset(lambda a, r: f"{r['chgend_pd_above_days']:.0f} of {r['chgend_days']:.0f} days for {a.name}")
    med = per_asset(lambda a, r: f"{money(r['chgend_overstatement_median'])}/MWh for {a.name}")
    half = per_asset(lambda a, r: f"{ndays(r['chgend_half_lost_days'])} for {a.name}")
    pay = per_asset(lambda a, r: f"{r['chgend_no_payback_days']:.0f} for {a.name}")
    bullet(f"**Charging decisions rest on a PD evening that often doesn't come.** By the time each battery had done "
           f"{CHARGE_DONE_SHARE:.0%} of its daytime charging, the latest pre-dispatch (PD) run showed better prices for the "
           f"rest of the day than actually came on {above}{ch('6_pd_at_charge_end.png')}. Usually PD was a little high "
           f"(median {med}), but on {half} at least half of the margin PD showed over the cost of the charge did not come, "
           f"and on {pay} the evening that came did not pay back the charge at all."
           + (f" The same check at the other {len(PEERS)} NSW batteries of 50 MW or more, each at its own charging "
              "times, found PD's best evening prices above the best that actually came on "
              f"{PEERS['above'].min():.0%}–{PEERS['above'].max():.0%} of days, depending on the battery: the "
              "overstatement is in PD, not in how our batteries charged." if len(PEERS) else ""))

called = da[da["pd_peak_da1600"] >= 5000]
hit = called[called["real_peak_da1600"] >= 5000]
hit_txt = ("none of them got there" if hit.empty else
           f"only {and_join([dlong(d) for d in hit['day']])} got there" if len(hit) < len(called) / 2 else
           f"{len(hit)} of them got there")
pd_txt = (f"**PD's high prices often did not come.** On {len(called)} days the PD run published at 4pm the day before "
          f"showed a half-hour above $5,000; {hit_txt}{ch('4_pd_day_ahead_peaks.png')}.")
if len(pdd) and "12-24h" in pdd.index:
    r12 = pdd.loc["12-24h"]
    pd_txt += (f" Counting days, PD 12–24 hours ahead showed ${THR:,.0f}/MWh or more on {ndays(r12['days_pd_called'])} "
               f"and {got_there(r12['days_pd_called'], r12['days_called_and_happened'])}.")
    if "under 2h" in pdd.index and pdd.loc["under 2h", "days_pd_called"] > 0:
        r2 = pdd.loc["under 2h"]
        pd_txt += (f" Even within two hours, PD showed it on {ndays(r2['days_pd_called'])} and "
                   f"{got_there(r2['days_pd_called'], r2['days_called_and_happened'])}.")
bullet(pd_txt)

if TLABS:
    t0 = TIM[TLABS[0]]
    other = (f" For {TLABS[1]}, whose longer window is easier to hit, it was {TIM[TLABS[1]]['mid_dis_in_share']:.0%}."
             if len(TLABS) > 1 else "")
    bullet(f"**Where prices came differed from where PD put them.** At midday PD put the rest of {TLABS[0]}'s discharge "
           f"in a block of about {words(round(t0['mid_pd_window_h_median']))} hours, usually in the evening. Only "
           f"{t0['mid_dis_in_share']:.0%} of {TLABS[0]}'s actual discharge after midday landed in it and "
           f"{t0['mid_dis_before_share']:.0%} came before it started; on {t0['mid_days_none_in']} of the "
           f"{t0['mid_days_compared']} days compared none of it landed there{ch('7_tb_timing_at_midday.png')}.{other}")

lead = ", and ".join(f"{a.name} realised {money(ALL[a.name]['realised_per_storage'])} against {a.tb_label}'s "
                     f"{money(ALL[a.name]['tb'])}" for a in ASSETS)
parts = "; ".join(
    f"for {a.name}, {money(r['gap_lower_spread'])} from a lower spread on the energy it cycled, "
    f"{money(r['gap_capacity_not_cycled'])} from using {r['cycles_per_day']:.2f} of a daily cycle rather than a full one, "
    f"and {money(r['gap_losses'])} of round-trip losses" for a in ASSETS for r in [ALL[a.name]])
bullet(f"**The gap to TB: per MWh of storage a day, {lead}.** The gap splits exactly into three "
       f"parts{ch('0_tb_vs_realised.png')}: {parts}. Trading performance is assessed separately, against the "
       "perfect-foresight benchmark in the monthly trading metrics.")

worst_txt = (f", and {money(h('tb2_worst_ramp_day_tb') - h('tb2_worst_ramp_day_ramped'))} less on {dlong(worst_day)}"
             if worst_day is not None else "")
bullet(f"**TB2 and TB4 are hindsight benchmarks, not schedules a battery can run.** They take the day's highest and lowest "
       f"5-minute prices wherever they fall: TB2's 24 discharge intervals typically sit in "
       f"{h('tb2_median_discharge_blocks'):.0f} separate blocks a day. Delivered the way NEM dispatch works, ramping in a "
       f"straight line between 5-minute targets, TB2 is worth {money(ramp_gap)}/MWh "
       f"({ramp_gap / h('tb2_mean'):.0%}) less on average{worst_txt} (Appendix A).")

if np.isfinite(h("tb2_dis_before_noon_share")):
    tb4_ = (f" ({h('tb4_dis_before_noon_share'):.0%} for TB4)" if np.isfinite(h("tb4_dis_before_noon_share")) else "")
    win_ = (f" Counting the morning, {h('tb2_day_dis_before_window_share'):.0%} of TB2's discharge came before the "
            "evening window PD pointed to at midday (Section 3)." if np.isfinite(h("tb2_day_dis_before_window_share"))
            else "")
    bullet(f"**Much of TB's discharge comes before a battery has charged.** {h('tb2_dis_before_noon_share'):.0%} of "
           f"TB2's discharge fell before 12pm{tb4_}, and on average {h('tb2_discharge_before_charge_mean'):.0%} of it "
           "came before the charging that pays for it that day. A battery that charges through the middle of the day "
           "and discharges into the evening has little to sell in the morning, so that part of TB's spread is out of "
           f"reach unless the battery holds charge from the night before (Appendix A).{win_}")

conc = monthly[monthly["month"].isin(MONTHS)].dropna(subset=["tb_top3_share"])
if len(conc) and conc["tb_top3_share"].max() >= 0.35:  # only worth saying when a few days carry the month
    c3 = conc.loc[conc["tb_top3_share"].idxmax()]
    top3 = [pd.Timestamp(x) for x in str(c3["tb_top3_days"]).split(", ")]
    when = f"In {mname(c3['month'])}" if len(MONTHS) > 1 else "This month"
    bullet(f"**A few days set TB.** {when}, {words(len(top3))} days ({dlist(top3)}) made up "
           f"{c3['tb_top3_share']:.0%} of {c3['asset']}'s {c3['tb_label']}; without them it was {money(c3['tb_excl_top3'])} "
           f"against {money(c3['tb'])}."
           + (" That month's TB mostly measures how those few days were traded." if c3["tb_top3_share"] >= 0.5 else ""))

# ====================================================================================== 1 charging on PD
if CE_ASSETS:
    doc.add_heading("1. Charging on pre-dispatch: the evening that didn't come", level=1)
    rte = h("rte_assumed", 0.85)
    para("A battery charges through the middle of the day because it expects better prices later, and the later prices "
         "it expects are largely the ones PD shows. For each battery and day, this takes the moment the battery had done "
         f"{CHARGE_DONE_SHARE:.0%} of its charging between 9:30am and 6pm, and the latest PD run published by then. It "
         "compares PD's best hours for the rest of the day (" + per_asset(lambda a, r: f"{a.name} {hours(a)}")
         + ", a full discharge at full power) with the best hours that actually came over the same half-hours"
         f"{ch('6_pd_at_charge_end.png')}. Both are measured against the charge's break-even: the average price paid "
         f"for that day's charge divided by an assumed {rte:.0%} round-trip efficiency.")
    noon = h("share_charged_by_noon")
    times = per_asset(lambda a, r: f"{hclock(r['chgend_time_median_h'])} for {a.name}")
    para("The best hours are picked separately in PD and in actual prices, so neither depends on when the battery "
         "discharged: this measures PD, not trading. Charging is spread through the day"
         + (f": by noon the batteries had done {noon:.0%} of their daytime charging" if np.isfinite(noon) else "")
         + f", and {CHARGE_DONE_SHARE:.0%} was done at a median of {times}.")

    rows = []
    for a in CE_ASSETS:
        rows.append(f"{a.name}: best {hours(a)} of the evening")
        for m in ROWS:
            r = mrow(a.name, m)
            if not r["chgend_days"] > 0:
                continue
            cells = [mlabel(m), f"{r['chgend_days']:.0f}",
                     f"{r['chgend_pd_above_days']:.0f} ({r['chgend_pd_above_days'] / r['chgend_days']:.0%})",
                     money(r["chgend_overstatement_median"], signed=True), money(r["chgend_pd_margin_median"]),
                     money(r["chgend_actual_margin_median"]),
                     f"{r['chgend_half_lost_days']:.0f} of {r['chgend_half_lost_eligible']:.0f}",
                     f"{r['chgend_no_payback_days']:.0f}"]
            rows.append((True, cells) if m == "all" else cells)
    table(["Month", "Days", "PD\nhigher", "PD minus\nwhat came,\nmedian day", "Margin\nin PD,\nmedian", "Margin\nthat came,\nmedian",
           "At least\nhalf the\nmargin lost", "Didn't pay\nback the\ncharge"],
          rows, [2.9, 1.2, 1.8, 2.1, 1.8, 1.9, 2.0, 1.9])
    caption(f"$/MWh. Days the battery charged at least {CHARGE_MIN_SHARE:.0%} of its storage between 9:30am and 6pm. "
            "PD higher: days PD's best hours of the evening were above the best hours that came. Margin: best hours of "
            f"the evening minus break-even (charge price ÷ {rte:.0%}). At least half the margin lost: of the days PD showed "
            f"a margin of ${HALF_LOST_MIN_MARGIN:,.0f}/MWh or more, days half or less of it came. Didn't pay back: PD "
            "showed a margin, but the best hours that came were below break-even.")
    figure("6_pd_at_charge_end.png")

    # Usually a little high, sometimes far too high.
    q = {a.name: ce.loc[ce["asset"] == a.name, "overstatement"].quantile(0.75) for a in CE_ASSETS}
    top = ce.sort_values("overstatement", ascending=False).drop_duplicates("day").head(3)
    top = top[top["overstatement"] > 0]
    big = and_join([f"{dlong(x['day'])} ({x['asset']}: at {tclock(x['charge_end'])} PD showed {money(x['pd_best'])} for "
                    f"its best {hours(BY_NAME[x['asset']])} and {money(x['actual_best'])} came)"
                    for _, x in top.iterrows()])
    bullet(f"**Usually a little high, sometimes far too high.** On the median day PD was above what came by "
           + per_asset(lambda a, r: f"{money(r['chgend_overstatement_median'])}/MWh for {a.name}")
           + ", and on a quarter of days by more than "
           + and_join([f"{money(q[a.name])} ({a.name})" for a in CE_ASSETS])
           + ". Over the charge's break-even, the median margin PD showed was "
           + per_asset(lambda a, r: f"{money(r['chgend_pd_margin_median'])}/MWh for {a.name}")
           + "; the median that came was "
           + and_join([money(ALL[a.name]["chgend_actual_margin_median"]) for a in CE_ASSETS]) + "."
           + (f" The largest gaps were on {big}." if big else ""))

    above_share = sum(ALL[a.name]["chgend_pd_above_days"] for a in CE_ASSETS) / sum(ALL[a.name]["chgend_days"] for a in CE_ASSETS)
    low = per_asset(lambda a, r: f"{ndays(r['chgend_pd_below_50_days'])} for {a.name}")
    bullet(f"**Rarely too low.** The best hours that came beat PD's by $50/MWh or more on {low}. For a forecast that was "
           "right on average it would be the other way round: actual prices scatter around the forecast, and the best "
           "hours of the actual prices pick up the upside of that scatter, so they would tend to come out above the best "
           f"hours of the forecast. PD being higher on {above_share:.0%} of days means it leans high for the evening, not "
           "just that it is uncertain.")

    dear = []
    for a in CE_ASSETS:
        x = ce[ce["asset"] == a.name]
        lost, rest = x.loc[x["half_lost"].astype(bool), "chg_price"], x.loc[~x["half_lost"].astype(bool), "chg_price"]
        if len(lost) >= 3 and len(rest):
            dear.append((a, lost.mean(), rest.mean()))
    if dear and all(m1 > m2 for _, m1, m2 in dear):
        bullet("**The charge cost more on the days it went wrong.** On the days at least half the margin was lost, the "
               "average charge price was " + and_join([f"{money(m1)}/MWh for {a.name}" for a, m1, _ in dear])
               + ", against " + and_join([f"{money(m2)}" for _, _, m2 in dear]) + " on the other days: these were days "
               "PD showed a strong evening and charging was dearer.")

    nopay = []
    for a in CE_ASSETS:
        x = ce[(ce["asset"] == a.name) & ce["no_payback"].astype(bool)]
        if len(x):
            nopay.append(f"{ndays(len(x))} for {a.name} ({dlist(sorted(x['day']))})")
    if nopay:
        bullet(f"**Charges that didn't pay back.** On {and_join(nopay)}, PD showed a margin when charging was done, but "
               "even the best hours that came were below break-even.")
    if len(PEERS):
        bullet(f"**Not just WSB and Orana.** The same check at the other {len(PEERS)} NSW batteries of 50 MW or more that "
               "ran through the period, each at its own charging times, found PD's best evening prices above the best "
               f"that actually came on {PEERS['above'].min():.0%}–{PEERS['above'].max():.0%} of days, depending on the "
               f"battery, with a median gap of {money(PEERS['chgend_overstatement_median'].min())}–"
               f"{money(PEERS['chgend_overstatement_median'].max()).lstrip('$')}/MWh. The overstatement is in PD itself, "
               "not in when our batteries charged.")
    if CARD_DAYS:
        para("Section 4 follows the most striking days through the day, PD run by PD run.")

# ====================================================================================== 2 TB vs realised
doc.add_heading("2. The gap to TB2/TB4, month by month", level=1)
para("TB assumes one full charge and discharge a day at the day's best prices. To compare like with like, what each "
     "battery earned from energy arbitrage (discharge revenue minus charging cost) is put per MWh of storage per day. "
     "The difference splits exactly into three parts:")
bullet("**Lower spread on the energy cycled:** the energy the battery did move earned less per MWh than TB's best "
       "intervals. (TB − spread on the energy cycled) × cycles a day.")
bullet("**Part of a daily cycle not used:** TB assumes the whole battery is filled and emptied every day. "
       "TB × (1 − cycles a day).")
bullet("**Round-trip losses:** energy bought but not sold back, at the charge price. This also picks up any change in "
       "stored energy between the first and last day.")

rows = []
for a in ASSETS:
    rows.append(f"{a.name} vs {a.tb_label}")
    for m in ROWS:
        r = mrow(a.name, m)
        cells = [mlabel(m), f"{r['days']:.0f}", f"{r['cycles_per_day']:.2f}", money(r["realised_spread"]), money(r["tb"]),
                 money(-r["gap_lower_spread"]), money(-r["gap_capacity_not_cycled"]), money(-r["gap_losses"]),
                 money(r["realised_per_storage"])]
        rows.append((True, cells) if m == "all" else cells)
table(["Month", "Days", "Cycles\na day", "Spread on\nenergy cycled", "TB", "Lower\nspread", "Cycle\nnot used",
       "Round-trip\nlosses", "Realised"],
      rows, [2.9, 1.1, 1.4, 2.0, 1.6, 1.8, 1.8, 2.0, 2.0])
caption("$ per MWh of storage a day, except spread on the energy cycled ($/MWh discharged minus $/MWh charged) and "
        "cycles a day (MWh discharged ÷ MWh of storage). TB less the three parts = realised. Realised from SCADA, "
        "operating day 9:30am–9:30am.")
figure("0_tb_vs_realised.png")

# Why per MWh of storage: a high spread on little energy is still a large gap.
beat = []
for a in ASSETS:
    x = rd[rd["asset"] == a.name].merge(tb[tb["tb_label"] == a.tb_label][["day", "tb"]], on="day")
    x = x[(x["captured"] > x["tb"]) & (x["dis_mwh"] > 0)]
    if len(x):
        beat.append((a, x))
why = ("**Why per MWh of storage, not spread alone.** A battery can earn more per MWh than TB on the energy it does "
       "cycle and still fall far short of TB. TB2 averages a day's 24 best intervals; a battery that discharges only a "
       "little, into the very best few, beats that average but uses a fraction of its capacity. Counting value per MWh "
       "of storage weighs price and volume together.")
if beat:
    counts = and_join([f"{ndays(len(x))} for {a.name}" for a, x in beat])
    a, x = max(beat, key=lambda ax: (ax[1]["captured"] - ax[1]["tb"]).max())
    e = x.loc[(x["captured"] - x["tb"]).idxmax()]
    per = (e["dis_value"] - e["chg_value"]) / a.mwh
    why += (f" In this period the spread on the energy cycled beat TB on {counts}. The largest case was "
            f"{dlong(e['day'])}: {a.name} discharged {e['dis_mwh']:,.0f} MWh ({e['dis_mwh'] / a.mwh:.2f} of a cycle) at a "
            f"spread of {money(e['captured'])}/MWh against {a.tb_label}'s {money(e['tb'])}, which is "
            f"{money(per)} per MWh of storage.")
para(why)

# Context: what drove the gap each month. TB at midday is per battery, on the same days as the table above.
ctx_rows = []
for m in ROWS:
    rs = [mrow(a.name, m) for a in ASSETS]
    cells = [mlabel(m),
             " / ".join(pct(r["tb_top3_share"]) for r in rs),
             " / ".join(pct(r.get("availability_pct", np.nan)) for r in rs),
             *[f"{money(r['tb_midday'])} ({money(r['tb_midday_actual'])})" for r in rs]]
    ctx_rows.append((True, cells) if m == "all" else cells)
names = " / ".join(a.name for a in ASSETS)
w_mid = 2.9
table(["Month", f"TB from the\n3 best days\n{names}", f"Availability\n\n{names}",
       *[f"{a.name}: {a.tb_label}\nat midday\n(actual)" for a in ASSETS]],
      ctx_rows, [2.9, 2.8, 2.8, *[w_mid] * len(ASSETS)])
caption("What drove the gap. TB from the 3 best days: share of each battery's TB from the month's three best days. "
        "Availability: average MW available in dispatch as a share of capacity. TB at midday: actual prices to 12pm and "
        "PD for the rest of the day, with the actual TB in brackets, on the same days as the table above (Section 3).")

lows = []
for a in ASSETS:
    av = {m: mrow(a.name, m).get("availability_pct", np.nan) for m in MONTHS}
    under = [m for m in MONTHS if av[m] < 0.8]
    if not under:
        continue
    txt = f"{a.name} {and_join([f'{av[m]:.0%} in {mname(m)}' for m in under])}"
    rest = [av[m] for m in MONTHS if m not in under and np.isfinite(av[m])]
    if rest:
        lo_, hi_ = min(rest), max(rest)
        txt += f" ({lo_:.0%} in the other months)" if f"{lo_:.0%}" == f"{hi_:.0%}" else \
            f" ({lo_:.0%}–{hi_:.0%} in the other months)"
    lows.append(txt)
if lows:
    para(f"**Availability.** The MW available in dispatch averaged less than 80% of capacity in some months: "
         f"{'; '.join(lows)}. Less availability leaves less of a daily cycle to use, and shows up in “part of a daily "
         "cycle not used”.")
for t in NOTES.get("overview", {}).get("paras", []):
    para(t)

# ====================================================================================== 3 PD more broadly
doc.add_heading("3. Pre-dispatch more broadly", level=1)
para("Section 1 looks at the PD run in force when charging was done. Across every PD run in the period:")
day_txt = (f"**Day ahead.** On {len(called)} days the PD run published at 4pm the day before showed a half-hour above "
           f"$5,000; {hit_txt}{ch('4_pd_day_ahead_peaks.png')}.")
under = da.dropna(subset=["pd_peak_da1600", "real_peak"])
under = under[(under["real_peak"] >= 1000) & (under["real_peak"] > 2 * under["pd_peak_da1600"])]
if len(under):
    u = under.loc[(under["real_peak"] - under["pd_peak_da1600"]).idxmax()]
    day_txt += (f" The other way, on {dlong(u['day'])} prices reached {money(u['real_peak'])} when PD had shown "
                f"{money(u['pd_peak_da1600'])} the day before.")
bullet(day_txt)
figure("4_pd_day_ahead_peaks.png")
if len(pdd):
    r12 = pdd.loc["12-24h"] if "12-24h" in pdd.index else None
    txt = f"**High prices, counted by day.** "
    if r12 is not None:
        txt += (f"12–24 hours ahead, PD showed a half-hour of ${THR:,.0f}/MWh or more on {ndays(r12['days_pd_called'])}; "
                f"{got_there(r12['days_pd_called'], r12['days_called_and_happened'])}.")
    if "under 2h" in pdd.index:
        r2 = pdd.loc["under 2h"]
        txt += (f" Within two hours, PD showed it on {ndays(r2['days_pd_called'])}"
                + (f" and {got_there(r2['days_pd_called'], r2['days_called_and_happened'])}"
                   if r2["days_pd_called"] > 0 else ""))
        txt += (f"; on {ndays(r2['days_happened_not_called'])} prices got there without PD showing it." if
                r2["days_happened_not_called"] > 0 else ".")
    bullet(txt)
    table(["Hours ahead", f"Days PD showed\n${THR:,.0f}+", "Prices got\nthere", f"Days prices\nreached ${THR:,.0f}+",
           "PD didn't\nshow it"],
          [[lead_label(k), f"{r['days_pd_called']:.0f}", f"{r['days_called_and_happened']:.0f}",
            f"{r['days_happened']:.0f}", f"{r['days_happened_not_called']:.0f}"] for k, r in pdd.iterrows()],
          [3.0, 2.8, 2.4, 2.8, 2.4])
    caption(f"Days, not forecasts: a day counts once however many PD runs or half-hours showed ${THR:,.0f}/MWh or more "
            f"at that lead time. Prices got there: a half-hour reached ${THR:,.0f}/MWh at any time that day. Out of "
            f"{pdd['days'].max():.0f} days. Forecast-by-forecast scores are in Appendix B.")
if len(mid2):
    still = (f" At noon about {1 - h('share_charged_by_noon'):.0%} of the day's charging was still to come (Section 1), "
             "so this is the view much of the charging was done on." if np.isfinite(h("share_charged_by_noon")) else "")
    bullet(f"**TB as it looked at midday.** By midday a battery knows the morning's prices and has PD for the rest of the "
           f"day. TB2 built from those was higher than the actual TB2 on {int((mid2['tb_midday'] > mid2['tb']).sum())} of "
           f"{len(mid2)} days, averaging {money(mid2['tb_midday'].mean())} against {money(mid2['tb'].mean())} (median day "
           f"{money(mid2['tb_midday'].median())} against {money(mid2['tb'].median())}); TB4 averaged "
           f"{money(mid4['tb_midday'].mean())} against {money(mid4['tb'].mean())}{ch('5_tb_at_midday.png')}.{still}")
    figure("5_tb_at_midday.png")
if TLABS:
    t0 = TIM[TLABS[0]]
    starts = tbt.loc[(tbt["tb_label"] == TLABS[0]) & (tbt["mid_pd_dis_n"] > 0), "mid_pd_window"].map(window_start_h)
    txt = (f"**Where TB landed, against where PD put it.** The same midday view also says when TB's discharge should "
           f"come. For {TLABS[0]} it was a block of about {words(round(t0['mid_pd_window_h_median']))} hours starting at "
           f"a median of {hclock(starts.median())}. Of {TLABS[0]}'s actual discharge after midday, only "
           f"{t0['mid_dis_in_share']:.0%} landed inside that block, {t0['mid_dis_before_share']:.0%} came before it "
           f"started and {t0['mid_dis_after_share']:.0%} after it ended; on {t0['mid_days_none_in']} of the "
           f"{t0['mid_days_compared']} days compared none of it landed inside, and on {t0['mid_days_centre_earlier']} it was "
           f"centred earlier than PD's block{ch('7_tb_timing_at_midday.png')}.")
    if len(TLABS) > 1:
        t1 = TIM[TLABS[1]]
        txt += (f" {TLABS[1]}'s window is longer, so more landed inside ({t1['mid_dis_in_share']:.0%}; none on "
                f"{t1['mid_days_none_in']} of {t1['mid_days_compared']} days).")
    chg = [f"{TIM[lab]['mid_chg_in_share']:.0%} ({lab})" for lab in TLABS if np.isfinite(TIM[lab]["mid_chg_in_share"])]
    if chg:
        txt += (" PD placed the afternoon charging better: " + and_join(chg) + " of TB's actual charging after midday "
                "fell where PD put it.")
    bullet(txt)
    rows = []
    for m in ROWS:
        cells = [mlabel(m)]
        for lab in TLABS:
            s = TIM[lab] if m == "all" else TIM_M.get((lab, m), {})
            ok = s.get("mid_days_compared", 0) > 0
            cells += [f"{s['mid_dis_in_share']:.0%} / {s['mid_dis_before_share']:.0%} / {s['mid_dis_after_share']:.0%}"
                      if ok else "n/a", f"{s['mid_days_none_in']:.0f} of {s['mid_days_compared']:.0f}" if ok else "n/a"]
        rows.append((True, cells) if m == "all" else cells)
    table(["Month", *[x for lab in TLABS for x in (f"{lab}: inside /\nbefore / after\nPD's window", f"{lab}: days\nnone inside")]],
          rows, [2.9, *[w for _ in TLABS for w in (3.4, 2.3)]])
    caption("Share of TB's actual discharge after midday (5-minute intervals) that landed inside the window PD gave it at "
            "midday, before the window started, and after it ended; the rest fell between the parts of a split window. "
            "PD's window: the half-hours that would hold TB's discharge, judged from actual prices to 12pm and the last PD "
            "run published before 12pm. Days none inside: of the days compared, those where PD put some of TB's "
            "discharge after 12pm and the actual TB did some of its discharging after 12pm. The days left out are "
            "described below.")

    # The days the comparison leaves out: TB's discharge was in the morning, either as seen at noon or in fact.
    def left_out_days(lab):
        x = tbt[tbt["tb_label"] == lab]
        return (len(x), sorted(x.loc[x["mid_pd_dis_n"] == 0, "day"]), sorted(x.loc[x["mid_act_dis_n"] == 0, "day"]))

    n0, nowin, noact = left_out_days(TLABS[0])
    if nowin or noact:
        both_ = sorted(set(nowin) & set(noact))

        def which(days):  # name the days only while the list stays readable
            return f" ({dlist(days)})" if len(days) <= 6 else ""

        overlap = ("" if not both_ else f" ({dlist(both_)} on both counts)" if len(both_) <= 3 else
                   f" ({ndays(len(both_))} on both counts)")
        txt = (f"**The days left out, and what they show.** The comparison needs PD's midday view to put some of TB's "
               f"discharge after 12pm, and the actual TB to discharge after 12pm. For {TLABS[0]} that held on "
               f"{t0['mid_days_compared']} of {n0} days.")
        if nowin:
            txt += (f" On {ndays(len(nowin))}{which(nowin)} the day's best prices, as seen at noon, had already "
                    f"passed: PD put none of {TLABS[0]}'s discharge after midday, so there was no window to compare.")
        if noact:
            txt += (f" On {ndays(len(noact))}{which(noact)} the actual {TLABS[0]} did all of its discharging before "
                    f"12pm{overlap}.")
        if len(TLABS) > 1:
            n1, nowin1, noact1 = left_out_days(TLABS[1])
            txt += (f" For {TLABS[1]} it was {ndays(len(nowin1))} with no window after midday and "
                    f"{ndays(len(noact1))} with all of its discharge before 12pm.")
        txt += (" These days are not noise: on them TB's spread was made in the morning, when a battery that charges "
                "through the middle of the day for the evening has little or nothing to sell.")
        if np.isfinite(t0.get("day_dis_before_window_share", np.nan)):
            other_w = (f" ({TIM[TLABS[1]]['day_dis_before_window_share']:.0%} for {TLABS[1]})"
                       if len(TLABS) > 1 and np.isfinite(TIM[TLABS[1]].get("day_dis_before_window_share", np.nan))
                       else "")
            txt += (f" Counting the morning as well as the afternoon discharge that came before PD's window, "
                    f"{t0['day_dis_before_window_share']:.0%} of {TLABS[0]}'s discharge over the whole day{other_w} "
                    "came before the evening window PD pointed to at midday. Appendix A sets out what that means for "
                    "a battery trying to follow TB.")
        bullet(txt)
    figure("7_tb_timing_at_midday.png")

# ====================================================================================== 4 challenging days
def day_facts(d):
    """Automatic facts for a challenging day without commentary."""
    r = da[da["day"] == d].iloc[0]
    facts = (f"PD's highest half-hour for the day was {money(r['pd_peak_da1600'])} at 4pm the day before and "
             f"{money(r['pd_peak_1100'])} for the rest of the day at 11am; the actual highest was "
             f"{money(r['real_peak'])}.")
    for a in ASSETS:
        x = ce_row(a, d)
        if x is not None:
            facts += (f" {a.name} had done {CHARGE_DONE_SHARE:.0%} of its charging by {tclock(x['charge_end'])}, at "
                      f"{money(x['chg_price'])}/MWh on average; PD then showed {money(x['pd_best'])} for its best "
                      f"{hours(a)} of the evening, and {money(x['actual_best'])} came.")
    g = H.get(f"pd_gave_up_{d:%Y%m%d}")
    if isinstance(g, str):
        facts += (f" PD's peak for the rest of the day fell below ${GAVE_UP_LEVEL:,.0f} for good in the run "
                  f"published at {tclock(g)}.")
    for a in ASSETS:
        mwh, cap = h(f"dis_mwh_{d:%Y%m%d}_{a.name}"), h(f"captured_{d:%Y%m%d}_{a.name}")
        if np.isfinite(mwh):
            facts += f" {a.name} discharged {mwh:,.0f} MWh at a spread of {money(cap)}/MWh on the energy cycled."
    return facts


if CARD_DAYS:
    doc.add_heading("4. Challenging days", level=1)
    req = sorted(d for d in CARD_DAYS if d in REQUESTED)
    para(f"Days picked for review: those where PD at 11am showed ${THR:,.0f}/MWh or more for later in the day and most "
         "overstated it" + (f", plus {dlist(req)} by request" if req else "") + ". Each day's chart follows PD's peak for "
         "the rest of the day run by run, and marks when each battery had done "
         f"{CHARGE_DONE_SHARE:.0%} of its charging.").paragraph_format.keep_with_next = True
    rows = []
    for d in CARD_DAYS:
        r = da[da["day"] == d]
        if r.empty:
            continue
        r = r.iloc[0]
        cells = [f"{d:%a} {d.day} {d:%b}", money(r["pd_peak_da1600"]), money(r["pd_peak_1100"]), money(r["real_peak"])]
        for a in ASSETS:
            x = ce_row(a, d)
            cells.append("n/a" if x is None else
                         f"{money(x['pd_best'])} / {money(x['actual_best'])}\nat {tclock(x['charge_end'])}")
        for a in ASSETS:
            cap, mwh = h(f"captured_{d:%Y%m%d}_{a.name}"), h(f"dis_mwh_{d:%Y%m%d}_{a.name}")
            cells.append(f"{money(cap)}\n{mwh:,.0f} MWh" if np.isfinite(mwh) else "n/a")
        rows.append(cells)
    table(["Day", "PD peak,\n4pm day\nbefore", "PD peak,\n11am", "Actual\npeak",
           *[f"{a.name}: PD /\nwhat came" for a in ASSETS], *[f"{a.name}\nrealised" for a in ASSETS]],
          rows, [2.3, 1.8, 1.7, 1.6, *[2.5] * len(ASSETS), *[2.2] * len(ASSETS)])
    caption("$/MWh. Peak = highest half-hour price; PD at 11am covers the rest of the day. PD / what came: when the battery "
            f"had done {CHARGE_DONE_SHARE:.0%} of its charging (time shown), PD's best hours of the evening and the best "
            "hours that came (" + and_join([f"{a.name} {hours(a)}" for a in ASSETS]) + "). n/a: little or no daytime "
            "charging. Realised = spread on the energy cycled, with MWh discharged (SCADA, operating day 9:30am–9:30am).")
    for d in CARD_DAYS:
        note = NOTES.get(f"{d:%Y-%m-%d}", {})
        refs = ch(f"day_{d:%Y%m%d}.png", f"day_{d:%Y%m%d}_ramp.png")
        doc.add_heading(f"{dlong(d)}: {note['title']}{refs}" if note.get("title") else f"{dlong(d)}{refs}", level=2)
        for t in note.get("paras", []):
            para(t)
        if not note.get("paras"):
            para(day_facts(d))
        when, morning = [], []
        for lab in TLABS:
            x = tbt[(tbt["day"] == d) & (tbt["tb_label"] == lab)]
            if not len(x):
                continue
            x = x.iloc[0]
            if x["mid_pd_dis_n"] > 0 and x["mid_act_dis_n"] > 0:
                when.append(f"{lab}'s discharge at {window_text(x['mid_pd_window'])}: {x['mid_dis_in']:.0f} of its "
                            f"{x['mid_act_dis_n']:.0f} actual discharge intervals after midday landed there and "
                            f"{x['mid_dis_before']:.0f} came earlier")
            elif x["mid_act_dis_n"] == 0:
                morning.append(f"all of {lab}'s discharge came before 12pm")
            else:
                morning.append(f"at midday the day's best prices for {lab} looked to have passed already")
        if when or morning:
            txt = ("At midday PD put the rest of " + "; the rest of ".join(when) + "." if when else "")
            if morning:
                m_ = and_join(morning)
                txt += (" " if txt else "") + m_[0].upper() + m_[1:] + "."
            para("**Where TB landed.** " + txt)
        figure(f"day_{d:%Y%m%d}.png")

# ====================================================================================== appendix A: TB is not a schedule
doc.add_heading("Appendix A. TB2/TB4 is not a schedule a battery can run", level=1)
para("TB2 is the average of the day's 24 highest 5-minute prices minus the average of its 24 lowest (TB4: 48 of each), "
     "as if a battery could discharge in every high interval and charge in every low one, in any order.")
ex = pd.Timestamp(H["example_day"]) if "example_day" in H else None
if ex is not None and len(tb2[tb2["day"] == ex]):
    e = tb2[tb2["day"] == ex].iloc[0]
    ref = chn("1_tb_example_day.png")
    bullet(f"**Fragmented.** On a typical day ({dlong(ex)}{', ' + ref if ref else ''}) TB2's discharge falls in "
           f"{e['discharge_blocks']:.0f} separate blocks and its charging in {e['charge_blocks']:.0f}. Over the period the "
           f"median is {h('tb2_median_discharge_blocks'):.0f} separate discharge blocks a day.")
    figure("1_tb_example_day.png")

# Out of order: TB sells energy in the morning that a battery charging through the middle of the day doesn't have.
TBL = [lab for lab in ("TB2", "TB4") if np.isfinite(h(f"{lab.lower()}_dis_before_noon_share"))]
if TBL and "dis_before_noon_share" in tbm:
    k0 = TBL[0].lower()
    alt = (lambda key, fmt: f" ({fmt(h(f'{TBL[1].lower()}_{key}'))} for {TBL[1]})" if len(TBL) > 1 else "")
    ndays_all = int(h("days"))
    noon = h("share_charged_by_noon")
    txt = (f"**Out of order: selling before buying.** TB takes the day's highest and lowest prices wherever they fall, "
           f"so it often sells energy before it has bought it. {h(f'{k0}_dis_before_noon_share'):.0%} of {TBL[0]}'s "
           f"discharge fell before 12pm{alt('dis_before_noon_share', lambda v: f'{v:.0%}')}; on "
           f"{h(f'{k0}_days_half_before_noon'):.0f} of {ndays_all} days at least half of it did, and on "
           f"{ndays(h(f'{k0}_days_all_before_noon'))} all of it. A battery run the usual way, charging through the "
           "middle of the day and discharging into the evening, starts the morning with little in it")
    txt += (f": by noon our batteries had done only {noon:.0%} of their daytime charging (Section 1)." if np.isfinite(noon)
            else ".")
    txt += (f" To follow TB, a battery would have to hold charge at midnight: on average "
            f"{h(f'{k0}_discharge_before_charge_mean'):.0%} of {TBL[0]}'s discharge came before the charging that "
            f"pays for it that day{alt('discharge_before_charge_mean', lambda v: f'{v:.0%}')}, and on "
            f"{h(f'{k0}_days_half_before_charge'):.0f} of {ndays_all} days at least half did. Without that charge, the "
            "morning part of TB's spread is out of reach however good the forecast; this is also why PD's midday "
            "view had no window to compare on some days (Section 3).")
    bullet(txt)
    rows = []
    for m in ROWS:
        cells = [mlabel(m)]
        for lab in TBL:
            if m == "all":
                k = lab.lower()
                v = (h(f"{k}_dis_before_noon_share"), h(f"{k}_discharge_before_charge_mean"),
                     h(f"{k}_days_half_before_charge"), h("days"))
            else:
                r = tbm[(tbm["tb_label"] == lab) & (tbm["month"] == m)]
                if r.empty:
                    cells += ["n/a"] * 3
                    continue
                r = r.iloc[0]
                v = (r["dis_before_noon_share"], r["discharge_before_charge_mean"], r["days_half_before_charge"], r["days"])
            cells += [f"{v[0]:.0%}", f"{v[1]:.0%}", f"{v[2]:.0f} of {v[3]:.0f}"]
        rows.append((True, cells) if m == "all" else cells)
    table(["Month", *[x for lab in TBL for x in (f"{lab}:\ndischarge\nbefore 12pm", f"{lab}: needed\nin battery at\nmidnight",
                                                 f"{lab}: days\nat least half")]],
          rows, [2.9, *[w for _ in TBL for w in (2.2, 2.4, 2.1)]])
    caption("Discharge before 12pm: share of TB's discharge intervals that end by 12pm. Needed in battery at midnight: "
            "the most TB has discharged ahead of its own charging at any point in the day, as a share of a full TB "
            "discharge, averaged over days (charge from earlier the same day, including overnight, counts). Days at "
            "least half: days that share was 50% or more.")

loss = tbm[tbm["tb_label"] == "TB2"]["ramp_loss_mean"]
rng = (f", {money(loss.min())}–{money(loss.max()).lstrip('$')}/MWh by month" if len(loss) > 1 else "")
fell = (f"; on {dlong(worst_day)} it fell from {money(h('tb2_worst_ramp_day_tb'))} to "
        f"{money(h('tb2_worst_ramp_day_ramped'))}" if worst_day is not None else "")
bullet("**Ramping.** In each 5-minute interval a unit moves in a straight line from its previous dispatch target to the "
       "new one. A battery that steps up to full power for one interval delivers only half of that interval's energy at "
       "its price; the rest lands in the next interval, at whatever that price turns out to be. Running each day's TB "
       f"schedule through this rule{ch('2_tb_ramping.png')} lowers TB2 by {money(ramp_gap)}/MWh on average "
       f"({ramp_gap / h('tb2_mean'):.0%}){rng}{fell}.")
figure("2_tb_ramping.png")
if len(rp):
    per = []
    worst = None
    for a in ASSETS:
        x = rp[rp["asset"] == a.name]
        per.append(f"{kmoney(x['ramp_value'].sum())} for {a.name} (positive on {int((x['ramp_value'] > 0).sum())} of "
                   f"{len(x)} days)")
        w = x.loc[x["ramp_value"].idxmin()]
        if worst is None or w["ramp_value"] < worst[1]["ramp_value"]:
            worst = (a, w)
    share = (rp["ramp_value"] > 0).mean()
    big = worst[1]["ramp_value"] < -20000
    worst_txt = f"{worst[0].name} {money(worst[1]['ramp_value'])} on {dlong(worst[1]['day'])}"
    ref = chn(f"day_{pd.Timestamp(worst[1]['day']):%Y%m%d}_ramp.png")
    if ref:
        worst_txt += f", {ref}"
    if share > 0.6:
        tone = (f"it helps a little on most days, but can cost a lot in a few intervals of a volatile day ({worst_txt})"
                if big else f"it helps a little on most days; the worst day was {worst_txt}")
    else:
        tone = f"the worst day was {worst_txt}"
    bullet(f"**On actual dispatch** the same rule was worth {and_join(per)} over the period: {tone}.")
para("Efficiency, the full state-of-charge path and cycling limits are covered by the perfect-foresight benchmark in the "
     "monthly trading metrics.", colour=INK2)
figure(*[f for f, _ in APPX if f.endswith("_ramp.png")])

# ====================================================================================== appendix B: PD scored forecast by forecast
if len(hi) or len(neg):
    doc.add_heading("Appendix B. PD scored forecast by forecast", level=1)
    para("Here every PD forecast for every half-hour counts separately, so a day that many runs forecast at the price cap "
         f"counts many times; Section 3 counts days instead{ch('3_pd_price_calls.png')}.")
    if len(hi):
        txt = (f"**High prices.** Of PD's forecasts of ${THR:,.0f}/MWh or more made 12–24 hours ahead, "
               f"{pct(hi.loc['12-24h', 'false_alarm_rate'])} did not happen.")
        if np.isfinite(hi.loc["under 2h", "false_alarm_rate"]):
            txt += f" Within two hours it was still {pct(hi.loc['under 2h', 'false_alarm_rate'])}."
        miss = hi.loc["under 2h", "miss_rate"]
        txt += (f" PD also missed {pct(miss)} of the high-priced half-hours that did occur, even within two hours."
                if np.isfinite(miss) else f" No half-hour reached ${THR:,.0f}/MWh within two hours of a PD run in this period.")
        bullet(txt)
    if len(neg):
        fa, ms = neg["false_alarm_rate"].dropna(), neg["miss_rate"].dropna()
        if len(fa) and len(ms):
            bullet(f"**Negative prices.** Depending on how far ahead, {fa.min():.0%}–{fa.max():.0%} of PD's negative-price "
                   f"forecasts did not happen, and it missed {ms.min():.0%}–{ms.max():.0%} of the negative-priced half-hours "
                   "that did occur.")
    figure("3_pd_price_calls.png")

# ====================================================================================== method
doc.add_heading("Method notes", level=1)
merchant = and_join([f"{a.name} at {a.mw:,.0f} MW / {a.mwh:,.0f} MWh" for a in ASSETS])


def left_out(what):
    out = []
    x = excl[excl["what"] == what] if len(excl) else excl
    for name, g in x.groupby("asset", sort=False):
        days = sorted(pd.to_datetime(g["day"]))
        runs, start = [], days[0]
        for p_, q_ in zip(days, days[1:] + [None]):
            if q_ is None or (q_ - p_).days > 1:
                runs.append(f"{start.day}–{p_.day} {p_:%b}" if p_ != start else f"{p_.day} {p_:%b}")
                start = q_
        out.append(f"{name} {', '.join(runs)}")
    return out


outages = left_out("realised")
chg_out = left_out("charge_end")
for txt in (
    f"AEMO data via NEMPoint: 5-minute prices, every PD run, dispatch targets and SCADA. {REGION}, NEM time. TB as in "
    "the existing spreads tool (calendar day, 5-minute, top N minus bottom N).",
    f"“When charging was done”: the 5-minute interval by which the battery had done {CHARGE_DONE_SHARE:.0%} of its "
    "charging (SCADA below zero) between 9:30am and 6pm. The PD run is the latest published by then (a run publishes "
    "about 90 seconds after it starts). The evening is the half-hours from the next half-hour boundary to midnight; the "
    "best hours are the best half-hours, enough for a full discharge at rated power ("
    + and_join([f"{a.name} {hours(a)}" for a in ASSETS]) + "), picked separately in PD and in actual half-hour prices. "
    f"Break-even = that day's volume-weighted charge price ÷ {h('rte_assumed', 0.85):.0%}, an assumed round-trip "
    f"efficiency. Days with less than {CHARGE_MIN_SHARE:.0%} of storage charged in the window are left out"
    + (f" ({'; '.join(chg_out)}, including outage days)" if chg_out else "") + ".",
    "“Where TB landed”: the same midday view as “TB at midday” puts TB's discharge in the intervals priced at or above "
    "its 24th (TB2) or 48th (TB4) highest price; after 12pm those are PD half-hours, and a run of PD half-hours at the "
    "same price is kept whole. That window is compared, 5-minute interval by interval, with where the actual TB "
    "discharged after 12pm (before 12pm both use actual prices). Days are compared only where both put some discharge "
    "after 12pm; the rest are reported separately.",
    "“Out of order”: TB's discharge before 12pm is its discharge intervals ending by 12pm. Charge needed at midnight is "
    "the largest excess, at any point in the calendar day, of TB's discharge so far over its charging so far, as a "
    "share of a full TB discharge.",
    *([f"Peers: every other {REGION} battery of 50 MW or more registered for the whole period ({len(PEERS)} units; "
       "AEMO registered MW and MWh, MMS DUDETAIL), through the same charge-end check with their own SCADA: the evening is "
       "the best 2 hours for units with up to 3 hours of storage and 4 hours otherwise. No outage days removed for "
       "peers."] if len(PEERS) else []),
    "“TB with ramping” passes each day's TB schedule (full power in its intervals, idle otherwise, starting at 0 MW) "
    "through the straight-line ramp rule; because TB picks the extremes, this can only lower it. “TB at midday” uses "
    "actual 5-minute prices to 12pm and the last PD run published before 12pm for the rest of the calendar day, each "
    "half-hour price standing for its six 5-minute intervals.",
    "The ramp effect on actual dispatch compares each interval's straight line from the previous dispatch target to the "
    "new one with holding the new target for the whole interval, at that interval's price. Where a unit's measured "
    "initial MW differs from its previous target (telemetry, regulation FCAS), that difference is valued separately "
    "(start_offset_value in the CSVs) and left out.",
    "Realised: SCADA MW × 5-minute price per operating day (9:30am–9:30am); not yet reconciled to settlement; excludes "
    f"FCAS and loss factors. Treated as fully merchant: {merchant} (config/assets.csv)."
    + (f" Days left out for outages or incomplete data: {'; '.join(outages)}." if outages else ""),
):
    bullet(txt, size=9, colour=INK2)


# ====================================================================================== charts
missed = [(f, c) for f, c in MAIN + APPX if f not in PLACED]
if missed:  # a chart the text didn't place (shouldn't happen): keep it rather than drop it
    doc.add_heading("Other charts", level=1)
    for f, _ in missed:
        figure(f)

# ------------------------------------------------------------------ footer
add_runs(sec.footer.paragraphs[0], "Akaysha Energy Confidential · Prepared from AEMO market data; figures are gross $/MWh "
         "unless stated", size=8, colour=INK2)

out = PACK / "TB_and_PD_evidence_note.docx"
doc.save(out)

# Register Inter in the font table as a sans-serif (swiss) family, so a machine without Inter substitutes a sans font
# (e.g. Arial) instead of Word's default serif.
entry = ('<w:font w:name="Inter"><w:panose1 w:val="020B0502030000000004"/><w:charset w:val="00"/>'
         '<w:family w:val="swiss"/><w:pitch w:val="variable"/></w:font>')
with zipfile.ZipFile(out) as zin:
    items = [(i, zin.read(i.filename)) for i in zin.infolist()]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
    for info, data in items:
        if info.filename == "word/fontTable.xml" and b'w:name="Inter"' not in data:
            data = data.replace(b"</w:fonts>", entry.encode() + b"</w:fonts>")
        if info.filename.endswith("/"):
            continue  # no folder entries (Word can refuse them via co-editing services)
        zout.writestr(info, data)
print(out)
