"""Retailer assessment scores: every retailer's questions for a month, filtered (retailer_assessment_scores)."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from ..db import get_db

router = APIRouter(prefix="/api", tags=["scores"])


def _out(r: m.RetailerAssessmentScore) -> dict:
    return dict(
        retailer=r.retailer_slug, retailer_name=r.retailer_name, market=r.market_code,
        period=r.period.strftime("%Y-%m"), run_date=r.run_date.isoformat() if r.run_date else None,
        data_source=r.data_source, qid=r.qid, lens=r.lens, dimension=r.dimension, sub_theme=r.sub_theme,
        level=r.level, question=r.question_text, status=r.status, sheet_status=r.sheet_status, score=r.score,
        finding=r.finding, source_codes=r.source_codes, source_urls=r.source_urls,
        microsoft_result=r.microsoft_result, competitor_result=r.competitor_result,
        comparison_rating=r.comparison_rating, evidence_urls=r.evidence_urls, how_collected=r.how_collected,
    )


@router.get("/retailer-scores")
def retailer_scores(
    period: str = Query(..., description="Month, YYYY-MM"),
    retailer: str | None = Query(None, description="Retailer slug, e.g. best-buy; omit for all"),
    market: str | None = Query(None, description="Country code, e.g. US; omit for all"),
    lens: str | None = Query(None, description="Maturity or Competitive · vendor; omit for both"),
    db: Session = Depends(get_db),
):
    try:
        month = date.fromisoformat(period + "-01")
    except ValueError:
        raise HTTPException(400, "period must be YYYY-MM")
    q = select(m.RetailerAssessmentScore).where(m.RetailerAssessmentScore.period == month)
    if retailer:
        q = q.where(m.RetailerAssessmentScore.retailer_slug == retailer)
    if market:
        q = q.where(m.RetailerAssessmentScore.market_code == market)
    if lens:
        q = q.where(m.RetailerAssessmentScore.lens == lens)
    rows = db.scalars(q.order_by(m.RetailerAssessmentScore.retailer_slug, m.RetailerAssessmentScore.qid)).all()
    return dict(period=period, count=len(rows), rows=[_out(r) for r in rows])
