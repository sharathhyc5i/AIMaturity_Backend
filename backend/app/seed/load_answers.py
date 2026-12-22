"""Load a retailer's answer sheet (the 'Readiness answers' sheet) as one assessment.

Usage (from the backend folder):

    python -m app.seed.load_answers "C:/path/HarveyNorman_AU_Answer_Sheet_2026-12-08.xlsx" --retailer harvey-norman --market AU --period 2026-12

It creates the assessment for that month (or replaces the results of an existing one) and writes:
- one QuestionResult per question: status, finding, score and the source codes it cites
- one Source per evidence URL (codes H01, H02 ...), listed in the Source register for the retailer and market

Status mapping: Pending and Not yet measurable become Check pending, which sits outside the score
until it is checked. Yes, Partial, No and N/A are kept as they are. The score column is kept as the sheet gives it.
"""
import argparse
import sys
from datetime import date, datetime
from urllib.parse import urlparse

from ..config import settings
from ..db import SessionLocal, engine
from ..models import AccountAssessmentResult, Assessment, Question, QuestionResult, RetailerMarket, Source
from sqlalchemy import delete, select

STATUS_MAP = {"Yes": "Yes", "Partial": "Partial", "No": "No", "N/A": "N/A", "Not disclosed": "Not disclosed",
              "Pending": "Check pending", "Not yet measurable": "Check pending",
              # The site blocked the crawler: the app's "Access blocked", left out of the score
              "Blocked": "Access blocked"}


def _clean(v) -> str:
    return v.strip() if isinstance(v, str) else ("" if v is None else str(v).strip())


def read_sheet(path: str) -> list[dict]:
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True)
    if "Readiness answers" not in wb.sheetnames:
        raise SystemExit("The workbook has no 'Readiness answers' sheet.")
    rows = list(wb["Readiness answers"].iter_rows(values_only=True))
    head = [_clean(c) for c in rows[0]]
    ix = {h: head.index(h) for h in ["Q-ID", "Dimension", "Status", "Answer / finding", "Score",
                                     "Evidence URL", "More evidence", "How collected"]}
    out = []
    for r in rows[1:]:
        qid = _clean(r[ix["Q-ID"]]) if r else ""
        if not qid:
            continue
        status = _clean(r[ix["Status"]])
        if status not in STATUS_MAP:
            raise SystemExit(f"{qid}: unknown status '{status}'.")
        urls = []
        for u in [_clean(r[ix["Evidence URL"]])] + _clean(r[ix["More evidence"]]).split("\n"):
            u = u.strip()
            if u and u not in urls:
                urls.append(u)
        score = r[ix["Score"]]
        out.append(dict(
            qid=qid, dimension=_clean(r[ix["Dimension"]]), status=STATUS_MAP[status],
            sheet_status=status, finding=_clean(r[ix["Answer / finding"]]),
            score=float(score) if isinstance(score, (int, float)) else None,
            urls=urls, how=_clean(r[ix["How collected"]]),
        ))
    dupes = {x["qid"] for x in out if sum(1 for y in out if y["qid"] == x["qid"]) > 1}
    if dupes:
        raise SystemExit(f"Duplicate Q-IDs: {', '.join(sorted(dupes))}")
    return out


def read_competitive(path: str) -> list[dict]:
    """The Competitive answers sheet: each question's status, Microsoft and competitor results, and whether
    Microsoft is Ahead, at Parity or Behind the competitors. Competitive questions are not in the score."""
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True)
    if "Competitive answers" not in wb.sheetnames:
        return []
    rows = list(wb["Competitive answers"].iter_rows(values_only=True))
    head = [_clean(c) for c in rows[0]]
    # The sheets name the two sides by their ecosystem: Microsoft / Competitor, or Windows / Apple + ChromeOS
    alias = {"Microsoft result": ["Microsoft result", "Windows result (incl. Surface)"],
             "Competitor result": ["Competitor result", "Apple + ChromeOS result"],
             "Microsoft vs competitors": ["Microsoft vs competitors", "Windows vs Apple + ChromeOS"]}
    ix = {}
    for name in ["Q-ID", "Dimension", "Status", "Finding", "Evidence URL", "More evidence", "How collected"]:
        ix[name] = head.index(name)
    for name, options in alias.items():
        ix[name] = next(head.index(o) for o in options if o in head)
    out = []
    for r in rows[1:]:
        qid = _clean(r[ix["Q-ID"]]) if r else ""
        if not qid:
            continue
        status = _clean(r[ix["Status"]])
        if status not in STATUS_MAP:
            raise SystemExit(f"{qid}: unknown competitive status '{status}'.")
        urls = []
        for u in [_clean(r[ix["Evidence URL"]])] + _clean(r[ix["More evidence"]]).split("\n"):
            u = u.strip()
            if u and u not in urls:
                urls.append(u)
        rating = _clean(r[ix["Microsoft vs competitors"]])
        out.append(dict(
            qid=qid, dimension=_clean(r[ix["Dimension"]]), status=STATUS_MAP[status], sheet_status=status,
            finding=_clean(r[ix["Finding"]]), score=None, urls=urls, how=_clean(r[ix["How collected"]]),
            comparison=dict(rating=rating if rating in ("Ahead", "Parity", "Behind") else None, sheet_status=status,
                            microsoft=_clean(r[ix["Microsoft result"]]), competitor=_clean(r[ix["Competitor result"]]),
                            evidence=urls, how=_clean(r[ix["How collected"]])),
        ))
    return out


def read_summary(path: str) -> tuple[list[dict], dict | None]:
    """The scores on the Summary sheet: the readiness score per dimension and overall, and the
    Microsoft-vs-competitor counts (Ahead, Parity, Behind)."""
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True)
    if "Summary" not in wb.sheetnames:
        return [], None
    lines = [[c for c in r] for r in wb["Summary"].iter_rows(values_only=True)]
    lines = [[c for c in r if c is not None] for r in lines]
    lines = [r for r in lines if r]
    readiness, competitive = [], None
    for i, r in enumerate(lines):
        if r[0] == "Dimension" and len(r) > 1 and str(r[1]).startswith("Score"):
            for s in lines[i + 1:]:
                if not isinstance(s[0], str) or not (s[0].startswith("D") or s[0].startswith("Overall")) or len(s) < 6:
                    break
                readiness.append(dict(
                    dimension="Overall" if s[0].startswith("Overall") else s[0].split(" ")[0],
                    score=float(s[1]), level=str(s[2]).split("/")[-1].strip(), rated=int(s[3]), pending=int(s[4]),
                    not_measurable=int(s[5]),
                ))
        if isinstance(r[0], str) and (r[0].startswith("Microsoft vs competitors") or r[0].startswith("Windows vs Apple")):
            counts = {}
            for s in lines[i + 1:]:
                if s[0] not in ("Ahead", "Parity", "Behind") or len(s) < 2:
                    break
                counts[s[0].lower()] = int(s[1])
            if counts:
                competitive = dict(ahead=counts.get("ahead", 0), parity=counts.get("parity", 0), behind=counts.get("behind", 0))
    return readiness, competitive


def main(path: str, retailer: str, market: str, period: date, run_date: date) -> None:
    AccountAssessmentResult.__table__.create(engine, checkfirst=True)
    readiness_rows = read_sheet(path)
    rows = readiness_rows + read_competitive(path)
    readiness, competitive = read_summary(path)
    with SessionLocal() as db:
        rm = db.scalar(select(RetailerMarket).join(RetailerMarket.retailer).join(RetailerMarket.market)
                       .where(RetailerMarket.retailer.has(slug=retailer), RetailerMarket.market.has(code=market)))
        if rm is None:
            raise SystemExit(f"{retailer} is not assessed in {market}.")
        qids = set(db.scalars(select(Question.qid)))
        missing = sorted(qids - {r["qid"] for r in rows})
        unknown = sorted({r["qid"] for r in rows} - qids)
        if unknown:
            raise SystemExit(f"Q-IDs not in the question set: {', '.join(unknown)}")

        a = db.scalar(select(Assessment).where(Assessment.retailer_market_id == rm.id, Assessment.period == period))
        if a is None:
            a = Assessment(retailer_market_id=rm.id, period=period, run_date=date.today(), data_source="workflow",
                           old_sources=[], notes=[])
            db.add(a)
            db.flush()
        # The run date is the day the sheet was loaded; the capture date stays in the notes
        a.run_date = date.today()
        a.data_source = "workflow"
        a.notes = [f"Answer sheet captured {run_date:%d %b %Y}. Preliminary: not yet reviewed by a second analyst or by Microsoft."]

        # Replace this month's results and this retailer's sources from the sheet
        db.execute(delete(QuestionResult).where(QuestionResult.assessment_id == a.id))
        db.execute(delete(Source).where(Source.retailer == retailer, Source.market == market))
        db.flush()

        code_of: dict[str, str] = {}
        cites: dict[str, list] = {}
        for r in rows:
            for u in r["urls"]:
                if u not in code_of:
                    code_of[u] = f"H{len(code_of) + 1:02d}"
                    cites[u] = []
                cites[u].append(r)
        for u, code in code_of.items():
            used = cites[u]
            db.add(Source(
                retailer=retailer, market=market, code=code, title=u[:300],
                publisher=urlparse(u).netloc, date=f"{run_date:%d %b %Y}",
                source_type=used[0]["how"], url=u,
                dimensions=sorted({r["dimension"] for r in used}),
                used_for=", ".join(r["qid"] for r in used), citing_rows=len(used),
            ))

        for r in rows:
            db.add(QuestionResult(
                assessment_id=a.id, qid=r["qid"], status=r["status"],
                finding=r["finding"] or ("Not yet measurable on a first reading." if r["sheet_status"] == "Not yet measurable" else ""),
                sources=[code_of[u] for u in r["urls"]], flags=[], score=r["score"],
                comparison=r.get("comparison"),
            ))
        for qid in missing:
            db.add(QuestionResult(assessment_id=a.id, qid=qid, status="Check pending",
                                  finding="Not in the answer sheet.", sources=[], flags=[], score=None))
        db.execute(delete(AccountAssessmentResult).where(AccountAssessmentResult.assessment_id == a.id))
        # The sheet's own status breakdown, kept on the Overall row
        from collections import Counter as _Counter
        status_order = ["Yes", "Partial", "No", "Not disclosed", "N/A", "Pending", "Not yet measurable"]
        seen = _Counter(r["sheet_status"] for r in readiness_rows)
        counts = {k: seen.get(k, 0) for k in status_order}
        for s in readiness:
            extra = dict(status_counts=counts) if s["dimension"] == "Overall" else {}
            db.add(AccountAssessmentResult(assessment_id=a.id, kind="readiness", added_by=settings.local_user_email, **s, **extra))
        if competitive:
            db.add(AccountAssessmentResult(assessment_id=a.id, kind="competitive", added_by=settings.local_user_email, **competitive))
        db.commit()
        from ..services.score_store import refresh
        refresh(db, a)
        db.commit()

    from collections import Counter
    print(f"{retailer} {market} {period:%Y-%m}: {len(rows)} answers loaded, {len(missing)} missing questions set to Check pending")
    print("statuses:", dict(Counter(r["status"] for r in rows)))
    print(f"sources: {len(code_of)} evidence links")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("path")
    p.add_argument("--retailer", required=True)
    p.add_argument("--market", required=True)
    p.add_argument("--period", required=True, help="YYYY-MM")
    p.add_argument("--run-date", default=None, help="YYYY-MM-DD; defaults to the file's capture date")
    a = p.parse_args()
    period = datetime.strptime(a.period, "%Y-%m").date().replace(day=1)
    run_date = datetime.strptime(a.run_date, "%Y-%m-%d").date() if a.run_date else period.replace(day=8)
    sys.exit(main(a.path, a.retailer, a.market, period, run_date))
