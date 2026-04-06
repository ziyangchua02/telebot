#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ORIGIN = "SIN"
DEFAULT_DESTINATION = "KMG"
DEFAULT_DEPART_DATE = "2026-07-18"
DEFAULT_RETURN_DATE = "2026-07-27"
DEFAULT_INTERVAL_MINUTES = 1
DEFAULT_STATE_FILENAME = ".trip_price_state.json"
DEFAULT_CONFIG_FILENAME = ".telegram_bot_config.json"

SCOOT_AIRLINE_SELECTOR = 'div[data-testid="flights-name"][title="Scoot"]'
SCOOT_PRICE_SELECTOR = '[data-testid^="flight_price_"]'
PRICE_PATTERN = re.compile(r"S\$\s*([\d,]+)")
TELEGRAM_TIMEOUT_SECONDS = 30
SCOOT_PRICE_MIN_OBSERVATION_SECONDS = 8
SCOOT_PRICE_SETTLE_SECONDS = 2
PRICE_CONFIRMATION_ATTEMPTS = 3
PRICE_CONFIRMATION_PAUSE_SECONDS = 2


@dataclass(frozen=True)
class PriceSnapshot:
    price: int
    price_text: str
    fetched_at: str
    search_url: str


def get_int_env(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value in (None, ""):
        return default
    try:
        return int(raw_value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer, got {raw_value!r}.") from exc


def resolve_default_path(*, env_var_name: str, filename: str) -> Path:
    explicit_path = os.getenv(env_var_name)
    if explicit_path:
        return Path(explicit_path).expanduser()

    data_dir = os.getenv("TRIP_ALERT_DATA_DIR")
    if data_dir:
        return Path(data_dir).expanduser() / filename

    return SCRIPT_DIR / filename


def load_json_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log(f"JSON file {path} is corrupted. Ignoring it.")
        return {}


def save_json_file(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_bot_config(path: Path) -> dict[str, Any]:
    return load_json_file(path)


def save_bot_config(path: Path, *, token: str | None, chat_id: int | None) -> None:
    payload: dict[str, Any] = {"telegram_chat_id": chat_id}
    if token:
        payload["telegram_bot_token"] = token
    save_json_file(path, payload)


def parse_args() -> argparse.Namespace:
    default_origin = os.getenv("TRIP_ALERT_ORIGIN", DEFAULT_ORIGIN)
    default_destination = os.getenv("TRIP_ALERT_DESTINATION", DEFAULT_DESTINATION)
    default_depart_date = os.getenv("TRIP_ALERT_DEPART_DATE", DEFAULT_DEPART_DATE)
    default_return_date = os.getenv("TRIP_ALERT_RETURN_DATE", DEFAULT_RETURN_DATE)
    default_interval_minutes = get_int_env(
        "TRIP_ALERT_INTERVAL_MINUTES",
        DEFAULT_INTERVAL_MINUTES,
    )
    default_state_file = resolve_default_path(
        env_var_name="TRIP_ALERT_STATE_FILE",
        filename=DEFAULT_STATE_FILENAME,
    )
    default_config_file = resolve_default_path(
        env_var_name="TRIP_ALERT_CONFIG_FILE",
        filename=DEFAULT_CONFIG_FILENAME,
    )
    config = load_bot_config(default_config_file)
    default_token = os.getenv("TRIP_ALERT_TELEGRAM_TOKEN") or config.get(
        "telegram_bot_token", ""
    )
    default_chat_id = os.getenv("TRIP_ALERT_TELEGRAM_CHAT_ID") or config.get(
        "telegram_chat_id"
    )

    parser = argparse.ArgumentParser(
        description=(
            "Continuously monitor a Trip.com fare and send a Telegram message "
            "with the latest Scoot price."
        )
    )
    parser.add_argument("--origin", default=default_origin, help="Origin airport code.")
    parser.add_argument(
        "--destination",
        default=default_destination,
        help="Destination airport code.",
    )
    parser.add_argument(
        "--depart-date",
        default=default_depart_date,
        help="Departure date in YYYY-MM-DD format.",
    )
    parser.add_argument(
        "--return-date",
        default=default_return_date,
        help="Return date in YYYY-MM-DD format.",
    )
    parser.add_argument(
        "--telegram-token",
        default=default_token,
        help=(
            "Telegram bot token. Defaults to TRIP_ALERT_TELEGRAM_TOKEN or "
            ".telegram_bot_config.json."
        ),
    )
    parser.add_argument(
        "--telegram-chat-id",
        type=int,
        default=int(default_chat_id) if default_chat_id not in (None, "") else None,
        help=(
            "Telegram chat ID. If omitted, the script will try to discover it from "
            "your bot's updates."
        ),
    )
    parser.add_argument(
        "--interval-minutes",
        type=int,
        default=default_interval_minutes,
        help="How often to check Trip.com for a new price.",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=default_state_file,
        help="Where the monitor state should be stored.",
    )
    parser.add_argument(
        "--config-file",
        type=Path,
        default=default_config_file,
        help="Where the Telegram bot token and chat ID should be stored.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Check once, send the current Telegram message, then exit.",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run Chromium with a visible window for debugging.",
    )
    return parser.parse_args()


def build_search_url(
    *,
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
) -> str:
    return (
        "https://sg.trip.com/flights/"
        f"{origin.lower()}-to-{destination.lower()}/"
        f"tickets-{origin.lower()}-{destination.lower()}"
        f"?dcity={origin.upper()}"
        f"&acity={destination.upper()}"
        f"&ddate={depart_date}"
        f"&rdate={return_date}"
        "&triptype=rt&class=y&quantity=1"
    )


def log(message: str) -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] {message}", flush=True)


def load_state(state_file: Path) -> dict[str, Any]:
    return load_json_file(state_file)


def save_state(state_file: Path, state: dict[str, Any]) -> None:
    save_json_file(state_file, state)


def extract_price(price_text: str) -> int:
    match = PRICE_PATTERN.search(price_text)
    if not match:
        raise ValueError(f"Could not extract a price from {price_text!r}")
    return int(match.group(1).replace(",", ""))


def fetch_trip_price(
    *,
    origin: str,
    destination: str,
    depart_date: str,
    return_date: str,
    headed: bool,
) -> PriceSnapshot:
    search_url = build_search_url(
        origin=origin,
        destination=destination,
        depart_date=depart_date,
        return_date=return_date,
    )

    snapshots: list[PriceSnapshot] = []
    for attempt in range(PRICE_CONFIRMATION_ATTEMPTS):
        snapshot = fetch_trip_price_once(search_url=search_url, headed=headed)
        snapshots.append(snapshot)

        if len(snapshots) >= 2 and snapshots[-1].price == snapshots[-2].price:
            return snapshots[-1]

        if attempt < PRICE_CONFIRMATION_ATTEMPTS - 1:
            if len(snapshots) >= 2 and snapshots[-1].price != snapshots[-2].price:
                page_prices = ", ".join(item.price_text for item in snapshots)
                log(
                    "Price confirmation mismatch across fresh loads. "
                    f"Observed so far: {page_prices}. Retrying."
                )
            time.sleep(PRICE_CONFIRMATION_PAUSE_SECONDS)

    price_counts = Counter(snapshot.price for snapshot in snapshots)
    most_common_price, frequency = price_counts.most_common(1)[0]
    if frequency >= 2:
        for snapshot in reversed(snapshots):
            if snapshot.price == most_common_price:
                return snapshot

    observed_prices = ", ".join(snapshot.price_text for snapshot in snapshots)
    raise RuntimeError(
        "Scoot price was inconsistent across fresh page loads. "
        f"Observed: {observed_prices}."
    )


def fetch_trip_price_once(*, search_url: str, headed: bool) -> PriceSnapshot:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not headed)
        context = browser.new_context(locale="en-SG", timezone_id="Asia/Singapore")
        page = context.new_page()

        try:
            page.goto(search_url, wait_until="domcontentloaded", timeout=120_000)
            price_text = wait_for_scoot_price_text(page)
        finally:
            context.close()
            browser.close()

    fetched_at = datetime.now(UTC).isoformat()
    return PriceSnapshot(
        price=extract_price(price_text),
        price_text=price_text.strip(),
        fetched_at=fetched_at,
        search_url=search_url,
    )


def wait_for_scoot_price_text(page, timeout_ms: int = 60_000) -> str:
    started_at = time.time()
    deadline = started_at + (timeout_ms / 1000)
    last_error: Exception | None = None
    latest_text: str | None = None
    last_changed_at: float | None = None

    while time.time() < deadline:
        try:
            scoot_names = page.locator(SCOOT_AIRLINE_SELECTOR)
            prices: list[int] = []
            price_texts: dict[int, str] = {}

            for index in range(scoot_names.count()):
                scoot_name = scoot_names.nth(index)
                if not scoot_name.is_visible():
                    continue

                card = scoot_name.locator(
                    'xpath=ancestor::*[contains(@class, "f-info-content")][1]'
                )
                if card.count() == 0 or not card.is_visible():
                    continue

                price_nodes = card.locator(SCOOT_PRICE_SELECTOR)
                for price_index in range(price_nodes.count()):
                    candidate = price_nodes.nth(price_index)
                    if not candidate.is_visible():
                        continue
                    text = candidate.inner_text(timeout=5_000).strip()
                    if not PRICE_PATTERN.search(text):
                        continue
                    price = extract_price(text)
                    prices.append(price)
                    price_texts[price] = text

            if prices:
                lowest_price = min(prices)
                current_text = price_texts[lowest_price]
                now = time.time()

                if current_text != latest_text:
                    latest_text = current_text
                    last_changed_at = now

                if (
                    latest_text is not None
                    and last_changed_at is not None
                    and now - started_at >= SCOOT_PRICE_MIN_OBSERVATION_SECONDS
                    and now - last_changed_at >= SCOOT_PRICE_SETTLE_SECONDS
                ):
                    return latest_text
        except (PlaywrightTimeoutError, PlaywrightError, ValueError) as exc:
            last_error = exc

        page.wait_for_timeout(1000)

    if latest_text is not None:
        return latest_text

    raise RuntimeError("Scoot price did not become available in time.") from last_error


def telegram_api_request(
    token: str,
    method: str,
    *,
    params: dict[str, Any] | None = None,
    json_payload: dict[str, Any] | None = None,
) -> Any:
    url = f"https://api.telegram.org/bot{token}/{method}"

    if json_payload is None:
        response = requests.get(
            url,
            params=params,
            timeout=TELEGRAM_TIMEOUT_SECONDS,
        )
    else:
        response = requests.post(
            url,
            json=json_payload,
            timeout=TELEGRAM_TIMEOUT_SECONDS,
        )

    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "Telegram API request failed."))
    return data["result"]


def get_bot_info(token: str) -> dict[str, Any]:
    return telegram_api_request(token, "getMe")


def get_telegram_updates(
    token: str,
    *,
    offset: int | None = None,
    timeout: int = 0,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {}
    if offset is not None:
        params["offset"] = offset
    if timeout > 0:
        params["timeout"] = timeout
    return telegram_api_request(token, "getUpdates", params=params)


def extract_chat_id_from_update(update: dict[str, Any]) -> int | None:
    candidates: list[dict[str, Any]] = []

    for key in ("message", "edited_message", "channel_post", "edited_channel_post"):
        if key in update and isinstance(update[key], dict):
            candidates.append(update[key])

    callback_query = update.get("callback_query")
    if isinstance(callback_query, dict):
        message = callback_query.get("message")
        if isinstance(message, dict):
            candidates.append(message)

    for key in ("my_chat_member", "chat_member"):
        value = update.get(key)
        if isinstance(value, dict):
            candidates.append(value)

    for candidate in candidates:
        chat = candidate.get("chat")
        if isinstance(chat, dict) and chat.get("type") == "private":
            chat_id = chat.get("id")
            if isinstance(chat_id, int):
                return chat_id

    return None


def extract_private_message_text(update: dict[str, Any]) -> tuple[int | None, str | None]:
    message_keys = (
        "message",
        "edited_message",
        "channel_post",
        "edited_channel_post",
    )
    for key in message_keys:
        message = update.get(key)
        if not isinstance(message, dict):
            continue
        chat = message.get("chat")
        if not isinstance(chat, dict) or chat.get("type") != "private":
            continue
        chat_id = chat.get("id")
        if not isinstance(chat_id, int):
            continue
        text = message.get("text") or message.get("caption")
        return chat_id, text if isinstance(text, str) else None
    return None, None


def is_start_command(text: str | None, bot_username: str) -> bool:
    if not text:
        return False
    command = text.strip().split(maxsplit=1)[0].lower()
    return command in {
        "/start",
        f"/start@{bot_username.lower()}",
    }


def process_telegram_updates(
    *,
    token: str,
    bot_username: str,
    state: dict[str, Any],
    fallback_chat_id: int | None,
    timeout_seconds: int = 0,
) -> tuple[dict[str, Any], int | None, bool]:
    last_update_id = state.get("telegram_last_update_id")
    offset = last_update_id + 1 if isinstance(last_update_id, int) else None
    updates = get_telegram_updates(token, offset=offset, timeout=timeout_seconds)

    chat_id = fallback_chat_id
    start_requested = False

    for update in updates:
        update_id = update.get("update_id")
        if isinstance(update_id, int):
            last_update_id = update_id

        update_chat_id = extract_chat_id_from_update(update)
        if update_chat_id is not None:
            chat_id = update_chat_id

        message_chat_id, message_text = extract_private_message_text(update)
        if (
            message_chat_id is not None
            and isinstance(chat_id, int)
            and message_chat_id == chat_id
            and is_start_command(message_text, bot_username)
        ):
            start_requested = True

    updated_state = dict(state)
    updated_state["telegram_chat_id"] = chat_id
    updated_state["telegram_last_update_id"] = last_update_id
    return updated_state, chat_id, start_requested


def send_telegram_message(token: str, chat_id: int, text: str) -> None:
    telegram_api_request(
        token,
        "sendMessage",
        json_payload={
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": True,
        },
    )


def build_telegram_message(*, snapshot: PriceSnapshot) -> str:
    return snapshot.price_text


def ensure_token(args: argparse.Namespace) -> str:
    token = args.telegram_token.strip()
    if not token:
        raise RuntimeError(
            "Telegram bot token is missing. Add it to .telegram_bot_config.json "
            "or set TRIP_ALERT_TELEGRAM_TOKEN."
        )
    return token


def persist_bot_config_if_needed(
    config_file: Path,
    *,
    token: str,
    chat_id: int | None,
) -> None:
    persisted_token = None if os.getenv("TRIP_ALERT_TELEGRAM_TOKEN") else token
    current = load_bot_config(config_file)
    if (
        current.get("telegram_bot_token") == persisted_token
        and current.get("telegram_chat_id") == chat_id
    ):
        return
    save_bot_config(config_file, token=persisted_token, chat_id=chat_id)


def check_once(args: argparse.Namespace, state: dict[str, Any]) -> dict[str, Any]:
    token = ensure_token(args)
    bot_info = get_bot_info(token)
    bot_username = bot_info.get("username", "")
    configured_chat_id = args.telegram_chat_id
    if configured_chat_id is None:
        configured_chat_id = state.get("telegram_chat_id")
    if configured_chat_id is None:
        configured_chat_id = load_bot_config(args.config_file).get("telegram_chat_id")

    state, chat_id, start_requested = process_telegram_updates(
        token=token,
        bot_username=bot_username,
        state=state,
        fallback_chat_id=configured_chat_id,
        timeout_seconds=0,
    )
    if isinstance(chat_id, int):
        persist_bot_config_if_needed(args.config_file, token=token, chat_id=chat_id)

    snapshot = fetch_trip_price(
        origin=args.origin,
        destination=args.destination,
        depart_date=args.depart_date,
        return_date=args.return_date,
        headed=args.headed,
    )

    last_telegram_price = state.get("last_telegram_price")

    log(
        "Current Scoot price for "
        f"{args.origin.upper()} -> {args.destination.upper()} "
        f"({args.depart_date} to {args.return_date}) is {snapshot.price_text}."
    )

    updated_state: dict[str, Any] = {
        "origin": args.origin.upper(),
        "destination": args.destination.upper(),
        "depart_date": args.depart_date,
        "return_date": args.return_date,
        "search_url": snapshot.search_url,
        "telegram_chat_id": chat_id,
        "telegram_bot_username": bot_username,
        "last_seen_price": snapshot.price,
        "last_seen_price_text": snapshot.price_text,
        "last_checked_at": snapshot.fetched_at,
        "last_telegram_price": last_telegram_price,
        "last_telegram_sent_at": state.get("last_telegram_sent_at"),
        "telegram_last_update_id": state.get("telegram_last_update_id"),
    }

    if chat_id is None:
        bot_url = f"https://t.me/{bot_username}" if bot_username else "your Telegram bot"
        log(
            "Telegram chat ID is not available yet. "
            f"Open {bot_url}, send any message such as /start, and the monitor "
            "will pick up your chat automatically on the next check."
        )
        return updated_state

    if start_requested:
        log("Received /start on Telegram. Running an immediate initial check.")

    message = build_telegram_message(
        snapshot=snapshot,
    )
    send_telegram_message(token, chat_id, message)
    log(f"Telegram message sent to chat {chat_id}.")

    updated_state["last_telegram_price"] = snapshot.price
    updated_state["last_telegram_sent_at"] = snapshot.fetched_at
    return updated_state


def run_monitor(args: argparse.Namespace) -> int:
    state = load_state(args.state_file)
    token = ensure_token(args)
    bot_info = get_bot_info(token)
    bot_username = bot_info.get("username", "")
    fallback_chat_id = args.telegram_chat_id
    if fallback_chat_id is None:
        fallback_chat_id = state.get("telegram_chat_id")
    if fallback_chat_id is None:
        fallback_chat_id = load_bot_config(args.config_file).get("telegram_chat_id")
    persist_bot_config_if_needed(
        args.config_file,
        token=token,
        chat_id=fallback_chat_id if isinstance(fallback_chat_id, int) else None,
    )
    interval_seconds = max(args.interval_minutes, 1) * 60
    next_price_check_at = time.monotonic()

    while True:
        try:
            timeout_seconds = 0
            if not args.once:
                timeout_seconds = min(
                    30,
                    max(0, int(next_price_check_at - time.monotonic())),
                )

            state, chat_id, start_requested = process_telegram_updates(
                token=token,
                bot_username=bot_username,
                state=state,
                fallback_chat_id=fallback_chat_id,
                timeout_seconds=timeout_seconds,
            )
            fallback_chat_id = chat_id

            if isinstance(chat_id, int):
                persist_bot_config_if_needed(
                    args.config_file,
                    token=token,
                    chat_id=chat_id,
                )

            should_run_check = args.once or start_requested or time.monotonic() >= next_price_check_at

            if should_run_check:
                state = check_once(args, state)
                save_state(args.state_file, state)
                fallback_chat_id = state.get("telegram_chat_id")
                next_price_check_at = time.monotonic() + interval_seconds
        except KeyboardInterrupt:
            log("Stopping monitor.")
            return 0
        except Exception as exc:
            log(f"Check failed: {exc}")
            if args.once:
                return 1

        if args.once:
            return 0

        if not start_requested and time.monotonic() < next_price_check_at:
            remaining_seconds = max(0, int(next_price_check_at - time.monotonic()))
            log(
                "Waiting for the next Telegram /start or periodic check "
                f"({remaining_seconds}s remaining)."
            )


def main() -> int:
    args = parse_args()
    return run_monitor(args)


if __name__ == "__main__":
    raise SystemExit(main())
