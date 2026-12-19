from __future__ import annotations

import logging
import os
import platform
import re
import shutil
import subprocess
import time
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


def check_printer_status(printer_name: Optional[str] = None) -> Dict[str, object]:
    """Check whether the target printer exists and is online/ready."""
    target = printer_name or PRINTER_NAME or get_default_printer()
    if DRY_RUN:
        return {
            "printer": target or "Test Printer",
            "ready": True,
            "status_text": "Test Mode",
        }

    if not target:
        return {
            "printer": "No Printer",
            "ready": False,
            "status_text": "No default printer found",
        }

    available = list_printers()
    if available and target not in available:
        return {
            "printer": target,
            "ready": False,
            "status_text": f"Printer '{target}' not found",
        }

    if IS_WINDOWS:
        try:
            import win32print  # type: ignore

            handle = win32print.OpenPrinter(target)
            try:
                info = win32print.GetPrinter(handle, 2)
            finally:
                win32print.ClosePrinter(handle)

            attrs = int(info.get("Attributes", 0))
            status = int(info.get("Status", 0))

            work_offline = getattr(win32print, "PRINTER_ATTRIBUTE_WORK_OFFLINE", 0x00000400)
            if attrs & work_offline:
                return {
                    "printer": target,
                    "ready": False,
                    "status_text": "Printer is offline (check USB & power)",
                }

            error_flags = [
                (getattr(win32print, "PRINTER_STATUS_OFFLINE", 0x80), "Printer is offline"),
                (getattr(win32print, "PRINTER_STATUS_NOT_AVAILABLE", 0x1000), "Printer is not available"),
                (getattr(win32print, "PRINTER_STATUS_PAUSED", 0x1), "Printer is paused"),
                (getattr(win32print, "PRINTER_STATUS_ERROR", 0x2), "Printer error"),
                (getattr(win32print, "PRINTER_STATUS_PAPER_JAM", 0x8), "Paper jam"),
                (getattr(win32print, "PRINTER_STATUS_PAPER_OUT", 0x10), "Out of paper"),
                (getattr(win32print, "PRINTER_STATUS_DOOR_OPEN", 0x400000), "Printer cover is open"),
                (getattr(win32print, "PRINTER_STATUS_USER_INTERVENTION", 0x100000), "Printer needs attention"),
            ]
            for flag, msg in error_flags:
                if status & flag:
                    return {
                        "printer": target,
                        "ready": False,
                        "status_text": msg,
                    }

            return {
                "printer": target,
                "ready": True,
                "status_text": "Ready",
            }
        except Exception as exc:
            return {
                "printer": target,
                "ready": False,
                "status_text": f"Cannot access printer: {exc}",
            }

    # macOS / Linux (CUPS)
    try:
        res = subprocess.run(
            ["lpstat", "-p", target],
            capture_output=True,
            text=True,
            timeout=5,
        )
        out = (res.stdout + " " + res.stderr).lower()
        if res.returncode != 0:
            return {
                "printer": target,
                "ready": False,
                "status_text": "Printer not available",
            }
        if "disabled" in out or "not accepting" in out or "offline" in out:
            return {
                "printer": target,
                "ready": False,
                "status_text": "Printer is offline or paused",
            }
        return {
            "printer": target,
            "ready": True,
            "status_text": "Ready",
        }
    except Exception:
        return {
            "printer": target,
            "ready": True,
            "status_text": "Ready",
        }


def get_system_queue(printer_name: Optional[str] = None) -> List[Dict[str, object]]:
    """Read active jobs from the OS print spooler."""
    target = printer_name or PRINTER_NAME or get_default_printer()
    if DRY_RUN or not target:
        return []

    if IS_WINDOWS:
        try:
            import win32print  # type: ignore

            handle = win32print.OpenPrinter(target)
            try:
                jobs = win32print.EnumJobs(handle, 0, -1, 1)
            finally:
                win32print.ClosePrinter(handle)

            result: List[Dict[str, object]] = []
            for j in jobs:
                status_int = int(j.get("Status", 0))
                status_str = (j.get("pStatus") or "").strip()
                is_error = False
                if not status_str:
                    flags = [
                        (0x00000002, "Error", True),
                        (0x00000020, "Offline", True),
                        (0x00000040, "Out of Paper", True),
                        (0x00000400, "User Intervention Needed", True),
                        (0x00000200, "Blocked", True),
                        (0x00000001, "Paused", True),
                        (0x00000010, "Printing", False),
                        (0x00000008, "Spooling", False),
                    ]
                    matched = []
                    for bit, label, err in flags:
                        if status_int & bit:
                            matched.append(label)
                            if err:
                                is_error = True
                    status_str = ", ".join(matched) if matched else "Waiting"

                result.append(
                    {
                        "id": j.get("JobId"),
                        "document": j.get("pDocument") or "Document",
                        "status": status_str,
                        "is_error": is_error,
                        "pages": j.get("TotalPages", 0),
                    }
                )
            return result
        except Exception as exc:
            logger.warning("Failed to read Windows print queue: %s", exc)
            return []

    # macOS / Linux (CUPS)
    try:
        res = subprocess.run(
            ["lpstat", "-o", target],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode != 0:
            return []
        jobs_out: List[Dict[str, object]] = []
        for line in res.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            jobs_out.append(
                {
                    "id": parts[0] if parts else "",
                    "document": line,
                    "status": "Queued",
                    "is_error": False,
                    "pages": 0,
                }
            )
        return jobs_out
    except Exception:
        return []


def clear_system_queue(printer_name: Optional[str] = None) -> str:
    """Cancel all pending jobs in the OS print queue."""
    target = printer_name or PRINTER_NAME or get_default_printer()
    if not target:
        return "No target printer."

    if IS_WINDOWS:
        import win32print  # type: ignore

        handle = win32print.OpenPrinter(target)
        try:
            win32print.SetPrinter(handle, 0, None, win32print.PRINTER_CONTROL_PURGE)
        finally:
            win32print.ClosePrinter(handle)
        return f"Cleared Windows print queue for {target}."

    res = subprocess.run(["cancel", "-a", target], capture_output=True, text=True, timeout=5)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "Could not clear queue").strip())
    return f"Cleared print queue for {target}."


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


def print_text(
    text: str,
    copies: int = 1,
    source: str = "web",
    orientation: str = "auto",
    pages: str = "",
) -> PrintJob:
    if not text.strip():
        raise ValueError("Please enter some text to print.")

    pdf_path = UPLOAD_DIR / f"note_{uuid.uuid4().hex[:8]}.pdf"
    text_to_pdf(text, pdf_path)
    return print_file(
        pdf_path,
        copies=copies,
        source=source,
        display_name="Text Note",
        orientation=orientation,
        pages=pages,
    )


def _normalize_pages(pages: str) -> str:
    cleaned = pages.replace(" ", "").strip()
    if not cleaned:
        return ""
    if not re.fullmatch(r"\d+(-\d+)?(,\d+(-\d+)?)*", cleaned):
        raise ValueError("Invalid page range. Use examples like 1-3 or 1,3,5.")
    return cleaned


def _expand_page_indices(clean_pages: str, total_pages: int) -> List[int]:
    if not clean_pages:
        return list(range(total_pages))
    indices: List[int] = []
    for part in clean_pages.split(","):
        if "-" in part:
            start_s, end_s = part.split("-", 1)
            start_i, end_i = int(start_s), int(end_s)
            if start_i > end_i:
                start_i, end_i = end_i, start_i
            for p in range(max(1, start_i), min(total_pages, end_i) + 1):
                if (p - 1) not in indices:
                    indices.append(p - 1)
        else:
            p = int(part)
            if 1 <= p <= total_pages and (p - 1) not in indices:
                indices.append(p - 1)
    if not indices:
        raise ValueError(f"Page range '{clean_pages}' is outside total pages ({total_pages}).")
    return indices


def _print_pdf_win32_gdi(
    pdf_path: Path,
    printer_name: str,
    job_name: str,
    copies: int = 1,
    orientation: str = "auto",
    clean_pages: str = "",
) -> None:
    import pypdfium2 as pdfium  # type: ignore
    import win32ui  # type: ignore
    from PIL import ImageWin

    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        total_pages = len(pdf)
        page_indices = _expand_page_indices(clean_pages, total_pages)
        rendered_pages: List[Image.Image] = []
        for idx in page_indices:
            page = pdf[idx]
            bitmap = page.render(scale=200 / 72)
            rendered_pages.append(bitmap.to_pil().convert("RGB"))
    finally:
        pdf.close()

    hdc = win32ui.CreateDC()
    hdc.CreatePrinterDC(printer_name)
    try:
        printable_w = hdc.GetDeviceCaps(8)   # HORZRES
        printable_h = hdc.GetDeviceCaps(10)  # VERTRES

        hdc.StartDoc(job_name)
        try:
            for _ in range(copies):
                for page_img in rendered_pages:
                    img = page_img
                    if orientation == "landscape" and img.width < img.height:
                        img = img.rotate(90, expand=True)
                    elif orientation == "portrait" and img.width > img.height:
                        img = img.rotate(90, expand=True)

                    scale = min(printable_w / img.width, printable_h / img.height)
                    draw_w = max(1, int(img.width * scale))
                    draw_h = max(1, int(img.height * scale))
                    x = (printable_w - draw_w) // 2
                    y = (printable_h - draw_h) // 2

                    hdc.StartPage()
                    dib = ImageWin.Dib(img)
                    dib.draw(hdc.GetHandleOutput(), (x, y, x + draw_w, y + draw_h))
                    hdc.EndPage()
        finally:
            hdc.EndDoc()
    finally:
        hdc.DeleteDC()


def print_file(
    file_path: Path,
    copies: int = 1,
    source: str = "web",
    display_name: Optional[str] = None,
    orientation: str = "auto",
    pages: str = "",
) -> PrintJob:
    copies = max(1, min(int(copies), 20))
    orientation = (orientation or "auto").strip().lower()
    if orientation not in {"auto", "portrait", "landscape"}:
        orientation = "auto"
    clean_pages = _normalize_pages(pages)

    label = display_name or file_path.name
    target_printer = PRINTER_NAME or get_default_printer()

    try:
        pdf_path = _prepare_printable_pdf(file_path)

        if DRY_RUN:
            msg = f"[TEST MODE] Would print {copies}x to '{target_printer or 'Default Printer'}'"
            logger.info("%s (%s)", msg, label)
            return _record_job(label, copies, source, "printed", msg)

        printer_info = check_printer_status(target_printer)
        if not printer_info["ready"]:
            raise RuntimeError(str(printer_info["status_text"]))

        if IS_WINDOWS:
            printer_to_use = target_printer or get_default_printer()
            if not printer_to_use:
                raise RuntimeError("No default printer found on Windows.")
            logger.info("Printing via Windows GDI to '%s': %s", printer_to_use, pdf_path)
            _print_pdf_win32_gdi(
                pdf_path,
                printer_name=printer_to_use,
                job_name=label,
                copies=copies,
                orientation=orientation,
                clean_pages=clean_pages,
            )
        else:
            cmd = ["lp", "-n", str(copies)]
            if orientation in {"portrait", "landscape"}:
                cmd.extend(["-o", orientation])
            if clean_pages:
                cmd.extend(["-P", clean_pages])
            if target_printer:
                cmd.extend(["-d", target_printer])
            cmd.append(str(pdf_path))

            logger.info("Running print command: %s", cmd)
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if res.returncode != 0:
                err = (res.stderr or res.stdout or "Unknown printer error").strip()
                raise RuntimeError(err)

        time.sleep(1.0)
        queue = get_system_queue(target_printer)
        for q_job in queue:
            if q_job.get("is_error"):
                raise RuntimeError(f"Printer queue error: {q_job.get('status')}")

        if queue:
            msg = (
                f"Queued in Windows ({len(queue)} job(s) waiting) - "
                f"check printer if it doesn't start"
            )
        else:
            msg = f"Sent {copies} copy/copies to {target_printer or 'Default Printer'}"
        return _record_job(label, copies, source, "printed", msg)

    except Exception as exc:
        logger.exception("Print failed for %s", label)
        _record_job(label, copies, source, "failed", str(exc))
        raise
