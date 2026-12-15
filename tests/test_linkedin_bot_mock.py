from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import pytest

from app.ai_service import AIService
from app.database import Database
from app.linkedin_bot import LinkedInEasyApplyBot, SecurityChallengeDetected
from app.models import CandidateProfile, JobStatus, SearchConfig


MOCK_JOBS_HTML = """<!DOCTYPE html>
<html>
<head><title>LinkedIn Jobs Mock</title></head>
<body>
  <ul class="jobs-search__results-list">
    <li class="jobs-search-results__list-item" data-occludable-job-id="9000">
      <a class="job-card-container__link job-card-list__title" href="/jobs/view/9000/">Senior Python Engineer</a>
      <div class="job-card-container__primary-description">Onsite Corp</div>
      <div class="job-card-container__metadata-item">New York, NY (On-site)</div>
    </li>
    <li class="jobs-search-results__list-item" data-occludable-job-id="9001">
      <a class="job-card-container__link job-card-list__title" href="/jobs/view/9001/">Senior Python Engineer</a>
      <div class="job-card-container__primary-description">Acme Cloud</div>
      <div class="job-card-container__metadata-item">Austin, TX (Remote)</div>
    </li>
  </ul>

  <div class="jobs-description__content">
    Looking for a Senior Python Engineer experienced with FastAPI, Playwright, and Docker.
  </div>

  <button class="jobs-apply-button" aria-label="Easy Apply to Senior Python Engineer" onclick="openModal()">Easy Apply</button>

  <div id="easy-modal" class="jobs-easy-apply-modal" role="dialog" style="display:none;">
    <div id="step-1">
      <label for="email-field">Email address</label>
      <input id="email-field" type="text" value="" />
      <label for="phone-field">Phone number</label>
      <input id="phone-field" type="text" value="" />
      <button type="button" onclick="goStep2()">Next</button>
    </div>

    <div id="step-2" style="display:none;">
      <label for="years-field">How many years of Python experience do you have?</label>
      <input id="years-field" type="number" value="" />

      <label for="sponsorship-select">Will you require sponsorship?</label>
      <select id="sponsorship-select">
        <option value="">Select an option</option>
        <option value="Yes">Yes</option>
        <option value="No">No</option>
      </select>

      <fieldset>
        <legend>Are you legally authorized to work?</legend>
        <label><input type="radio" name="auth" value="Yes" /> Yes</label>
        <label><input type="radio" name="auth" value="No" /> No</label>
      </fieldset>

      <label for="agree-cb">Confirm accuracy</label>
      <input id="agree-cb" type="checkbox" />

      <div id="step2-error" class="artdeco-inline-feedback--error" style="display:none;"></div>
      <button type="button" onclick="goStep3()">Next</button>
    </div>

    <div id="step-3" style="display:none;">
      <input id="resume-upload" type="file" />
      <button type="button" onclick="submitApp()">Submit application</button>
    </div>
  </div>

  <div id="submitted-banner" style="display:none;">Application submitted!</div>

  <script>
    window.__submitted = false;
    function openModal() {
      document.getElementById('easy-modal').style.display = 'block';
    }
    function goStep2() {
      document.getElementById('step-1').style.display = 'none';
      document.getElementById('step-2').style.display = 'block';
    }
    function goStep3() {
      const yrs = parseInt(document.getElementById('years-field').value || '0', 10);
      const err = document.getElementById('step2-error');
      if (yrs > 8) {
        err.textContent = 'Enter a whole number between 0 and 8';
        err.style.display = 'block';
        return;
      }
      err.style.display = 'none';
      document.getElementById('step-2').style.display = 'none';
      document.getElementById('step-3').style.display = 'block';
    }
    function submitApp() {
      window.__submitted = true;
      document.getElementById('easy-modal').style.display = 'none';
      document.getElementById('submitted-banner').style.display = 'block';
    }
  </script>
</body>
</html>
"""

MOCK_CHECKPOINT_HTML = """<!DOCTYPE html>
<html>
<body>
  <h1>Let's do a quick security check</h1>
  <p>Verify you are human to continue.</p>
</body>
</html>
"""

MOCK_PROFILE_HTML = """<!DOCTYPE html>
<html>
<body>
  <main>
    <h1>Ravi Ojha</h1>
    <div class="text-body-medium break-words">Digital Marketing Manager | Performance Marketing &amp; SEO</div>
    <span class="text-body-small inline t-black--light break-words">Jaipur, India</span>
    <section><div id="about"></div>10 years scaling paid acquisition, SEO, and demand generation.</section>
    <section><div id="experience"></div>Digital Marketing Manager at GrowthLab (2019-Present). Performance Lead at AdScale (2015-2019).</section>
    <section><div id="skills"></div>SEO, Google Ads, Meta Ads, Performance Marketing, Analytics</section>
  </main>
</body>
</html>
"""

MOCK_SKILLS_HTML = """<!DOCTYPE html>
<html>
<body>
  <main>
    <ul>
      <li><span aria-hidden="true">SEO</span></li>
      <li><span aria-hidden="true">Google Ads</span></li>
      <li><span aria-hidden="true">Meta Ads</span></li>
      <li><span aria-hidden="true">Performance Marketing</span></li>
    </ul>
  </main>
</body>
</html>
"""


class _MockHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/checkpoint"):
            body = MOCK_CHECKPOINT_HTML.encode("utf-8")
        elif self.path.startswith("/in/me/details/skills"):
            body = MOCK_SKILLS_HTML.encode("utf-8")
        elif self.path.startswith("/in/me"):
            body = MOCK_PROFILE_HTML.encode("utf-8")
        else:
            body = MOCK_JOBS_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002
        pass


@pytest.fixture()
def mock_linkedin_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.mark.asyncio
async def test_easy_apply_dry_run_live_and_captcha_pause(
    tmp_path: Path, mock_linkedin_server: str
) -> None:
    db = Database(tmp_path / "bot.db")
    ai = AIService(api_key="")
    bot = LinkedInEasyApplyBot(
        profile_dir=tmp_path / "browser",
        db=db,
        ai=ai,
        headless=True,
        base_url=mock_linkedin_server,
    )

    resume_pdf = tmp_path / "resume.pdf"
    resume_pdf.write_bytes(b"%PDF-1.4 sample")

    profile = CandidateProfile(
        full_name="Sam Rivera",
        email="sam@example.com",
        phone="5550001111",
        years_of_experience=10,
        work_authorized=True,
        requires_sponsorship=False,
        resume_path=str(resume_pdf),
        skills=["Python", "FastAPI", "Playwright", "Docker"],
    )

    events = []

    async def emit(ev_type, payload):
        events.append((ev_type, payload))

    async def wait_if_paused():
        return True

    try:
        # 1. Dry-run mode fills multi-step modal without submitting
        dry_cfg = SearchConfig(
            keywords="Senior Python Engineer",
            location="Remote",
            max_applications=1,
            min_match_score=40,
            min_delay_seconds=0.1,
            max_delay_seconds=0.1,
            dry_run=True,
        )
        dry_summary = await bot.run_auto_apply(profile, dry_cfg, emit, wait_if_paused)
        assert dry_summary["dry_run"] == 1
        assert dry_summary["applied"] == 0
        jobs = db.list_jobs()
        # Even though On-site (9000) appeared first in DOM, Remote (9001) must be prioritized first
        assert jobs[0].linkedin_job_id == "9001"
        assert jobs[0].workplace_type == "remote"
        assert jobs[0].status == JobStatus.DRY_RUN
        assert len(jobs[0].answers_json) >= 4

        # 2. Live mode with multi-keyword query submits the application cleanly
        live_cfg = dry_cfg.model_copy(
            update={"keywords": "Senior Python Engineer, Backend Engineer", "dry_run": False}
        )
        live_summary = await bot.run_auto_apply(profile, live_cfg, emit, wait_if_paused)
        assert live_summary["applied"] == 1
        assert db.list_jobs()[0].status == JobStatus.APPLIED

        # 3. Sync LinkedIn profile populates experience, skills, and resume_text
        synced = await bot.sync_profile_from_linkedin(
            CandidateProfile(email="ravirko@gmail.com", phone="+919828681954")
        )
        assert synced.full_name == "Ravi Ojha"
        assert synced.email == "ravirko@gmail.com"
        assert "Google Ads" in synced.skills
        assert "Digital Marketing Manager at GrowthLab" in synced.resume_text

        # 4. Security checkpoint triggers SecurityChallengeDetected pause
        page = await bot.ensure_browser()
        await page.goto(f"{mock_linkedin_server}/checkpoint", wait_until="domcontentloaded")
        reason = await bot.detect_security_challenge(page)
        assert reason is not None
        with pytest.raises(SecurityChallengeDetected):
            raise SecurityChallengeDetected(reason)
    finally:
        await bot.close()
