# Internship Attendance Auto-Filler

Automated daily launcher for **Internship Attendance BCA 'A' Section Batch 2024-2027** that fills **Dhanush H**, **Vishal R**, and **Abilash**, auto-attaches Geo Tag Photos (`assets/`), verifies every DOM + hidden `entry.*` field, sends Gmail approval buttons, and submits sequentially one-by-one only after approval.

## Daily 11:00 AM Automation (Windows + GitHub)

### 1. Local PC Auto-Fill + Live HTTPS Dashboard (`11:00 AM` Sharp)
1. Start the local dashboard (`start_dashboard.bat` / `python cli.py --serve`) or live HTTPS dashboard (`start_live_dashboard.bat` / `python cli.py --serve --live` with automatic passcode lock).
2. In **Daily Alerts & Mobile Pre-fill Links**:
   - Recipients: `252410024.sclas@saveetha.com`, `252410007.sclas@saveetha.com`, `252410002.sclas@saveetha.com`, `hemanath.r65@gmail.com`.
   - Paste your 16-character [Google App Password](https://myaccount.google.com/apppasswords) for `hemanath.r65@gmail.com` and click **Save Gmail Settings** (stored only in local `.env`, ignored by git) -> **Send Test Email**.
3. Click **Enable Daily Schedule** (or run `python cli.py --install-schedule 11:00`).
   - At **11:00 AM** every day, Windows fills Form 1 (**Dhanush H** + `dhanush.jpeg`) in Dedicated Chrome, sends your Gmail approval request, and after your click/reply automatically submits **Dhanush H** -> **Vishal R** (`vishal.jpeg`) -> **Abilash** (`assets/abilash/`).

### 2. GitHub Account Hosting (GitHub Pages + GitHub Actions `11:00 AM IST`)
- **Live Companion Site (`https://dhanushjayan.github.io/Attendence_checker/`):** Static mobile & desktop quick launcher in `docs/` with today's date and 1-tap pre-filled links for **Dhanush H**, **Vishal R**, and **Abilash**.
  - One-time setup in **Settings -> Pages**: set **Build and deployment -> Source** to **GitHub Actions** (deployed by `.github/workflows/deploy-pages.yml`), or **Deploy from a branch** (`main` / `/docs`).
- **GitHub Actions Daily Reminder (`.github/workflows/daily-attendance.yml`):** Runs daily at `05:30 UTC` (**11:00 AM IST**) and emails pre-filled links to configured recipients even when your laptop is off.
  - One-time setup in **Settings -> Secrets and variables -> Actions**: add:
    - `SMTP_EMAIL` = `hemanath.r65@gmail.com`
    - `SMTP_APP_PASSWORD` = *(your 16-char Google App Password from local `.env`)*
    - `NOTIFY_EMAILS` *(optional override)*

## Why One-by-One (Auto-Next) Is Default
This Google Form has cloud-draft autosave enabled per Google account. Opening two tabs of the same form in one account triggers `"Update progress"` reload loops that wipe inputs. One-by-one mode keeps only one tab open at a time, then advances automatically right after each submission.
