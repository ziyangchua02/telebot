# Trip.com Flight Price Monitor

This script watches the Scoot price on Trip.com for a round trip from `SIN` to `KMG` on `2026-07-18` to `2026-07-27` and sends the current price to your Telegram bot from your Mac.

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

## Local Mac setup

```bash
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium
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

If you do not want to save the token or chat ID in `.telegram_bot_config.json`, you can provide them with environment variables:

```bash
export TRIP_ALERT_TELEGRAM_TOKEN='your-bot-token'
export TRIP_ALERT_TELEGRAM_CHAT_ID='your-chat-id'
```

## Notes

- The monitor only runs while your Mac is on, connected to the internet, and the script process is still running.
- State is stored locally in `.trip_price_state.json`.
- Bot settings are stored locally in `.telegram_bot_config.json`.
