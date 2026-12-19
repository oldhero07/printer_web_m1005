from __future__ import annotations

import asyncio
import logging
import socket
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from bot import create_bot_application
from config import (
    ALLOWED_EXTENSIONS,
    BASE_DIR,
    DRY_RUN,
    HOST,
    MAX_FILE_SIZE_BYTES,
    MAX_FILE_SIZE_MB,
    PORT,
    PRINTER_NAME,
    TELEGRAM_BOT_TOKEN,
    UPLOAD_DIR,
)
from printer import (
    check_printer_status,
    clear_system_queue,
    get_default_printer,
    get_job_history,
    get_system_queue,
    list_printers,
    print_file,
    print_text,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(str(BASE_DIR / "printer_web.log"), encoding="utf-8"),
    ],
)
logger = logging.getLogger("printer_web")

STATIC_DIR = BASE_DIR / "static"

if sys.stdout is None:
    sys.stdout = open(BASE_DIR / "printer_web.log", "a", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = sys.stdout


def _get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


async def _start_bot_with_retry(bot_app) -> None:
    """Retry Telegram bot startup until Wi-Fi/internet is ready after boot."""
    while True:
        try:
            logger.info("Starting Telegram bot...")
            await bot_app.initialize()
            await bot_app.start()
            if bot_app.updater:
                await bot_app.updater.start_polling(
                    poll_interval=1.0,
                    drop_pending_updates=True,
                )
                logger.info("Telegram bot is online and listening for messages!")
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Telegram bot startup failed (%s); retrying in 10s...", exc)
            await asyncio.sleep(10)


@asynccontextmanager
async def lifespan(app: FastAPI):
    bot_app = create_bot_application()
    bot_task = None
    if bot_app is not None:
        bot_task = asyncio.create_task(_start_bot_with_retry(bot_app))
    else:
        logger.info("TELEGRAM_BOT_TOKEN not set; running Web UI only.")

    local_ip = _get_local_ip()
    active_printer = PRINTER_NAME or get_default_printer() or "System Default"
    logger.info("==================================================")
    logger.info("Home Printer Web UI: http://%s:%s", local_ip, PORT)
    logger.info("Target Printer:      %s", active_printer)
    logger.info("Dry Run Mode:        %s", DRY_RUN)
    logger.info("==================================================")

    try:
        yield
    finally:
        if bot_task is not None and not bot_task.done():
            bot_task.cancel()
        if bot_app is not None:
            logger.info("Stopping Telegram bot...")
            try:
                if bot_app.updater and bot_app.updater.running:
                    await bot_app.updater.stop()
                if bot_app.running:
                    await bot_app.stop()
                await bot_app.shutdown()
            except Exception as exc:
                logger.warning("Error during bot shutdown: %s", exc)


app = FastAPI(title="Home Printer", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/status")
async def status():
    info = await asyncio.to_thread(check_printer_status)
    queue = await asyncio.to_thread(get_system_queue)
    return {
        "printer": info["printer"],
        "printer_ready": info["ready"],
        "printer_status": info["status_text"],
        "available_printers": list_printers(),
        "queue_count": len(queue),
        "queue_jobs": queue,
        "dry_run": DRY_RUN,
        "telegram_enabled": bool(TELEGRAM_BOT_TOKEN),
        "jobs": get_job_history(),
    }


@app.post("/api/clear-queue")
async def api_clear_queue():
    try:
        msg = await asyncio.to_thread(clear_system_queue)
        return {"ok": True, "message": msg}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/print-file")
async def api_print_file(
    file: UploadFile = File(...),
    copies: int = Form(1),
    orientation: str = Form("auto"),
    pages: str = Form(""),
    page_mode: str = Form("all"),
    pages_per_sheet: int = Form(1),
    paper_size: str = Form("a4"),
    scale_mode: str = Form("fit"),
    color_mode: str = Form("auto"),
    collate: bool = Form(True),
):
    orig_name = file.filename or "upload.pdf"
    ext = Path(orig_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Please choose a PDF, Photo, or TXT file.",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The selected file is empty.")
    if len(data) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"File is too large. Maximum allowed size is {MAX_FILE_SIZE_MB} MB.",
        )

    dest = UPLOAD_DIR / f"web_{uuid.uuid4().hex[:8]}{ext}"
    dest.write_bytes(data)

    try:
        job = await asyncio.to_thread(
            print_file,
            dest,
            copies=copies,
            source="web",
            display_name=orig_name,
            orientation=orientation,
            pages=pages,
            page_mode=page_mode,
            pages_per_sheet=pages_per_sheet,
            paper_size=paper_size,
            scale_mode=scale_mode,
            color_mode=color_mode,
            collate=collate,
        )
        return {"ok": True, "job": job.__dict__}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/print-text")
async def api_print_text(
    text: str = Form(...),
    copies: int = Form(1),
    orientation: str = Form("auto"),
    pages: str = Form(""),
    page_mode: str = Form("all"),
    pages_per_sheet: int = Form(1),
    paper_size: str = Form("a4"),
    scale_mode: str = Form("fit"),
    color_mode: str = Form("auto"),
    collate: bool = Form(True),
):
    try:
        job = await asyncio.to_thread(
            print_text,
            text,
            copies=copies,
            source="web",
            orientation=orientation,
            pages=pages,
            page_mode=page_mode,
            pages_per_sheet=pages_per_sheet,
            paper_size=paper_size,
            scale_mode=scale_mode,
            color_mode=color_mode,
            collate=collate,
        )
        return {"ok": True, "job": job.__dict__}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


if __name__ == "__main__":
    uvicorn.run("app:app", host=HOST, port=PORT, reload=False, use_colors=False)
