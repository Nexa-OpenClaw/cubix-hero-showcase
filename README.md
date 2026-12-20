<p align="center">
  <img src="assets/wordmark.svg" alt="Netflix" width="360">
</p>

<p align="center">
  <b>Terminal Netflix Cookie Checker, Account Extractor &amp; Auto-Login Link Generator</b><br>
  Validate session cookies, inspect plan/billing/profile details, and generate single-click PC, Smart TV, and Mobile login links — all from one <code>netflix</code> command.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.8%2B-blue?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/UI-Rich%20Terminal-E50914" alt="Rich UI">
  <img src="https://img.shields.io/badge/NFToken-Auto--Login-B20710" alt="NFToken">
</p>

---

## ⚡ Quick Install

**Linux / macOS**
```sh
curl -fsSL https://raw.githubusercontent.com/sumitvoid/netflix-tools/main/install.sh | sh
```

**Start Using**
```sh
netflix
```

---

## 🚀 Usage

Installs into `./netflix-tools/` in your current workspace. Upload your `.txt` cookie files (JSON, Netscape, or `key=value` format) into `netflix-tools/` (or `netflix-tools/cookies/`), then run:

```sh
# Run from any directory containing cookies/ or .txt files
netflix

# Scan a specific cookie file or directory
netflix /path/to/cookies

# Or run directly with Python
python3 run.py
```

---

## ✨ Features

- **Session Validation**: Checks `NetflixId` / `SecureNetflixId` sessions with automatic retry on transient network errors.
- **Full Account Extraction**: Displays account holder, email, phone, signup country, membership status, plan & quality tier, next billing date, payment methods, extra member slots, and profiles.
- **Auto-Login Links (`NFToken`)**: Generates PC / Browser, Smart TV, and Mobile App login links with token expiration timestamps.
- **Clean Terminal UI**: Uniform Netflix-red ASCII banner, `dots12` loader, boxed per-account results, and single-line truncated links in the terminal (full untruncated links are saved to disk).

---

## 📁 Output Files

Results are automatically appended inside `results/`:

| File | Description |
| :--- | :--- |
| `results/alive.txt` | Full account details, plan, billing, extra slots, and profiles for active cookies |
| `results/dead.txt` | Timestamped log of invalid, expired, or unreadable cookie files |
| `results/links.txt` | Full untruncated PC, Smart TV, and Mobile auto-login links with expiry |

---

## 🤖 Telegram Bot (Render Hosting Ready)

`bot.py` wraps the checker, account extractor, and NFToken link generator into a Telegram bot with a built-in HTTP health-check server (`/` and `/health` on `$PORT`) so it runs smoothly on **Render Free Web Services**.

### Bot Features
- Send a `.txt` / `.json` cookie file or paste cookie text directly in chat.
- Upload a `.zip` archive (up to 50 cookie files) for batch checking + downloadable report.
- Returns account info, plan/billing/profiles, and 1-click inline URL buttons for PC, Smart TV, and Mobile auto-login.
- Optional `ALLOWED_USERS` restriction by Telegram user ID.

### Deploy to Render
1. Push this repo to GitHub.
2. On [Render](https://render.com), create a **New Web Service** (or **Blueprint** using `render.yaml`).
3. Set Build Command: `pip install -r requirements.txt` and Start Command: `python3 bot.py`.
4. Add environment variables:
   - `BOT_TOKEN` — Your Telegram bot token from `@BotFather`
   - `ALLOWED_USERS` *(optional)* — Comma-separated Telegram user IDs (leave empty to allow anyone)
5. Deploy! Render's `/health` check will pass automatically.

### Run Locally
```sh
export BOT_TOKEN="your_bot_token"
python3 bot.py
```
