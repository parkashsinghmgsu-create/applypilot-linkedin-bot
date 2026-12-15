from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import (
    Depends,
    FastAPI,
    File,
    HTTPException,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.ai_service import AIService, BotToolCallbacks
from app.auth import AuthService, SESSION_COOKIE_NAME
from app.config import Settings, get_settings
from app.database import Database
from app.linkedin_bot import LinkedInEasyApplyBot
from app.models import (
    AuthLoginRequest,
    AuthSetupRequest,
    BotState,
    CandidateProfile,
    ChatMessage,
    ChatRequest,
    ChatResponse,
    CreateUserRequest,
    SearchConfig,
    UserAccount,
    UserRole,
)
from app.orchestrator import BotOrchestrator
from app.resume_parser import extract_resume_text

STATIC_DIR = Path(__file__).resolve().parent / "static"


class ApiKeyRequest(BaseModel):
    api_key: str


def _extract_token(request: Request) -> str | None:
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return None


def create_app(
    settings: Settings | None = None,
    base_url: str = "https://www.linkedin.com",
) -> FastAPI:
    cfg = settings or get_settings()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.browser_profile_dir.mkdir(parents=True, exist_ok=True)
    cfg.resumes_dir.mkdir(parents=True, exist_ok=True)

    db = Database(cfg.db_path)
    auth = AuthService(
        db=db,
        super_admin_email=cfg.super_admin_email,
        super_admin_password=cfg.super_admin_password,
        session_ttl_hours=cfg.session_ttl_hours,
    )
    ai = AIService(api_key=cfg.gemini_api_key, model=cfg.gemini_model)
    bot = LinkedInEasyApplyBot(
        profile_dir=cfg.browser_profile_dir,
        db=db,
        ai=ai,
        headless=cfg.headless,
        base_url=base_url,
    )
    orchestrator = BotOrchestrator(db=db, ai=ai, bot=bot)

    def get_current_user(request: Request) -> UserAccount:
        user = auth.get_user_for_token(_extract_token(request))
        if not user:
            raise HTTPException(status_code=401, detail="Authentication required.")
        return user

    def require_super_admin(
        user: UserAccount = Depends(get_current_user),
    ) -> UserAccount:
        if user.role != UserRole.SUPER_ADMIN:
            raise HTTPException(
                status_code=403,
                detail="Super Admin access required.",
            )
        return user

    def _update_search_config(patch: dict[str, Any]) -> SearchConfig:
        current = db.get_search_config().model_dump()
        for k, v in patch.items():
            if k in current and v is not None:
                current[k] = v
        updated = SearchConfig.model_validate(current)
        return db.save_search_config(updated)

    def _update_profile(patch: dict[str, Any]) -> CandidateProfile:
        current = db.get_profile().model_dump()
        for k, v in patch.items():
            if k in current and v is not None:
                current[k] = v
        updated = CandidateProfile.model_validate(current)
        return db.save_profile(updated)

    callbacks = BotToolCallbacks(
        get_status=orchestrator.get_status,
        update_search_config=_update_search_config,
        update_profile=_update_profile,
        start_bot=orchestrator.start,
        pause_bot=orchestrator.pause,
        resume_bot=orchestrator.resume,
        stop_bot=orchestrator.stop,
        open_browser=orchestrator.open_browser,
        sync_linkedin_profile=orchestrator.sync_linkedin_profile,
        list_recent_jobs=lambda limit: [j.model_dump() for j in db.list_jobs(limit)],
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if (
            cfg.auto_resume_on_boot
            and db.get_meta("bot_should_run", False) is True
            and db.get_search_config().continuous_24_7
        ):
            await orchestrator.start()
        yield
        await orchestrator.stop(preserve_auto_resume=True)
        await bot.close()

    app = FastAPI(title="ApplyPilot — LinkedIn Auto-Apply Chatbot", lifespan=lifespan)
    app.state.db = db
    app.state.auth = auth
    app.state.ai = ai
    app.state.bot = bot
    app.state.orchestrator = orchestrator

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "auth_required": True,
            "needs_setup": auth.needs_setup(),
            "super_admin_email": auth.super_admin_email,
        }

    @app.get("/api/auth/me")
    async def auth_me(request: Request) -> dict[str, Any]:
        user = auth.get_user_for_token(_extract_token(request))
        return {
            "authenticated": user is not None,
            "needs_setup": auth.needs_setup(),
            "super_admin_email": auth.super_admin_email,
            "user": user.model_dump() if user else None,
        }

    @app.post("/api/auth/setup")
    async def auth_setup(body: AuthSetupRequest, response: Response) -> dict[str, Any]:
        try:
            user = auth.setup_super_admin(body.email, body.password)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        token = auth.create_session(user.email)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            httponly=True,
            samesite="lax",
            max_age=cfg.session_ttl_hours * 3600,
        )
        return {"ok": True, "user": user.model_dump()}

    @app.post("/api/auth/login")
    async def auth_login(body: AuthLoginRequest, response: Response) -> dict[str, Any]:
        if auth.needs_setup():
            raise HTTPException(
                status_code=409,
                detail=f"Initial setup required for Super Admin ({auth.super_admin_email}).",
            )
        user = auth.authenticate(body.email, body.password)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid email or password.")

        token = auth.create_session(user.email)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            httponly=True,
            samesite="lax",
            max_age=cfg.session_ttl_hours * 3600,
        )
        return {"ok": True, "user": user.model_dump()}

    @app.post("/api/auth/logout")
    async def auth_logout(request: Request, response: Response) -> dict[str, bool]:
        auth.revoke_token(_extract_token(request))
        response.delete_cookie(SESSION_COOKIE_NAME)
        return {"ok": True}

    @app.get("/api/auth/users")
    async def list_users(
        _admin: UserAccount = Depends(require_super_admin),
    ) -> list[dict[str, Any]]:
        return [u.model_dump() for u in db.list_users()]

    @app.post("/api/auth/users")
    async def upsert_user(
        body: CreateUserRequest,
        _admin: UserAccount = Depends(require_super_admin),
    ) -> dict[str, Any]:
        user = auth.create_or_update_user(body.email, body.password, body.role)
        return {"ok": True, "user": user.model_dump()}

    @app.delete("/api/auth/users/{email}")
    async def remove_user(
        email: str,
        _admin: UserAccount = Depends(require_super_admin),
    ) -> dict[str, bool]:
        try:
            removed = auth.delete_user(email)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if not removed:
            raise HTTPException(status_code=404, detail="User not found.")
        return {"ok": True}

    @app.get("/api/status")
    async def get_status(
        user: UserAccount = Depends(get_current_user),
    ) -> dict[str, Any]:
        return {"status": "ok", "current_user": user.model_dump(), **orchestrator.get_status()}

    @app.post("/api/settings/api-key")
    async def set_api_key(
        body: ApiKeyRequest,
        _admin: UserAccount = Depends(require_super_admin),
    ) -> dict[str, Any]:
        ai.set_api_key(body.api_key)
        await orchestrator.broadcast("state", orchestrator.get_status())
        return {"ok": True, "ai_configured": ai.is_configured, "model": ai.model}

    @app.get("/api/profile")
    async def get_profile(
        _user: UserAccount = Depends(get_current_user),
    ) -> CandidateProfile:
        return db.get_profile()

    @app.put("/api/profile")
    async def save_profile(
        profile: CandidateProfile,
        _admin: UserAccount = Depends(require_super_admin),
    ) -> CandidateProfile:
        saved = db.save_profile(profile)
        await orchestrator.broadcast("state", orchestrator.get_status())
        return saved

    @app.post("/api/profile/sync-linkedin")
    async def sync_linkedin_profile(
        _admin: UserAccount = Depends(require_super_admin),
    ) -> CandidateProfile:
        try:
            return await orchestrator.sync_linkedin_profile()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/resume")
    async def upload_resume(
        file: UploadFile = File(...),
        _admin: UserAccount = Depends(require_super_admin),
    ) -> CandidateProfile:
        filename = Path(file.filename or "resume.txt").name
        suffix = Path(filename).suffix.lower()
        if suffix not in {".pdf", ".txt", ".md"}:
            raise HTTPException(
                status_code=400,
                detail="Unsupported file type. Upload a .pdf, .txt, or .md resume.",
            )
        dest = cfg.resumes_dir / filename
        content = await file.read()
        dest.write_bytes(content)

        try:
            text = extract_resume_text(dest)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not read resume: {exc}") from exc

        if len(text.strip()) < 80 and suffix == ".pdf" and ai.is_configured:
            ocr_text = ai.extract_pdf_text_with_gemini(dest)
            if ocr_text:
                text = ocr_text

        existing = db.get_profile()
        existing.resume_path = str(dest)
        parsed = ai.parse_resume_to_profile(text, existing)
        saved = db.save_profile(parsed)
        await orchestrator.broadcast("state", orchestrator.get_status())
        if not text.strip():
            await orchestrator.broadcast(
                "log",
                {
                    "level": "warning",
                    "message": (
                        f"'{filename}' appears to be an image/scanned PDF with no selectable text. "
                        "Set GEMINI_API_KEY first so Gemini can OCR it, or upload a text-based PDF/TXT."
                    ),
                },
            )
        else:
            await orchestrator.broadcast(
                "log",
                {"level": "success", "message": f"Parsed resume '{filename}' ({len(text)} chars)."},
            )
        return saved

    @app.get("/api/config")
    async def get_config(
        _user: UserAccount = Depends(get_current_user),
    ) -> SearchConfig:
        return db.get_search_config()

    @app.put("/api/config")
    async def save_config(
        config: SearchConfig,
        _admin: UserAccount = Depends(require_super_admin),
    ) -> SearchConfig:
        saved = db.save_search_config(config)
        await orchestrator.broadcast("state", orchestrator.get_status())
        return saved

    @app.get("/api/jobs")
    async def list_jobs(
        limit: int = 100,
        _user: UserAccount = Depends(get_current_user),
    ) -> dict[str, Any]:
        return {
            "stats": db.get_job_stats(),
            "jobs": [j.model_dump() for j in db.list_jobs(limit)],
        }

    @app.delete("/api/jobs/dry-run")
    async def clear_dry_run_jobs(
        _admin: UserAccount = Depends(require_super_admin),
    ) -> dict[str, Any]:
        removed = db.clear_dry_run_jobs()
        await orchestrator.broadcast("state", orchestrator.get_status())
        return {"removed": removed, "stats": db.get_job_stats()}

    @app.get("/api/chat")
    async def get_chat(
        _user: UserAccount = Depends(get_current_user),
    ) -> list[ChatMessage]:
        return db.list_chat_messages(limit=200)

    @app.delete("/api/chat")
    async def clear_chat(
        _admin: UserAccount = Depends(require_super_admin),
    ) -> dict[str, bool]:
        db.clear_chat_messages()
        return {"ok": True}

    @app.post("/api/chat")
    async def post_chat(
        req: ChatRequest,
        _admin: UserAccount = Depends(require_super_admin),
    ) -> ChatResponse:
        text = req.message.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Message cannot be empty.")

        history = db.list_chat_messages(limit=50)
        db.add_chat_message(ChatMessage(role="user", content=text))

        reply, tool_events = await ai.chat(text, history, callbacks)
        db.add_chat_message(
            ChatMessage(role="assistant", content=reply, tool_events=tool_events)
        )
        await orchestrator.broadcast("state", orchestrator.get_status())
        return ChatResponse(
            reply=reply,
            tool_events=tool_events,
            bot_state=BotState(orchestrator.state.value),
            profile=db.get_profile(),
            config=db.get_search_config(),
        )

    @app.post("/api/browser/open")
    async def open_browser(
        _admin: UserAccount = Depends(require_super_admin),
    ) -> dict[str, Any]:
        return await orchestrator.open_browser()

    @app.post("/api/bot/start")
    async def start_bot(
        _admin: UserAccount = Depends(require_super_admin),
    ) -> dict[str, Any]:
        return await orchestrator.start()

    @app.post("/api/bot/pause")
    async def pause_bot(
        _admin: UserAccount = Depends(require_super_admin),
    ) -> dict[str, Any]:
        return await orchestrator.pause()

    @app.post("/api/bot/resume")
    async def resume_bot(
        _admin: UserAccount = Depends(require_super_admin),
    ) -> dict[str, Any]:
        return await orchestrator.resume()

    @app.post("/api/bot/stop")
    async def stop_bot(
        _admin: UserAccount = Depends(require_super_admin),
    ) -> dict[str, Any]:
        return await orchestrator.stop()

    @app.websocket("/ws/events")
    async def ws_events(websocket: WebSocket) -> None:
        token = websocket.cookies.get(SESSION_COOKIE_NAME)
        if not auth.get_user_for_token(token):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        orchestrator.register_ws(websocket)
        try:
            await websocket.send_json(
                {"type": "state", "payload": orchestrator.get_status()}
            )
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            orchestrator.unregister_ws(websocket)
        except Exception:
            orchestrator.unregister_ws(websocket)

    return app


app = create_app()
