# Образ веб-приложения для сервера (см. deploy/README.md).
FROM python:3.14-slim

# TZ: время создания сценариев (datetime.now) -- московское, а не UTC.
# Строка POSIX «MSK-3» (UTC+3, без перехода на летнее время) работает
# и без файлов часовых поясов (пакета tzdata) в образе.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLCONFIGDIR=/tmp/matplotlib \
    TZ=MSK-3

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

# Один процесс с несколькими потоками. Подбор идёт секунды и занимает
# поток (окно прогресса держит соединение открытым всё это время), но
# одновременно идёт только один подбор (PLANNER_SLOT в planning.py), так что
# остальные потоки отвечают на другие запросы и на проверку здоровья.
# В одном процессе общие и счётчики лимитов Flask-Limiter: с двумя
# процессами у каждого был бы свой счётчик и лимит фактически удваивался.
# Таймаут 120 с -- с запасом для подбора.
CMD ["gunicorn", "--workers", "1", "--worker-class", "gthread", \
     "--threads", "4", "--bind", "0.0.0.0:8000", "--timeout", "120", \
     "--access-logfile", "-", "app:create_app()"]
