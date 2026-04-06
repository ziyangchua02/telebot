# Trip.com Flight Price Monitor

This script watches the Scoot price on Trip.com for a round trip from `SIN` to `KMG` on `2026-07-18` to `2026-07-27` and sends the current price to your Telegram bot.

## What it does

- Opens the Trip.com search page with Playwright.
- Waits for the visible Scoot fare card to settle before reading its price.
- Confirms the price across fresh page loads so temporary bad quotes are ignored.
- Sends the first Telegram alert as soon as your bot can identify your private chat.
- Checks every 1 minute by default.
- Sends only the price text, for example `S$ 437`.

## Run once right now

```bash
python3 trip_price_monitor.py --once
```

## Run continuously

```bash
python3 trip_price_monitor.py
```

The default polling interval is 1 minute. You can still change it:

```bash
python3 trip_price_monitor.py --interval-minutes 30
```

## Telegram setup

1. Open your Telegram bot chat
2. Send the bot any message, for example `/start`
3. Run the monitor

After that first message, the script will discover your private chat ID automatically and reuse it for future runs.

## Environment variables

You can configure the monitor without editing code:

```bash
export TRIP_ALERT_TELEGRAM_TOKEN='your-bot-token'
export TRIP_ALERT_TELEGRAM_CHAT_ID='your-chat-id'
export TRIP_ALERT_INTERVAL_MINUTES='1'
export TRIP_ALERT_DATA_DIR='/var/data'
```

Optional route overrides:

```bash
export TRIP_ALERT_ORIGIN='SIN'
export TRIP_ALERT_DESTINATION='KMG'
export TRIP_ALERT_DEPART_DATE='2026-07-18'
export TRIP_ALERT_RETURN_DATE='2026-07-27'
```

`TRIP_ALERT_DATA_DIR` tells the script where to keep `.trip_price_state.json` and `.telegram_bot_config.json`. On Render, set it to `/var/data` and mount your persistent disk there.

## Deploy on Render

1. Rotate your Telegram bot token first if the old one was shared anywhere.
2. Push this folder to GitHub.
3. In Render, click `New +` and create a `Background Worker`.
4. Connect your GitHub repo.
5. Choose the repo branch and let Render use the included `Dockerfile`.
6. In `Environment`, add:
   - `TRIP_ALERT_TELEGRAM_TOKEN`
   - `TRIP_ALERT_TELEGRAM_CHAT_ID`
   - `TRIP_ALERT_INTERVAL_MINUTES=1`
   - `TRIP_ALERT_DATA_DIR=/var/data`
7. In `Disks`, add a persistent disk and mount it at `/var/data`.
8. Deploy the worker.
9. Stop the copy running on your laptop so only one bot instance is polling Telegram updates.

If you do not set `TRIP_ALERT_TELEGRAM_CHAT_ID`, deploy first and then send `/start` to the bot once so it can discover your private chat.
