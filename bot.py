from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Optional

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import (
    ALLOWED_EXTENSIONS,
    ALLOWED_TELEGRAM_USER_IDS,
    TELEGRAM_BOT_TOKEN,
    UPLOAD_DIR,
)
from printer import print_file, print_text

logger = logging.getLogger(__name__)


def _is_authorized(update: Update) -> bool:
    if not ALLOWED_TELEGRAM_USER_IDS:
        return True
    user = update.effective_user
    return bool(user and user.id in ALLOWED_TELEGRAM_USER_IDS)


def _parse_copies(caption: Optional[str]) -> int:
    if not caption:
        return 1
    cleaned = caption.strip()
    if cleaned.isdigit():
        return max(1, min(int(cleaned), 20))
    return 1


async def _reject_unauthorized(update: Update) -> None:
    user = update.effective_user
    uid = user.id if user else "unknown"
    logger.warning("Unauthorized Telegram print attempt from user_id=%s", uid)
    if update.message:
        await update.message.reply_text(
            f"Sorry, you are not authorized to use this printer.\nYour Telegram ID is: {uid}"
        )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    user = update.effective_user
    uid = user.id if user else "unknown"
    logger.info("Telegram /start from user_id=%s", uid)
    if not _is_authorized(update):
        await update.message.reply_text(
            f"Hi! Ask the owner to add your Telegram ID ({uid}) to ALLOWED_TELEGRAM_USER_IDS."
        )
        return

    await update.message.reply_text(
        "Home Printer Ready!\n\n"
        "Just send me:\n"
        "- A PDF or document\n"
        "- A photo\n"
        "- Or a text message\n\n"
        "Tip: Add a number (like 2) as the caption to print multiple copies.\n"
        f"Your Telegram ID: {uid}"
    )


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not _is_authorized(update):
        await _reject_unauthorized(update)
        return

    doc = update.message.document
    if not doc:
        return

    orig_name = doc.file_name or "document.pdf"
    ext = Path(orig_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        await update.message.reply_text(
            f"Cannot print '{ext}' files yet.\nSupported: PDF, PNG, JPG, TXT."
        )
        return

    copies = _parse_copies(update.message.caption)
    status_msg = await update.message.reply_text("Sending to printer...")

    dest = UPLOAD_DIR / f"tg_{uuid.uuid4().hex[:8]}{ext}"
    try:
        tg_file = await context.bot.get_file(doc.file_id)
        await tg_file.download_to_drive(custom_path=str(dest))
        job = await asyncio.to_thread(
            print_file, dest, copies=copies, source="telegram", display_name=orig_name
        )
        await status_msg.edit_text(f"Printed '{orig_name}' ({job.copies}x)!")
    except Exception as exc:
        await status_msg.edit_text(f"Print failed: {exc}")


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not _is_authorized(update):
        await _reject_unauthorized(update)
        return

    photos = update.message.photo
    if not photos:
        return

    largest = photos[-1]
    copies = _parse_copies(update.message.caption)
    status_msg = await update.message.reply_text("Sending photo to printer...")

    dest = UPLOAD_DIR / f"tg_photo_{uuid.uuid4().hex[:8]}.jpg"
    try:
        tg_file = await context.bot.get_file(largest.file_id)
        await tg_file.download_to_drive(custom_path=str(dest))
        job = await asyncio.to_thread(
            print_file, dest, copies=copies, source="telegram", display_name="Telegram Photo"
        )
        await status_msg.edit_text(f"Printed photo ({job.copies}x)!")
    except Exception as exc:
        await status_msg.edit_text(f"Print failed: {exc}")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    if not _is_authorized(update):
        await _reject_unauthorized(update)
        return

    text = update.message.text or ""
    if not text.strip():
        return

    status_msg = await update.message.reply_text("Printing your note...")
    try:
        job = await asyncio.to_thread(print_text, text, copies=1, source="telegram")
        await status_msg.edit_text(f"Printed note ({job.copies}x)!")
    except Exception as exc:
        await status_msg.edit_text(f"Print failed: {exc}")


async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.warning("Telegram bot error: %s", context.error)


def create_bot_application() -> Optional[Application]:
    if not TELEGRAM_BOT_TOKEN:
        return None

    app = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .connect_timeout(20.0)
        .read_timeout(30.0)
        .write_timeout(30.0)
        .get_updates_connect_timeout(20.0)
        .get_updates_read_timeout(30.0)
        .build()
    )
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(handle_error)
    return app
