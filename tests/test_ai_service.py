from types import SimpleNamespace
import pytest

from app.ai_service import AIService, BotToolCallbacks
from app.models import CandidateProfile, ScreeningQuestion, SearchConfig


def test_fallback_resume_extraction_and_exclusions() -> None:
    ai = AIService(api_key="")
    profile = ai.parse_resume_to_profile(
        "Jane Doe\njane.doe@example.com\n+1 555 123 4567\nhttps://linkedin.com/in/janedoe\nSkills: Python, FastAPI, Docker",
        CandidateProfile(),
    )
    assert profile.full_name == "Jane Doe"
    assert profile.email == "jane.doe@example.com"
    assert "Python" in profile.skills

    cfg = SearchConfig(
        excluded_companies=["SpamCorp"],
        excluded_title_keywords=["Intern"],
    )
    blocked_co = ai.evaluate_job_match("Python Dev", "SpamCorp LLC", "Remote", "Python", profile, cfg)
    assert blocked_co.should_apply is False
    assert blocked_co.score == 0

    blocked_title = ai.evaluate_job_match("Software Engineer Intern", "GoodCo", "Remote", "Python", profile, cfg)
    assert blocked_title.should_apply is False


def test_workplace_priority_scoring_remote_hybrid_onsite() -> None:
    ai = AIService(api_key="")
    profile = CandidateProfile(skills=["Python", "FastAPI"], years_of_experience=5)
    cfg = SearchConfig(keywords="Python Engineer", min_match_score=40, prioritize_remote=True)

    remote_eval = ai.evaluate_job_match(
        "Python Engineer", "Alpha", "Austin, TX (Remote)", "Python FastAPI role", profile, cfg
    )
    hybrid_eval = ai.evaluate_job_match(
        "Python Engineer", "Alpha", "Austin, TX (Hybrid)", "Python FastAPI role", profile, cfg
    )
    onsite_eval = ai.evaluate_job_match(
        "Python Engineer", "Alpha", "Austin, TX (On-site)", "Python FastAPI role", profile, cfg
    )

    assert remote_eval.workplace_type == "remote"
    assert hybrid_eval.workplace_type == "hybrid"
    assert onsite_eval.workplace_type == "onsite"
    assert remote_eval.score > hybrid_eval.score > onsite_eval.score


def test_gemini_pdf_ocr_fallback(tmp_path) -> None:
    ai = AIService(api_key="fake-key")
    pdf_file = tmp_path / "scanned.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 fake scanned bytes")

    captured = {}

    def fake_create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(output_text="Ravi Ojha\nravirko@gmail.com\nDigital Marketing Manager\nSkills: SEO, Google Ads")

    ai._client = SimpleNamespace(interactions=SimpleNamespace(create=fake_create))
    text = ai.extract_pdf_text_with_gemini(pdf_file)
    assert "Ravi Ojha" in text
    assert captured["input"][1]["type"] == "document"
    assert captured["input"][1]["mime_type"] == "application/pdf"


def test_deterministic_and_heuristic_screening_answers() -> None:
    ai = AIService(api_key="")
    profile = CandidateProfile(
        full_name="Jane Doe",
        email="jane@example.com",
        phone="5551112222",
        years_of_experience=6,
        work_authorized=True,
        requires_sponsorship=False,
    )
    questions = [
        ScreeningQuestion(question_id="q1", label="Email address", field_type="text"),
        ScreeningQuestion(
            question_id="q2",
            label="Are you legally authorized to work in the US?",
            field_type="radio",
            options=["Yes", "No"],
        ),
        ScreeningQuestion(
            question_id="q3",
            label="Will you now or in the future require sponsorship?",
            field_type="select",
            options=["Select an option", "Yes", "No"],
        ),
        ScreeningQuestion(
            question_id="q4",
            label="How many years of Python experience do you have?",
            field_type="number",
        ),
    ]
    answers = ai.answer_screening_questions(questions, "Backend Dev", "Acme", "", profile)
    by_id = {a.question_id: a.answer for a in answers}
    assert by_id["q1"] == "jane@example.com"
    assert by_id["q2"] == "Yes"
    assert by_id["q3"] == "No"
    assert by_id["q4"] == "6"


@pytest.mark.asyncio
async def test_gemini_tool_calling_loop() -> None:
    ai = AIService(api_key="fake-key")
    cfg_state = SearchConfig()

    def update_cfg(patch):
        nonlocal cfg_state
        cfg_state = cfg_state.model_copy(update=patch)
        return cfg_state

    async def noop():
        return {"ok": True}

    async def noop_profile():
        return CandidateProfile()

    callbacks = BotToolCallbacks(
        get_status=lambda: {"bot_state": "idle", "config": cfg_state.model_dump()},
        update_search_config=update_cfg,
        update_profile=lambda p: CandidateProfile(**p),
        start_bot=noop,
        pause_bot=noop,
        resume_bot=noop,
        stop_bot=noop,
        open_browser=noop,
        sync_linkedin_profile=noop_profile,
        list_recent_jobs=lambda _n: [],
    )

    calls = []

    def fake_create(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return SimpleNamespace(
                id="int-1",
                steps=[
                    SimpleNamespace(
                        type="function_call",
                        id="call-1",
                        name="update_search_config",
                        arguments={"keywords": "Staff Python Engineer", "dry_run": True},
                    )
                ],
                output_text="",
            )
        return SimpleNamespace(
            id="int-2",
            steps=[],
            output_text="Updated your search to Staff Python Engineer with dry-run enabled.",
        )

    ai._client = SimpleNamespace(interactions=SimpleNamespace(create=fake_create))
    reply, events = await ai.chat("Search for Staff Python Engineer with dry run on", [], callbacks)

    assert "Staff Python Engineer" in reply
    assert len(events) == 1
    assert events[0]["tool"] == "update_search_config"
    assert cfg_state.keywords == "Staff Python Engineer"
    assert calls[1]["previous_interaction_id"] == "int-1"
