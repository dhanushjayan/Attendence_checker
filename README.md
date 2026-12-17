# Internship Attendance Auto-Filler

Automated daily launcher for **Internship Attendance BCA 'A' Section Batch 2024-2027** that fills **Dhanush H** and **Vishal R**, verifies every DOM + hidden `entry.*` field, sends Gmail alerts with 1-tap pre-filled mobile links, and **stops before Submit** so you can upload each Geo Tag Photo safely.

## Daily 11:00 AM Automation (Windows + GitHub)

### 1. Local PC Auto-Fill at 11:00 AM Sharp (Recommended)
1. Start the dashboard (`start_dashboard.bat` or `python cli.py --serve`).
2. In **Daily Alerts & Mobile Pre-fill Links**:
   - Verify recipients (`252410024.sclas@saveetha.com`, `252410007.sclas@saveetha.com`, `hemanath.r65@gmail.com`).
   - Paste a 16-character [Google App Password](https://myaccount.google.com/apppasswords) for `hemanath.r65@gmail.com` and click **Save Gmail Settings** (stored only in local `.env`, ignored by git) -> **Send Test Email**.
3. Click **Enable Daily Schedule** (or double-click `setup_daily_schedule.bat`).
   - At **11:00 AM** every day, Windows opens Form 1 (**Dhanush H**) in Chrome, emails your Gmail alerts, waits for you to attach the Geo Tag Photo & click **Submit**, and opens Form 2 (**Vishal R**) automatically right after!

### 2. GitHub Hosting (GitHub Pages + GitHub Actions 11:00 AM IST)
- **GitHub Pages (`docs/`):** Static mobile & desktop quick launcher with today's date and 1-tap pre-filled links for Dhanush H and Vishal R.
- **GitHub Actions (`.github/workflows/daily-attendance.yml`):** Runs daily at `05:30 UTC` (**11:00 AM IST**) and emails pre-filled links to your configured recipients even when your laptop is off.
  - In your GitHub repo **Settings -> Secrets and variables -> Actions**, add:
    - `SMTP_EMAIL` = `hemanath.r65@gmail.com`
    - `SMTP_APP_PASSWORD` = *(your 16-char Google App Password)*
  - In **Settings -> Pages**, choose **GitHub Actions** (handled by `.github/workflows/deploy-pages.yml`).

## Why One-by-One (Auto-Next) Is Default
This Google Form has cloud-draft autosave enabled per Google account. Opening two tabs of the same form in one account triggers `"Update progress"` reload loops that wipe inputs. One-by-one mode keeps only one tab open at a time, then opens Person 2 automatically right after Person 1 submits.
