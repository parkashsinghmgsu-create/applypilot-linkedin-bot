from pathlib import Path
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_test_app(tmp_path: Path):
    settings = Settings(
        gemini_api_key="",
        headless=True,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "app.db",
        browser_profile_dir=tmp_path / "data" / "profile",
        resumes_dir=tmp_path / "data" / "resumes",
    )
    return create_app(settings=settings)


def test_api_endpoints_and_resume_upload(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        res = client.get("/")
        assert res.status_code == 200
        assert "ApplyPilot" in res.text

        health = client.get("/api/health").json()
        assert health["status"] == "ok"
        assert health["bot_state"] == "idle"

        upload = client.post(
            "/api/resume",
            files={"file": ("resume.txt", b"Alex Mercer\nalex@example.com\nSkills: Python, Playwright, SQL", "text/plain")},
        )
        assert upload.status_code == 200
        prof = upload.json()
        assert prof["email"] == "alex@example.com"
        assert "Python" in prof["skills"]

        cfg_res = client.put(
            "/api/config",
            json={
                "keywords": "Python Automation Engineer",
                "location": "Remote",
                "remote_types": ["remote"],
                "experience_levels": ["mid_senior"],
                "date_posted": "past_week",
                "max_applications": 5,
                "min_match_score": 50,
                "min_delay_seconds": 1.0,
                "max_delay_seconds": 2.0,
                "dry_run": True,
                "excluded_companies": [],
                "excluded_title_keywords": [],
            },
        )
        assert cfg_res.status_code == 200
        assert cfg_res.json()["max_applications"] == 5

        chat_res = client.post("/api/chat", json={"message": "status"})
        assert chat_res.status_code == 200
        data = chat_res.json()
        assert "idle" in data["reply"]
        assert data["tool_events"][0]["tool"] == "get_bot_status"
