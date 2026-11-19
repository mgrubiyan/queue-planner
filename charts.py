"""Графики Matplotlib для веб-страниц.

Используется объектный API (matplotlib.figure.Figure) без pyplot: он не
хранит глобального состояния, поэтому безопасен в веб-приложении, где
запросы обрабатываются параллельно. Картинка отдаётся в шаблон строкой
base64 и вставляется в <img> без сохранения файлов на диск.
"""
import base64
import io

from matplotlib.figure import Figure

MEAN_COLOR = "#8fb3d9"
P95_COLOR = "#1f5f99"
LIMIT_COLOR = "#c0392b"


def _to_base64(fig: Figure) -> str:
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=120, bbox_inches="tight")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def hourly_chart(hourly: list, open_hour: int, limit: float) -> str:
    """Среднее и 95-й процентиль ожидания по часам + линия норматива."""
    fig = Figure(figsize=(8, 3.6))
    ax = fig.subplots()
    x = range(len(hourly))
    ax.bar([i - 0.2 for i in x], [h["mean_wait"] for h in hourly], 0.4,
           color=MEAN_COLOR, label="среднее")
    ax.bar([i + 0.2 for i in x], [h["p95_wait"] for h in hourly], 0.4,
           color=P95_COLOR, label="95 % клиентов ждут не дольше")
    ax.axhline(limit, color=LIMIT_COLOR, linestyle="--",
               label=f"норматив {limit:g} мин")
    ax.set_xticks(list(x), [f"{open_hour + h['hour']}:00" for h in hourly])
    ax.set_ylabel("ожидание, мин")
    ax.set_title("Ожидание в очереди по часу прихода")
    ax.grid(axis="y", alpha=0.3)
    # Легенда под графиком, чтобы не закрывать высокие столбцы.
    ax.legend(fontsize=8, ncol=3, loc="upper center",
              bbox_to_anchor=(0.5, -0.12), frameon=False)
    return _to_base64(fig)


def queue_chart(queue: list, open_hour: int, hours: int) -> str:
    """Средняя длина очереди в течение дня."""
    fig = Figure(figsize=(8, 3.2))
    ax = fig.subplots()
    times = [open_hour + minute / 60 for minute in range(len(queue))]
    ax.plot(times, queue, color=P95_COLOR, linewidth=1.2)
    ax.fill_between(times, queue, color=P95_COLOR, alpha=0.15)
    ax.axvline(open_hour + hours, color="grey", linestyle=":",
               label="закрытие")
    ax.set_xlabel("время суток, ч")
    ax.set_ylabel("человек в очереди")
    ax.set_title("Средняя длина очереди")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    return _to_base64(fig)


def histogram_chart(histogram: dict, share_waiting: float):
    """Распределение времени ожидания (только тех, кто ждал)."""
    edges, shares = histogram["edges"], histogram["shares"]
    if not edges:
        return None
    fig = Figure(figsize=(8, 3.2))
    ax = fig.subplots()
    widths = [b - a for a, b in zip(edges, edges[1:])]
    ax.bar(edges[:-1], [s * 100 for s in shares], width=widths,
           align="edge", color=MEAN_COLOR, edgecolor=P95_COLOR)
    ax.set_xlabel("ожидание, мин")
    ax.set_ylabel("% всех клиентов")
    ax.set_title(f"Распределение ожидания (ждали {share_waiting:.0%} "
                 "клиентов, остальные — 0 мин)")
    ax.grid(axis="y", alpha=0.3)
    return _to_base64(fig)


def compare_chart(names: list, p95: list, costs: list) -> str:
    """Сравнение сценариев: качество обслуживания и затраты.

    p95 -- 95-й процентиль ожидания в ХУДШИЙ час (тот же критерий,
    по которому проверяется норматив).
    """
    fig = Figure(figsize=(9, 3.6))
    left, right = fig.subplots(1, 2)
    y = range(len(names))
    left.barh(list(y), p95, color=P95_COLOR)
    left.set_yticks(list(y), names)
    left.invert_yaxis()
    left.set_xlabel("худший час: 95 % ждут не дольше, мин")
    left.grid(axis="x", alpha=0.3)
    right.barh(list(y), costs, color=MEAN_COLOR)
    right.set_yticks(list(y), [""] * len(names))
    right.invert_yaxis()
    right.set_xlabel("затраты на окна, руб./день")
    right.grid(axis="x", alpha=0.3)
    fig.suptitle("Сравнение сценариев")
    return _to_base64(fig)
