# Образ веб-приложения для сервера (см. deploy/README.md).
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLCONFIGDIR=/tmp/matplotlib

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# Отдельный пользователь без прав root; instance/ -- для файла БД SQLite.
# Домашняя папка нужна gunicorn 27 для служебного сокета.
RUN useradd --system --uid 10001 --create-home app \
    && mkdir -p instance && chown app:app instance
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=4)"

# Два процесса: расчёт нагружает процессор, а один процесс Python
# использует одно ядро (GIL). Таймаут 120 с -- с запасом для подбора.
CMD ["gunicorn", "--workers", "2", "--bind", "0.0.0.0:8000", \
     "--timeout", "120", "--access-logfile", "-", "app:create_app()"]
