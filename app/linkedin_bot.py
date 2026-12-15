from __future__ import annotations

import asyncio
import json
import random
import re
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlencode

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from app.ai_service import (
    AIService,
    WORKPLACE_PRIORITY_RANK,
    classify_workplace_type,
)
from app.database import Database
from app.models import (
    CandidateProfile,
    JobApplicationRecord,
    JobStatus,
    ScreeningAnswer,
    ScreeningQuestion,
    SearchConfig,
)


class SecurityChallengeDetected(Exception):
    """Raised when LinkedIn presents a CAPTCHA, 2FA, or login wall."""


class BotPausedOrStopped(Exception):
    """Raised when the user pauses or stops the run."""


REMOTE_MAP = {"onsite": "1", "remote": "2", "hybrid": "3"}
EXP_MAP = {
    "internship": "1",
    "entry": "2",
    "associate": "3",
    "mid_senior": "4",
    "director": "5",
    "executive": "6",
}
DATE_MAP = {
    "any": "",
    "past_24h": "r86400",
    "past_week": "r604800",
    "past_month": "r2592000",
}


def build_search_url(
    config: SearchConfig, base_url: str = "https://www.linkedin.com", start: int = 0
) -> str:
    params: dict[str, str] = {
        "keywords": config.keywords,
        "location": config.location,
        "f_AL": "true",  # Easy Apply only
        "start": str(start),
    }
    wt = [REMOTE_MAP[r] for r in config.remote_types if r in REMOTE_MAP]
    if wt:
        params["f_WT"] = ",".join(wt)
    exp = [EXP_MAP[e] for e in config.experience_levels if e in EXP_MAP]
    if exp:
        params["f_E"] = ",".join(exp)
    tpr = DATE_MAP.get(config.date_posted, "")
    if tpr:
        params["f_TPR"] = tpr
    return f"{base_url.rstrip('/')}/jobs/search/?{urlencode(params)}"


class LinkedInEasyApplyBot:
    """Playwright-backed browser session and Easy Apply automation engine."""

    def __init__(
        self,
        profile_dir: Path,
        db: Database,
        ai: AIService,
        headless: bool = False,
        base_url: str = "https://www.linkedin.com",
    ) -> None:
        self.profile_dir = profile_dir
        self.db = db
        self.ai = ai
        self.headless = headless
        self.base_url = base_url.rstrip("/")

        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._lock = asyncio.Lock()

    @property
    def is_browser_open(self) -> bool:
        return self._context is not None and self._page is not None and not self._page.is_closed()

    async def ensure_browser(self) -> Page:
        async with self._lock:
            if self.is_browser_open and self._page is not None:
                return self._page

            self.profile_dir.mkdir(parents=True, exist_ok=True)
            self._playwright = await async_playwright().start()
            self._context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=self.headless,
                viewport={"width": 1366, "height": 900},
                args=["--disable-blink-features=AutomationControlled"],
            )
            self._page = (
                self._context.pages[0]
                if self._context.pages
                else await self._context.new_page()
            )
            return self._page

    async def open_for_login(self) -> str:
        page = await self.ensure_browser()
        await self._safe_goto(page, f"{self.base_url}/login")
        return page.url

    async def sync_profile_from_linkedin(
        self, existing: CandidateProfile
    ) -> CandidateProfile:
        """Read the signed-in user's LinkedIn profile (/in/me/) into CandidateProfile."""
        page = await self.ensure_browser()
        await self._safe_goto(page, f"{self.base_url}/in/me/")
        await page.wait_for_timeout(2000)

        challenge = await self.detect_security_challenge(page)
        if challenge:
            raise SecurityChallengeDetected(challenge)

        # Wait briefly for profile main heading and scroll down so lazy LinkedIn sections load
        try:
            await page.wait_for_selector("main h1, h1", timeout=8000)
        except Exception:
            pass
        for scroll_y in (600, 1400, 2200, 3200, 4200):
            try:
                await page.evaluate(f"window.scrollTo(0, {scroll_y})")
                await page.wait_for_timeout(350)
            except Exception:
                break

        profile_url = page.url.split("?")[0].rstrip("/") + "/"
        name = await self._first_text(page, ["main h1", "h1.text-heading-xlarge", "h1"], default="")
        headline = await self._first_text(
            page,
            [
                "div.text-body-medium.break-words",
                "[data-testid='profile-headline']",
                "main .text-body-medium",
            ],
            default="",
        )
        location_txt = await self._first_text(
            page,
            [
                "span.text-body-small.inline.t-black--light.break-words",
                "[data-testid='profile-location']",
            ],
            default="",
        )

        about_text = await self._extract_section_text(page, "about")
        exp_text = await self._extract_section_text(page, "experience")
        edu_text = await self._extract_section_text(page, "education")
        skills_text = await self._extract_section_text(page, "skills")

        if not exp_text and "/in/" in profile_url:
            try:
                await self._safe_goto(page, f"{profile_url}details/experience/")
                await page.wait_for_selector("main li", timeout=5000)
                exp_text = await self._first_text(page, ["main section ul", "main"], default="")
            except Exception:
                pass

        # Try detailed skills page on LinkedIn for full skill list
        skill_items: list[str] = []
        if "/in/" in profile_url:
            try:
                await self._safe_goto(page, f"{profile_url}details/skills/")
                try:
                    await page.wait_for_selector("main li", timeout=5000)
                except Exception:
                    await page.wait_for_timeout(1200)
                if not await self.detect_security_challenge(page):
                    raw_skills = await page.locator(
                        "main li span[aria-hidden='true'], [data-testid='skill-item']"
                    ).all_inner_texts()
                    cleaned = []
                    seen_sk: set[str] = set()
                    for s in raw_skills:
                        val = re.sub(r"\s+", " ", s).strip()
                        if (
                            val
                            and len(val) <= 60
                            and "endorsement" not in val.lower()
                            and "skill" != val.lower()
                            and val.lower() not in seen_sk
                        ):
                            seen_sk.add(val.lower())
                            cleaned.append(val)
                    skill_items = cleaned[:35]
            except Exception:
                pass

        sections = [
            name or existing.full_name,
            f"LinkedIn: {profile_url}",
            f"Headline: {headline}" if headline else "",
            f"Location: {location_txt}" if location_txt else "",
            f"\nSUMMARY / ABOUT\n{about_text}" if about_text else "",
            f"\nEXPERIENCE\n{exp_text}" if exp_text else "",
            f"\nEDUCATION\n{edu_text}" if edu_text else "",
            (
                f"\nSKILLS\n{', '.join(skill_items)}"
                if skill_items
                else (f"\nSKILLS\n{skills_text}" if skills_text else "")
            ),
        ]
        compiled_resume = "\n".join(s for s in sections if s).strip()
        if not compiled_resume:
            raise RuntimeError(
                "Could not extract LinkedIn profile sections. Make sure you are signed in to LinkedIn in Chromium."
            )

        updated = existing.model_copy(deep=True)
        if name:
            updated.full_name = name
        if "/in/" in profile_url:
            updated.linkedin_url = profile_url
        if location_txt and not updated.location:
            updated.location = location_txt
        if headline and not updated.summary:
            updated.summary = headline
        if skill_items:
            updated.skills = skill_items

        parsed = self.ai.parse_resume_to_profile(compiled_resume, updated)
        # Preserve explicit user-entered fields if AI overwritten or emptied them
        if existing.email:
            parsed.email = existing.email
        if existing.phone:
            parsed.phone = existing.phone
        if existing.location:
            parsed.location = existing.location
        if existing.portfolio_url and not parsed.portfolio_url:
            parsed.portfolio_url = existing.portfolio_url
        if not (about_text or exp_text or skill_items) and len(existing.resume_text) > len(compiled_resume):
            parsed.resume_text = existing.resume_text
        if skill_items:
            merged = list(dict.fromkeys([*skill_items, *parsed.skills, *existing.skills]))
            parsed.skills = merged[:40]
        elif existing.skills and not parsed.skills:
            parsed.skills = existing.skills
        return parsed

    @staticmethod
    async def _extract_section_text(page: Page, anchor_id: str) -> str:
        selectors = [
            f"section:has(#{anchor_id})",
            f"[data-testid='profile-section-{anchor_id}']",
            f"#{anchor_id}",
        ]
        for sel in selectors:
            loc = page.locator(sel).first
            if await loc.count() > 0:
                try:
                    txt = (await loc.inner_text(timeout=1500)).strip()
                    if txt:
                        return txt
                except Exception:
                    continue
        return ""

    async def _safe_goto(self, page: Page, url: str) -> None:
        """Navigate cleanly even when LinkedIn triggers an immediate client-side redirect."""
        for attempt in range(2):
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                return
            except Exception as exc:
                msg = str(exc)
                if "ERR_ABORTED" in msg and attempt == 0:
                    await page.wait_for_timeout(1500)
                    try:
                        await page.wait_for_load_state("domcontentloaded", timeout=10000)
                    except Exception:
                        pass
                    return
                if attempt == 1:
                    raise
                await page.wait_for_timeout(1000)

    async def _wait_for_search_results(self, page: Page) -> None:
        """Wait for LinkedIn SPA job cards or an empty-results / challenge state."""
        card_selector = (
            "li.jobs-search-results__list-item, "
            "li.scaffold-layout__list-item, "
            "li[data-occludable-job-id], "
            "[data-job-id], "
            "a[href*='/jobs/view/']"
        )
        for _ in range(24):
            if await self.detect_security_challenge(page):
                return
            if await page.locator(card_selector).count() > 0:
                # Scroll the job list container briefly to trigger lazy rendering
                for list_sel in (
                    ".jobs-search-results-list",
                    ".scaffold-layout__list",
                    "ul.scaffold-layout__list-container",
                ):
                    loc = page.locator(list_sel).first
                    if await loc.count() > 0:
                        try:
                            await loc.evaluate("el => { el.scrollTop = 600; }")
                            await page.wait_for_timeout(400)
                            await loc.evaluate("el => { el.scrollTop = 0; }")
                        except Exception:
                            pass
                        break
                return
            if await page.locator(".jobs-search-no-results-banner").count() > 0:
                return
            await page.wait_for_timeout(500)

    async def close(self) -> None:
        async with self._lock:
            if self._context is not None:
                await self._context.close()
                self._context = None
                self._page = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None

    async def detect_security_challenge(self, page: Page) -> str | None:
        url = page.url.lower()
        if any(
            token in url
            for token in ("/checkpoint", "/challenge", "/uas/login", "authwall")
        ):
            return f"LinkedIn sign-in or security verification required ({page.url})."

        challenge_selectors = [
            "iframe[src*='captcha']",
            "iframe[src*='recaptcha']",
            "iframe[src*='arkose']",
            "iframe[src*='turnstile']",
            "#captcha-internal",
            "input[name='pin']",
        ]
        for selector in challenge_selectors:
            if await page.locator(selector).count() > 0:
                return "CAPTCHA or two-factor verification prompt detected on LinkedIn."

        body_text = ""
        try:
            body_text = (await page.locator("body").inner_text(timeout=1500)).lower()
        except Exception:
            pass

        challenge_phrases = (
            "let's do a quick security check",
            "verify you are human",
            "enter the code we sent",
            "two-step verification",
            "unusual activity",
        )
        for phrase in challenge_phrases:
            if phrase in body_text:
                return f"Security verification detected ('{phrase}')."
        return None

    async def run_auto_apply(
        self,
        profile: CandidateProfile,
        config: SearchConfig,
        emit: Callable[[str, dict[str, Any]], Awaitable[None]],
        wait_if_paused: Callable[[], Awaitable[bool]],
    ) -> dict[str, int]:
        """Run the automated search -> score -> Easy Apply loop."""
        page = await self.ensure_browser()
        summary = {"applied": 0, "dry_run": 0, "skipped": 0, "failed": 0}
        processed_count = 0

        queries = [q.strip() for q in config.keywords.split(",") if q.strip()] or [config.keywords]

        for query in queries:
            if processed_count >= config.max_applications:
                break
            query_cfg = config.model_copy(update={"keywords": query})
            page_offset = 0

            while processed_count < config.max_applications:
                if not await wait_if_paused():
                    raise BotPausedOrStopped()

                search_url = build_search_url(query_cfg, self.base_url, start=page_offset)
                await emit("log", {"level": "info", "message": f"Searching '{query}' (offset {page_offset})"})
                await self._safe_goto(page, search_url)
                await self._wait_for_search_results(page)

                challenge = await self.detect_security_challenge(page)
                if challenge:
                    raise SecurityChallengeDetected(challenge)

                cards = await self._collect_job_cards(page)
                if not cards:
                    await emit(
                        "log",
                        {
                            "level": "warning",
                            "message": f"No Easy Apply job cards found for '{query}' at offset {page_offset}.",
                        },
                    )
                    break

                if config.prioritize_remote:
                    cards.sort(
                        key=lambda c: WORKPLACE_PRIORITY_RANK.get(c.get("workplace_type", ""), 2)
                    )

                for card in cards:
                    if processed_count >= config.max_applications:
                        break
                    if not await wait_if_paused():
                        raise BotPausedOrStopped()

                    job_id = card["job_id"]
                    if self.db.has_processed_job(job_id):
                        continue

                    await emit(
                        "log",
                        {
                            "level": "info",
                            "message": f"Inspecting: {card['title']} at {card['company']}",
                        },
                    )

                    try:
                        record = await self._process_single_job(
                            page, card, profile, query_cfg, emit, wait_if_paused
                        )
                        self.db.record_job(record)
                        await emit("job_update", record.model_dump())

                        if record.status == JobStatus.APPLIED:
                            summary["applied"] += 1
                            processed_count += 1
                        elif record.status == JobStatus.DRY_RUN:
                            summary["dry_run"] += 1
                            processed_count += 1
                        elif record.status == JobStatus.SKIPPED:
                            summary["skipped"] += 1
                        else:
                            summary["failed"] += 1
                    except (SecurityChallengeDetected, BotPausedOrStopped):
                        raise
                    except Exception as exc:
                        failed = JobApplicationRecord(
                            linkedin_job_id=job_id,
                            title=card["title"],
                            company=card["company"],
                            location=card["location"],
                            job_url=card["job_url"],
                            status=JobStatus.FAILED,
                            error_message=str(exc),
                        )
                        self.db.record_job(failed)
                        await emit("job_update", failed.model_dump())
                        summary["failed"] += 1

                    delay = random.uniform(
                        max(0.5, config.min_delay_seconds),
                        max(config.min_delay_seconds, config.max_delay_seconds),
                    )
                    await emit(
                        "log",
                        {"level": "info", "message": f"Waiting {delay:.1f}s before next job..."},
                    )
                    await asyncio.sleep(delay)

                page_offset += 25
                if len(cards) < 25 and self.base_url != "https://www.linkedin.com":
                    # Mock server single-page fixture
                    break

        return summary

    async def _collect_job_cards(self, page: Page) -> list[dict[str, str]]:
        selectors = [
            "li.jobs-search-results__list-item",
            "li[data-occludable-job-id]",
            "li.scaffold-layout__list-item",
            "div.job-card-container[data-job-id]",
            "[data-job-id]",
            "a[href*='/jobs/view/']",
        ]
        locator = None
        for sel in selectors:
            if await page.locator(sel).count() > 0:
                locator = page.locator(sel)
                break
        if locator is None:
            return []

        count = await locator.count()
        cards: list[dict[str, str]] = []
        seen: set[str] = set()
        for idx in range(count):
            el = locator.nth(idx)
            href = ""
            tag_name = ""
            try:
                tag_name = await el.evaluate("e => e.tagName.toLowerCase()")
            except Exception:
                pass
            if tag_name == "a":
                href = await el.get_attribute("href") or ""
                card_root = el.locator(
                    "xpath=ancestor::*[self::li or contains(@class,'job-card')][1]"
                ).first
                root_el = card_root if await card_root.count() > 0 else el
            else:
                root_el = el
                link = el.locator("a[href*='/jobs/view/'], a").first
                if await link.count() > 0:
                    href = await link.get_attribute("href") or ""

            href_match = re.search(r"/jobs/view/(\d+)", href)
            job_id = (
                await el.get_attribute("data-occludable-job-id")
                or await el.get_attribute("data-job-id")
                or (href_match.group(1) if href_match else "")
                or f"job-{idx}"
            )
            if job_id in seen:
                continue
            seen.add(job_id)

            title = await self._first_text(
                root_el,
                [
                    "a.job-card-list__title--link",
                    ".job-card-list__title",
                    "a.job-card-container__link",
                    "[data-testid='job-title']",
                    "strong",
                    "a",
                ],
                default=(await el.inner_text(timeout=500)).strip() if tag_name == "a" else "Unknown Role",
            )
            company = await self._first_text(
                root_el,
                [
                    ".artdeco-entity-lockup__subtitle",
                    ".job-card-container__primary-description",
                    "[data-testid='company-name']",
                ],
                default="Unknown Company",
            )
            location = await self._first_text(
                root_el,
                [
                    ".artdeco-entity-lockup__caption",
                    ".job-card-container__metadata-wrapper",
                    ".job-card-container__metadata-item",
                    "[data-testid='job-location']",
                ],
                default="",
            )
            if href and href.startswith("/"):
                href = f"{self.base_url}{href}"

            cards.append(
                {
                    "job_id": job_id,
                    "title": title.strip(),
                    "company": company.strip(),
                    "location": location.strip(),
                    "workplace_type": classify_workplace_type(location, title),
                    "job_url": href or f"{self.base_url}/jobs/view/{job_id}/",
                    "selector_index": str(idx),
                }
            )
        return cards

    async def _process_single_job(
        self,
        page: Page,
        card: dict[str, str],
        profile: CandidateProfile,
        config: SearchConfig,
        emit: Callable[[str, dict[str, Any]], Awaitable[None]],
        wait_if_paused: Callable[[], Awaitable[bool]],
    ) -> JobApplicationRecord:
        # Click the card in the left pane (or navigate to job_url if needed)
        card_locator = page.locator(
            f"[data-occludable-job-id='{card['job_id']}'], [data-job-id='{card['job_id']}']"
        ).first
        if await card_locator.count() > 0:
            await card_locator.scroll_into_view_if_needed()
            await card_locator.click()
            try:
                await page.wait_for_selector(
                    ".jobs-details__main-content, .jobs-description__content, #job-details, button.jobs-apply-button",
                    timeout=5000,
                )
            except Exception:
                pass
            await page.wait_for_timeout(1200)
        elif card["job_url"]:
            await self._safe_goto(page, card["job_url"])
            await page.wait_for_timeout(1200)

        challenge = await self.detect_security_challenge(page)
        if challenge:
            raise SecurityChallengeDetected(challenge)

        description = await self._first_text(
            page,
            [
                ".jobs-description__content",
                ".jobs-box__html-content",
                "#job-details",
                "[data-testid='job-description']",
                "[data-testid='expandable-text-box']",
                ".job-details-about-the-job-module__description",
                "section:has(h2:has-text('About the job'))",
                "main",
            ],
            default="",
        )

        assessment = self.ai.evaluate_job_match(
            job_title=card["title"],
            company=card["company"],
            location=card["location"],
            description=description,
            profile=profile,
            config=config,
        )

        if not assessment.should_apply:
            await emit(
                "log",
                {
                    "level": "info",
                    "message": f"Skipped {card['title']} ({assessment.score}/100): {assessment.reason}",
                },
            )
            return JobApplicationRecord(
                linkedin_job_id=card["job_id"],
                title=card["title"],
                company=card["company"],
                location=card["location"],
                workplace_type=assessment.workplace_type or card.get("workplace_type", ""),
                job_url=card["job_url"],
                match_score=assessment.score,
                match_reason=assessment.reason,
                status=JobStatus.SKIPPED,
            )

        easy_apply_selectors = [
            ".jobs-apply-button--top-card button.jobs-apply-button:has-text('Easy Apply')",
            ".jobs-s-apply button:has-text('Easy Apply')",
            ".jobs-details__main-content button:has-text('Easy Apply')",
            ".jobs-search__job-details--wrapper button:has-text('Easy Apply')",
            "button.jobs-apply-button:has-text('Easy Apply')",
            "a.jobs-apply-button:has-text('Easy Apply')",
            "button[id^='jobs-apply-button']:has-text('Easy Apply')",
            "button[aria-label^='Easy Apply to']",
            "a[aria-label^='Easy Apply to']",
            "button[aria-label*='Easy Apply']:not([aria-label*='filter'])",
            "button:has-text('Easy Apply'):not([aria-label*='filter'])",
        ]
        easy_apply_btn = await self._find_first_visible(page, easy_apply_selectors)
        if easy_apply_btn is None and card["job_url"] and "/jobs/view/" not in page.url:
            await self._safe_goto(page, card["job_url"])
            await page.wait_for_timeout(1800)
            easy_apply_btn = await self._find_first_visible(page, easy_apply_selectors)

        if easy_apply_btn is None:
            return JobApplicationRecord(
                linkedin_job_id=card["job_id"],
                title=card["title"],
                company=card["company"],
                location=card["location"],
                workplace_type=assessment.workplace_type or card.get("workplace_type", ""),
                job_url=card["job_url"],
                match_score=assessment.score,
                match_reason=assessment.reason,
                status=JobStatus.SKIPPED,
                error_message="Easy Apply button not available (external apply or already applied).",
            )

        await easy_apply_btn.scroll_into_view_if_needed()
        try:
            await easy_apply_btn.click(timeout=5000)
        except Exception:
            await easy_apply_btn.click(force=True)

        modal_selectors = (
            ".jobs-easy-apply-modal, [data-test-modal-id='easy-apply-modal'], "
            "div.artdeco-modal[role='dialog'], [role='dialog'], "
            "div[data-testid='easy-apply-modal']"
        )
        modal_opened = False
        for _ in range(10):
            if await self._find_modal_root(page) is not None:
                modal_opened = True
                break
            await page.wait_for_timeout(450)

        if not modal_opened and card["job_url"] and "/jobs/view/" not in page.url:
            await self._safe_goto(page, card["job_url"])
            await page.wait_for_timeout(1800)
            direct_btn = await self._find_first_visible(page, easy_apply_selectors)
            if direct_btn is not None:
                await direct_btn.scroll_into_view_if_needed()
                await direct_btn.click(force=True)
                for _ in range(10):
                    if await self._find_modal_root(page) is not None:
                        break
                    await page.wait_for_timeout(450)

        status, captured_answers, error_msg = await self._walk_easy_apply_modal(
            page=page,
            job_title=card["title"],
            company=card["company"],
            description=description,
            profile=profile,
            config=config,
            emit=emit,
            wait_if_paused=wait_if_paused,
        )

        return JobApplicationRecord(
            linkedin_job_id=card["job_id"],
            title=card["title"],
            company=card["company"],
            location=card["location"],
            workplace_type=assessment.workplace_type or card.get("workplace_type", ""),
            job_url=card["job_url"],
            match_score=assessment.score,
            match_reason=assessment.reason,
            status=status,
            answers_json=captured_answers,
            error_message=error_msg,
        )

    async def _find_modal_root(self, page: Page) -> Any | None:
        modal_list = [
            ".jobs-easy-apply-modal",
            "[data-test-modal-id='easy-apply-modal']",
            "div.artdeco-modal[role='dialog']",
            "[role='dialog']",
            "div[data-testid='easy-apply-modal']",
        ]
        modal = await self._find_first_visible(page, modal_list)
        if modal is not None:
            return modal
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            modal = await self._find_first_visible(
                frame, [*modal_list, "form:has(button:has-text('Next'), button:has-text('Submit application'))"]
            )
            if modal is not None:
                return modal
        return None

    async def _dump_modal_diag(self, page: Page, job_id: str) -> None:
        try:
            diag_path = self.profile_dir.parent / "last_dom_diag.json"
            btns = await page.locator("button, a.jobs-apply-button").all_inner_texts()
            diag = {
                "job_id": job_id,
                "url": page.url,
                "frames": [f.url for f in page.frames],
                "dialogs_count": await page.locator("[role='dialog'], .artdeco-modal").count(),
                "apply_buttons_text": [re.sub(r"\s+", " ", b).strip() for b in btns if "apply" in b.lower()][:15],
            }
            diag_path.write_text(json.dumps(diag, indent=2), encoding="utf-8")
        except Exception:
            pass

    async def _walk_easy_apply_modal(
        self,
        page: Page,
        job_title: str,
        company: str,
        description: str,
        profile: CandidateProfile,
        config: SearchConfig,
        emit: Callable[[str, dict[str, Any]], Awaitable[None]],
        wait_if_paused: Callable[[], Awaitable[bool]],
    ) -> tuple[JobStatus, list[dict[str, Any]], str]:
        modal = await self._find_modal_root(page)
        if modal is None:
            await self._dump_modal_diag(page, job_title)
            return JobStatus.FAILED, [], "Easy Apply modal did not open."

        all_answers: list[dict[str, Any]] = []

        for step_idx in range(12):
            if not await wait_if_paused():
                raise BotPausedOrStopped()

            challenge = await self.detect_security_challenge(page)
            if challenge:
                raise SecurityChallengeDetected(challenge)

            await self._ensure_modal_resume(page, modal, profile)

            questions = await self._extract_modal_questions(modal)
            if questions:
                answers = self.ai.answer_screening_questions(
                    questions=questions,
                    job_title=job_title,
                    company=company,
                    job_description=description,
                    profile=profile,
                )
                await self._fill_modal_answers(modal, questions, answers)
                for q, a in zip(questions, answers):
                    all_answers.append(
                        {"question": q.label, "answer": a.answer, "reasoning": a.reasoning}
                    )

            submit_btn = await self._find_first_visible(
                modal,
                [
                    "button[aria-label*='Submit application']",
                    "button:has-text('Submit application')",
                ],
            )
            if submit_btn is not None:
                if config.dry_run:
                    await self._dismiss_modal(page, modal)
                    await emit(
                        "log",
                        {
                            "level": "success",
                            "message": f"[Dry Run] Completed Easy Apply form for {job_title} at {company} (stopped before submit).",
                        },
                    )
                    return JobStatus.DRY_RUN, all_answers, ""

                await submit_btn.click()
                await page.wait_for_timeout(1200)
                await self._dismiss_post_submit_dialog(page)
                await emit(
                    "log",
                    {
                        "level": "success",
                        "message": f"Applied to {job_title} at {company}!",
                    },
                )
                return JobStatus.APPLIED, all_answers, ""

            next_selectors = [
                "button[aria-label*='Review your application']",
                "button:has-text('Review')",
                "button[aria-label*='Continue to next step']",
                "button:has-text('Next')",
            ]
            next_btn = await self._find_first_visible(modal, next_selectors)
            if next_btn is None:
                await self._dismiss_modal(page, modal)
                return JobStatus.FAILED, all_answers, f"No Next/Review/Submit button found at step {step_idx + 1}."

            await next_btn.click()
            await page.wait_for_timeout(700)

            err_selectors = [".artdeco-inline-feedback--error", "[data-test-form-element-error]"]
            err_text = await self._first_text(modal, err_selectors, default="", visible_only=True)
            for _retry in range(2):
                if not err_text:
                    break
                await emit(
                    "log",
                    {
                        "level": "warning",
                        "message": f"Auto-correcting validation hurdle on {job_title}: {err_text}",
                    },
                )
                retry_questions = await self._extract_modal_questions(modal)
                if retry_questions:
                    fixed = self.ai.answer_screening_questions(
                        questions=retry_questions,
                        job_title=job_title,
                        company=company,
                        job_description=description,
                        profile=profile,
                        error_hint=err_text,
                    )
                    await self._fill_modal_answers(modal, retry_questions, fixed)
                    for q, a in zip(retry_questions, fixed):
                        all_answers.append(
                            {
                                "question": f"{q.label} (retry)",
                                "answer": a.answer,
                                "reasoning": a.reasoning,
                            }
                        )
                retry_next = await self._find_first_visible(modal, next_selectors)
                if retry_next is None:
                    break
                await retry_next.click()
                await page.wait_for_timeout(700)
                err_text = await self._first_text(modal, err_selectors, default="", visible_only=True)

            if err_text:
                await self._dismiss_modal(page, modal)
                return JobStatus.FAILED, all_answers, f"Form validation error: {err_text}"

        await self._dismiss_modal(page, modal)
        return JobStatus.FAILED, all_answers, "Exceeded maximum Easy Apply modal steps."

    async def _extract_modal_questions(self, modal: Any) -> list[ScreeningQuestion]:
        questions: list[ScreeningQuestion] = []

        # 1. Text, number, and textarea fields
        inputs = modal.locator(
            "input:not([type='hidden']):not([type='file']):not([type='radio']):not([type='checkbox']), textarea"
        )
        in_count = await inputs.count()
        for idx in range(in_count):
            el = inputs.nth(idx)
            if not await el.is_visible():
                continue
            tag = await el.evaluate("e => e.tagName.toLowerCase()")
            input_type = (await el.get_attribute("type") or "text").lower()
            el_id = await el.get_attribute("id") or f"input-{idx}"
            label = await self._resolve_field_label(modal, el, el_id)
            current_val = (await el.input_value() or "").strip()
            field_type = (
                "textarea"
                if tag == "textarea"
                else ("number" if input_type == "number" else "text")
            )
            questions.append(
                ScreeningQuestion(
                    question_id=f"field:{el_id}:{idx}",
                    label=label,
                    field_type=field_type,
                    required=await el.get_attribute("required") is not None,
                    current_value=current_val,
                )
            )

        # 2. Select dropdowns
        selects = modal.locator("select")
        sel_count = await selects.count()
        for idx in range(sel_count):
            el = selects.nth(idx)
            if not await el.is_visible():
                continue
            el_id = await el.get_attribute("id") or f"select-{idx}"
            label = await self._resolve_field_label(modal, el, el_id)
            options = await el.locator("option").all_inner_texts()
            options = [o.strip() for o in options if o.strip()]
            questions.append(
                ScreeningQuestion(
                    question_id=f"select:{el_id}:{idx}",
                    label=label,
                    field_type="select",
                    options=options,
                )
            )

        # 3. Radio fieldsets
        fieldsets = modal.locator("fieldset")
        fs_count = await fieldsets.count()
        for idx in range(fs_count):
            fs = fieldsets.nth(idx)
            if not await fs.is_visible():
                continue
            radios = fs.locator("input[type='radio']")
            if await radios.count() == 0:
                continue
            legend = await self._first_text(fs, ["legend", "span"], default=f"Question {idx + 1}")
            opt_labels = await fs.locator("label").all_inner_texts()
            opt_labels = [o.strip() for o in opt_labels if o.strip()]
            questions.append(
                ScreeningQuestion(
                    question_id=f"radio:{idx}",
                    label=legend,
                    field_type="radio",
                    options=opt_labels,
                )
            )

        # 4. Standalone checkboxes
        checkboxes = modal.locator("input[type='checkbox']")
        cb_count = await checkboxes.count()
        for idx in range(cb_count):
            cb = checkboxes.nth(idx)
            if not await cb.is_visible():
                continue
            el_id = await cb.get_attribute("id") or f"cb-{idx}"
            label = await self._resolve_field_label(modal, cb, el_id)
            questions.append(
                ScreeningQuestion(
                    question_id=f"checkbox:{el_id}:{idx}",
                    label=label,
                    field_type="checkbox",
                )
            )

        return questions

    async def _fill_modal_answers(
        self,
        modal: Any,
        questions: list[ScreeningQuestion],
        answers: list[ScreeningAnswer],
    ) -> None:
        answer_map = {a.question_id: a.answer for a in answers}

        for q in questions:
            val = answer_map.get(q.question_id, "")
            if not val:
                continue

            parts = q.question_id.split(":")
            kind = parts[0]

            try:
                if kind == "field":
                    idx = int(parts[-1])
                    el = modal.locator(
                        "input:not([type='hidden']):not([type='file']):not([type='radio']):not([type='checkbox']), textarea"
                    ).nth(idx)
                    if await el.is_visible():
                        await el.fill(str(val))
                        is_combo = (
                            (await el.get_attribute("role") or "").lower() == "combobox"
                            or (await el.get_attribute("aria-autocomplete") or "").lower() == "list"
                        )
                        if is_combo:
                            await modal.page.wait_for_timeout(600)
                            opt = modal.locator(".basic-typeahead__selectable, [role='option']").first
                            if await opt.count() > 0:
                                try:
                                    await opt.click()
                                except Exception:
                                    await el.press("ArrowDown")
                                    await el.press("Enter")
                            else:
                                await el.press("ArrowDown")
                                await el.press("Enter")

                elif kind == "select":
                    idx = int(parts[-1])
                    el = modal.locator("select").nth(idx)
                    if await el.is_visible():
                        try:
                            await el.select_option(label=val)
                        except Exception:
                            # Fallback partial match
                            for opt in q.options:
                                if val.lower() in opt.lower():
                                    await el.select_option(label=opt)
                                    break

                elif kind == "radio":
                    idx = int(parts[-1])
                    fs = modal.locator("fieldset").nth(idx)
                    lbl = fs.locator(f"label:has-text('{val}')").first
                    if await lbl.count() > 0:
                        await lbl.click()
                    else:
                        radios = fs.locator("input[type='radio']")
                        if await radios.count() > 0:
                            await radios.first.check()

                elif kind == "checkbox":
                    idx = int(parts[-1])
                    cb = modal.locator("input[type='checkbox']").nth(idx)
                    if await cb.is_visible() and val.lower() in {"true", "yes", "1"}:
                        if not await cb.is_checked():
                            await cb.check()
            except Exception:
                continue

    async def _ensure_modal_resume(
        self, page: Page, modal: Any, profile: CandidateProfile
    ) -> None:
        if not profile.resume_path or not Path(profile.resume_path).exists():
            return
        resume_name = Path(profile.resume_path).name

        # If LinkedIn already lists our latest resume in the picker, select it
        card = modal.locator(
            f".jobs-document-upload-redesign-card__container:has-text('{resume_name}'), "
            f"label:has-text('{resume_name}')"
        ).first
        if await card.count() > 0:
            try:
                await card.click()
                await page.wait_for_timeout(400)
                return
            except Exception:
                pass

        # Otherwise upload via file input (works even when LinkedIn hides input[type='file'])
        file_inputs = modal.locator("input[type='file']")
        if await file_inputs.count() > 0:
            try:
                await file_inputs.first.set_input_files(profile.resume_path)
                await page.wait_for_timeout(1200)
            except Exception:
                pass

    async def _resolve_field_label(self, modal: Any, el: Any, el_id: str) -> str:
        if el_id and not el_id.startswith(("input-", "select-", "cb-")):
            lbl = modal.locator(f"label[for='{el_id}']").first
            if await lbl.count() > 0:
                txt = (await lbl.inner_text()).strip()
                if txt:
                    return re.sub(r"\s+", " ", txt)
        aria = await el.get_attribute("aria-label")
        if aria:
            return aria.strip()
        placeholder = await el.get_attribute("placeholder")
        if placeholder:
            return placeholder.strip()
        return el_id

    async def _dismiss_modal(self, page: Page, modal: Any) -> None:
        close_btn = await self._find_first_visible(
            modal,
            ["button[aria-label='Dismiss']", "button.artdeco-modal__dismiss", "button:has-text('Close')"],
        )
        if close_btn is not None:
            await close_btn.click()
            await page.wait_for_timeout(300)
            discard = await self._find_first_visible(
                page,
                [
                    "button[data-control-name='discard_application_confirm_btn']",
                    "button:has-text('Discard')",
                ],
            )
            if discard is not None:
                await discard.click()
                await page.wait_for_timeout(300)

    async def _dismiss_post_submit_dialog(self, page: Page) -> None:
        done_btn = await self._find_first_visible(
            page,
            [
                "button[aria-label='Dismiss']",
                "button:has-text('Done')",
            ],
        )
        if done_btn is not None:
            await done_btn.click()
            await page.wait_for_timeout(300)

    @staticmethod
    async def _find_first_visible(root: Any, selectors: list[str]) -> Any | None:
        for sel in selectors:
            loc = root.locator(sel)
            count = await loc.count()
            for i in range(count):
                cand = loc.nth(i)
                try:
                    if await cand.is_visible():
                        return cand
                except Exception:
                    continue
        return None

    @staticmethod
    async def _first_text(
        root: Any, selectors: list[str], default: str = "", visible_only: bool = False
    ) -> str:
        for sel in selectors:
            loc = root.locator(sel)
            count = await loc.count()
            for i in range(count):
                cand = loc.nth(i)
                try:
                    if visible_only and not await cand.is_visible():
                        continue
                    txt = (await cand.inner_text(timeout=1000)).strip()
                    if txt:
                        return re.sub(r"\s+", " ", txt)
                except Exception:
                    continue
        return default
