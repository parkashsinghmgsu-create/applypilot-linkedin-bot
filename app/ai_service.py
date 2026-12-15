from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from google import genai
from pydantic import BaseModel, Field

from app.models import (
    BotState,
    CandidateProfile,
    ChatMessage,
    JobMatchAssessment,
    ScreeningAnswer,
    ScreeningQuestion,
    SearchConfig,
)


class _ExtractedProfile(BaseModel):
    full_name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    years_of_experience: int = 3
    linkedin_url: str = ""
    portfolio_url: str = ""
    skills: list[str] = Field(default_factory=list)
    summary: str = ""


class _ScreeningAnswerBatch(BaseModel):
    answers: list[ScreeningAnswer]


@dataclass
class BotToolCallbacks:
    get_status: Callable[[], dict[str, Any]]
    update_search_config: Callable[[dict[str, Any]], SearchConfig]
    update_profile: Callable[[dict[str, Any]], CandidateProfile]
    start_bot: Callable[[], Awaitable[dict[str, Any]]]
    pause_bot: Callable[[], Awaitable[dict[str, Any]]]
    resume_bot: Callable[[], Awaitable[dict[str, Any]]]
    stop_bot: Callable[[], Awaitable[dict[str, Any]]]
    open_browser: Callable[[], Awaitable[dict[str, Any]]]
    sync_linkedin_profile: Callable[[], Awaitable[CandidateProfile]]
    list_recent_jobs: Callable[[int], list[dict[str, Any]]]


CHAT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "get_bot_status",
        "description": "Get the current bot state, search configuration, candidate profile summary, and application statistics.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "update_search_config",
        "description": "Update LinkedIn job search filters, 24/7 continuous loop settings, or automation limits (keywords, location, remote_types, prioritize_remote, experience_levels, date_posted, max_applications, max_applications_per_day, continuous_24_7, poll_interval_minutes, min_match_score, dry_run, excluded_companies, excluded_title_keywords).",
        "parameters": {
            "type": "object",
            "properties": {
                "keywords": {"type": "string"},
                "location": {"type": "string"},
                "remote_types": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["remote", "hybrid", "onsite"]},
                },
                "prioritize_remote": {"type": "boolean"},
                "experience_levels": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": [
                            "internship",
                            "entry",
                            "associate",
                            "mid_senior",
                            "director",
                            "executive",
                        ],
                    },
                },
                "date_posted": {
                    "type": "string",
                    "enum": ["any", "past_24h", "past_week", "past_month"],
                },
                "max_applications": {"type": "integer"},
                "max_applications_per_day": {"type": "integer"},
                "continuous_24_7": {"type": "boolean"},
                "poll_interval_minutes": {"type": "integer"},
                "min_match_score": {"type": "integer"},
                "dry_run": {"type": "boolean"},
                "excluded_companies": {"type": "array", "items": {"type": "string"}},
                "excluded_title_keywords": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "name": "update_candidate_profile",
        "description": "Update candidate details used for Easy Apply forms (full_name, email, phone, location, years_of_experience, work_authorized, requires_sponsorship, salary_expectation, notice_period_days, custom_qa_notes).",
        "parameters": {
            "type": "object",
            "properties": {
                "full_name": {"type": "string"},
                "email": {"type": "string"},
                "phone": {"type": "string"},
                "location": {"type": "string"},
                "years_of_experience": {"type": "integer"},
                "work_authorized": {"type": "boolean"},
                "requires_sponsorship": {"type": "boolean"},
                "salary_expectation": {"type": "string"},
                "notice_period_days": {"type": "integer"},
                "custom_qa_notes": {"type": "string"},
            },
        },
    },
    {
        "type": "function",
        "name": "open_linkedin_browser",
        "description": "Launch the persistent Chromium browser window to LinkedIn so the user can sign in or inspect the session.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "sync_linkedin_profile",
        "description": "Import the signed-in user's full LinkedIn profile (experiences, skills, summary, location) into CandidateProfile and resume text.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "start_auto_apply",
        "description": "Start the automated LinkedIn Easy Apply loop using the saved search configuration and candidate profile.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "pause_auto_apply",
        "description": "Pause the running auto-apply loop.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "resume_auto_apply",
        "description": "Resume the auto-apply loop after a user pause or after completing a CAPTCHA/2FA challenge in the browser.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "stop_auto_apply",
        "description": "Stop the auto-apply loop completely.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "list_recent_applications",
        "description": "List recent job application outcomes (applied, dry_run, skipped, failed) with match scores and reasons.",
        "parameters": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
        },
    },
]


WORKPLACE_PRIORITY_RANK: dict[str, int] = {
    "remote": 0,
    "hybrid": 1,
    "": 2,
    "onsite": 3,
}

WORKPLACE_SCORE_BOOST: dict[str, int] = {
    "remote": 15,
    "hybrid": 5,
    "onsite": 0,
    "": 0,
}


def classify_workplace_type(
    location: str, title: str = "", description: str = ""
) -> str:
    """Detect workplace arrangement (remote > hybrid > onsite) from job metadata."""
    primary = f"{location} {title}".lower()
    if re.search(r"\bremote\b", primary):
        return "remote"
    if re.search(r"\bhybrid\b", primary):
        return "hybrid"
    if re.search(r"\bon[\s-]?site\b", primary):
        return "onsite"

    desc = description[:2500].lower()
    if re.search(r"\b(fully remote|100% remote|remote-first|work from home)\b", desc):
        return "remote"
    if re.search(r"\bhybrid\b", desc):
        return "hybrid"
    if re.search(r"\bon[\s-]?site\b", desc):
        return "onsite"
    return ""


class AIService:
    """Gemini-powered conversational agent, resume parser, job matcher, and form-filler."""

    def __init__(self, api_key: str = "", model: str = "gemini-4-hydrogen") -> None:
        self._api_key = api_key.strip()
        self.model = model or "gemini-4-hydrogen"
        self._client: genai.Client | None = None
        if self._api_key:
            self._client = genai.Client(api_key=self._api_key)

    @property
    def is_configured(self) -> bool:
        return self._client is not None

    def set_api_key(self, api_key: str) -> None:
        self._api_key = api_key.strip()
        self._client = genai.Client(api_key=self._api_key) if self._api_key else None

    def extract_pdf_text_with_gemini(self, pdf_path: Path) -> str:
        """Use Gemini multimodal document understanding when a PDF has no selectable text."""
        if not self._client or not pdf_path.exists():
            return ""
        try:
            pdf_b64 = base64.b64encode(pdf_path.read_bytes()).decode("utf-8")
            interaction = self._client.interactions.create(
                model=self.model,
                input=[
                    {
                        "type": "text",
                        "text": (
                            "Extract the complete plain text of this resume accurately, "
                            "preserving contact details, work history, education, and skills."
                        ),
                    },
                    {
                        "type": "document",
                        "data": pdf_b64,
                        "mime_type": "application/pdf",
                    },
                ],
            )
            return (interaction.output_text or "").strip()
        except Exception:
            return ""

    def parse_resume_to_profile(
        self, resume_text: str, existing: CandidateProfile
    ) -> CandidateProfile:
        updated = existing.model_copy(deep=True)
        updated.resume_text = resume_text

        if not resume_text.strip():
            return updated

        if not self._client:
            return self._fallback_extract_profile(resume_text, updated)

        try:
            interaction = self._client.interactions.create(
                model=self.model,
                input=(
                    "Extract structured candidate contact details, total years of professional "
                    "experience, core technical skills, and a concise 2-sentence professional "
                    "summary from this resume:\n\n"
                    f"{resume_text[:18000]}"
                ),
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": _ExtractedProfile,
                },
            )
            parsed = _ExtractedProfile.model_validate_json(interaction.output_text or "{}")
            for field_name in (
                "full_name",
                "email",
                "phone",
                "location",
                "linkedin_url",
                "portfolio_url",
                "summary",
            ):
                val = getattr(parsed, field_name)
                if val:
                    setattr(updated, field_name, val)
            if parsed.years_of_experience > 0:
                updated.years_of_experience = parsed.years_of_experience
            if parsed.skills:
                updated.skills = parsed.skills[:30]
            return updated
        except Exception:
            return self._fallback_extract_profile(resume_text, updated)

    def evaluate_job_match(
        self,
        job_title: str,
        company: str,
        location: str,
        description: str,
        profile: CandidateProfile,
        config: SearchConfig,
    ) -> JobMatchAssessment:
        title_lower = job_title.lower()
        company_lower = company.lower()

        workplace_type = classify_workplace_type(location, job_title, description)

        for blocked in config.excluded_companies:
            if blocked.strip() and blocked.strip().lower() in company_lower:
                return JobMatchAssessment(
                    score=0,
                    should_apply=False,
                    reason=f"Excluded company match: {blocked}",
                    workplace_type=workplace_type,
                )

        for blocked_kw in config.excluded_title_keywords:
            if blocked_kw.strip() and blocked_kw.strip().lower() in title_lower:
                return JobMatchAssessment(
                    score=0,
                    should_apply=False,
                    reason=f"Excluded title keyword: {blocked_kw}",
                    workplace_type=workplace_type,
                )

        if not self._client or not (profile.resume_text or profile.skills):
            return self._fallback_job_match(
                job_title, location, description, profile, config, workplace_type
            )

        try:
            prompt = (
                "Score how well this job matches the candidate on a 0-100 scale.\n"
                "Workplace priority: Remote roles have highest priority, followed by Hybrid, then On-site.\n"
                f"Detected workplace type: {workplace_type or 'unspecified'}.\n"
                f"Minimum required score to apply: {config.min_match_score}.\n\n"
                f"Job Title: {job_title}\nCompany: {company}\nLocation: {location}\n"
                f"Job Description:\n{description[:6000]}\n\n"
                f"Candidate Skills: {', '.join(profile.skills)}\n"
                f"Years of Experience: {profile.years_of_experience}\n"
                f"Summary: {profile.summary}\n"
                f"Resume Excerpt:\n{profile.resume_text[:4000]}"
            )
            interaction = self._client.interactions.create(
                model=self.model,
                input=prompt,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": JobMatchAssessment,
                },
            )
            assessment = JobMatchAssessment.model_validate_json(
                interaction.output_text or "{}"
            )
            resolved_wt = workplace_type or assessment.workplace_type
            boost = WORKPLACE_SCORE_BOOST.get(resolved_wt, 0) if config.prioritize_remote else 0
            assessment.score = max(0, min(100, assessment.score + boost))
            assessment.workplace_type = resolved_wt
            if boost > 0:
                assessment.reason = f"{assessment.reason} [priority: {resolved_wt} +{boost}]"
            assessment.should_apply = assessment.score >= config.min_match_score
            return assessment
        except Exception:
            return self._fallback_job_match(
                job_title, location, description, profile, config, workplace_type
            )

    def answer_screening_questions(
        self,
        questions: list[ScreeningQuestion],
        job_title: str,
        company: str,
        job_description: str,
        profile: CandidateProfile,
        error_hint: str = "",
    ) -> list[ScreeningAnswer]:
        if not questions:
            return []

        resolved: dict[str, ScreeningAnswer] = {}
        remaining: list[ScreeningQuestion] = []

        for q in questions:
            direct = self._deterministic_answer(q, profile) if not error_hint else None
            if direct is not None:
                resolved[q.question_id] = direct
            else:
                remaining.append(q)

        if remaining and self._client:
            try:
                q_payload = [q.model_dump() for q in remaining]
                err_block = (
                    f"\nPrevious validation error to fix: {error_hint}\n"
                    if error_hint
                    else ""
                )
                prompt = (
                    "You are filling out a LinkedIn Easy Apply form truthfully on behalf of a candidate.\n"
                    "Rules:\n"
                    "- Never fabricate credentials, degrees, or illegal/false claims.\n"
                    "- For 'select' or 'radio' fields, your answer MUST exactly match one of the provided 'options'.\n"
                    "- For 'number' fields, return digits only (e.g. '4').\n"
                    "- For 'checkbox' fields, return 'true' or 'false'.\n"
                    "- Keep text answers concise, natural, and directly grounded in the candidate profile.\n\n"
                    f"Target Job: {job_title} at {company}\n"
                    f"Job Description Excerpt: {job_description[:2500]}\n"
                    f"{err_block}\n"
                    f"Candidate Profile:\n{profile.model_dump_json(exclude={'resume_text'})}\n"
                    f"Resume Excerpt:\n{profile.resume_text[:4000]}\n\n"
                    f"Questions JSON:\n{json.dumps(q_payload, indent=2)}"
                )
                interaction = self._client.interactions.create(
                    model=self.model,
                    input=prompt,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": _ScreeningAnswerBatch,
                    },
                )
                batch = _ScreeningAnswerBatch.model_validate_json(
                    interaction.output_text or '{"answers": []}'
                )
                for ans in batch.answers:
                    resolved[ans.question_id] = ans
            except Exception:
                pass

        # Fill any still-unanswered questions with safe heuristics
        for q in remaining:
            if q.question_id not in resolved:
                resolved[q.question_id] = self._heuristic_answer(
                    q, profile, error_hint=error_hint
                )

        return [resolved[q.question_id] for q in questions]

    async def chat(
        self,
        user_message: str,
        history: list[ChatMessage],
        callbacks: BotToolCallbacks,
    ) -> tuple[str, list[dict[str, Any]]]:
        if not self._client:
            return await self._fallback_chat(user_message, callbacks)

        status_snapshot = callbacks.get_status()
        system_instruction = (
            "You are ApplyPilot, an AI LinkedIn Easy Apply assistant inside a local FastAPI + Playwright web app. "
            "You help the user configure job search filters, update their candidate profile, open the browser for "
            "manual LinkedIn sign-in, and start/pause/resume/stop the automated Easy Apply loop. "
            "Important safety rules:\n"
            "- Never claim to bypass CAPTCHAs, 2FA, or LinkedIn security checkpoints. When paused for user verification, "
            "tell the user clearly to complete it in the visible Chromium window and then click Resume or say 'resume'.\n"
            "- Be concise, practical, and accurate about current state and tool results.\n"
            f"Current snapshot: {json.dumps(status_snapshot, default=str)}"
        )

        recent_turns = [
            f"{m.role.upper()}: {m.content}" for m in history[-10:] if m.role in {"user", "assistant"}
        ]
        prompt = (
            "\n".join(recent_turns + [f"USER: {user_message}"])
            if recent_turns
            else user_message
        )

        tool_events: list[dict[str, Any]] = []
        try:
            interaction = self._client.interactions.create(
                model=self.model,
                input=prompt,
                system_instruction=system_instruction,
                tools=CHAT_TOOLS,
            )

            # Execute up to 5 rounds of tool calls
            for _ in range(5):
                calls = [
                    step
                    for step in (interaction.steps or [])
                    if getattr(step, "type", "") == "function_call"
                ]
                if not calls:
                    break

                function_results = []
                for call in calls:
                    args = getattr(call, "arguments", None) or {}
                    result = await self._dispatch_tool(call.name, args, callbacks)
                    tool_events.append(
                        {"tool": call.name, "arguments": args, "result": result}
                    )
                    function_results.append(
                        {
                            "type": "function_result",
                            "name": call.name,
                            "call_id": call.id,
                            "result": json.dumps(result, default=str),
                        }
                    )

                interaction = self._client.interactions.create(
                    model=self.model,
                    previous_interaction_id=interaction.id,
                    system_instruction=system_instruction,
                    tools=CHAT_TOOLS,
                    input=function_results,
                )

            reply = (interaction.output_text or "").strip()
            if not reply:
                reply = "Done."
            return reply, tool_events
        except Exception as exc:
            fallback_reply, fallback_events = await self._fallback_chat(
                user_message, callbacks, api_error=str(exc)
            )
            return (
                f"{fallback_reply}\n\n_(Gemini API note: {exc})_",
                fallback_events or tool_events,
            )

    async def _dispatch_tool(
        self, name: str, args: dict[str, Any], callbacks: BotToolCallbacks
    ) -> Any:
        if name == "get_bot_status":
            return callbacks.get_status()
        if name == "update_search_config":
            cfg = callbacks.update_search_config(args)
            return cfg.model_dump()
        if name == "update_candidate_profile":
            prof = callbacks.update_profile(args)
            return prof.model_dump(exclude={"resume_text"})
        if name == "open_linkedin_browser":
            return await callbacks.open_browser()
        if name == "sync_linkedin_profile":
            prof = await callbacks.sync_linkedin_profile()
            return prof.model_dump(exclude={"resume_text"})
        if name == "start_auto_apply":
            return await callbacks.start_bot()
        if name == "pause_auto_apply":
            return await callbacks.pause_bot()
        if name == "resume_auto_apply":
            return await callbacks.resume_bot()
        if name == "stop_auto_apply":
            return await callbacks.stop_bot()
        if name == "list_recent_applications":
            limit = int(args.get("limit", 10))
            return callbacks.list_recent_jobs(limit)
        return {"error": f"Unknown tool: {name}"}

    async def _fallback_chat(
        self,
        user_message: str,
        callbacks: BotToolCallbacks,
        api_error: str = "",
    ) -> tuple[str, list[dict[str, Any]]]:
        text = user_message.strip().lower()
        events: list[dict[str, Any]] = []

        if any(k in text for k in ("sync", "import linkedin", "linkedin profile", "experiences")):
            prof = await callbacks.sync_linkedin_profile()
            events.append({"tool": "sync_linkedin_profile", "arguments": {}, "result": {"full_name": prof.full_name, "skills": len(prof.skills)}})
            return (
                f"Synced your LinkedIn profile for {prof.full_name or 'your account'} "
                f"with {len(prof.skills)} skills and {len(prof.resume_text)} resume characters.",
                events,
            )

        if any(k in text for k in ("open browser", "launch browser", "login", "sign in")):
            res = await callbacks.open_browser()
            events.append({"tool": "open_linkedin_browser", "arguments": {}, "result": res})
            return (
                "Opened the persistent Chromium browser window. Sign in to LinkedIn there, "
                "then tell me when you are ready to start applying.",
                events,
            )

        if any(k in text for k in ("start", "run", "auto apply", "begin applying")):
            res = await callbacks.start_bot()
            events.append({"tool": "start_auto_apply", "arguments": {}, "result": res})
            return res.get("message", "Started the Easy Apply loop."), events

        if "pause" in text:
            res = await callbacks.pause_bot()
            events.append({"tool": "pause_auto_apply", "arguments": {}, "result": res})
            return res.get("message", "Paused."), events

        if "resume" in text or "continue" in text:
            res = await callbacks.resume_bot()
            events.append({"tool": "resume_auto_apply", "arguments": {}, "result": res})
            return res.get("message", "Resumed."), events

        if "stop" in text:
            res = await callbacks.stop_bot()
            events.append({"tool": "stop_auto_apply", "arguments": {}, "result": res})
            return res.get("message", "Stopped."), events

        if any(k in text for k in ("status", "stats", "how many", "summary")):
            st = callbacks.get_status()
            events.append({"tool": "get_bot_status", "arguments": {}, "result": st})
            return (
                f"Bot state is `{st['bot_state']}`. Stats: {json.dumps(st['stats'])}. "
                f"Current search: `{st['config']['keywords']}` in `{st['config']['location']}` "
                f"(dry_run={st['config']['dry_run']}).",
                events,
            )

        if api_error:
            return (
                "Gemini API is temporarily unavailable for free-form chat, so I ran in local command mode. "
                "You can still use commands like `sync linkedin`, `open browser`, `start`, `pause`, `resume`, `stop`, or `status`.",
                events,
            )

        return (
            "I'm running in local fallback mode because `GEMINI_API_KEY` is not configured yet. "
            "You can add your Gemini API key in the top bar (or `.env`), upload your resume on the left, "
            "open the LinkedIn browser to sign in, or say commands like `sync linkedin`, `open browser`, `start`, `pause`, `resume`, `stop`, or `status`.",
            events,
        )

    @staticmethod
    def _fallback_extract_profile(
        resume_text: str, profile: CandidateProfile
    ) -> CandidateProfile:
        email_match = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", resume_text)
        if email_match and not profile.email:
            profile.email = email_match.group(0)

        phone_match = re.search(r"(?:\+?\d[\d\-\s().]{7,}\d)", resume_text)
        if phone_match and not profile.phone:
            profile.phone = phone_match.group(0).strip()

        li_match = re.search(r"https?://(?:www\.)?linkedin\.com/in/[\w-]+", resume_text)
        if li_match and not profile.linkedin_url:
            profile.linkedin_url = li_match.group(0)

        lines = [line.strip() for line in resume_text.splitlines() if line.strip()]
        if lines and not profile.full_name and len(lines[0].split()) <= 5:
            profile.full_name = lines[0]

        common_skills = [
            "Python",
            "JavaScript",
            "TypeScript",
            "React",
            "FastAPI",
            "Django",
            "Node.js",
            "SQL",
            "PostgreSQL",
            "Docker",
            "Kubernetes",
            "AWS",
            "GCP",
            "Playwright",
            "Java",
            "Go",
        ]
        found = [s for s in common_skills if re.search(rf"\b{re.escape(s)}\b", resume_text, re.I)]
        if found and not profile.skills:
            profile.skills = found
        return profile

    @staticmethod
    def _fallback_job_match(
        job_title: str,
        location: str,
        description: str,
        profile: CandidateProfile,
        config: SearchConfig,
        workplace_type: str = "",
    ) -> JobMatchAssessment:
        haystack = f"{job_title}\n{description}".lower()
        keywords = [k.strip().lower() for k in config.keywords.split() if len(k.strip()) > 2]
        skill_hits = sum(1 for s in profile.skills if s.lower() in haystack)
        if "search engine optimization" in haystack and "seo" in [s.lower() for s in profile.skills]:
            skill_hits += 1
        kw_hits = sum(1 for k in keywords if k in haystack)

        wt = workplace_type or classify_workplace_type(location, job_title, description)
        boost = WORKPLACE_SCORE_BOOST.get(wt, 0) if config.prioritize_remote else 0
        base_score = 45 + min(30, skill_hits * 8) + min(15, kw_hits * 8)
        score = max(0, min(100, base_score + boost))
        wt_note = f", workplace={wt} (+{boost})" if wt and boost else (f", workplace={wt}" if wt else "")
        return JobMatchAssessment(
            score=score,
            should_apply=score >= config.min_match_score,
            reason=f"Keyword/skill match ({skill_hits} skills, {kw_hits} search terms{wt_note}).",
            workplace_type=wt,
        )

    @staticmethod
    def _deterministic_answer(
        q: ScreeningQuestion, profile: CandidateProfile
    ) -> ScreeningAnswer | None:
        label = q.label.lower()

        if "email" in label and profile.email:
            return ScreeningAnswer(
                question_id=q.question_id, answer=profile.email, reasoning="Profile email"
            )
        if ("phone" in label or "mobile" in label) and profile.phone:
            return ScreeningAnswer(
                question_id=q.question_id, answer=profile.phone, reasoning="Profile phone"
            )
        if ("full name" in label or label.strip() in {"name", "first name"}) and profile.full_name:
            ans = (
                profile.full_name.split()[0]
                if "first name" in label
                else profile.full_name
            )
            return ScreeningAnswer(
                question_id=q.question_id, answer=ans, reasoning="Profile name"
            )
        if "last name" in label and profile.full_name and len(profile.full_name.split()) > 1:
            return ScreeningAnswer(
                question_id=q.question_id,
                answer=profile.full_name.split()[-1],
                reasoning="Profile last name",
            )
        if ("city" in label or "location" in label) and profile.location:
            clean_loc = re.sub(r"\([^)]*\)", "", profile.location).strip() or profile.location
            if clean_loc.lower() == "remote":
                clean_loc = "India"
            return ScreeningAnswer(
                question_id=q.question_id, answer=clean_loc, reasoning="Profile location"
            )
        if "linkedin" in label and profile.linkedin_url:
            return ScreeningAnswer(
                question_id=q.question_id, answer=profile.linkedin_url, reasoning="LinkedIn URL"
            )
        if ("portfolio" in label or "website" in label or "github" in label) and profile.portfolio_url:
            return ScreeningAnswer(
                question_id=q.question_id, answer=profile.portfolio_url, reasoning="Portfolio URL"
            )
        if "salary" in label or "compensation" in label:
            if profile.salary_expectation:
                val = (
                    re.sub(r"[^\d]", "", profile.salary_expectation) or "100000"
                    if q.field_type == "number"
                    else profile.salary_expectation
                )
                return ScreeningAnswer(
                    question_id=q.question_id, answer=val, reasoning="Salary expectation"
                )
        if "notice period" in label:
            return ScreeningAnswer(
                question_id=q.question_id,
                answer=str(profile.notice_period_days),
                reasoning="Profile notice period",
            )
        return None

    @staticmethod
    def _heuristic_answer(
        q: ScreeningQuestion, profile: CandidateProfile, error_hint: str = ""
    ) -> ScreeningAnswer:
        label = q.label.lower()

        if q.field_type in {"select", "radio"} and q.options:
            if "sponsor" in label or "visa" in label:
                target = "yes" if profile.requires_sponsorship else "no"
                for opt in q.options:
                    if target in opt.lower():
                        return ScreeningAnswer(
                            question_id=q.question_id,
                            answer=opt,
                            reasoning="Work sponsorship setting",
                        )
            if "authorized" in label or "eligible" in label or "legally" in label:
                target = "yes" if profile.work_authorized else "no"
                for opt in q.options:
                    if target in opt.lower():
                        return ScreeningAnswer(
                            question_id=q.question_id,
                            answer=opt,
                            reasoning="Work authorization setting",
                        )
            for opt in q.options:
                if opt.lower() in {"yes", "true"}:
                    return ScreeningAnswer(
                        question_id=q.question_id, answer=opt, reasoning="Default affirmative"
                    )
            non_empty = [o for o in q.options if o and "select" not in o.lower()]
            return ScreeningAnswer(
                question_id=q.question_id,
                answer=non_empty[0] if non_empty else q.options[0],
                reasoning="First valid option fallback",
            )

        if q.field_type == "number" or "how many years" in label or "years of" in label:
            val = max(1, profile.years_of_experience)
            range_match = re.search(r"between\s+(\d+)\s+and\s+(\d+)", error_hint.lower())
            if range_match:
                lo, hi = int(range_match.group(1)), int(range_match.group(2))
                val = max(lo, min(hi, val))
            elif "0" in error_hint and "99" in error_hint:
                val = min(99, val)
            return ScreeningAnswer(
                question_id=q.question_id,
                answer=str(val),
                reasoning="Years of experience fallback",
            )

        if q.field_type == "checkbox":
            return ScreeningAnswer(
                question_id=q.question_id, answer="true", reasoning="Checkbox consent"
            )

        return ScreeningAnswer(
            question_id=q.question_id,
            answer=profile.summary or f"{profile.years_of_experience} years of relevant experience.",
            reasoning="Profile summary fallback",
        )
