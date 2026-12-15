from pathlib import Path

from app.database import Database
from app.models import CandidateProfile, ChatMessage, JobApplicationRecord, JobStatus, SearchConfig


def test_profile_and_config_roundtrip(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    profile = CandidateProfile(
        full_name="Ada Lovelace",
        email="ada@example.com",
        skills=["Python", "FastAPI"],
        years_of_experience=5,
    )
    db.save_profile(profile)
    loaded_profile = db.get_profile()
    assert loaded_profile.full_name == "Ada Lovelace"
    assert loaded_profile.skills == ["Python", "FastAPI"]

    cfg = SearchConfig(keywords="Backend Engineer", max_applications=8, dry_run=False)
    db.save_search_config(cfg)
    loaded_cfg = db.get_search_config()
    assert loaded_cfg.keywords == "Backend Engineer"
    assert loaded_cfg.dry_run is False


def test_job_dedup_and_stats(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.record_job(
        JobApplicationRecord(
            linkedin_job_id="101",
            title="Python Dev",
            company="Acme",
            status=JobStatus.APPLIED,
            match_score=88,
        )
    )
    db.record_job(
        JobApplicationRecord(
            linkedin_job_id="102",
            title="QA Engineer",
            company="Beta",
            status=JobStatus.DRY_RUN,
            match_score=75,
        )
    )
    assert db.has_processed_job("101") is True
    # Dry-run jobs should remain re-runnable in live mode
    assert db.has_processed_job("102") is False

    stats = db.get_job_stats()
    assert stats["applied"] == 1
    assert stats["dry_run"] == 1
    assert stats["total"] == 2
    assert db.count_applications_today(dry_run=False) == 1
    assert db.count_applications_today(dry_run=True) == 1

    removed = db.clear_dry_run_jobs()
    assert removed == 1
    assert db.get_job_stats()["dry_run"] == 0


def test_chat_messages(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.add_chat_message(ChatMessage(role="user", content="Hello"))
    db.add_chat_message(
        ChatMessage(role="assistant", content="Hi!", tool_events=[{"tool": "get_bot_status"}])
    )
    msgs = db.list_chat_messages()
    assert len(msgs) == 2
    assert msgs[1].tool_events[0]["tool"] == "get_bot_status"
    db.clear_chat_messages()
    assert db.list_chat_messages() == []
