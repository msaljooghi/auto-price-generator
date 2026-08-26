# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Persian-language cigarette price list poster generator for "ایران دخان" (Iran Dokhan). Generates branded price list images from JSON data by rendering an HTML template through headless Chrome. Includes both a manual generation script and a Telegram bot for price management.

## Key Commands

### Generate poster manually
```bash
python generate_poster.py
```

### Run Telegram bot
```bash
python automation_bot.py
```

**Note**: The bot requires Chrome/Chromium installed. On systems without Chrome (like PythonAnywhere), generate posters locally and upload the PNG.

## Architecture

### Data Flow
1. Price data lives in `cigarette_prices.json` (array of `{item, price_thousands_toman}`)
2. `poster.py` loads prices, injects them into `irandokhan_final.html` template with current Persian date
3. Fonts are embedded as base64 data URIs to avoid CORS issues in headless Chrome
4. Chrome renders the HTML to `price_list_poster.png` at 950×1350px

### Core Module: `poster.py`

Shared logic between manual script and bot to avoid duplication. Key functions:

- **`load_prices()` / `save_prices(data)`**: Atomic JSON operations with file locking
- **`render_html()`**: Injects prices and date into template, embeds fonts, returns warnings for mismatches
- **`generate_poster()`**: Full pipeline returning `(image_path, warnings)`
- **`generate_poster_bytes()`**: Same but returns image bytes for Telegram upload
- **`item_token(name)`**: Stable CRC32-based item identifier to survive list reordering

Price matching uses BeautifulSoup to find `<tr>` rows and update the second `<td>`. Warns when template/JSON have mismatched items.

### Telegram Bot: `automation_bot.py`

- **Admin-only**: User IDs in `ADMIN_IDS` constant
- **Three input surfaces, deliberately split**:
  - *Command menu* (the blue **Menu** button next to the input box) = the six slash commands, registered via `setMyCommands`.
  - *Reply keyboard* (bottom of screen) = menu navigation. Changes per menu.
  - *Inline keyboard* (in-message) = item list pagination and item selection only.
- **Paginated UI**: Inline keyboard with 12 items per page
- **Item tokens**: Each callback includes CRC32 token to prevent updating wrong item if list order changes mid-edit
- **Thread safety**: `LOCK` from `poster.py` guards concurrent price updates and image generation; `_STATE_LOCK` guards the per-chat menu state
- **Proxy auto-detection**: `_detect_proxy()` returns the PythonAnywhere proxy only when `PYTHONANYWHERE_DOMAIN`/`PYTHONANYWHERE_SITE` is in the environment, otherwise a direct connection. Retry counts follow: 10 attempts behind a shared proxy, 3 on a direct link (where heavy retrying only delays the real error). `BOT_PROXY` overrides everything — `none`/`direct`/`off` force direct, `env` uses `HTTPS_PROXY`, any URL is used as-is. One file runs on both a plain Linux VPS and PythonAnywhere; there is deliberately no second copy of the bot to keep in sync.

#### Menu state machine

Per-chat state lives in `_CHAT_STATE` (`{chat_id: {'menu', 'page'}}`). Four menus, each with its own reply keyboard defined in `MENU_ROWS`:

| Menu | Buttons |
|---|---|
| `MENU_MAIN` | آپدیت قیمت‌ها از API / تغییر قیمت / انتشار پوستر / پیش‌نمایش / راهنما |
| `MENU_ITEMS` | آپدیت قیمت‌ها از API / پیش‌نمایش / انتشار پوستر / بازگشت |
| `MENU_PRICE` | ناموجود / بازگشت / لغو |
| `MENU_PUBLISH` | تایید و انتشار / پیش‌نمایش / بازگشت |

`BACK_TARGET` maps each menu to its parent, so بازگشت walks up one level (price → items → main).

**Critical constraint — why `route_button()` and `route_command()` are called twice**: in telebot, `process_new_messages` runs `_notify_next_handlers` *before* `_notify_command_handlers`, and pops handled messages off the list. So while a `register_next_step_handler_by_chat_id` is armed (i.e. the bot is waiting for a price), **no `@bot.message_handler` fires at all — not even command handlers**. Reply-keyboard buttons and Menu-button commands both arrive as ordinary text messages, so they land in `process_new_price`. That function must therefore call `route_button()` and `route_command()` itself before trying to parse the text as a price. Any new reply-keyboard button must be added to `NAV_BUTTONS`, and any new command to `COMMAND_ACTIONS`, or it will be misread as a price.

#### Command menu (the blue **Menu** button)

`BOT_COMMANDS` is the single list of `(command, description)` pairs Telegram shows when the admin taps **Menu** next to the input box — so commands are picked from a list instead of typed. `register_commands()` runs once at startup (after `check_connection()`), and `register_chat_commands()` runs again on every `/start` because Telegram rejects `setMyCommands` for a chat that has never been opened.

Scoping is deliberate: the full list is registered per-admin with `BotCommandScopeChat`, and `BotCommandScopeDefault` is set to an **empty** list so non-admins see no commands they cannot run. `set_chat_menu_button(…, MenuButtonCommands())` guarantees the button opens the command list rather than a web app.

`COMMAND_ACTIONS` maps each command name to a `f(chat_id)` function; both the `@bot.message_handler(commands=[…])` handlers and `route_command()` dispatch through it, so a command behaves identically no matter which path delivers it. Adding a command means touching `BOT_COMMANDS`, `COMMAND_ACTIONS`, and a handler — all three, or the Menu list will advertise something that does nothing.


Changing the bottom keyboard requires **sending a new message** — `edit_message_reply_markup` only affects inline keyboards. `switch_menu()` handles this; `show_items_menu()` skips the extra message when the menu hasn't actually changed, to avoid chat noise.

**`is_persistent` must stay `False` in `keyboard_for()`.** Telegram's docs: *"Defaults to false, in which case the custom keyboard can be hidden and opened with a keyboard icon."* That icon — grid ⊞ when collapsed, chevron ⌄ when open — is the only way to collapse the reply keyboard, and it is also what makes Android's back button close the keyboard instead of leaving the chat. Setting `is_persistent=True` removes both. Do not reach for `one_time_keyboard` as a substitute: it collapses the keyboard after *every* button press, which in a menu-driven bot means reopening it after each selection.

Bot workflow: `/start` → main menu → تغییر قیمت → pick item from inline list → send new price → auto-returns to list → انتشار پوستر → تایید و انتشار → posts to channel.

`/start` and `/help` are separate handlers: `/start` shows the welcome plus main menu, `/help` shows `HELP_TITLE`. They were one handler before the Menu list existed, which made the `/help` entry misleading.

**Publishing requires confirmation.** `/publish` and the انتشار پوستر button both open a confirm menu rather than publishing immediately, since posting to a public channel is not reversible. Only تایید و انتشار actually sends. پیش‌نمایش renders the poster and sends it to the admin's own chat instead.

The `cancel_update` and `back_` callback branches are no longer generated by any current keyboard — they remain only so messages sent before the menu rework still respond instead of erroring.


### Price Sync: `prices_api.py`

Fetches live prices from the Hesabfa API (`api.hesabfa.com/v1/item/getItems`) and rewrites `cigarette_prices.json`. Replaces the two standalone scripts `get_prices_api.py` + `update_prices.py`, which are kept on disk for reference but no longer used by the bot.

- **Join key is `Code`**, not the Persian item name. Rows in `cigarette_prices.json` carry an optional `"Code"` field; rows without one are skipped and stay manual (currently the 5 «جور» blend rows, which are averages, not real SKUs).
- **`SellPrice` is rials, divided by 1000** to get the `price_thousands_toman` the poster shows.
- `update_prices_from_api()` returns a summary dict — `updated` (name, old, new), `unchanged`, `no_code`, `not_in_api`, `total` — which the bot renders as a Telegram report.
- Writes go through `poster.save_prices()` under `poster.LOCK`, so a sync can't interleave with a manual price edit or a poster render. Nothing is written when no price changed.
- API errors, non-`Success` responses, and missing/zero `SellPrice` are all handled and reported rather than raising.

**Why not just call the old scripts**: `update_prices.py` indexed the price file by `Code` into a dict, so every row lacking a `Code` collapsed onto the single `None` key and all but the last were silently dropped — 4 rows lost per run. It also crashed on `SellPrice // 1000` when an item was absent from the API response. `prices_api.py` iterates the list in place instead, so row count is invariant.

### Chrome Rendering

`poster.py` handles Chrome discovery and invocation:
- Tries `--headless=new` (Chrome 109+) then falls back to `--headless` for older versions
- Uses `--no-sandbox`, `--disable-dev-shm-usage` for containerized/restricted environments
- Temporary profile per render to avoid lock contention
- 90-second timeout with actionable error messages

**Font embedding**: Fonts in `fonts/` are read and embedded as `data:font/ttf;base64,...` in a `<style>` tag appended to `<head>`. This bypasses Chrome's CORS restrictions on `file://` font loading and ensures consistent output across systems.

## Important Constants

### Bot Configuration (`automation_bot.py`)
- `BOT_TOKEN`: Telegram bot token (currently exposed in code—consider env var)
- `CHANNEL_ID`: Target channel for `/publish`
- `ADMIN_IDS`: Set of authorized user IDs
- `PROXY`: computed by `_detect_proxy()` at import, not hand-edited. Override with the `BOT_PROXY` env var (`none` / `env` / a proxy URL).

### Template Matching
Template expects specific Persian item names in `<td>` cells. If adding items:
1. Update `cigarette_prices.json` with exact name
2. Add matching `<tr><td>نام</td><td>قیمت</td></tr>` in `irandokhan_final.html`

`render_html()` warns about mismatches but continues with stale/missing data.

## Persian-Specific Details

- **Calendar**: Uses `jdatetime` for Shamsi date calculation (Iran timezone: UTC+3:30 fixed, no DST since 2022)
- **Digits**: All numbers converted to Persian digits (۰-۹) via `to_persian_digits()`
- **RTL layout**: HTML uses `dir="rtl"` and `lang="fa"`
- **Font**: Peyda family (SemiBold/Bold/Black weights) embedded from `fonts/` directory

## Dependencies

- `beautifulsoup4`: Template manipulation
- `jdatetime`: Persian calendar
- `requests`, `pyTelegramBotAPI`: Bot
- `urllib3`: Retry logic
- Chrome/Chromium: Required for rendering (not a Python dependency)

## Common Modifications

### Adding a new cigarette brand
1. Add entries to `cigarette_prices.json`
2. Add table rows in appropriate column in `irandokhan_final.html`
3. Test with `python generate_poster.py` and check warnings

### Changing poster layout
Edit `irandokhan_final.html`. Colors, fonts, and spacing are all in embedded `<style>`. Keep:
- Date spans with `class="date-sub"` (first = weekday, second = date)
- Price cells as second `<td>` in each `<tr>`

### Deployment to restricted environments
If direct Chrome access fails, set `PROXY` in `automation_bot.py`. For PythonAnywhere specifically, the current retry configuration (10 attempts, backoff 0.8, max 5s) handles typical 503 proxy errors.

### Running on a plain Linux server (VPS)
No proxy is needed and none is set — `_detect_proxy()` returns `None` unless PythonAnywhere env vars are present. Install Chromium so the poster can render (`sudo apt install chromium-browser`) plus the Python deps, then run `python automation_bot.py` (ideally under systemd or `screen`/`tmux` so it survives logout). Unlike PythonAnywhere, a normal VPS has open outbound network, so the `/sync` API update works without whitelisting.
