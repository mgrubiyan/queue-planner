"""Графики Matplotlib для веб-страниц.

Используется объектный API (matplotlib.figure.Figure) без pyplot: он не
хранит глобального состояния, поэтому безопасен в веб-приложении, где
запросы обрабатываются параллельно. Картинка отдаётся в шаблон строкой
base64 и вставляется в <img> без сохранения файлов на диск.

Формат SVG (векторный): график остаётся чётким при любом размере и на
экранах высокой плотности, где растровый PNG выглядит размытым.
"""
import base64
import io
import textwrap

from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter, MaxNLocator

from formatting import format_number
from services import QUEUE_TAIL

# Цвета -- те же, что в static/style.css: синий (--ok) -- процентиль,
# его светлый тон -- среднее, оранжевый (--bad-fill) -- норматив.
MEAN_COLOR = "#b9cbea"
P95_COLOR = "#1f5fad"
LIMIT_COLOR = "#d9590b"
TEXT_COLOR = "#1a2333"
MUTED_COLOR = "#556070"
BORDER_COLOR = "#c5ccd6"


def _style(ax) -> None:
    """Общий спокойный вид осей: без верхней и правой рамки."""
    ax.set_axisbelow(True)  # сетка под столбцами, а не поверх
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color(BORDER_COLOR)
    ax.tick_params(colors=MUTED_COLOR, labelsize=9)
    ax.xaxis.label.set_color(MUTED_COLOR)
    ax.yaxis.label.set_color(MUTED_COLOR)
    ax.title.set_color(TEXT_COLOR)


def _to_base64(fig: Figure) -> str:
    for ax in fig.axes:
        _style(ax)
    buffer = io.BytesIO()
    # Date=None: без даты создания, одинаковые данные -- одинаковый файл.
    fig.savefig(buffer, format="svg", bbox_inches="tight",
                metadata={"Date": None})
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _error_bars(errors: list, values: list) -> list:
    """«Усы» погрешности [нижние, верхние]. Нижний не уходит ниже нуля:
    ожидание не бывает отрицательным."""
    upper = [e or 0.0 for e in errors]
    return [[min(e, v) for e, v in zip(upper, values)], upper]


def tick_labels(starts: list) -> list:
    """Подписи оси по началу интервалов (минуты от полуночи): «9:00»,
    «9:30». Если интервалов много, подписаны только целые часы."""
    crowded = len(starts) > 16
    # Каждый час от первого целого часа; если день идёт со сдвигом
    # (8:15, 8:45, ...) -- от открытия
    anchor = next((m for m in starts if m % 60 == 0),
                  starts[0] if starts else 0)
    return ["" if crowded and (m - anchor) % 60
            else f"{m // 60}:{m % 60:02d}" for m in starts]


def hourly_chart(hourly: list, starts: list, limit: float,
                 errors: list | None = None, by_hour: bool = True) -> str:
    """Среднее и 95-й процентиль ожидания по интервалам + линия норматива.

    starts -- начало каждого интервала, минуты от полуночи;
    errors -- погрешность процентиля по интервалам (services.confidence):
    рисуется «усами» на столбцах процентиля.
    """
    fig = Figure(figsize=(10, 3.8))
    ax = fig.subplots()
    x = range(len(hourly))
    ax.bar([i - 0.2 for i in x], [h["mean_wait"] for h in hourly], 0.4,
           color=MEAN_COLOR, label="среднее")
    p95 = [h["p95_wait"] for h in hourly]
    yerr = _error_bars(errors, p95) if errors else None
    label = "95 % клиентов ждут не дольше"
    if yerr:
        label += " (± погрешность)"
    ax.bar([i + 0.2 for i in x], p95, 0.4, color=P95_COLOR, label=label,
           yerr=yerr, capsize=3,
           error_kw={"ecolor": "#1d2733", "elinewidth": 1})
    ax.axhline(limit, color=LIMIT_COLOR, linestyle="--",
               label=f"норматив {limit:g} мин")
    ax.set_xticks(list(x), tick_labels([starts[h["hour"]] for h in hourly]))
    ax.set_ylabel("ожидание, мин")
    ax.set_title("Ожидание в очереди по " +
                 ("часу прихода" if by_hour else "интервалу прихода"))
    ax.grid(axis="y", alpha=0.3)
    # Легенда под графиком, чтобы не закрывать высокие столбцы.
    ax.legend(fontsize=8, ncol=3, loc="upper center",
              bbox_to_anchor=(0.5, -0.12), frameon=False)
    return _to_base64(fig)


# Сколько времени после закрытия показывает график очереди, мин. При
# перегрузке очередь дослуживается десятки часов, и на полной оси сам
# рабочий день сжимается в узкую полосу. QUEUE_TAIL (из services) --
# столько профиль очереди и хранится.
def duration(minutes: float) -> str:
    """95.0 -> '95 мин', 5880.0 -> '98,0 ч' (как в строке «Сверхурочно»)."""
    if minutes >= QUEUE_TAIL:
        return f"{format_number(minutes / 60)} ч"
    return f"{minutes:.0f} мин"


def crop_tail(queue: list, hours: int, slot: int = 60) -> tuple[list, bool]:
    """Очередь по минутам до QUEUE_TAIL после закрытия (день -- hours
    интервалов по slot мин) и признак, что дальше она ещё не разошлась."""
    end = hours * slot + QUEUE_TAIL + 1
    return queue[:end], len(queue) > end


def queue_chart(queue: list, open_hour: float, hours: int,
                overtime: float = 0.0, slot: int = 60) -> str:
    """Средняя длина очереди в течение дня.

    overtime -- среднее время после закрытия, пока расходится очередь,
    мин. Если хотя бы в один день очередь не разошлась за QUEUE_TAIL,
    хвост обрезается; когда и в среднем она расходится дольше, в
    заголовке написано, сколько."""
    fig = Figure(figsize=(10, 3.4))
    ax = fig.subplots()
    queue, cut = crop_tail(queue, hours, slot)
    # open_hour -- время открытия в часах (8.5 -- это 8:30)
    times = [open_hour + minute / 60 for minute in range(len(queue))]
    ax.plot(times, queue, color=P95_COLOR, linewidth=1.2)
    ax.fill_between(times, queue, color=P95_COLOR, alpha=0.15)
    ax.axvline(open_hour + hours * slot / 60, color="grey", linestyle=":",
               label="закрытие")
    ax.set_xlabel("время суток, ч")
    ax.set_ylabel("человек в очереди")
    ax.set_ylim(bottom=0)  # при пустой очереди ось не уходит в минус
    ax.set_title("Средняя длина очереди")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    if cut:
        # Подпись в заголовке: внутри осей она легла бы на кривую
        ax.set_xlim(right=times[-1])
        title = "Средняя длина очереди (показаны 2 ч после закрытия"
        if overtime >= QUEUE_TAIL:
            title += (f"; очередь расходится в среднем "
                      f"{duration(overtime)}")
        ax.set_title(title + ")")
    return _to_base64(fig)


def histogram_chart(histogram: dict, share_waiting: float):
    """Распределение времени ожидания (только тех, кто ждал)."""
    edges, shares = histogram["edges"], histogram["shares"]
    # Никто не ждал (или доли округлились до нуля) -- рисовать нечего,
    # «0 %» уже видно в показателях
    if not edges or not any(shares):
        return None
    fig = Figure(figsize=(10, 3.4))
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


def short_label(name: str, width: int = 30, lines: int = 2) -> str:
    """Длинное название -- в две строки, дальше обрезается: иначе подписи
    съедают весь график (полное название -- в таблице под ним)."""
    parts = textwrap.wrap(name, width) or [""]
    if len(parts) > lines:
        last = parts[lines - 1][:width - 1].rstrip()
        parts = parts[:lines - 1] + [last + "…"]
    return "\n".join(parts)


def compare_chart(names: list, p95: list, costs: list,
                  errors: list | None = None,
                  limit: float | None = None) -> str:
    """Сравнение сценариев: качество обслуживания и затраты.

    p95 -- 95-й процентиль ожидания в ХУДШИЙ час (тот же критерий,
    по которому проверяется норматив); errors -- его погрешность
    (None -- неизвестна); limit -- норматив, если он у всех один.
    """
    # Высота растёт с числом сценариев: одна полоса не должна занимать
    # весь график, а десять -- сливаться.
    fig = Figure(figsize=(10, 1.4 + 0.5 * len(names)))
    left, right = fig.subplots(1, 2)
    y = range(len(names))
    xerr = _error_bars(errors, p95) if errors and any(errors) else None
    left.barh(list(y), p95, height=0.6, color=P95_COLOR, xerr=xerr,
              capsize=3, error_kw={"ecolor": TEXT_COLOR, "elinewidth": 1})
    if limit is not None:
        left.axvline(limit, color=LIMIT_COLOR, linestyle="--")
        # Подпись над графиком, а не легендой: легенда закрывала полосы.
        left.text(limit, 1.01, f"норматив {limit:g} мин",
                  transform=left.get_xaxis_transform(), ha="center",
                  va="bottom", fontsize=8, color=LIMIT_COLOR)
    left.set_yticks(list(y), [short_label(n) for n in names])
    # Названия вводят пользователи: «$» в них -- обычный символ, а не
    # начало формулы matplotlib (иначе «$\foo$» уронил бы страницу).
    for label in left.get_yticklabels():
        label.set_parse_math(False)
    left.invert_yaxis()
    left.set_xlabel("худший интервал: 95 % ждут не дольше, мин")
    left.grid(axis="x", alpha=0.3)
    right.barh(list(y), costs, height=0.6, color=MEAN_COLOR)
    right.set_yticks(list(y), [""] * len(names))
    right.invert_yaxis()
    right.set_xlabel("затраты на персонал, руб./день")
    # 12000 -> «12 000», как в таблицах на странице.
    right.xaxis.set_major_formatter(
        FuncFormatter(lambda x, _: format_number(x, 0)))
    # Не больше пяти делений: «10 000 12 000 14 000» иначе слипаются.
    right.xaxis.set_major_locator(MaxNLocator(nbins=5))
    right.grid(axis="x", alpha=0.3)
    fig.suptitle("Сравнение сценариев")
    return _to_base64(fig)
