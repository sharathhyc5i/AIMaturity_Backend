"""Retailer, competitor and technology partner comparison (any signed-in user).

Each tab compares one entity (left) with any number of others (right) on the same dimensions,
inside the retailer × market × month picked in the header.

Where an assessment exists the real scores are used: a retailer with a workflow or illustrative
run in this market, or a vendor with treatment scores inside this retailer. Everything else is a
static placeholder (stable for the same inputs) until that data is loaded.
"""
import hashlib
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .. import models as m
from ..auth import current_user
from ..db import get_db
from ..services.cache import cached
from ..services.context import build_ctx, dims_of, find_assessment, max_level, scores_for, scoring_settings
from .overview import filters
from .registers import competitor_detail, placeholder_detail, placeholder_level, vendor_comparison

router = APIRouter(prefix="/api", tags=["comparison"], dependencies=[Depends(current_user)])

VENDORS = ["Microsoft", "Apple", "Dell", "HP", "Acer", "ASUS", "Lenovo"]
SETS = {
    "retailer": dict(label="Retailer comparison", left_label="Retailer", right_label="Compare with",
                     options=["Best Buy", "Costco", "Walmart", "Amazon.com", "Newegg.com", "Microsoft Center", "Target"]),
    "competitor": dict(label="Competitor comparison", left_label="Vendor", right_label="Competitors",
                       options=VENDORS, default_left="Microsoft"),
    # Apple is not a technology partner in this comparison, and Microsoft is the vendor being assessed, so it is left out too
    "partner": dict(label="Technology partner comparison", left_label="Technology partner", right_label="Compare with",
                    options=[v for v in VENDORS if v not in ("Apple", "Microsoft")], default_left="Dell"),
}


# Dimensions not scored yet ("Coming soon" in the app): kept in the per-dimension scores but left
# out of the overall. Keep in step with COMING_SOON in the frontend's lib/constants.ts.
COMING_SOON = {"D4"}


def _h(*parts: str) -> int:
    return int(hashlib.sha1("|".join(parts).encode()).hexdigest()[:8], 16)


def _static(kind: str, name: str, retailer: str, market: str, dim: str, months: list[str]) -> list[float]:
    """A stable placeholder level per month: a base between L1.6 and L3.8 that climbs gently to the latest month."""
    h = _h(kind, name, retailer, market, dim)
    base = 1.6 + (h % 2200) / 1000
    step = 0.03 + (h >> 12) % 7 / 100
    n = len(months)
    return [round(max(0.5, base - (n - 1 - i) * step), 2) for i in range(n)]


def _entity(name: str, source: str, dims: list[str], months: list[str], trend: dict[str, list[float | None]], slug: str = "") -> dict:
    scores = {d: (trend[d][-1] if trend[d] else None) for d in dims}
    vals = [v for d, v in scores.items() if v is not None and d not in COMING_SOON]
    return dict(name=name, source=source, slug=slug, scores=scores,
                overall=round(sum(vals) / len(vals), 2) if vals else None,
                trend={d: trend[d] for d in dims})


def build(db: Session, kind: str, retailer: str, market: str, period: str) -> dict:
    if kind not in SETS:
        raise HTTPException(404, f"Unknown comparison '{kind}'. Use retailer, competitor or partner.")
    cfg = SETS[kind]
    a, rm = find_assessment(db, retailer, market, period)
    # Retailer comparison lists the retailers assessed in this market (the enabled ones)
    options = cfg["options"]
    if kind == "retailer":
        in_market = db.scalars(select(m.RetailerMarket).join(m.Market).where(m.Market.code == market)
                               .options(selectinload(m.RetailerMarket.retailer)).order_by(m.RetailerMarket.id)).all()
        options = [x.retailer.name for x in in_market]
    ctx = build_ctx(db, retailer=retailer, market=market, period=period)
    dims = [d.code for d in db.scalars(select(m.Dimension).order_by(m.Dimension.position))]
    all_months = db.scalars(select(m.Assessment).where(m.Assessment.retailer_market_id == rm.id).order_by(m.Assessment.period)
                            .options(selectinload(m.Assessment.results))).all()
    # A retailer loaded from an answer sheet shows only its sheet months; others show months with a run
    hist = [x for x in all_months if x.period <= a.period and x.data_source != "not_run"]
    if a.data_source == "workflow":
        hist = [x for x in hist if x.data_source == "workflow"]
    months = [x.period.strftime("%Y-%m") for x in hist]

    # Read once for every month and retailer below, rather than once per month
    cfg_s, dims_s, maxl = scoring_settings(db), dims_of(db), max_level(db)

    def real_retailer(slug: str, name: str) -> dict | None:
        """Real month-by-month scores for a retailer that has runs in this market."""
        rm2 = db.scalar(select(m.RetailerMarket).join(m.Retailer).join(m.Market)
                        .where(m.Retailer.slug == slug, m.Market.code == market))
        if not rm2:
            return None
        runs = {x.period.strftime("%Y-%m"): x for x in db.scalars(
            select(m.Assessment).where(m.Assessment.retailer_market_id == rm2.id).options(selectinload(m.Assessment.results)))}
        if period not in runs:
            return None
        trend = {d: [] for d in dims}
        for p in months:
            sc = {s["dimension"]: s["value"] for s in scores_for(db, runs[p], ctx.questions, cfg_s, dims_s, maxl)} if p in runs else {}
            for d in dims:
                trend[d].append(sc.get(d))
        return _entity(name, runs[period].data_source, dims, months, trend, slug=slug)

    current = real_retailer(retailer, rm.retailer.name)

    vendor_data = None
    if kind == "competitor":
        vc = vendor_comparison(retailer=retailer, market=market, period=period, db=db)
        vendor_data = vc

    by_name = {r.name.lower(): r.slug for r in db.scalars(select(m.Retailer))}
    entities = []
    for name in options:
        e = None
        if kind == "retailer" and name.lower() in by_name:
            e = real_retailer(by_name[name.lower()], name)
        if kind == "competitor" and vendor_data and name in vendor_data["vendors"]:
            trend = {}
            for d in dims:
                series = {t["period"]: t["scores"].get(name) for t in vendor_data["dim_trend"].get(d, [])}
                trend[d] = [placeholder_level(series[p]) if series.get(p) is not None else None for p in months]
            e = _entity(name, "static", dims, months, trend)
        if e is None:
            e = _entity(name, "static", dims, months, {d: _static(kind, name, retailer, market, d, months) for d in dims})
        entities.append(e)

    if kind == "competitor":
        # Cards show Microsoft against the competitor group from the competitive answers (index 0-100 shown on 0-5)
        cs = competitor_summary.__wrapped__(retailer=retailer, market=market, period=period, db=db)
        by_dim = {x["dimension"]: x for x in cs["by_dimension"]}

        def card_trend(key: str) -> dict:
            out = {}
            for d in dims:
                v = by_dim.get(d, {}).get(key)
                out[d] = [None] * (len(months) - 1) + [round(v / 20, 2)] if v is not None else [None] * len(months)
            return out

        entities = [_entity(e["name"], "static", dims, months,
                            card_trend("microsoft_index" if e["name"] == "Microsoft" else "competitor_index"))
                    for e in entities]

    left = cfg.get("default_left") or rm.retailer.name
    right_default = next((x for x in options if x.lower() != left.lower()), "")
    return dict(kind=kind, label=cfg["label"], left_label=cfg["left_label"], right_label=cfg["right_label"],
                retailer=rm.retailer.name, slug=rm.retailer.slug, market=rm.market.name, market_code=rm.market.code,
                period=a.period.strftime("%Y-%m"), months=months,
                dimensions=[dict(code=d.code, name=d.name) for d in db.scalars(select(m.Dimension).order_by(m.Dimension.position))],
                options=options, default_left=left, default_right=[right_default] if right_default else [],
                current=current, entities=entities)




def _band(index: float | None) -> str:
    """Above 60 is Ahead, 40 to 60 is Parity, below 40 is Behind; 50 is parity."""
    if index is None:
        return "no rated items"
    return "Ahead" if index > 60 else "Parity" if index >= 40 else "Behind"


SCORE = {"Ahead": 100, "Parity": 50, "Behind": 0}


def _competitive_agg(items: list) -> dict:
    """Ahead, Parity and Behind counts, and Microsoft's index as on the OEM Comparison tab: each rated question
    scores Ahead 100, Parity 50, Behind 0, weighted by level x confidence (Partial counts 0.5, otherwise 1).
    The index is the weighted average over rated questions. The competitors' index is 100 minus Microsoft's."""
    rated = [(q, r) for q, r in items if r.comparison and r.comparison.get("rating") in SCORE]
    counts = Counter(r.comparison["rating"] for _, r in rated)
    ahead, parity, behind = counts.get("Ahead", 0), counts.get("Parity", 0), counts.get("Behind", 0)
    weight = total = 0.0
    for q, r in rated:
        w = (q.level or 1) * (0.5 if r.comparison.get("sheet_status") == "Partial" else 1.0)
        weight += w
        total += w * SCORE[r.comparison["rating"]]
    ms = round(total / weight, 1) if weight else None
    comp = round(100 - ms, 1) if ms is not None else None
    return dict(ahead=ahead, parity=parity, behind=behind, rated=len(rated), total=len(items),
                coverage=round(len(rated) / len(items) * 100) if items else None,
                microsoft_index=ms, competitor_index=comp, band=_band(ms))


@router.get("/competitor-summary")
@cached
def competitor_summary(retailer: str = Query(...), market: str = Query(...), period: str = Query(...),
                       db: Session = Depends(get_db)):
    """Microsoft against its competitors for one retailer's assessment, from the competitive answers."""
    a, _ = find_assessment(db, retailer, market, period)
    results = {r.qid: r for r in a.results}
    qs = db.scalars(select(m.Question).where(m.Question.lens == "Competitive · vendor")).all()
    items = [(q, results[q.qid]) for q in qs if q.qid in results]
    dims = sorted({q.dimension for q in qs})
    levels = sorted({q.level for q in qs if q.level})
    rated_items = [(q, r) for q, r in items if r.comparison and r.comparison.get("rating")]
    unrated = [r.comparison.get("sheet_status") for _, r in items if r.comparison and not r.comparison.get("rating")]
    # The sheet's placeholders name the vendor and its competitors; on this tab that is Microsoft against competitors
    fill = lambda t: t.replace("[VENDOR]", "Microsoft").replace("[COMPETING VENDORS]", "competitors")
    questions = [dict(qid=q.qid, dimension=q.dimension, sub_theme=q.sub_theme, text=fill(q.text), lens=q.lens,
                      level=q.level, status=(results[q.qid].status if q.qid in results else "Check pending"),
                      finding=(results[q.qid].finding if q.qid in results else ""),
                      sources=[], flags=[], in_run=q.in_run, origin=None,
                      comparison=(results[q.qid].comparison if q.qid in results else None),
                      microsoft_result=((results[q.qid].comparison or {}).get("microsoft", "") if q.qid in results else ""),
                      competitor_result=((results[q.qid].comparison or {}).get("competitor", "") if q.qid in results else ""),
                      evidence=((results[q.qid].comparison or {}).get("evidence", []) if q.qid in results else []),
                      how=((results[q.qid].comparison or {}).get("how", "") if q.qid in results else ""))
                 for q in qs]
    return dict(
        retailer=retailer, market=market, period=period,
        questions=questions,
        headline=_competitive_agg(items),
        by_dimension=[dict(dimension=d, **_competitive_agg([x for x in items if x[0].dimension == d])) for d in dims],
        by_level=[dict(level=lv, **_competitive_agg([x for x in items if x[0].level == lv])) for lv in levels],
        not_in_score=dict(excluded=len(items) - len(rated_items),
                          not_yet_measurable=unrated.count("Not yet measurable"), pending=unrated.count("Pending")),
    )


@router.get("/comparison")
@cached
def comparison(kind: str = Query("retailer"), f: dict = Depends(filters), db: Session = Depends(get_db)):
    return build(db, kind, **f)


@router.get("/entity-detail")
def entity_detail(kind: str = Query(...), name: str = Query(...), dimension: str = Query(..., pattern="^D[0-9]{1,2}$"),
                  retailer: str = Query(...), market: str = Query(...), period: str = Query(...), db: Session = Depends(get_db)):
    """The scorecard pop-up for one entity in a comparison (same shape as /api/dimension-detail).

    Real retailers use /api/dimension-detail instead; this serves vendors and placeholders.
    """
    if kind == "competitor":
        vc = vendor_comparison(retailer=retailer, market=market, period=period, db=db)
        if name in vc["vendors"]:
            return competitor_detail(vendor=name, dimension=dimension, retailer=retailer, market=market, period=period, db=db)
    data = build(db, kind, retailer, market, period)
    e = next((x for x in data["entities"] if x["name"] == name), None)
    dim = db.get(m.Dimension, dimension)
    if not e or not dim:
        raise HTTPException(404, f"No {kind} data for {name} on {dimension}.")
    value = e["scores"].get(dimension) or 0
    ctx = build_ctx(db, retailer=retailer, market=market, period=period)
    lens = "Competitive · retailer" if kind == "retailer" else "Competitive · vendor"
    rows = [r for r in ctx.rows() if r["in_run"] and r["lens"] == lens and r["dimension"] == dimension]
    what = {"retailer": "retailer", "competitor": "competitor", "partner": "technology partner"}[kind]
    out = placeholder_detail(
        db, ctx, dim, value, rows, retailer, market,
        met_text=f"Level {int(value)} met (static placeholder): {name} as a {what} on {dim.name} in {data['market']}.",
        none_text=f"No level established yet for {name} on {dim.name}.",
        basis=f"Static placeholder · {SETS[kind]['label'].lower()}")
    out["competitor"] = dict(name=name, kind=kind, level=value)
    return out