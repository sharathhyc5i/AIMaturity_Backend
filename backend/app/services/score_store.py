"""Writes an assessment's results into retailer_assessment_scores, one row per question.

The rows are rebuilt from the assessment's results each time, so the table always matches what the app shows.
"""
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import models as m


def refresh(db: Session, assessment: m.Assessment) -> int:
    """Replace the rows for this retailer x market x month with the assessment's current results."""
    rm = assessment.retailer_market
    slug, market, period = rm.retailer.slug, rm.market.code, assessment.period
    db.execute(delete(m.RetailerAssessmentScore).where(
        m.RetailerAssessmentScore.retailer_slug == slug,
        m.RetailerAssessmentScore.market_code == market,
        m.RetailerAssessmentScore.period == period,
    ))
    urls = {s.code: s.url for s in db.scalars(select(m.Source).where(m.Source.retailer == slug, m.Source.market == market))}
    questions = {q.qid: q for q in db.scalars(select(m.Question))}
    results = db.scalars(select(m.QuestionResult).where(m.QuestionResult.assessment_id == assessment.id)).all()
    now = datetime.utcnow()
    for r in results:
        q = questions.get(r.qid)
        cmp = r.comparison or {}
        evidence = list(cmp.get("evidence") or [])
        db.add(m.RetailerAssessmentScore(
            retailer_slug=slug, retailer_name=rm.retailer.name, market_code=market, period=period,
            run_date=assessment.run_date, data_source=assessment.data_source,
            qid=r.qid, lens=q.lens if q else "", dimension=q.dimension if q else "",
            sub_theme=(q.sub_theme or "") if q else "", level=q.level if q else None,
            question_text=(q.text or "") if q else "",
            status=r.status, sheet_status=cmp.get("sheet_status") or "", score=r.score, finding=r.finding or "",
            source_codes=list(r.sources or []),
            source_urls=[urls[c] for c in (r.sources or []) if c in urls],
            microsoft_result=cmp.get("microsoft") or "", competitor_result=cmp.get("competitor") or "",
            comparison_rating=cmp.get("rating"), evidence_urls=evidence,
            how_collected=cmp.get("how") or "", has_comparison=r.comparison is not None,
            flags=list(r.flags or []), loaded_at=now,
        ))
    db.flush()
    return len(results)


class ResultView:
    """A question's result as the screens read it: the same fields as a QuestionResult."""
    def __init__(self, row: m.RetailerAssessmentScore):
        self.qid = row.qid
        self.status = row.status
        self.finding = row.finding
        self.sources = list(row.source_codes or [])
        self.flags = list(row.flags or [])
        self.score = row.score
        self.comparison = None
        if row.has_comparison:
            self.comparison = dict(rating=row.comparison_rating, sheet_status=row.sheet_status,
                                   microsoft=row.microsoft_result, competitor=row.competitor_result,
                                   evidence=list(row.evidence_urls or []), how=row.how_collected)


def results_of(db: Session, assessment: m.Assessment) -> dict[str, ResultView]:
    """The results of one retailer x market x month, read from retailer_assessment_scores."""
    rm = assessment.retailer_market
    rows = db.scalars(select(m.RetailerAssessmentScore).where(
        m.RetailerAssessmentScore.retailer_slug == rm.retailer.slug,
        m.RetailerAssessmentScore.market_code == rm.market.code,
        m.RetailerAssessmentScore.period == assessment.period,
    )).all()
    return {r.qid: ResultView(r) for r in rows}
