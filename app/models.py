from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field


class UserRole(str, Enum):
    SUPER_ADMIN = "super_admin"
    VIEWER = "viewer"


class UserAccount(BaseModel):
    email: str
    role: UserRole = UserRole.VIEWER
    is_active: bool = True
    has_password: bool = False
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class AuthSetupRequest(BaseModel):
    email: str
    password: str = Field(min_length=6)


class AuthLoginRequest(BaseModel):
    email: str
    password: str


class CreateUserRequest(BaseModel):
    email: str
    password: str = Field(min_length=6)
    role: UserRole = UserRole.VIEWER


class BotState(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    SLEEPING = "sleeping"
    PAUSED_FOR_USER = "paused_for_user"
    PAUSED = "paused"
    STOPPING = "stopping"


class JobStatus(str, Enum):
    APPLIED = "applied"
    DRY_RUN = "dry_run"
    SKIPPED = "skipped"
    FAILED = "failed"


class CandidateProfile(BaseModel):
    full_name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    years_of_experience: int = 3
    work_authorized: bool = True
    requires_sponsorship: bool = False
    salary_expectation: str = ""
    notice_period_days: int = 14
    linkedin_url: str = ""
    portfolio_url: str = ""
    skills: list[str] = Field(default_factory=list)
    summary: str = ""
    resume_text: str = ""
    resume_path: str = ""
    custom_qa_notes: str = ""


class SearchConfig(BaseModel):
    keywords: str = "Software Engineer"
    location: str = "United States"
    remote_types: list[str] = Field(default_factory=lambda: ["remote", "hybrid", "onsite"])
    prioritize_remote: bool = True
    experience_levels: list[str] = Field(default_factory=lambda: ["mid_senior", "associate"])
    date_posted: str = "past_week"  # any, past_24h, past_week, past_month
    max_applications: int = 15
    max_applications_per_day: int = 25
    continuous_24_7: bool = True
    poll_interval_minutes: int = 30
    min_match_score: int = 60
    min_delay_seconds: float = 4.0
    max_delay_seconds: float = 10.0
    dry_run: bool = True
    excluded_companies: list[str] = Field(default_factory=list)
    excluded_title_keywords: list[str] = Field(default_factory=list)


class JobApplicationRecord(BaseModel):
    id: int | None = None
    linkedin_job_id: str
    title: str
    company: str
    location: str = ""
    workplace_type: str = ""  # remote, hybrid, onsite, or ""
    job_url: str = ""
    match_score: int = 0
    match_reason: str = ""
    status: JobStatus
    answers_json: list[dict[str, Any]] = Field(default_factory=list)
    error_message: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ChatMessage(BaseModel):
    id: int | None = None
    role: str  # "user" | "assistant" | "system"
    content: str
    tool_events: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ChatRequest(BaseModel):
    message: str


class ChatResponse(BaseModel):
    reply: str
    tool_events: list[dict[str, Any]] = Field(default_factory=list)
    bot_state: BotState
    profile: CandidateProfile
    config: SearchConfig


class ScreeningQuestion(BaseModel):
    question_id: str
    label: str
    field_type: str  # "text", "textarea", "number", "select", "radio", "checkbox"
    required: bool = True
    options: list[str] = Field(default_factory=list)
    current_value: str = ""


class ScreeningAnswer(BaseModel):
    question_id: str
    answer: str
    reasoning: str = ""


class JobMatchAssessment(BaseModel):
    score: int = Field(ge=0, le=100)
    should_apply: bool
    reason: str
    workplace_type: str = ""
