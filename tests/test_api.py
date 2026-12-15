from pathlib import Path
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_test_app(tmp_path: Path, super_admin_password: str = ""):
    settings = Settings(
        gemini_api_key="",
        headless=True,
        super_admin_email="ravirko@gmail.com",
        super_admin_password=super_admin_password,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "app.db",
        browser_profile_dir=tmp_path / "data" / "profile",
        resumes_dir=tmp_path / "data" / "resumes",
    )
    return create_app(settings=settings)


def test_super_admin_auth_and_rbac_api(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        res = client.get("/")
        assert res.status_code == 200
        assert "ApplyPilot" in res.text

        health = client.get("/api/health").json()
        assert health["status"] == "ok"
        assert health["needs_setup"] is True
        assert health["super_admin_email"] == "ravirko@gmail.com"

        # Protected endpoints reject unauthenticated callers
        assert client.get("/api/status").status_code == 401
        assert client.post("/api/bot/start").status_code == 401

        # Setup restricted to ravirko@gmail.com
        bad_setup = client.post(
            "/api/auth/setup",
            json={"email": "other@example.com", "password": "password123"},
        )
        assert bad_setup.status_code == 403

        setup = client.post(
            "/api/auth/setup",
            json={"email": "ravirko@gmail.com", "password": "strongpassword"},
        )
        assert setup.status_code == 200
        assert setup.json()["user"]["role"] == "super_admin"

        status = client.get("/api/status").json()
        assert status["bot_state"] == "idle"
        assert status["current_user"]["email"] == "ravirko@gmail.com"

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
                "remote_types": ["remote", "hybrid", "onsite"],
                "prioritize_remote": True,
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

        # Super Admin cannot be deleted
        assert client.delete("/api/auth/users/ravirko@gmail.com").status_code == 403

        # Create a read-only viewer and verify RBAC enforcement
        create_viewer = client.post(
            "/api/auth/users",
            json={"email": "viewer@example.com", "password": "viewerpass", "role": "viewer"},
        )
        assert create_viewer.status_code == 200

        client.post("/api/auth/logout")
        assert client.get("/api/status").status_code == 401

        login_viewer = client.post(
            "/api/auth/login",
            json={"email": "viewer@example.com", "password": "viewerpass"},
        )
        assert login_viewer.status_code == 200
        assert client.get("/api/status").status_code == 200
        assert client.post("/api/bot/start").status_code == 403
        assert client.put("/api/config", json={"keywords": "Hacked"}).status_code == 403
