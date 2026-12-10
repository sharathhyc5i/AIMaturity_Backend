"""Load a question-set workbook into the questionset table, as one version.

Usage (from the backend folder):

    python -m app.seed.load_questionset "D:/path/FinalisedQset.xlsx" --version v1

The workbook's first sheet holds one question per row under a header row with these columns:
Q-ID, Dimension, Level, Capability, Question. Capability is stored as capabilities (the sub-theme).

Rows are matched on (version, Q-ID). A new row is added with date_added and added_by set; a row
that already exists is updated when something changed, with updated_date and updated_by set.
Running it again with the same file changes nothing.
"""
import argparse
import re
import sys
from datetime import datetime, timezone

from ..config import settings
from ..db import SessionLocal, engine
from ..models import QuestionSetItem

HEADERS = ["Q-ID", "Dimension", "Level", "Capability", "Question"]


def _clean(v) -> str:
    return v.strip() if isinstance(v, str) else ("" if v is None else str(v).strip())


def _level(v) -> int:
    text = _clean(v).lower().replace("level", "").strip()
    if not text.isdigit():
        raise SystemExit(f"Level '{v}' is not 'Level N'.")
    return int(text)


def read_workbook(path: str, sheet: str | None = None) -> list[dict]:
    """Read the questions from the first sheet, or from `sheet`. A sheet without a Capability column
    (the Competitive answers sheet) loads its questions with an empty capability."""
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb[sheet] if sheet else wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    head = next((i for i, r in enumerate(rows) if r and "Q-ID" in [_clean(c) for c in r]), None)
    if head is None:
        raise SystemExit("No header row starting with 'Q-ID' was found on the sheet.")
    cols = [_clean(c) for c in rows[head]]
    required = [h for h in HEADERS if not (sheet == "Competitive answers" and h == "Capability")]
    missing = [h for h in required if h not in cols]
    if missing:
        raise SystemExit(f"Missing columns: {', '.join(missing)}")
    ix = {h: cols.index(h) for h in required}

    out, seen = [], set()
    for r in rows[head + 1:]:
        qid = _clean(r[ix["Q-ID"]]) if r else ""
        if not qid:
            continue
        if qid in seen:
            raise SystemExit(f"Duplicate Q-ID: {qid}")
        seen.add(qid)
        dim_text = _clean(r[ix["Dimension"]])
        level_text = _clean(r[ix["Level"]])
        if sheet == "Retailer Questions":
            # Dimension reads "D1 - Discoverability..." (the code is enough); the level is "Not Scored"
            m = re.match(r"(D\d)", dim_text)
            dim_text = m.group(1) if m else dim_text
            level = None if "not scored" in level_text.lower() else _level(level_text)
        else:
            level = _level(level_text)
        item = dict(
            qid=qid,
            dimension=dim_text,
            level=level,
            capabilities=_clean(r[ix["Capability"]]) if "Capability" in ix else "",
            question=_clean(r[ix["Question"]]),
        )
        needed = ("dimension", "question") if sheet == "Competitive answers" else ("dimension", "capabilities", "question")
        if not all(item[k] for k in needed):
            raise SystemExit(f"{qid}: dimension, capability or question is empty.")
        out.append(item)
    return out


def main(path: str, version: str, by: str, sheet: str | None = None) -> None:
    QuestionSetItem.__table__.create(engine, checkfirst=True)
    rows = read_workbook(path, sheet)
    now = datetime.now(timezone.utc)
    added = updated = same = 0
    with SessionLocal() as db:
        existing = {q.qid: q for q in db.query(QuestionSetItem).filter(QuestionSetItem.version == version)}
        for row in rows:
            cur = existing.get(row["qid"])
            if cur is None:
                db.add(QuestionSetItem(version=version, added_by=by, updated_by=by, date_added=now, updated_date=now, **row))
                added += 1
                continue
            changed = [k for k, v in row.items() if getattr(cur, k) != v]
            if not changed:
                same += 1
                continue
            for k in changed:
                setattr(cur, k, row[k])
            cur.updated_by = by
            cur.updated_date = now
            updated += 1
        db.commit()
    print(f"version {version}: {len(rows)} questions in the file · added {added} · updated {updated} · unchanged {same}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("path")
    p.add_argument("--version", default="v1")
    p.add_argument("--by", default=settings.local_user_email, help="Who is recorded as adding or updating the rows")
    p.add_argument("--sheet", default=None, help="Sheet to read (default: the first sheet)")
    a = p.parse_args()
    sys.exit(main(a.path, a.version, a.by, a.sheet))
