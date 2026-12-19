from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
import uuid
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Deque, Dict, List, Optional

from fpdf import FPDF
from PIL import Image, ImageOps

from config import BASE_DIR, DRY_RUN, PRINTER_NAME, SUMATRA_PDF_PATH, UPLOAD_DIR

logger = logging.getLogger(__name__)

IS_WINDOWS = platform.system().lower() == "windows"
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


@dataclass
class PrintJob:
    id: str
    filename: str
    copies: int
    source: str
    status: str
    message: str
    created_at: str


JOB_HISTORY: Deque[PrintJob] = deque(maxlen=20)


def get_job_history() -> List[Dict[str, object]]:
    return [asdict(job) for job in JOB_HISTORY]


def _record_job(
    filename: str,
    copies: int,
    source: str,
    status: str,
    message: str,
) -> PrintJob:
    job = PrintJob(
        id=uuid.uuid4().hex[:8],
        filename=filename,
        copies=copies,
        source=source,
        status=status,
        message=message,
        created_at=datetime.now().strftime("%I:%M %p"),
    )
    JOB_HISTORY.appendleft(job)
    return job


def get_default_printer() -> Optional[str]:
    if IS_WINDOWS:
        try:
            import win32print  # type: ignore

            return win32print.GetDefaultPrinter()
        except Exception:
            return None

    try:
        res = subprocess.run(
            ["lpstat", "-d"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and ":" in res.stdout:
            return res.stdout.split(":", 1)[1].strip()
    except Exception:
        pass
    return None


def list_printers() -> List[str]:
    if IS_WINDOWS:
        try:
            import win32print  # type: ignore

            flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            printers = win32print.EnumPrinters(flags)
            return [p[2] for p in printers if len(p) > 2]
        except Exception:
            return []

    try:
        res = subprocess.run(
            ["lpstat", "-e"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            return [line.strip() for line in res.stdout.splitlines() if line.strip()]
    except Exception:
        pass
    return []


def find_sumatra_pdf() -> Optional[str]:
    if SUMATRA_PDF_PATH and Path(SUMATRA_PDF_PATH).is_file():
        return SUMATRA_PDF_PATH

    local_portable = BASE_DIR / "SumatraPDF.exe"
    if local_portable.is_file():
        return str(local_portable)

    in_path = shutil.which("SumatraPDF.exe") or shutil.which("SumatraPDF")
    if in_path:
        return in_path

    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "SumatraPDF" / "SumatraPDF.exe",
        Path(os.environ.get("ProgramFiles", "")) / "SumatraPDF" / "SumatraPDF.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "SumatraPDF" / "SumatraPDF.exe",
    ]
    for candidate in candidates:
        if str(candidate) and candidate.is_file():
            return str(candidate)
    return None


def text_to_pdf(text: str, output_path: Path) -> Path:
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)

    safe_text = text.encode("latin-1", "replace").decode("latin-1")
    for line in safe_text.splitlines() or [""]:
        pdf.multi_cell(0, 7, line)

    pdf.output(str(output_path))
    return output_path


def image_to_pdf(image_path: Path, output_path: Path) -> Path:
    with Image.open(image_path) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "P", "LA"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "P":
                img = img.convert("RGBA")
            background.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")

        temp_jpg = output_path.with_suffix(".converted.jpg")
        img.save(temp_jpg, "JPEG", quality=92)
        width_px, height_px = img.size

    try:
        # Fit neatly inside A4 with 10mm margins
        is_landscape = width_px > height_px
        pdf = FPDF(orientation="L" if is_landscape else "P", unit="mm", format="A4")
        pdf.add_page()

        page_w = pdf.w - 20
        page_h = pdf.h - 20
        ratio = min(page_w / width_px, page_h / height_px)
        draw_w = width_px * ratio
        draw_h = height_px * ratio
        x = (pdf.w - draw_w) / 2
        y = (pdf.h - draw_h) / 2

        pdf.image(str(temp_jpg), x=x, y=y, w=draw_w, h=draw_h)
        pdf.output(str(output_path))
    finally:
        if temp_jpg.exists():
            temp_jpg.unlink(missing_ok=True)

    return output_path


def _prepare_printable_pdf(file_path: Path) -> Path:
    ext = file_path.suffix.lower()
    if ext == ".pdf":
        return file_path

    out_pdf = UPLOAD_DIR / f"{file_path.stem}_{uuid.uuid4().hex[:6]}.pdf"
    if ext == ".txt":
        content = file_path.read_text(encoding="utf-8", errors="replace")
        return text_to_pdf(content, out_pdf)

    if ext in IMAGE_EXTENSIONS:
        return image_to_pdf(file_path, out_pdf)

    raise ValueError(f"Unsupported file type: {ext}")


def print_text(text: str, copies: int = 1, source: str = "web") -> PrintJob:
    if not text.strip():
        raise ValueError("Please enter some text to print.")

    pdf_path = UPLOAD_DIR / f"note_{uuid.uuid4().hex[:8]}.pdf"
    text_to_pdf(text, pdf_path)
    return print_file(
        pdf_path,
        copies=copies,
        source=source,
        display_name="Text Note",
    )


def print_file(
    file_path: Path,
    copies: int = 1,
    source: str = "web",
    display_name: Optional[str] = None,
) -> PrintJob:
    copies = max(1, min(int(copies), 20))
    label = display_name or file_path.name
    target_printer = PRINTER_NAME or get_default_printer()

    try:
        pdf_path = _prepare_printable_pdf(file_path)

        if DRY_RUN:
            msg = f"[TEST MODE] Would print {copies}x to '{target_printer or 'Default Printer'}'"
            logger.info("%s (%s)", msg, label)
            return _record_job(label, copies, source, "printed", msg)

        if IS_WINDOWS:
            sumatra = find_sumatra_pdf()
            if not sumatra:
                raise RuntimeError(
                    "SumatraPDF.exe not found. Download portable SumatraPDF.exe and place it "
                    "in the printer_web folder (or install SumatraPDF)."
                )

            cmd = [sumatra]
            if target_printer:
                cmd.extend(["-print-to", target_printer])
            else:
                cmd.append("-print-to-default")
            cmd.extend(["-print-settings", f"{copies}x", "-silent", str(pdf_path)])
        else:
            cmd = ["lp", "-n", str(copies)]
            if target_printer:
                cmd.extend(["-d", target_printer])
            cmd.append(str(pdf_path))

        logger.info("Running print command: %s", cmd)
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "Unknown printer error").strip()
            raise RuntimeError(err)

        msg = f"Sent {copies} copy/copies to {target_printer or 'Default Printer'}"
        return _record_job(label, copies, source, "printed", msg)

    except Exception as exc:
        logger.exception("Print failed for %s", label)
        _record_job(label, copies, source, "failed", str(exc))
        raise
