#!/usr/bin/env python3
"""
Netflix Tools Telegram Bot (Render-ready)
-----------------------------------------
Wraps run.py's cookie checker, account extractor, and NFToken link generator
for Telegram, with a built-in HTTP health-check server for Render Web Services.
"""

import asyncio
import html
import io
import json
import logging
import os
import re
import threading
import time
import urllib.request
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Set, Tuple

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from run import (
    parse_cookies,
    step1_check_status,
    step2_extract_info,
    step3_generate_links,
)

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("netflix-tools-bot")

MAX_FILE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_ZIP_FILES = 50


def parse_allowed_users() -> Set[int]:
    """Parse ALLOWED_USERS env var (comma-separated Telegram user IDs)."""
    raw = os.environ.get("ALLOWED_USERS", "").strip()
    if not raw:
        return set()
    allowed: Set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            allowed.add(int(part))
    return allowed


ALLOWED_USERS = parse_allowed_users()


def is_authorized(update: Update) -> bool:
    """Return True if ALLOWED_USERS is unset or the sender is in it."""
    if not ALLOWED_USERS:
        return True
    user = update.effective_user
    return user is not None and user.id in ALLOWED_USERS


# =====================================================================
# RENDER HTTP HEALTH-CHECK SERVER
# =====================================================================
class HealthHandler(BaseHTTPRequestHandler):
    """Lightweight HTTP handler so Render Web Services pass port/health checks."""

    def _send_ok(self, include_body: bool = True) -> None:
        body = json.dumps(
            {"status": "ok", "service": "netflix-tools-tg-bot"}
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if include_body:
            self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path in ("/", "/health", "/healthz"):
            self._send_ok(include_body=True)
        else:
            self.send_response(404)
            self.end_headers()

    def do_HEAD(self) -> None:
        if self.path in ("/", "/health", "/healthz"):
            self._send_ok(include_body=False)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        # Silence noisy per-request HTTP access logs
        return


def start_health_server(port: int) -> ThreadingHTTPServer:
    """Start the health-check HTTP server in a daemon thread."""
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Health-check HTTP server listening on 0.0.0.0:%d", port)
    return server


def start_keep_alive() -> None:
    """Periodically ping RENDER_EXTERNAL_URL/health to help prevent free-tier spin-down."""
    base_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if not base_url:
        return

    interval = int(os.environ.get("KEEP_ALIVE_INTERVAL", "600"))
    health_url = f"{base_url}/health"

    def _ping_loop() -> None:
        while True:
            time.sleep(interval)
            try:
                req = urllib.request.Request(health_url, method="GET")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    logger.debug("Keep-alive ping %s -> %d", health_url, resp.status)
            except Exception as exc:
                logger.warning("Keep-alive ping failed: %s", exc)

    threading.Thread(target=_ping_loop, daemon=True).start()
    logger.info("Keep-alive pinger enabled for %s every %ds", health_url, interval)


# =====================================================================
# CORE CHECKER & FORMATTING
# =====================================================================
def check_cookie_content(name: str, content: str) -> Dict[str, Any]:
    """Parse cookies and run Step 1-3 synchronously (run via asyncio.to_thread)."""
    cookies = parse_cookies(content)
    if not cookies:
        return {
            "name": name,
            "active": False,
            "status": "DEAD (No valid cookies parsed)",
            "cookie_count": 0,
        }

    is_active, status_msg, html_text = step1_check_status(cookies)
    if not is_active:
        return {
            "name": name,
            "active": False,
            "status": status_msg,
            "cookie_count": len(cookies),
        }

    info = step2_extract_info(html_text)
    links: Optional[Dict[str, str]] = None
    expiry = "Unknown"
    link_error: Optional[str] = None
    try:
        links, expiry = step3_generate_links(cookies)
    except Exception as exc:
        link_error = str(exc)

    return {
        "name": name,
        "active": True,
        "status": status_msg,
        "cookie_count": len(cookies),
        "info": info,
        "links": links,
        "expiry": expiry,
        "link_error": link_error,
    }


def format_result_message(
    result: Dict[str, Any],
) -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    """Format a single check result as Telegram HTML + optional link buttons."""
    esc = html.escape
    name = esc(result["name"])

    if not result["active"]:
        text = (
            f"🔴 <b>DEAD COOKIE</b>\n"
            f"📄 <b>File:</b> <code>{name}</code>\n"
            f"🍪 <b>Parsed:</b> {result['cookie_count']} cookie(s)\n"
            f"❌ <b>Reason:</b> <code>{esc(result['status'])}</code>"
        )
        return text, None

    info = result["info"]
    lines = [
        f"🟢 <b>ACTIVE NETFLIX ACCOUNT</b>",
        f"📄 <b>Source:</b> <code>{name}</code>",
        "",
        f"👤 <b>Holder:</b> {esc(str(info['name']))}",
        f"📧 <b>Email:</b> <code>{esc(str(info['email']))}</code>",
        f"📱 <b>Phone:</b> <code>{esc(str(info['phone']))}</code>",
        f"🌍 <b>Country:</b> {esc(str(info['country']))}",
        f"📅 <b>Member Since:</b> {esc(str(info['member_since']))}",
        f"✅ <b>Status:</b> {esc(str(info['membership_status']))}",
        f"🎬 <b>Plan:</b> {esc(str(info['plan_name']))} ({esc(str(info['quality']))})",
        f"💳 <b>Next Billing:</b> {esc(str(info['billing_date']))}",
    ]

    if info.get("payment_methods"):
        pms = ", ".join(str(p) for p in info["payment_methods"])
        lines.append(f"💰 <b>Payment:</b> {esc(pms)}")

    if info.get("extra_members_max", 0) > 0:
        lines.append(
            f"👥 <b>Extra Members:</b> {info['extra_members_used']} / {info['extra_members_max']}"
        )

    profiles = info.get("profiles") or []
    if profiles:
        prof_parts = []
        for p in profiles[:8]:
            badges = []
            if p.get("is_owner"):
                badges.append("Owner")
            if p.get("is_kids"):
                badges.append("Kids")
            if p.get("is_locked"):
                badges.append("Locked")
            badge_str = f" [{', '.join(badges)}]" if badges else ""
            prof_parts.append(f"{esc(str(p['name']))}{badge_str}")
        if len(profiles) > 8:
            prof_parts.append(f"... +{len(profiles) - 8} more")
        lines.append(f"🎭 <b>Profiles ({len(profiles)}):</b> " + ", ".join(prof_parts))

    keyboard: Optional[InlineKeyboardMarkup] = None
    links = result.get("links")
    if links:
        lines.extend(
            [
                "",
                f"🔑 <b>Auto-Login Links (NFToken)</b>",
                f"⏳ <b>Expires:</b> <code>{esc(str(result['expiry']))}</code>",
                f"🖥 <b>PC:</b> <code>{esc(links['PC / Browser'])}</code>",
                f"📺 <b>TV:</b> <code>{esc(links['Smart TV'])}</code>",
                f"📲 <b>Mobile:</b> <code>{esc(links['Mobile App'])}</code>",
            ]
        )
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🖥 Open PC", url=links["PC / Browser"]),
                    InlineKeyboardButton("📺 Open TV", url=links["Smart TV"]),
                ],
                [
                    InlineKeyboardButton("📲 Open Mobile", url=links["Mobile App"]),
                ],
            ]
        )
    elif result.get("link_error"):
        lines.append("")
        lines.append(
            f"⚠️ <b>Link Error:</b> <code>{esc(str(result['link_error']))}</code>"
        )

    msg = "\n".join(lines)
    if len(msg) > 4000:
        msg = msg[:3990] + "\n..."
    return msg, keyboard


def build_batch_report(results: List[Dict[str, Any]]) -> bytes:
    """Create a plain-text report for batch ZIP checks."""
    out: List[str] = []
    ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
    out.append(f"NETFLIX TOOLS BATCH REPORT ({ts})")
    out.append("=" * 65 + "\n")

    for res in results:
        if not res["active"]:
            out.append(f"[DEAD] {res['name']} -> {res['status']}")
            continue

        info = res["info"]
        out.append("=" * 65)
        out.append(f"[ACTIVE] {res['name']}")
        out.append(f"Holder:       {info['name']}")
        out.append(f"Email:        {info['email']}")
        out.append(f"Phone:        {info['phone']}")
        out.append(f"Country:      {info['country']}")
        out.append(f"Status:       {info['membership_status']}")
        out.append(f"Plan:         {info['plan_name']} ({info['quality']})")
        out.append(f"Next Billing: {info['billing_date']}")
        if res.get("links"):
            out.append(f"Token Expiry: {res['expiry']}")
            out.append(f"PC / Browser: {res['links']['PC / Browser']}")
            out.append(f"Smart TV:     {res['links']['Smart TV']}")
            out.append(f"Mobile App:   {res['links']['Mobile App']}")
        elif res.get("link_error"):
            out.append(f"Link Error:   {res['link_error']}")
        out.append("=" * 65 + "\n")

    return "\n".join(out).encode("utf-8")


# =====================================================================
# ANIMATED CUSTOM EMOJI IDS (from Statet pack) & REPLY KEYBOARD MENU
# =====================================================================
EMOJI_NETFLIX = "6026351531656223022"   # 🎥
EMOJI_SPOTIFY = "6026256492619895014"   # 🎵
EMOJI_CHATGPT = "6026243612012974483"   # 🧠
EMOJI_LOVABLE = "6026236216079290036"   # 💜
EMOJI_TELEGRAM = "6023974774064026637"  # 🛩
EMOJI_COOKIE = "5782979086729089520"    # 🍪
EMOJI_SPARKLE = "6026162407066309019"   # ✨
EMOJI_BOLT = "6026367225466720832"      # 🌩
EMOJI_CROWN = "6026292029179301727"     # 👑
EMOJI_ONLINE = "6025904064783454041"    # 🟢
EMOJI_CHECK = "6023911066814125057"     # ✅
EMOJI_DIAMOND = "6023832365833392885"   # 💎
EMOJI_CROSS = "6032903688949862892"     # ❌
EMOJI_CHART = "6032808241891644148"     # 📊
EMOJI_BELL = "6032629094510760660"      # 🔔
EMOJI_ARROW = "6026034017608930629"     # 🔻


def tg_emoji(emoji_id: str, fallback: str) -> str:
    """Render an animated Telegram custom emoji tag with a standard fallback."""
    return f'<tg-emoji emoji-id="{emoji_id}">{html.escape(fallback)}</tg-emoji>'


BTN_NETFLIX = "Netflix"
BTN_SPOTIFY = "Spotify"
BTN_CHATGPT = "ChatGPT"
BTN_LOVABLE = "Lovable"
BTN_TELEGRAM = "Telegram"

MAIN_MENU_KEYBOARD = ReplyKeyboardMarkup(
    [
        [
            KeyboardButton(BTN_NETFLIX, style="danger", icon_custom_emoji_id=EMOJI_NETFLIX),
            KeyboardButton(BTN_SPOTIFY, style="success", icon_custom_emoji_id=EMOJI_SPOTIFY),
        ],
        [
            KeyboardButton(BTN_CHATGPT, style="success", icon_custom_emoji_id=EMOJI_CHATGPT),
            KeyboardButton(BTN_LOVABLE, style="primary", icon_custom_emoji_id=EMOJI_LOVABLE),
        ],
        [
            KeyboardButton(BTN_TELEGRAM, style="primary", icon_custom_emoji_id=EMOJI_TELEGRAM),
        ],
    ],
    resize_keyboard=True,
    is_persistent=True,
)


# =====================================================================
# ANIMATED PROGRESS & WELCOME HELPERS
# =====================================================================
SPINNER_FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]


def render_progress_bar(done: int, total: int, width: int = 10) -> str:
    """Render an ASCII block progress bar like [███░░░░░░░]."""
    if total <= 0:
        return "[" + ("░" * width) + "]"
    filled = max(0, min(width, int((done / total) * width)))
    return "[" + ("█" * filled) + ("░" * (width - filled)) + "]"


def format_bulk_progress(
    frame: str,
    done: int,
    total: int,
    working: int,
    premium: int,
    dead: int,
    completed: bool = False,
) -> str:
    """Format the animated bulk-checker progress card."""
    pct = int((done / total) * 100) if total > 0 else 0
    bar = render_progress_bar(done, total, width=10)
    header = (
        f"{tg_emoji(EMOJI_CHECK, '✅')} <b>NETFLIX SILENT BULK CHECKER — DONE</b> {tg_emoji(EMOJI_COOKIE, '🍪')}"
        if completed
        else f"{frame} <b>NETFLIX SILENT BULK CHECKER</b> {tg_emoji(EMOJI_NETFLIX, '🎬')}"
    )
    return (
        f"{header}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"{tg_emoji(EMOJI_BOLT, '⚡')} <b>Progress:</b> {done}/{total} ({pct}%)\n"
        f"<code>{bar}</code>\n\n"
        f"{tg_emoji(EMOJI_CHECK, '✅')} <b>Working:</b> {working}\n"
        f"{tg_emoji(EMOJI_DIAMOND, '💎')} <b>Premium:</b> {premium}\n"
        f"{tg_emoji(EMOJI_CROSS, '❌')} <b>Dead:</b> {dead}"
    )


async def run_with_spinner(status_msg: Any, label: str, name: str, content: str) -> Dict[str, Any]:
    """Run check_cookie_content in a background thread while animating status_msg."""
    task = asyncio.create_task(asyncio.to_thread(check_cookie_content, name, content))
    step = 0
    while not task.done():
        frame = SPINNER_FRAMES[step % len(SPINNER_FRAMES)]
        bar = render_progress_bar((step % 9) + 1, 10, width=10)
        text = (
            f"{frame} <b>{html.escape(label)}</b> {tg_emoji(EMOJI_NETFLIX, '🎬')}\n"
            f"━━━━━━━━━━━━━━━━━━━━━\n"
            f"{tg_emoji(EMOJI_BOLT, '⚡')} <b>Target:</b> <code>{html.escape(name)}</code>\n"
            f"<code>{bar}</code>"
        )
        try:
            await status_msg.edit_text(text, parse_mode=ParseMode.HTML)
        except Exception:
            pass
        step += 1
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=0.8)
        except asyncio.TimeoutError:
            continue
    return await task


# =====================================================================
# TELEGRAM HANDLERS
# =====================================================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await update.effective_message.reply_text("⛔ You are not authorized to use this bot.")
        return

    user = update.effective_user
    first_name = html.escape(user.first_name) if user and user.first_name else "there"

    text = (
        f"{tg_emoji(EMOJI_NETFLIX, '🎬')} <b>Welcome to 127HUB Checker Bot, {first_name}!</b> {tg_emoji(EMOJI_COOKIE, '🍪')}\n\n"
        f"{tg_emoji(EMOJI_SPARKLE, '✨')} <i>Premium high-speed OTT checking &amp; token generation ecosystem!</i>\n\n"
        f"{tg_emoji(EMOJI_CROWN, '👑')} <b>Supported Ecosystem Services:</b>\n"
        f"• {tg_emoji(EMOJI_NETFLIX, '🎬')} <b>Netflix:</b> Silent Bulk, Smart TV Code Login &amp; Auto-Token Links\n"
        f"• {tg_emoji(EMOJI_SPOTIFY, '🎵')} <b>Spotify:</b> Premium Account &amp; Family Slot Checker\n"
        f"• {tg_emoji(EMOJI_CHATGPT, '🧠')} <b>ChatGPT:</b> Plus / Team / API Session Checker\n"
        f"• {tg_emoji(EMOJI_LOVABLE, '💜')} <b>Lovable:</b> Account &amp; Credit Balance Checker\n"
        f"• {tg_emoji(EMOJI_TELEGRAM, '🛩')} <b>Telegram:</b> Bot Status, Live Health &amp; Quick Tools\n"
        f"• {tg_emoji(EMOJI_BOLT, '⚡')} <b>Auto Login Tokens:</b> 1-Click Multi-device instant browser links!\n\n"
        f"{tg_emoji(EMOJI_CHART, '📊')} <b>System Status:</b> Online &amp; Ready {tg_emoji(EMOJI_ONLINE, '🟢')}\n"
        f"{tg_emoji(EMOJI_BELL, '🔔')} <b>Updates Channel:</b> @lusufer127 | <b>Owner:</b> @lusuferr\n\n"
        f"{tg_emoji(EMOJI_ARROW, '🔻')} <b>Select a platform from the menu below to get started:</b>"
    )
    await update.effective_message.reply_text(
        text, parse_mode=ParseMode.HTML, reply_markup=MAIN_MENU_KEYBOARD
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await update.effective_message.reply_text("⛔ You are not authorized to use this bot.")
        return

    text = (
        "📖 <b>How to Use</b>\n\n"
        "1. <b>Single Cookie:</b> Send a <code>.txt</code>/<code>.json</code> file or paste cookies directly.\n"
        "2. <b>Batch Check:</b> Zip up to 50 cookie files into a <code>.zip</code> and send it.\n\n"
        "<b>Accepted Cookie Formats:</b>\n"
        "• <b>JSON</b> (Cookie-Editor / EditThisCookie export)\n"
        "• <b>Netscape</b> (tab-separated)\n"
        "• <b>Header / key=value</b> (<code>NetflixId=...; SecureNetflixId=...</code>)"
    )
    await update.effective_message.reply_text(
        text, parse_mode=ParseMode.HTML, reply_markup=MAIN_MENU_KEYBOARD
    )


async def cmd_ping(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await update.effective_message.reply_text("⛔ You are not authorized to use this bot.")
        return
    await update.effective_message.reply_text("🏓 Pong! Bot is online.")


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await update.effective_message.reply_text("⛔ You are not authorized to use this bot.")
        return

    message = update.effective_message
    doc = message.document
    if doc is None:
        return

    filename = doc.file_name or "cookies.txt"
    lower_name = filename.lower()

    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        await message.reply_text("❌ File is too large (max 5 MB).")
        return

    if not lower_name.endswith((".txt", ".json", ".zip", ".cookies")):
        await message.reply_text(
            "⚠️ Unsupported file type. Please send a <code>.txt</code>, <code>.json</code>, or <code>.zip</code> file.",
            parse_mode=ParseMode.HTML,
        )
        return

    status_msg = await message.reply_text(
        f"{SPINNER_FRAMES[0]} <b>NETFLIX SILENT CHECKER</b> 🍿\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"⚡ <b>Target:</b> <code>{html.escape(filename)}</code>\n"
        f"<code>{render_progress_bar(1, 10)}</code>",
        parse_mode=ParseMode.HTML,
    )

    tg_file = await doc.get_file()
    buf = io.BytesIO()
    await tg_file.download_to_memory(out=buf)
    raw_bytes = buf.getvalue()

    if lower_name.endswith(".zip"):
        await _process_zip_upload(status_msg, message, filename, raw_bytes)
        return

    content = raw_bytes.decode("utf-8-sig", errors="replace")
    result = await run_with_spinner(status_msg, "NETFLIX SILENT CHECKER", filename, content)
    reply_text, keyboard = format_result_message(result)
    await status_msg.edit_text(
        reply_text,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
        disable_web_page_preview=True,
    )


async def _process_zip_upload(status_msg: Any, message: Any, filename: str, raw_bytes: bytes) -> None:
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile:
        await status_msg.edit_text("❌ Invalid or corrupted ZIP archive.")
        return

    entries: List[Tuple[str, str]] = []
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            base = os.path.basename(info.filename)
            if not base or base.startswith(".") or "__MACOSX" in info.filename:
                continue
            if not base.lower().endswith((".txt", ".json", ".cookies")):
                continue
            if info.file_size > MAX_FILE_BYTES:
                continue
            content = zf.read(info.filename).decode("utf-8-sig", errors="replace")
            entries.append((base, content))
            if len(entries) >= MAX_ZIP_FILES:
                break

    if not entries:
        await status_msg.edit_text("⚠️ No <code>.txt</code> or <code>.json</code> cookie files found inside the ZIP.", parse_mode=ParseMode.HTML)
        return

    total = len(entries)
    results: List[Dict[str, Any]] = []
    working_count = 0
    premium_count = 0
    dead_count = 0

    for idx, (entry_name, content) in enumerate(entries, 1):
        frame = SPINNER_FRAMES[(idx - 1) % len(SPINNER_FRAMES)]
        if idx == 1 or idx % 2 == 0 or idx == total:
            try:
                await status_msg.edit_text(
                    format_bulk_progress(
                        frame=frame,
                        done=idx - 1,
                        total=total,
                        working=working_count,
                        premium=premium_count,
                        dead=dead_count,
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        res = await asyncio.to_thread(check_cookie_content, entry_name, content)
        results.append(res)
        if res["active"]:
            working_count += 1
            info = res.get("info") or {}
            plan_str = f"{info.get('plan_name', '')} {info.get('quality', '')}".lower()
            if "premium" in plan_str or "4k" in plan_str or "ultra" in plan_str:
                premium_count += 1
            msg_text, keyboard = format_result_message(res)
            await message.reply_text(
                msg_text,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
                disable_web_page_preview=True,
            )
        else:
            dead_count += 1

    await status_msg.edit_text(
        format_bulk_progress(
            frame="✅",
            done=total,
            total=total,
            working=working_count,
            premium=premium_count,
            dead=dead_count,
            completed=True,
        ),
        parse_mode=ParseMode.HTML,
    )

    report_bytes = build_batch_report(results)
    report_io = io.BytesIO(report_bytes)
    report_io.name = f"report_{os.path.splitext(filename)[0]}.txt"
    await message.reply_document(document=report_io, caption="📄 Full batch check report")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await update.effective_message.reply_text("⛔ You are not authorized to use this bot.")
        return

    message = update.effective_message
    text = (message.text or "").strip()
    if not text:
        return

    menu_responses = {
        BTN_NETFLIX: (
            "🎬 <b>Netflix Checker</b>\n\n"
            "Send a <code>.txt</code>, <code>.json</code>, or <code>.zip</code> cookie file, "
            "or paste your Netflix cookies directly in chat to check status, account info, "
            "and generate PC/TV/Mobile auto-login links."
        ),
        BTN_SPOTIFY: (
            "🎧 <b>Spotify</b>\n\n"
            "Spotify tools are coming soon! Meanwhile, you can use <b>🎬 Netflix</b> to check Netflix cookies."
        ),
        BTN_CHATGPT: (
            "🤖 <b>ChatGPT</b>\n\n"
            "ChatGPT tools are coming soon! Meanwhile, you can use <b>🎬 Netflix</b> to check Netflix cookies."
        ),
        BTN_LOVABLE: (
            "💜 <b>Lovable</b>\n\n"
            "Lovable tools are coming soon! Meanwhile, you can use <b>🎬 Netflix</b> to check Netflix cookies."
        ),
        BTN_TELEGRAM: (
            "✈️ <b>Telegram Bot Status</b>\n\n"
            "🟢 Bot is online and ready.\n"
            "Use /start to refresh the menu, /help for supported cookie formats, or /ping to test latency."
        ),
    }

    if text in menu_responses:
        await message.reply_text(
            menu_responses[text],
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_MENU_KEYBOARD,
        )
        return

    # Extract custom_emoji IDs if the user sent animated/custom emojis
    custom_entities = [
        e for e in (message.entities or []) if e.type == "custom_emoji" and e.custom_emoji_id
    ]
    if custom_entities:
        lines = ["✨ <b>Detected Custom Emoji IDs:</b>", ""]
        for ent in custom_entities:
            glyph = text[ent.offset : ent.offset + ent.length] or "⭐️"
            eid = html.escape(ent.custom_emoji_id)
            lines.append(
                f"<tg-emoji emoji-id=\"{eid}\">{html.escape(glyph)}</tg-emoji> → <code>{eid}</code>"
            )
        await message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        return

    # Extract custom_emoji IDs from a t.me/addemoji/<pack> link
    pack_match = re.search(r"t\.me/addemoji/([A-Za-z0-9_]+)", text)
    if pack_match:
        pack_name = pack_match.group(1)
        try:
            sticker_set = await context.bot.get_sticker_set(pack_name)
            lines = [f"📦 <b>Emoji Pack:</b> <code>{html.escape(pack_name)}</code>", ""]
            for s in sticker_set.stickers[:40]:
                if s.custom_emoji_id:
                    glyph = html.escape(s.emoji or "⭐️")
                    eid = html.escape(s.custom_emoji_id)
                    lines.append(f"<tg-emoji emoji-id=\"{eid}\">{glyph}</tg-emoji> → <code>{eid}</code>")
            if len(sticker_set.stickers) > 40:
                lines.append(f"\n<i>...and {len(sticker_set.stickers) - 40} more</i>")
            await message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        except Exception as exc:
            await message.reply_text(f"❌ Could not read pack <code>{html.escape(pack_name)}</code>: {html.escape(str(exc))}", parse_mode=ParseMode.HTML)
        return

    cookies = parse_cookies(text)
    if not cookies or ("NetflixId" not in cookies and "SecureNetflixId" not in cookies):
        await message.reply_text(
            "⚠️ No valid Netflix cookies detected.\n"
            "Send a <code>.txt</code>/<code>.json</code> cookie file, or paste text containing <code>NetflixId</code>.",
            parse_mode=ParseMode.HTML,
        )
        return

    status_msg = await message.reply_text(
        f"{SPINNER_FRAMES[0]} <b>NETFLIX SILENT CHECKER</b> 🍿\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"⚡ <b>Target:</b> <code>pasted_cookies.txt</code>\n"
        f"<code>{render_progress_bar(1, 10)}</code>",
        parse_mode=ParseMode.HTML,
    )
    result = await run_with_spinner(status_msg, "NETFLIX SILENT CHECKER", "pasted_cookies.txt", text)
    reply_text, keyboard = format_result_message(result)
    await status_msg.edit_text(
        reply_text,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
        disable_web_page_preview=True,
    )


def main() -> None:
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        logger.error("BOT_TOKEN environment variable is not set!")
        raise SystemExit(1)

    port = int(os.environ.get("PORT", "10000"))
    start_health_server(port)
    start_keep_alive()

    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("ping", cmd_ping))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    logger.info("Starting Telegram bot in polling mode...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
