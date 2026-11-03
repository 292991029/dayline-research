"""Industry evidence is a separate display overlay, never a fitted probability."""
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class IndustryEvidence:
    source_url: str
    published_at: datetime
    first_seen_at: datetime
    score: float  # -1 to 1
    confidence: float
    rationale: str


def overlay(technical_probability: float, evidence: list[IndustryEvidence],
            as_of: datetime, weight: float = 0.0) -> dict:
    if not 0 <= technical_probability <= 1 or not 0 <= weight <= .2:
        raise ValueError('Probability must be [0,1]; industry weight must be [0,.2]')
    if as_of.tzinfo is None:
        raise ValueError('Use timezone-aware knowledge timestamps')
    usable = []
    for item in evidence:
        if item.published_at.tzinfo is None or item.first_seen_at.tzinfo is None:
            raise ValueError('Evidence timestamps need timezones')
        if not -1 <= item.score <= 1 or not 0 <= item.confidence <= 1:
            raise ValueError('Invalid evidence scale')
        if item.published_at <= as_of and item.first_seen_at <= as_of and item.source_url:
            usable.append(item)
    # Confidence affects contribution; no evidence produces a neutral delta.
    score = sum(x.score*x.confidence for x in usable)/len(usable) if usable else 0.
    delta = 100*weight*score
    technical = 100*technical_probability
    return {'technical_probability':technical_probability, 'technical_score':technical,
            'industry_weight':weight if usable else 0., 'industry_delta':delta,
            'reference_score':max(0.,min(100.,technical+delta)),
            'reference_score_is_probability':False, 'eligible_evidence':len(usable),
            'trading_rule_changed':False}
