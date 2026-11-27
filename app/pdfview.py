"""PDF-вид документа для доказательства (Word, PowerPoint, Excel — настоящими страницами) и скачивание в нужном формате.

Не-PDF документ один раз конвертируется LibreOffice в PDF и кладётся рядом с загрузками (кэш).
Страницу с фрагментом-доказательством ищем по совпадению слов: у Word нет «страниц» в тексте,
номер страницы появляется только после вёрстки.
"""
import json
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
IMAGE_PDF_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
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


def supported(doc: dict) -> bool:
    """Можно ли показать документ страницей PDF."""
    return doc["ext"] == ".pdf" or (doc["ext"] in CONVERT_EXT and SOFFICE is not None)


def _convert(doc: dict, target: str) -> Path | None:
    """LibreOffice: документ → target ("pdf" или "docx"); результат кэшируется на диске."""
    out = CACHE_DIR / f"{doc['id']}.{target}"
    if out.exists():
        return out
    if SOFFICE is None:
        return None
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
                   "--convert-to", target, "--outdir", tmp, str(src)]
            try:
                subprocess.run(cmd, capture_output=True, timeout=TIMEOUT, check=False)
            except subprocess.TimeoutExpired:
                log.warning("LibreOffice не успел сконвертировать %s", doc["name"])
                return None
            made = Path(tmp) / f"{src.stem}.{target}"
            if not made.exists():
                log.warning("LibreOffice не сделал %s из %s", target, doc["name"])
                return None
            shutil.move(str(made), out)
    return out


def pdf_path(doc: dict) -> Path | None:
    """Путь к PDF-виду документа; при первом обращении конвертирует (несколько секунд)."""
    if doc["ext"] == ".pdf":
        return store.file_path(doc)
    return _convert(doc, "pdf") if supported(doc) else None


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


# ---------------------------------------------------------------- скачивание в выбранном формате

FORMATS = ("original", "pdf", "docx", "txt")
LO_DOCX_EXT = {".doc", ".odt", ".rtf"}  # LibreOffice переводит их в .docx с сохранением вёрстки


def _pages(doc: dict) -> list[dict]:
    """Текст документа по страницам (у сканов — после OCR). Разбираем оригинал один раз и кэшируем."""
    cache = CACHE_DIR / f"{doc['id']}.pages.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    from .parsers import parse_file

    pages = [{"text": p["text"], "loc": p.get("loc", {})}
             for p in parse_file(doc["name"], store.file_path(doc).read_bytes())]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")
    return pages


def _blocks(doc: dict) -> list[tuple]:
    """Текст документа как блоки для export.to_docx/to_pdf; при нескольких страницах — с подзаголовками."""
    from .export import md_blocks
    from .lang import format_loc

    pages = _pages(doc)
    blocks: list[tuple] = []
    for p in pages:
        if len(pages) > 1 and p["loc"]:
            blocks.append(("h3", [(format_loc(p["loc"], _lang(doc)), "")]))
        blocks += md_blocks(p["text"])
    return blocks


def _lang(doc: dict) -> str:
    return doc.get("lang") if doc.get("lang") in ("kk", "ru", "en") else "ru"


def formats(doc: dict) -> list[str]:
    """Какие форматы предложить: без повторов (PDF у PDF-файла — это и есть оригинал)."""
    ext = doc["ext"]
    out = ["original"]
    if ext != ".pdf":
        out.append("pdf")
    if ext != ".docx":
        out.append("docx")
    if ext != ".txt":
        out.append("txt")
    return out


def download(doc: dict, fmt: str) -> tuple[Path | bytes, str, str | None] | None:
    """Файл для скачивания: (путь или байты, имя файла, MIME). None — формат недоступен."""
    stem = Path(doc["name"]).stem
    ext = doc["ext"]
    title, lang = stem, _lang(doc)
    if fmt == "original" or (fmt == "pdf" and ext == ".pdf") or (fmt == "docx" and ext == ".docx"):
        return store.file_path(doc), doc["name"], None
    if fmt == "pdf":
        name, mime = f"{stem}.pdf", "application/pdf"
        if supported(doc) and (path := pdf_path(doc)):
            return path, name, mime
        if ext in IMAGE_PDF_EXT:  # картинку кладём на страницу PDF как есть
            import pymupdf

            with pymupdf.open(store.file_path(doc)) as img:
                return img.convert_to_pdf(), name, mime
        from .export import to_pdf

        return to_pdf(title, _blocks(doc), lang), name, mime
    if fmt == "docx":
        name = f"{stem}.docx"
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if ext in LO_DOCX_EXT and (path := _convert(doc, "docx")):
            return path, name, mime
        from .export import to_docx

        return to_docx(title, _blocks(doc), lang), name, mime
    if fmt == "txt":
        text = "\n\n".join(p["text"].strip() for p in _pages(doc))
        return text.encode("utf-8"), f"{stem}.txt", "text/plain; charset=utf-8"
    return None
