FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY crashlens ./crashlens
COPY frontend ./frontend

RUN useradd --create-home --uid 10001 crashlens \
    && mkdir -p /data \
    && chown -R crashlens:crashlens /data

USER crashlens
ENV CRASHLENS_DB=/data/crashlens.sqlite3
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=2)"

CMD ["uvicorn", "crashlens.api:app", "--host", "0.0.0.0", "--port", "8765"]
