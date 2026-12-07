"""Wire schemas exposed to consumers through the teaching OpenAPI document."""

from typing import Literal
from pydantic import AwareDatetime, BaseModel, Field

Level = Literal["L1", "L2", "L3", "L4"]


class Evidence(BaseModel):
    evidence_id: str
    task_id: str
    result: Literal["passed", "not_passed", "not_assessed", "insufficient_evidence"]
    assistance: Literal["independent", "hinted", "guided", "revealed"] | None
    level: Level
    label: str


class Mastery(BaseModel):
    concept_id: str
    level: Level
    status: Literal["demonstrated", "retained"]
    evidence_id: str


class DueReview(BaseModel):
    review_id: str
    task_id: str
    due_at: AwareDatetime


class LearningSummary(BaseModel):
    goal_id: str
    goal_title: str
    goal_status: Literal["draft", "active", "paused", "completed", "archived"]
    confirmed_constraints: list[str]
    next_task_id: str | None
    next_task_title: str | None
    estimated_minutes: int | None = Field(gt=0)
    mastery_summary: list[Mastery]
    due_reviews: list[DueReview]
    recent_progress_evidence: list[Evidence]
    last_learning_at: AwareDatetime | None
    updated_at: AwareDatetime
    summary_version: int
    plan_version: int
    activity: Literal["idle", "learning", "assessing", "unknown"]


class TeachingEvent(BaseModel):
    event_id: str
    event_type: str
    schema_version: Literal[1]
    user_id: str
    goal_id: str | None
    occurred_at: AwareDatetime
    aggregate_version: int
    payload_ref: str | None
    grant_id: str
    scope: str | None = None


class EventPage(BaseModel):
    events: list[TeachingEvent]
    next_cursor: str


class Navigation(BaseModel):
    status: Literal["ready"]
    path: str = Field(pattern=r"^/[^/]")
    plan_version: int
