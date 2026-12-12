"""Validated extraction, evidence, and report records."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from unicodedata import category

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from scout.models import QA, Attempt, NonBlank, Plan, Scope

Confidence = Literal["High", "Medium", "Low"]
Skill = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)
]


class ReportRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Extraction(ReportRecord):
    id: NonBlank
    skills: list[Skill] = Field(max_length=20)

    @field_validator("skills")
    @classmethod
    def validate_skill_labels(cls, skills: list[str]) -> list[str]:
        if any(
            char in "<>" or category(char) in {"Cc", "Cf"}
            for skill in skills
            for char in skill
        ):
            raise ValueError(
                "Skill labels cannot contain markup or control characters."
            )
        return skills


class BatchResult(ReportRecord):
    index: int = Field(ge=0)
    rows: list[Extraction]
    error: str | None = None


class Observation(ReportRecord):
    id: NonBlank
    url: str | None = None
    employer: str | None = None
    age_days: int | None = Field(default=None, ge=0)
    annual_mid: Decimal | None = None
    pay_exclusion: str | None = None
    skills: list[Skill] | None = None
    has_text: bool


class Metric(ReportRecord):
    key: NonBlank
    value: str | None
    ids: list[NonBlank]
    denominator: int = Field(ge=0)
    confidence: Confidence

    @model_validator(mode="after")
    def validate_support(self) -> Self:
        if len(set(self.ids)) != len(self.ids) or len(self.ids) > self.denominator:
            raise ValueError("Metric support must be unique and fit its denominator.")
        return self


class Stats(ReportRecord):
    matched: int = Field(ge=0)
    analysed: int = Field(ge=0)
    disclosure_count: int = Field(ge=0)
    comparable_count: int = Field(ge=0)
    currency: str
    metrics: list[Metric]
    evidence: list[Observation]

    @model_validator(mode="after")
    def validate_evidence(self) -> Self:
        evidence_ids = {row.id for row in self.evidence}
        if len(evidence_ids) != self.matched or len(self.evidence) != self.matched:
            raise ValueError("Matched postings must have distinct evidence IDs.")
        keys = {metric.key for metric in self.metrics}
        if len(keys) != len(self.metrics) or any(
            not evidence_ids.issuperset(metric.ids) for metric in self.metrics
        ):
            raise ValueError("Metrics must have distinct keys and known evidence IDs.")
        if not (self.comparable_count <= self.disclosure_count <= self.matched):
            raise ValueError("Pay evidence counts are inconsistent.")
        if self.analysed > self.matched:
            raise ValueError("Analysed count cannot exceed matched postings.")
        return self


class Draft(ReportRecord):
    focus_key: NonBlank
    title_index: int = Field(ge=0, strict=True)
    skill_keys: list[NonBlank] = Field(max_length=5)


class Insight(ReportRecord):
    text: NonBlank
    metric_key: NonBlank
    count: int = Field(ge=0)
    confidence: Confidence


class Recommendation(ReportRecord):
    title: NonBlank
    annual_band: tuple[str, str] | None = None
    skills: list[Skill]
    caveat: str | None = None


class Outlook(ReportRecord):
    label: Literal["Favourable", "Competitive", "Hard to fill"]
    reason: NonBlank


class Notes(ReportRecord):
    as_of: datetime
    scope: Scope
    qa: list[QA]
    plans: list[Plan] = Field(min_length=1)
    attempts: list[Attempt]
    fetched: int = Field(ge=0)
    matched: int = Field(ge=0)
    analysed: int = Field(ge=0)
    warnings: list[str]
    assumptions: list[str]
    source_url: str = "https://www.adzuna.co.uk/"


class Brief(ReportRecord):
    summary: NonBlank
    insights: list[Insight] = Field(min_length=3)
    recommendations: Recommendation
    outlook: Outlook
    notes: Notes
    stats: Stats

    @model_validator(mode="after")
    def validate_insight_support(self) -> Self:
        metrics = {metric.key: metric for metric in self.stats.metrics}
        for insight in self.insights:
            metric = metrics.get(insight.metric_key)
            if (
                metric is None
                or insight.count != len(metric.ids)
                or insight.confidence != metric.confidence
            ):
                raise ValueError(
                    "Every insight must match its metric's evidence and confidence."
                )
        if (self.notes.matched, self.notes.analysed) != (
            self.stats.matched,
            self.stats.analysed,
        ):
            raise ValueError("Run notes must agree with analysed and matched counts.")
        return self
