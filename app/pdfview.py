"""PDF-вид документа для доказательства: Word, PowerPoint, Excel показываем настоящими страницами.

Не-PDF документ один раз конвертируется LibreOffice в PDF и кладётся рядом с загрузками (кэш).
Страницу с фрагментом-доказательством ищем по совпадению слов: у Word нет «страниц» в тексте,
номер страницы появляется только после вёрстки.
"""
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from .config import settings
from .retriever import tokenize
from .store import store

log = logging.getLogger(__name__)

CONVERT_EXT = {".docx", ".doc", ".odt", ".rtf", ".pptx", ".xlsx"}
CACHE_DIR = settings.data_dir / "pdfcache"
TIMEOUT = 120

_lock = threading.Lock()  # LibreOffice не любит параллельные запуски с одним профилем


def _soffice() -> str | None:
    for cand in (os.getenv("SOFFICE"), shutil.which("soffice"), shutil.which("libreoffice"),
                 "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        if cand and Path(cand).exists():
            return cand
    return None


SOFFICE = _soffice()


def _cached(doc: dict) -> Path:
    return CACHE_DIR / f"{doc['id']}.pdf"


def supported(doc: dict) -> bool:
    """Можно ли показать документ страницей PDF."""
    return doc["ext"] == ".pdf" or (doc["ext"] in CONVERT_EXT and SOFFICE is not None)


def pdf_path(doc: dict) -> Path | None:
    """Путь к PDF-виду документа; при первом обращении конвертирует (несколько секунд)."""
    if doc["ext"] == ".pdf":
        return store.file_path(doc)
    if not supported(doc):
        return None
    out = _cached(doc)
    if out.exists():
        return out
    with _lock:
        if out.exists():  # пока ждали замок, другой поток уже сконвертировал
            return out
        src = store.file_path(doc)
        if not src.exists():
            return None
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "profile"
            cmd = [SOFFICE, f"-env:UserInstallation=file://{profile}", "--headless", "--norestore",
                   "--convert-to", "pdf", "--outdir", tmp, str(src)]
            try:
                subprocess.run(cmd, capture_output=True, timeout=TIMEOUT, check=False)
            except subprocess.TimeoutExpired:
                log.warning("LibreOffice не успел сконвертировать %s", doc["name"])
                return None
            made = Path(tmp) / f"{src.stem}.pdf"
            if not made.exists():
                log.warning("LibreOffice не сделал PDF из %s", doc["name"])
                return None
            shutil.move(str(made), out)
    return out


def warm(doc: dict) -> None:
    """Конвертирует заранее, сразу после загрузки, чтобы первое «доказательство» открылось быстро."""
    try:
        if doc["ext"] != ".pdf" and supported(doc):
            pdf_path(doc)
    except Exception:  # noqa: BLE001 — фоновая подготовка, ошибка не должна мешать загрузке
        log.exception("Не удалось подготовить PDF-вид %s", doc.get("name"))


def find_page(doc: dict, chunk: dict, pdf) -> int:
    """Номер страницы (с 1), где лежит фрагмент."""
    if doc["ext"] == ".pdf" and chunk["loc"].get("type") == "page":
        return int(chunk["loc"]["value"])
    want = set(tokenize(chunk["text"]))
    if not want:
        return 1
    best, best_score = 1, -1.0
    for i, page in enumerate(pdf):
        score = len(want & set(tokenize(page.get_text()))) / len(want)
        if score > best_score:
            best, best_score = i + 1, score
    return best
