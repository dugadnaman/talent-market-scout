"""Validated records for intake, clarification, and search planning."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Country = Literal["us", "in"]
WorkMode = Literal["remote", "onsite", "hybrid"]
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)
    ]
    review: bool = False
    target: int = Field(default=30, ge=1, le=240)
    remember: bool = False


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    role: str | None = None
    location: str | None = None
    country: Country | None = None
    seniority: str | None = None
    mode: WorkMode | None = None
    currency: str | None = None


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope
    questions: list[NonBlank] = Field(default_factory=list, max_length=3)
    aliases: list[NonBlank] = Field(default_factory=list)


class QA(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: NonBlank
    answer: NonBlank


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    titles: list[NonBlank] = Field(min_length=1, max_length=3)
    location: NonBlank
    country: Country
    days: int = Field(ge=1, le=90)
    target: int = Field(ge=1, le=240)
