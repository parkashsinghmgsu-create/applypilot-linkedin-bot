# ApplyPilot — LinkedIn Auto-Apply Chatbot

An AI-powered LinkedIn Easy Apply chatbot built with **FastAPI**, **Playwright**, and the **Google Gemini API (`google-genai` / `gemini-4-hydrogen`)**.

## Features

- **Conversational Chatbot Control**: Configure search keywords, locations, workplace filters, excluded companies/titles, daily limits, and start/pause/resume/stop runs in natural language via Gemini tool-calling (with local fallback commands when no API key is set).
- **Resume Upload & AI Parsing**: Upload `.pdf`, `.txt`, or `.md` resumes to automatically populate candidate details and skills.
- **Playwright Easy Apply Automation**:
  - Uses a persistent Chromium profile (`data/browser_profile/`) so you sign in once manually—no credentials stored in plaintext.
  - Scores job descriptions against your resume (`min_match_score`) before applying.
  - Dynamically walks multi-step Easy Apply modals (text inputs, numbers, `<select>` dropdowns, radio buttons, checkboxes, and file uploads).
  - **Dry-Run Mode**: Fills every form step and logs all answers without clicking final Submit until you disable Dry-Run Mode.
  - **CAPTCHA / 2FA Safety Pause**: Immediately pauses and alerts you in the web UI if LinkedIn presents a login wall, 2FA prompt, or CAPTCHA so you can resolve it manually in the Chromium window.
- **SQLite Deduplication & Audit Log**: Tracks `applied`, `dry_run`, `skipped`, and `failed` jobs along with all screening Q&A answers.

## Setup

1. Create and activate the virtual environment, then install dependencies:
   ```powershell
   uv venv .venv
   uv pip install --python .venv\Scripts\python.exe -r requirements.txt
   .venv\Scripts\python.exe -m playwright install chromium
   ```

2. Configure your environment variables:
   ```powershell
   Copy-Item .env.example .env
   # Add GEMINI_API_KEY=... inside .env (or paste it in the web UI top bar)
   ```

3. Start the server (single run or 24/7 watchdog):
   ```powershell
   # Standard run:
   .venv\Scripts\python.exe run.py

   # Or 24/7 auto-restarting watchdog:
   .\start_24_7.ps1

   # Optional: register Windows Task Scheduler auto-start at logon:
   .\install_autostart.ps1
   ```
   Open [http://127.0.0.1:8000](http://127.0.0.1:8000) on your PC. `run.py` binds to `0.0.0.0:8000` by default and prints your **Mobile URL** (e.g. `http://192.168.x.x:8000`) so you can open and control the chatbot from your phone over the same Wi-Fi or [Tailscale](https://tailscale.com/).

## Opening from Mobile (Phone / Tablet)

1. Run `.\start_24_7.ps1` (or `.venv\Scripts\python.exe run.py`) on your Windows PC.
2. Note the `Mobile URL: http://<LAN-IP>:8000` printed in the terminal (or your Tailscale IP if accessing away from home Wi-Fi).
3. If Windows Firewall prompts or blocks port `8000` on your private Wi-Fi network, allow inbound TCP `8000` on Private networks:
   ```powershell
   New-NetFirewallRule -DisplayName "ApplyPilot 8000" -Direction Inbound -LocalPort 8000 -Protocol TCP -Action Allow -Profile Private
   ```
4. Open that URL in your phone's browser (you can also tap **Share -> Add to Home Screen**).

## Access Control & Super Admin

- **Super Admin**: `ravirko@gmail.com` (`SUPER_ADMIN_EMAIL`) is provisioned automatically as the immutable Super Admin with full dashboard, profile, search, API key, user management, and bot execution access.
- **First-Time Login**: Leave `SUPER_ADMIN_PASSWORD` empty in `.env` to set your password in the browser on first visit, or set `SUPER_ADMIN_PASSWORD` in `.env` before starting.
- **Role-Based Access**: Super Admin can invite additional `viewer` (read-only) or `super_admin` accounts from the **Access** tab.

## Workplace Priority Scoring

- When **Prioritize Remote first** is enabled (default), ApplyPilot orders search results and weights match scores so **Remote** roles rank highest (`+15`), followed by **Hybrid** (`+5`), and then **On-site** (`+0`).

## 24/7 Working Model

- **Continuous Scheduling (`continuous_24_7`)**: Automatically sleeps `poll_interval_minutes` (default `30` min) between search cycles to pick up newly posted jobs.
- **Daily Quota Enforcement (`max_applications_per_day`)**: Persisted in SQLite across restarts; when reached, sleeps until the next UTC day.
- **Auto-Recovery & Auto-Resume on Boot**: Transient browser/network errors reset Chromium and retry with backoff; if `start_24_7.ps1` restarts the server while a 24/7 run was active, the loop resumes automatically.
- **CAPTCHA / 2FA Safety**: Never attempts to bypass security challenges—pauses immediately in `paused_for_user` state until you verify in Chromium and click **Resume**.

## Usage Flow

1. Upload your resume in **Candidate & Resume** and review your contact & work-authorization fields.
2. Click **Open LinkedIn** and sign in inside the visible Chromium window.
3. Configure your target role, location, match threshold, and **Dry-run mode** (recommended for your first test run).
4. Click **Start Auto-Apply** or ask the chatbot to start. If LinkedIn asks for 2FA or a security check, complete it in Chromium and click **Resume**.

## Running Tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```
