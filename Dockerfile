# Mind AI — образ для Railway / любого Docker-хостинга
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

# Tesseract для распознавания сканов (языковые модели kaz/rus/eng лежат в папке tessdata/);
# DejaVu — шрифт с казахскими буквами для экспорта ответов в PDF;
# LibreOffice — верстает Word/PowerPoint/Excel в PDF, чтобы «доказательство» было настоящей страницей
# (Liberation и Carlito/Caladea по метрикам совпадают с Times/Arial/Calibri/Cambria — вёрстка как в Word)
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr fonts-dejavu-core \
       libreoffice-writer-nogui libreoffice-impress-nogui libreoffice-calc-nogui \
       fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# --proxy-headers: за прокси Railway видим настоящий IP клиента (нужно для лимитов) и https
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
