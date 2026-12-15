from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import WebSocket

from app.ai_service import AIService
from app.database import Database
from app.linkedin_bot import (
    BotPausedOrStopped,
    LinkedInEasyApplyBot,
    SecurityChallengeDetected,
)
from app.models import BotState, CandidateProfile, ChatMessage


class BotOrchestrator:
    """Manages background 24/7 Easy Apply lifecycle, pause/resume signaling, and WS events."""

    def __init__(self, db: Database, ai: AIService, bot: LinkedInEasyApplyBot) -> None:
        self.db = db
        self.ai = ai
        self.bot = bot

        self.state: BotState = BotState.IDLE
        self.pause_reason: str = ""
        self.next_run_at: str = ""
        self.cycle_count: int = 0
        self._task: asyncio.Task[None] | None = None
        self._resume_event = asyncio.Event()
        self._resume_event.set()
        self._wake_sleep_event = asyncio.Event()
        self._stop_requested = False
        self._clients: set[WebSocket] = set()

    def register_ws(self, ws: WebSocket) -> None:
        self._clients.add(ws)

    def unregister_ws(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        message = {
            "type": event_type,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "payload": payload,
        }
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    def get_status(self) -> dict[str, Any]:
        config = self.db.get_search_config()
        return {
            "bot_state": self.state.value,
            "pause_reason": self.pause_reason,
            "next_run_at": self.next_run_at,
            "cycle_count": self.cycle_count,
            "applied_today": self.db.count_applications_today(dry_run=config.dry_run),
            "browser_open": self.bot.is_browser_open,
            "ai_configured": self.ai.is_configured,
            "model": self.ai.model,
            "stats": self.db.get_job_stats(),
            "profile": self.db.get_profile().model_dump(exclude={"resume_text"}),
            "has_resume": bool(self.db.get_profile().resume_text),
            "config": config.model_dump(),
        }

    async def open_browser(self) -> dict[str, Any]:
        url = await self.bot.open_for_login()
        await self.broadcast(
            "log",
            {
                "level": "info",
                "message": f"Browser opened at {url}. Sign in to LinkedIn inside the Chromium window.",
            },
        )
        await self.broadcast("state", self.get_status())
        return {"ok": True, "url": url, "message": "Chromium browser opened to LinkedIn."}

    async def sync_linkedin_profile(self) -> CandidateProfile:
        existing = self.db.get_profile()
        synced = await self.bot.sync_profile_from_linkedin(existing)
        saved = self.db.save_profile(synced)
        await self.broadcast("state", self.get_status())
        await self.broadcast(
            "log",
            {
                "level": "success",
                "message": (
                    f"Synced LinkedIn profile for {saved.full_name or 'user'} "
                    f"({len(saved.skills)} skills, {len(saved.resume_text)} resume chars)."
                ),
            },
        )
        return saved

    async def start(self) -> dict[str, Any]:
        if self._task and not self._task.done():
            if self.state == BotState.SLEEPING:
                self._wake_sleep_event.set()
                return {"ok": True, "message": "Waking sleeping 24/7 loop for an immediate scan."}
            return {"ok": False, "message": f"Bot is already {self.state.value}."}

        self._stop_requested = False
        self.pause_reason = ""
        self.next_run_at = ""
        self._resume_event.set()
        self._wake_sleep_event.clear()
        self.db.set_meta("bot_should_run", True)
        self.state = BotState.RUNNING
        await self.broadcast("state", self.get_status())

        self._task = asyncio.create_task(self._run_loop())
        mode_label = "24/7 continuous" if self.db.get_search_config().continuous_24_7 else "single-pass"
        return {"ok": True, "message": f"Started LinkedIn Easy Apply ({mode_label} mode)."}

    async def pause(self, reason: str = "Paused by user.") -> dict[str, Any]:
        if self.state not in {BotState.RUNNING, BotState.SLEEPING, BotState.PAUSED_FOR_USER}:
            return {"ok": False, "message": f"Cannot pause while {self.state.value}."}
        self._resume_event.clear()
        self.state = BotState.PAUSED
        self.pause_reason = reason
        self.next_run_at = ""
        await self.broadcast("state", self.get_status())
        await self.broadcast("log", {"level": "warning", "message": reason})
        return {"ok": True, "message": reason}

    async def resume(self) -> dict[str, Any]:
        if self.state not in {BotState.PAUSED, BotState.PAUSED_FOR_USER, BotState.SLEEPING}:
            return {"ok": False, "message": f"Bot is {self.state.value}, not paused."}
        self.pause_reason = ""
        self.state = BotState.RUNNING
        self._resume_event.set()
        self._wake_sleep_event.set()
        await self.broadcast("state", self.get_status())
        await self.broadcast("log", {"level": "info", "message": "Resumed Easy Apply loop."})
        return {"ok": True, "message": "Resumed Easy Apply loop."}

    async def stop(self, preserve_auto_resume: bool = False) -> dict[str, Any]:
        self._stop_requested = True
        if not preserve_auto_resume:
            self.db.set_meta("bot_should_run", False)
        self._resume_event.set()
        self._wake_sleep_event.set()
        if self._task and not self._task.done():
            self.state = BotState.STOPPING
            await self.broadcast("state", self.get_status())
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self.state = BotState.IDLE
        self.pause_reason = ""
        self.next_run_at = ""
        await self.broadcast("state", self.get_status())
        await self.broadcast("log", {"level": "info", "message": "Auto-apply loop stopped."})
        return {"ok": True, "message": "Stopped Easy Apply loop."}

    async def _wait_if_paused(self) -> bool:
        while not self._resume_event.is_set():
            if self._stop_requested:
                return False
            await asyncio.sleep(0.25)
        return not self._stop_requested

    async def _sleep_until_next_cycle(self, seconds: float, reason: str) -> bool:
        """Sleep interruptibly between 24/7 cycles, honoring pause/stop/wake signals."""
        self.state = BotState.SLEEPING
        self._wake_sleep_event.clear()
        target = datetime.now(timezone.utc) + timedelta(seconds=seconds)
        self.next_run_at = target.isoformat()
        await self.broadcast("state", self.get_status())
        await self.broadcast("log", {"level": "info", "message": reason})

        elapsed = 0.0
        while elapsed < seconds:
            if self._stop_requested:
                return False
            if not await self._wait_if_paused():
                return False
            if self._wake_sleep_event.is_set():
                self._wake_sleep_event.clear()
                break
            step = min(1.0, seconds - elapsed)
            await asyncio.sleep(step)
            elapsed += step

        self.next_run_at = ""
        if not self._stop_requested:
            self.state = BotState.RUNNING
            await self.broadcast("state", self.get_status())
        return not self._stop_requested

    async def _run_loop(self) -> None:
        consecutive_errors = 0

        while not self._stop_requested:
            if not await self._wait_if_paused():
                break

            profile = self.db.get_profile()
            config = self.db.get_search_config()
            applied_today = self.db.count_applications_today(dry_run=config.dry_run)
            remaining_daily = max(0, config.max_applications_per_day - applied_today)

            if remaining_daily == 0:
                if not config.continuous_24_7:
                    msg = f"Daily limit reached ({applied_today}/{config.max_applications_per_day}). Stopping."
                    await self.broadcast("log", {"level": "warning", "message": msg})
                    break

                now_utc = datetime.now(timezone.utc)
                next_midnight = (now_utc + timedelta(days=1)).replace(
                    hour=0, minute=1, second=0, microsecond=0
                )
                wait_sec = max(60.0, (next_midnight - now_utc).total_seconds())
                should_continue = await self._sleep_until_next_cycle(
                    wait_sec,
                    f"Daily cap reached ({applied_today}/{config.max_applications_per_day}). Sleeping until next UTC day.",
                )
                if not should_continue:
                    break
                continue

            cycle_cfg = config.model_copy(
                update={"max_applications": min(config.max_applications, remaining_daily)}
            )

            try:
                self.cycle_count += 1
                await self.broadcast(
                    "log",
                    {
                        "level": "info",
                        "message": f"Starting cycle #{self.cycle_count} (daily quota: {applied_today}/{config.max_applications_per_day}).",
                    },
                )
                summary = await self.bot.run_auto_apply(
                    profile=profile,
                    config=cycle_cfg,
                    emit=self.broadcast,
                    wait_if_paused=self._wait_if_paused,
                )
                consecutive_errors = 0
                msg = (
                    f"Cycle #{self.cycle_count} complete — Applied: {summary['applied']}, "
                    f"Dry Run: {summary['dry_run']}, "
                    f"Skipped: {summary['skipped']}, Failed: {summary['failed']}."
                )
                await self.broadcast("log", {"level": "success", "message": msg})
                self.db.add_chat_message(ChatMessage(role="system", content=msg))
                await self.broadcast("chat_system", {"content": msg})

                if not config.continuous_24_7:
                    break

                wait_sec = max(1, config.poll_interval_minutes) * 60
                should_continue = await self._sleep_until_next_cycle(
                    wait_sec,
                    f"24/7 mode: waiting {config.poll_interval_minutes} min before next job scan...",
                )
                if not should_continue:
                    break

            except SecurityChallengeDetected as exc:
                self.state = BotState.PAUSED_FOR_USER
                self.pause_reason = str(exc)
                self._resume_event.clear()
                alert_msg = (
                    f"Paused for manual verification: {exc} "
                    "Complete the sign-in / CAPTCHA / 2FA inside the Chromium window, "
                    "then click Resume or tell me 'resume'."
                )
                await self.broadcast("state", self.get_status())
                await self.broadcast("challenge", {"message": alert_msg})
                self.db.add_chat_message(ChatMessage(role="system", content=alert_msg))
                await self.broadcast("chat_system", {"content": alert_msg})

                resumed = await self._wait_if_paused()
                if not resumed:
                    break

            except (BotPausedOrStopped, asyncio.CancelledError):
                break

            except Exception as exc:
                consecutive_errors += 1
                err_msg = f"Cycle error ({consecutive_errors}): {exc}"
                await self.broadcast("log", {"level": "error", "message": err_msg})

                if not config.continuous_24_7:
                    self.db.add_chat_message(ChatMessage(role="system", content=err_msg))
                    await self.broadcast("chat_system", {"content": err_msg})
                    break

                # Self-heal browser context on transient crash/disconnect in 24/7 mode
                try:
                    await self.bot.close()
                except Exception:
                    pass
                backoff = min(300.0, 15.0 * consecutive_errors)
                should_continue = await self._sleep_until_next_cycle(
                    backoff,
                    f"24/7 recovery: resetting browser and retrying in {int(backoff)}s...",
                )
                if not should_continue:
                    break

        self.state = BotState.IDLE
        self.pause_reason = ""
        self.next_run_at = ""
        if not self._stop_requested:
            self.db.set_meta("bot_should_run", False)
        await self.broadcast("state", self.get_status())
