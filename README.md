# YTB — YouTube to Telegram

Monitors configured YouTube channels and forwards newly published videos to a private Telegram channel.

## Important
This project downloads only videos whose extracted YouTube metadata explicitly identifies a Creative Commons licence. A channel being described as “free use” is not by itself proof that every video is reusable. Verify each video's licence and any third-party material in it. YouTube's terms and API policies may impose additional restrictions on downloading; see the official [licence guide](https://support.google.com/youtube/answer/2797468) and [developer policies](https://developers.google.com/youtube/terms/developer-policies).

## Setup
1. Add channel IDs to `config/channels.json`. Use the channel ID (usually starts with `UC`), not the @handle. Set `enabled` to true only for channels whose videos you are authorized to reuse.
2. Create a Telegram bot with BotFather, add it as an administrator to your private channel, and allow it to post messages.
3. In **Settings → Secrets and variables → Actions**, add:
   - `TELEGRAM_BOT_TOKEN`: bot token
   - `TELEGRAM_CHAT_ID`: private channel ID (often starts with `-100`)
4. Ensure Actions are enabled for this repository.
5. Run **YouTube to Telegram** manually once from the Actions tab. The workflow then checks every 15 minutes.

## Settings
- `quality`: maximum video height (default 360)
- `max_upload_mb`: Telegram upload safety limit (default 49 MB; Telegram Bot API currently documents a 50 MB limit for sendVideo)
- `check_interval_minutes`: documentation/config value; change the cron in `.github/workflows/downloader.yml` to change the actual schedule.

## Notes
- Videos larger than the configured upload limit are skipped, not silently transcoded.
- A persistent JSON history prevents duplicate posts. The workflow commits history changes back to `main`.
- First run records the latest videos as baseline and does not backfill the channel's entire history. Use `baseline_on_first_run: false` if you want to process recent RSS entries on first run.
- GitHub-hosted runners are temporary; downloaded media is removed after each run.
