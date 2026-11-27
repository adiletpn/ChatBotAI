"""Доказательство на языке вопроса: страница документа переводится прямо в PDF.

Спросили по-английски о казахском документе — страница-доказательство показывается по-английски:
каждый текстовый блок страницы стирается и на его место вписывается перевод того же размера,
жёлтая подсветка переносится на переведённые блоки. Переводы кэшируются на диске.
"""
import json
import logging
import re

from . import insights, llm, pdfview
from .config import settings
from .export import _font_dir
from .lang import LANG_NAMES

log = logging.getLogger(__name__)

PROMPT = """You translate parts of a document page into {lang_name}.
You get a JSON array of strings. Translate every string into {lang_name}.
Keep numbers, dates, amounts, codes, URLs, names of laws and organisations exactly. Do not add anything.
Return ONLY a JSON array of exactly {n} strings, in the same order."""

BATCH_CHARS = 5000


def _cache(doc: dict, key: str):
    return pdfview.CACHE_DIR / f"{doc['id']}.{key}.json"


def _parse_list(text: str) -> list | None:
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end <= start:
        return None
    try:
        out = json.loads(text[start:end + 1])
        return out if isinstance(out, list) else None
    except json.JSONDecodeError:
        pass
    # модель иногда ломает кавычки в одной строке — разбираем массив построчно: "текст",
    out = []
    for line in text[start + 1:end].splitlines():
        line = line.strip().rstrip(",").strip()
        if len(line) < 2 or not (line.startswith('"') and line.endswith('"')):
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            out.append(line[1:-1].replace('\\"', '"').strip('"\\ '))
    return out or None


async def _translate(texts: list[str], lang: str) -> list[str]:
    """Переводит список строк пачками; если пачка не перевелась — оставляет оригинал."""
    out: list[str] = []
    batch: list[str] = []

    async def flush():
        if not batch:
            return
        prompt = PROMPT.format(lang_name=LANG_NAMES[lang], n=len(batch))
        try:
            reply = await llm.complete(prompt, [{"role": "user", "content": json.dumps(batch, ensure_ascii=False)}],
                                       max_tokens=4000, temperature=0.1)
            got = _parse_list(reply)
        except llm.LLMError as exc:
            log.warning("Перевод страницы не удался: %s", exc)
            got = None
        if not got or len(got) != len(batch):
            got = batch  # лучше оригинал, чем сдвинутые строки
        out.extend(str(x) for x in got)
        batch.clear()

    for text in texts:
        if batch and sum(map(len, batch)) + len(text) > BATCH_CHARS:
            await flush()
        batch.append(text)
    await flush()
    return out


def target_lang(doc: dict, query: str, ui: str | None = None) -> str | None:
    """На какой язык переводить доказательство: язык интерфейса (настройки сайта), а если его нет —
    язык вопроса/ответа. None — если он совпадает с языком документа."""
    from .lang import detect_lang

    if not settings.llm_enabled:
        return None
    if ui in LANG_NAMES:
        lang = ui
    elif query.strip():
        lang = detect_lang(query)
    else:
        return None
    return lang if lang in LANG_NAMES and lang != doc.get("lang") else None


def _blocks(page) -> list[dict]:
    """Текстовые блоки страницы: прямоугольник, текст, размер шрифта, жирность."""
    blocks = []
    for b in page.get_text("dict").get("blocks", []):
        spans = [s for line in b.get("lines", []) for s in line.get("spans", []) if s["text"].strip()]
        if not spans:
            continue
        text = " ".join("".join(s["text"] for s in line.get("spans", [])).strip() for line in b["lines"])
        text = re.sub(r"(\w)- (\w)", r"\1\2", re.sub(r"\s+", " ", text)).strip()  # переносы слов
        if not re.search(r"\w", text):
            continue
        sizes = sorted(s["size"] for s in spans)
        bold = sum(1 for s in spans if s["flags"] & 16) > len(spans) / 2
        blocks.append({"bbox": tuple(b["bbox"]), "text": text, "size": sizes[len(sizes) // 2], "bold": bold})
    return blocks


async def translated_page(doc: dict, chunk: dict, query: str, lang: str) -> bytes | None:
    """PDF из одной страницы-доказательства, переведённой на lang, с подсветкой."""
    import asyncio

    import pymupdf

    path = await asyncio.to_thread(pdfview.pdf_path, doc) if insights._has_page(doc, chunk) else None
    fonts = _font_dir()
    if not path or not fonts:
        return None
    with pymupdf.open(path) as src:
        page_no = pdfview.find_page(doc, chunk, src)
        blocks = _blocks(src[page_no - 1])
    if not blocks:
        return None

    cache = _cache(doc, f"p{page_no}.{lang}")
    texts = [b["text"] for b in blocks]
    saved = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else None
    if saved and saved.get("src") == texts:
        translated = saved["out"]
    else:
        translated = await _translate(texts, lang)
        if translated != texts:  # не запоминаем неудачу — в следующий раз попробуем снова
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps({"src": texts, "out": translated}, ensure_ascii=False), encoding="utf-8")

    return await asyncio.to_thread(_render, path, page_no, chunk, query, blocks, translated, fonts)


def _render(path, page_no: int, chunk: dict, query: str, blocks: list[dict], translated: list[str], fonts) -> bytes:
    import html

    import pymupdf

    folder, regular, bold = fonts
    css = (f'@font-face {{font-family: Body; src: url("{regular}");}}'
           f'@font-face {{font-family: Body; src: url("{bold}"); font-weight: bold;}}'
           "* {font-family: Body; color: #1c1c22; margin: 0; padding: 0;}")
    archive = pymupdf.Archive(folder)
    with pymupdf.open(path) as src:
        out = pymupdf.open()
        out.insert_pdf(src, from_page=page_no - 1, to_page=page_no - 1)
    page = out[0]
    # какие блоки подсветить — решаем по оригиналу, до стирания текста
    hits = insights.matched_lines(page, chunk, query)
    lit = [any(pymupdf.Rect(b["bbox"]).intersects(r) for r in hits) for b in blocks]
    for b in blocks:
        page.add_redact_annot(pymupdf.Rect(b["bbox"]), fill=(1, 1, 1))
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
    right = max(b["bbox"][2] for b in blocks)  # правый край колонки текста
    rects = []
    for i, b in enumerate(blocks):
        rect = pymupdf.Rect(b["bbox"])
        # перевод бывает длиннее: даём блоку место до правого края колонки и до следующего блока ниже
        rect.x1 = max(rect.x1, right)
        below = [o["bbox"][1] for j, o in enumerate(blocks) if j != i and o["bbox"][1] >= b["bbox"][3] - 1
                 and o["bbox"][0] < rect.x1 and o["bbox"][2] > rect.x0]
        rect.y1 = max(rect.y1, min(below, default=page.rect.y1 - 20) - 2)
        # однострочный заголовок: рамка оригинала впритык — HTML-строке нужно чуть больше места,
        # иначе заголовок ужимается в 1,5 раза и тянет за собой общий масштаб страницы
        rect.y1 = max(rect.y1, rect.y0 + b["size"] * 1.5)
        rects.append(rect)

    def html_of(b, text, k):
        weight = "bold" if b["bold"] else "normal"
        return (f'<p style="font-size:{b["size"] * k:.2f}pt; font-weight:{weight}; line-height:1.05">'
                f"{html.escape(text)}</p>")

    # 1-й проход «на черновике»: насколько пришлось бы ужать каждый блок. Берём общий масштаб для всей
    # страницы, чтобы шрифт был одинаковым, а не «скакал» от блока к блоку
    scratch = pymupdf.open()
    draft = scratch.new_page(width=page.rect.width, height=page.rect.height)
    scales = sorted(draft.insert_htmlbox(r, html_of(b, t, 1), css=css, archive=archive, scale_low=0)[1]
                    for b, t, r in zip(blocks, translated, rects))
    scratch.close()
    k = max(0.6, scales[len(scales) // 10])  # общий масштаб для страницы: шрифт не «скачет» от блока к блоку

    to_mark = []
    for b, text, on, rect in zip(blocks, translated, lit, rects):
        spare, _scale = page.insert_htmlbox(rect, html_of(b, text, k), css=css, archive=archive, scale_low=0)
        if on:
            to_mark.append(pymupdf.Rect(rect.x0, rect.y0, rect.x1, rect.y1 - max(0, spare)))
    # подсветка — по самим строкам переведённого текста, как в оригинале, а не плашкой на весь блок
    for area in to_mark:
        for blk in page.get_text("dict", clip=area).get("blocks", []):
            for line in blk.get("lines", []):
                box = pymupdf.Rect(line["bbox"])
                if "".join(sp["text"] for sp in line.get("spans", [])).strip() and area.contains(box.tl + (1, 1)):
                    insights.mark(page, box)
    out.subset_fonts()  # шрифт встраивается в каждый блок — оставляем один набор нужных букв
    data = out.tobytes(garbage=4, deflate=True)
    out.close()
    return data


async def translated_quote(doc: dict, chunk: dict, lang: str) -> str:
    """Перевод текста фрагмента (цитата под страницей)."""
    cache = _cache(doc, f"c{chunk['id'].split(':')[-1]}.{lang}")
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))["out"]
    text = (await _translate([chunk["text"]], lang))[0]
    if text != chunk["text"]:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"out": text}, ensure_ascii=False), encoding="utf-8")
    return text
