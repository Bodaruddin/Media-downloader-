# Multi-Platform Media Downloader Telegram Bot

Production-ready async Telegram bot powered by `python-telegram-bot` v21+ and `yt-dlp`.

## Local Setup

1. Install Python 3.11+ and FFmpeg:
   - macOS: `brew install ffmpeg`
   - Ubuntu/Debian: `sudo apt install ffmpeg`
   - Windows: `winget install Gyan.FFmpeg`
2. Create a virtual environment and install dependencies:
   ```bash
   python -m venv .venv
   source .venv/bin/activate  # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. Copy `env.example` to `.env` and add your `BOT_TOKEN` from `@BotFather` plus your numeric Telegram ID in `ADMIN_IDS` (get it from `@userinfobot`).
4. Run the bot:
   ```bash
   python bot.py
   ```

## Deploy on Railway (Recommended)

1. Push these files to a GitHub repository.
2. Open railway.app → New Project → Deploy from GitHub Repo.
3. Railway automatically detects `Dockerfile` (which includes FFmpeg).
4. Add `BOT_TOKEN`, `ADMIN_IDS`, and `DAILY_LIMIT` under Variables.
5. Deploy — Railway runs `python bot.py` continuously.

## Deploy on Render

1. Push these files to GitHub.
2. On render.com → New → Web Service (free tier) → select repo.
3. Choose **Docker** as the Runtime so FFmpeg is bundled.
4. Add `BOT_TOKEN`, `ADMIN_IDS`, and `DAILY_LIMIT` in Environment Variables.
5. Render sets `PORT` automatically; `bot.py` starts a lightweight `/health` HTTP server on that port so deployment stays healthy.
6. Tip: Add a free cron ping (e.g. UptimeRobot) every 10 minutes if you want the free Render web service to stay awake.

## Troubleshooting

- **Missing FFmpeg**: Install FFmpeg locally or deploy with the included `Dockerfile`.
- **Files > 50 MB**: Telegram's cloud Bot API enforces a 50 MB upload cap. Users can select 480p, 360p, or MP3 — or you can self-host `telegram-bot-api` for 2 GB uploads.
- **YouTube/Instagram Login Errors**: Export cookies to `cookies.txt` and set `COOKIES_FILE=/app/cookies.txt`.
- **Bot Token Leaked?**: Revoke immediately via `/revoke` in `@BotFather`.
