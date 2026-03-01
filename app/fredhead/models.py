from datetime import datetime

from pydantic import BaseModel, Field


class SubmissionRecord(BaseModel):
    submission_id: str
    team_id: str
    day: str
    user_id: str
    user_name: str
    channel_id: str | None = None
    prompt_text: str
    quality_score: float = Field(ge=0.0, le=100.0)
    vote_count: int = Field(ge=0)
    composite_score: float = Field(ge=0.0)
    created_at: datetime


class LeaderboardResponse(BaseModel):
    team_id: str
    timezone: str
    day: str
    winner: SubmissionRecord | None
    submissions: list[SubmissionRecord]


class SlackCommandResponse(BaseModel):
    response_type: str = "ephemeral"
    text: str


class DayFundingSummary(BaseModel):
    team_id: str
    day: str
    total_pool: float = Field(ge=0.0)
    contributions: int = Field(ge=0)


class DaySettlement(BaseModel):
    team_id: str
    day: str
    timezone: str
    closed_at: datetime
    closed_by: str
    winning_submission_id: str | None = None
    winner_user_id: str | None = None
    winner_user_name: str | None = None
    total_pool: float = Field(ge=0.0)
    platform_fee: float = Field(ge=0.0)
    winner_payout: float = Field(ge=0.0)
    platform_cut_pct: float = Field(ge=0.0, le=1.0)


class TeamSettings(BaseModel):
    team_id: str
    timezone: str
    updated_at: datetime
