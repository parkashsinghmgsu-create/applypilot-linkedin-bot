from __future__ import annotations

import asyncio
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from app.ai_service import AIService
from app.config import Settings
from app.database import Database
from app.main import create_app
from app.models import BotState, JobApplicationRecord, JobStatus, SearchConfig
from app.orchestrator import BotOrchestrator


class _FakeBot:
    def __init__(self, fail_first: bool = False) -> None:
        self.is_browser_open = False
        self.calls = 0
        self.closed_count = 0
        self.fail_first = fail_first

    async def open_for_login(self) -> str:
        self.is_browser_open = True
        return "https://www.linkedin.com/login"

    async def close(self) -> None:
        self.closed_count += 1
        self.is_browser_open = False

    async def run_auto_apply(self, profile, config, emit, wait_if_paused):
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise RuntimeError("Transient browser crash")
        return {"applied": 1, "dry_run": 0, "skipped": 0, "failed": 0}


@pytest.mark.asyncio
async def test_24_7_cycle_sleep_wake_and_stop(tmp_path: Path) -> None:
    db = Database(tmp_path / "247.db")
    db.save_search_config(
        SearchConfig(continuous_24_7=True, poll_interval_minutes=15, dry_run=False)
    )
    bot = _FakeBot()
    orch = BotOrchestrator(db=db, ai=AIService(api_key=""), bot=bot)  # type: ignore[arg-type]

    res = await orch.start()
    assert res["ok"] is True
    assert db.get_meta("bot_should_run", False) is True

    # Wait for cycle 1 to complete and enter SLEEPING state
    for _ in range(40):
        if orch.state == BotState.SLEEPING:
            break
        await asyncio.sleep(0.05)

    assert orch.state == BotState.SLEEPING
    assert orch.cycle_count == 1
    assert orch.next_run_at != ""
    assert bot.calls == 1

    # Wake early for cycle 2
    await orch.resume()
    for _ in range(40):
        if orch.cycle_count >= 2 and orch.state == BotState.SLEEPING:
            break
        await asyncio.sleep(0.05)

    assert orch.cycle_count >= 2
    assert bot.calls >= 2

    await orch.stop()
    assert orch.state == BotState.IDLE
    assert db.get_meta("bot_should_run", True) is False


@pytest.mark.asyncio
async def test_24_7_daily_cap_sleeps_without_running(tmp_path: Path) -> None:
    db = Database(tmp_path / "cap.db")
    db.save_search_config(
        SearchConfig(
            continuous_24_7=True,
            max_applications_per_day=1,
            dry_run=False,
        )
    )
    db.record_job(
        JobApplicationRecord(
            linkedin_job_id="already-1",
            title="Python Dev",
            company="Acme",
            status=JobStatus.APPLIED,
        )
    )
    bot = _FakeBot()
    orch = BotOrchestrator(db=db, ai=AIService(api_key=""), bot=bot)  # type: ignore[arg-type]

    await orch.start()
    for _ in range(40):
        if orch.state == BotState.SLEEPING:
            break
        await asyncio.sleep(0.05)

    assert orch.state == BotState.SLEEPING
    assert bot.calls == 0
    await orch.stop()


@pytest.mark.asyncio
async def test_24_7_error_resets_browser_and_recovers(tmp_path: Path) -> None:
    db = Database(tmp_path / "recover.db")
    db.save_search_config(
        SearchConfig(continuous_24_7=True, poll_interval_minutes=10, dry_run=False)
    )
    bot = _FakeBot(fail_first=True)
    orch = BotOrchestrator(db=db, ai=AIService(api_key=""), bot=bot)  # type: ignore[arg-type]

    await orch.start()
    for _ in range(40):
        if orch.state == BotState.SLEEPING:
            break
        await asyncio.sleep(0.05)

    assert bot.closed_count == 1
    assert orch.state == BotState.SLEEPING
    await orch.stop()


def test_auto_resume_on_boot(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "app.db"
    db = Database(db_path)
    db.save_search_config(SearchConfig(continuous_24_7=True))
    db.set_meta("bot_should_run", True)

    settings = Settings(
        gemini_api_key="",
        headless=True,
        auto_resume_on_boot=True,
        super_admin_email="ravirko@gmail.com",
        super_admin_password="boot-test-password",
        data_dir=tmp_path / "data",
        db_path=db_path,
        browser_profile_dir=tmp_path / "data" / "profile",
        resumes_dir=tmp_path / "data" / "resumes",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={"email": "ravirko@gmail.com", "password": "boot-test-password"},
        )
        assert login.status_code == 200
        status = client.get("/api/status").json()
        assert status["bot_state"] in {"running", "sleeping", "paused_for_user"}
    # Lifespan shutdown preserves bot_should_run for watchdog restarts
    assert Database(db_path).get_meta("bot_should_run", False) is True
