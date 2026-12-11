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
import json
import textwrap
import threading

from collections import OrderedDict
from functools import cache, lru_cache, wraps

from matplotlib.colors import same_color
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.font_manager import FontProperties, findfont
from matplotlib.ft2font import FT2Font
from matplotlib.text import Text
from matplotlib.ticker import FuncFormatter, MaxNLocator, MultipleLocator

from formatting import format_number, format_wait_text
from services import QUEUE_TAIL

# Цвета -- те же, что в static/style.css. Синий (--ok-fill) и оранжевый
# (--bad-fill) значат только норматив: выполнен или нарушен (им же
# нарисована линия норматива). Всё остальное -- нейтральное: среднее
# (--bar-strong), очередь, гистограмма и затраты (NEUTRAL_COLOR).
OK_COLOR = "#2160d9"
LIMIT_COLOR = "#e2620f"
MEAN_COLOR = "#b9c1cb"
NEUTRAL_COLOR = "#6f7885"
TEXT_COLOR = "#1c2128"
MUTED_COLOR = "#5a6270"
BORDER_COLOR = "#c6ccd4"
# Фон панели графика (--surface, белый). На единицу темнее белого: цвета
# -- ключи DARK_COLORS, и белый уже занят фоном легенды (LEGEND_BG).
SURFACE_COLOR = "#fffffe"
# Цвета, которые matplotlib берёт сам: подписи легенды и общий заголовок
# (чёрный), фон и рамка легенды.
DEFAULT_TEXT = "#000000"
LEGEND_BG = "#ffffff"
LEGEND_EDGE = "#cccccc"

# Графики очереди и ожидания стоят в узкой колонке страницы сценария:
# фигура меньше, чтобы подписи остались читаемыми, дюймы
SIDE_WIDTH = 5.2
SIDE_HEIGHT = 3.4

# Потолок шкалы сравнения по часам -- во столько нормативов
CAP = 3

# Тёмная тема. График -- картинка <img>, стили страницы на неё не
# действуют, поэтому SVG переключает цвета сам: в него встраивается
# <style> с @media (prefers-color-scheme: dark), который подменяет
# цвета, записанные matplotlib в атрибутах style. Фон у SVG прозрачный,
# его даёт панель .chart-wrap -- светлая или тёмная, как вся страница.
DARK_COLORS = {
    TEXT_COLOR: "#dfe3e9",
    DEFAULT_TEXT: "#dfe3e9",
    MUTED_COLOR: "#9aa3af",
    BORDER_COLOR: "#3b434e",
    LEGEND_EDGE: "#3b434e",
    LEGEND_BG: "#161a20",
    OK_COLOR: "#5b8def",
    LIMIT_COLOR: "#ef8a3e",
    MEAN_COLOR: "#4b5460",
    NEUTRAL_COLOR: "#7c8592",
    SURFACE_COLOR: "#161a20",
}
DARK_RULES = "".join(
    f'[style*="{prop}: {light}"] {{ {prop}: {dark} !important; }}'
    for light, dark in DARK_COLORS.items() for prop in ("fill", "stroke"))
DARK_STYLE = ("<style>@media (prefers-color-scheme: dark) "
              f"{{{DARK_RULES}}}</style>")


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
    # Текст без явного цвета (легенда, общий заголовок) matplotlib пишет
    # в SVG без цвета, то есть чёрным, и тёмная тема его не находит
    for text in fig.findobj(Text):
        if same_color(text.get_color(), "black"):
            text.set_color(TEXT_COLOR)
    buffer = io.BytesIO()
    # Date=None: без даты создания, одинаковые данные -- одинаковый файл.
    fig.savefig(buffer, format="svg", bbox_inches="tight", transparent=True,
                metadata={"Date": None})
    svg = buffer.getvalue().decode("utf-8")
    # <style> -- сразу после открывающего тега <svg ...>
    tag_end = svg.index(">", svg.index("<svg")) + 1
    svg = svg[:tag_end] + DARK_STYLE + svg[tag_end:]
    return base64.b64encode(svg.encode("utf-8")).decode("ascii")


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


def state_color(value: float, limit: float) -> str:
    """Цвет столбика ожидания: синий -- норматив выполнен, оранжевый --
    нарушен (тот же признак, что у Run.meets_limit)."""
    return LIMIT_COLOR if value > limit else OK_COLOR


# Графики страницы сценария: расчёт после сохранения не меняется (новый
# расчёт -- новый Run), а три графика на слабом сервере рисуются около
# секунды на каждый показ страницы. Готовая картинка запоминается по
# аргументам; 24 последних -- несколько мегабайт.
MEMO_SIZE = 24
_memo_store = OrderedDict()
_memo_lock = threading.Lock()


def memo(draw):
    """Запоминает картинку draw по аргументам (списки и словари -- через
    JSON: lru_cache их не принимает). Запросы идут в несколько потоков,
    поэтому кэш -- под блокировкой; рисование -- вне её."""
    @wraps(draw)
    def cached(*args, **kwargs):
        key = (draw.__name__,
               json.dumps([args, kwargs], sort_keys=True, default=str))
        with _memo_lock:
            if key in _memo_store:
                _memo_store.move_to_end(key)
                return _memo_store[key]
        image = draw(*args, **kwargs)
        with _memo_lock:
            _memo_store[key] = image
            while len(_memo_store) > MEMO_SIZE:
                _memo_store.popitem(last=False)
        return image
    return cached


@memo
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
    mean = ax.bar([i - 0.2 for i in x], [h["mean_wait"] for h in hourly],
                  0.4, color=MEAN_COLOR)
    p95 = [h["p95_wait"] for h in hourly]
    yerr = _error_bars(errors, p95) if errors else None
    p95_label = "95 % клиентов ждут не дольше"
    if yerr:
        p95_label += " (± погрешность)"
    # Цвет столбика процентиля -- выполнен ли норматив
    ax.bar([i + 0.2 for i in x], p95, 0.4,
           color=[state_color(v, limit) for v in p95],
           yerr=yerr, capsize=3,
           error_kw={"ecolor": TEXT_COLOR, "elinewidth": 1})
    line = ax.axhline(limit, color=LIMIT_COLOR, linestyle="--")
    ax.set_xticks(list(x), tick_labels([starts[h["hour"]] for h in hourly]))
    ax.set_ylabel("ожидание, мин")
    ax.set_title("Ожидание в очереди по " +
                 ("часу прихода" if by_hour else "интервалу прихода"))
    ax.grid(axis="y", alpha=0.3)
    # Легенда под графиком, чтобы не закрывать высокие столбцы
    ax.legend([mean, Patch(color=OK_COLOR), Patch(color=LIMIT_COLOR), line],
              ["среднее", f"{p95_label}: в норме", "95 %: норматив нарушен",
               f"норматив {limit:g} мин"],
              fontsize=8, ncol=2, loc="upper center",
              bbox_to_anchor=(0.5, -0.12), frameon=False)
    return _to_base64(fig)


def clock_label(hour: float) -> str:
    """Время суток в часах -> подпись оси: 9.25 -> «9:15». Через целые
    минуты, чтобы 9.9999 не стало «9:60»."""
    minutes = round(hour * 60)
    return f"{minutes // 60}:{minutes % 60:02d}"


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


@memo
def queue_chart(queue: list, open_hour: float, hours: int,
                overtime: float = 0.0, slot: int = 60) -> str:
    """Средняя длина очереди в течение дня.

    overtime -- среднее время после закрытия, пока расходится очередь,
    мин. Если хотя бы в один день очередь не разошлась за QUEUE_TAIL,
    хвост обрезается; когда и в среднем она расходится дольше, в
    заголовке написано, сколько.

    График узкий: на странице сценария он стоит в колонке рядом
    с «Живым днём»."""
    fig = Figure(figsize=(SIDE_WIDTH, SIDE_HEIGHT))
    ax = fig.subplots()
    queue, cut = crop_tail(queue, hours, slot)
    # open_hour -- время открытия в часах (8.5 -- это 8:30)
    times = [open_hour + minute / 60 for minute in range(len(queue))]
    ax.plot(times, queue, color=NEUTRAL_COLOR, linewidth=1.2)
    ax.fill_between(times, queue, color=NEUTRAL_COLOR, alpha=0.2)
    ax.axvline(open_hour + hours * slot / 60, color="grey", linestyle=":",
               label="закрытие")
    ax.set_xlabel("время суток, ч")
    ax.set_ylabel("человек в очереди")
    ax.set_ylim(bottom=0)  # при пустой очереди ось не уходит в минус
    # Короткий день (час-два): деления по 15 или 30 мин с подписями
    # «9:30», а не дробные часы «9.2»
    day = hours * slot / 60
    if day <= 4:
        ax.xaxis.set_major_locator(MultipleLocator(0.25 if day <= 2 else 0.5))
        ax.xaxis.set_major_formatter(
            FuncFormatter(lambda x, _: clock_label(x)))
    ax.set_title("Средняя длина очереди")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    if cut:
        # Подпись в заголовке: внутри осей она легла бы на кривую
        ax.set_xlim(right=times[-1])
        title = "Средняя длина очереди\n(показаны 2 ч после закрытия"
        if overtime >= QUEUE_TAIL:
            title += (f"; очередь расходится в среднем "
                      f"{duration(overtime)}")
        ax.set_title(title + ")")
    return _to_base64(fig)


@memo
def histogram_chart(histogram: dict, share_waiting: float):
    """Распределение времени ожидания (только тех, кто ждал); узкий,
    как queue_chart."""
    edges, shares = histogram["edges"], histogram["shares"]
    # Никто не ждал (или доли округлились до нуля) -- рисовать нечего,
    # «0 %» уже видно в показателях
    if not edges or not any(shares):
        return None
    fig = Figure(figsize=(SIDE_WIDTH, SIDE_HEIGHT))
    ax = fig.subplots()
    widths = [b - a for a, b in zip(edges, edges[1:])]
    ax.bar(edges[:-1], [s * 100 for s in shares], width=widths,
           align="edge", color=NEUTRAL_COLOR, edgecolor=TEXT_COLOR,
           linewidth=0.5)
    ax.set_xlabel("ожидание, мин")
    ax.set_ylabel("% всех клиентов")
    ax.set_title(f"Распределение ожидания\n(ждали {share_waiting * 100:.0f} % "
                 "клиентов, остальные — 0 мин)")
    ax.grid(axis="y", alpha=0.3)
    return _to_base64(fig)


@cache
def _glyphs() -> frozenset:
    """Коды символов, которые есть в шрифте графиков (DejaVu Sans)."""
    return frozenset(FT2Font(findfont(FontProperties())).get_charmap())


def drawable(name: str) -> str:
    """Название без символов, которых нет в шрифте графиков (эмодзи
    вроде 📮 или ⭐): вместо них рисовались бы пустые квадраты."""
    kept = "".join(ch for ch in name if ord(ch) in _glyphs())
    return " ".join(kept.split())


def short_label(name: str, width: int = 30, lines: int = 2) -> str:
    """Длинное название -- в две строки, дальше обрезается: иначе подписи
    съедают весь график (полное название -- в таблице под ним)."""
    parts = textwrap.wrap(drawable(name), width) or [""]
    if len(parts) > lines:
        last = parts[lines - 1][:width - 1].rstrip()
        parts = parts[:lines - 1] + [last + "…"]
    return "\n".join(parts)


def series_label(name: str, number: int, width: int = 30,
                 lines: int = 2) -> str:
    """Подпись сценария на графике. Название из одних эмодзи рисовать
    нечем -- тогда «сценарий N» (N -- строка таблицы)."""
    label = short_label(name, width, lines) or f"сценарий {number}"
    # Подпись с «_» в начале matplotlib в легенду не берёт
    return " " + label if label.startswith("_") else label


def _cap(limits, peaks: list) -> float | None:
    """Потолок шкалы сравнения -- CAP наибольших нормативов, если что-то
    выше него: иначе перегрузка (десятки суток) прячет остальные
    столбики. limits -- норматив каждого сценария (пусто -- неизвестны),
    peaks -- наибольшее значение каждого."""
    top = CAP * max(limits) if limits else None
    return top if top and max(peaks) > top else None


def _common(limits) -> float | None:
    """Норматив, если он у всех сценариев один, иначе None."""
    return limits[0] if limits and len(set(limits)) == 1 else None


def _mark_clipped(ax, k: int, top: float, value: float,
                  vertical: bool, **text) -> None:
    """Обрезанный потолком столбик k: разрыв у конца (он обрезан, а не
    равен потолку) и настоящее значение за концом."""
    gap, across = [top * 0.9] * 2, [k - 0.35, k + 0.35]
    ax.plot(*((across, gap) if vertical else (gap, across)),
            color=SURFACE_COLOR, linewidth=2.5)
    label = format_wait_text(value)
    if vertical:
        ax.text(k, top, label, ha="center", va="bottom", **text)
    else:
        ax.text(top, k, " " + label, ha="left", va="center", **text)


def compare_hourly_chart(names: list, starts: list, p95: list,
                         limits: list | None = None) -> str:
    """95-й процентиль ожидания по часам для нескольких сценариев с
    одинаковыми часами работы: у каждого сценария свой маленький график
    на общей шкале (линии на одном графике сливались, а одинаковые
    закрывали друг друга). Столбик -- выполнен ли норматив сценария
    в этот час; limits -- норматив каждого сценария (пусто -- столбики
    нейтральные). starts -- начало интервалов (минуты от полуночи)."""
    return _compare_hourly(tuple(names), tuple(starts),
                           tuple(map(tuple, p95)), tuple(limits or ()))


# Расчёты не меняются, а график на 12 сценариев рисуется ~0,3 с и
# занимает десятки МБ: повторный показ того же сравнения -- из кэша
@lru_cache(maxsize=8)
def _compare_hourly(names: tuple, starts: tuple, p95: tuple,
                    limits: tuple) -> str:
    count = len(names)
    cols = 2 if count in (2, 4) else min(count, 3)
    rows = -(-count // cols)
    fig = Figure(figsize=(10, 0.9 + 2.1 * rows), layout="constrained")
    axes = list(fig.subplots(rows, cols, sharex=True, sharey=True,
                             squeeze=False).flat)
    x = list(range(len(starts)))
    # В маленьком графике -- не больше шести подписей по оси
    step = max(1, -(-len(starts) // 6))
    labels = [text if i % step == 0 else ""
              for i, text in enumerate(tick_labels(list(starts)))]
    # Шкала -- не выше трёх нормативов, как столбики «По часам»
    top = _cap(limits, [max(values) for values in p95])
    for i, (ax, name, values) in enumerate(zip(axes, names, p95)):
        limit = limits[i] if limits else None
        colors = ([state_color(v, limit) for v in values]
                  if limit is not None else NEUTRAL_COLOR)
        ax.bar(x, [min(v, top) for v in values] if top else values, 0.7,
               color=colors)
        for k, v in enumerate(values if top else []):
            if v > top:
                _mark_clipped(ax, k, top, v, True, fontsize=7,
                              rotation=90 if len(x) > 10 else 0)
        if limit is not None:
            ax.axhline(limit, color=LIMIT_COLOR, linestyle="--", linewidth=1)
        # «$» в названии -- обычный символ, а не начало формулы
        ax.set_title(series_label(name, i + 1, 34), fontsize=9,
                     loc="left", parse_math=False)
        ax.set_xticks(x, labels)
        # sharex подписывает часы только в нижнем ряду; если под графиком
        # пустая клетка (5 сценариев в три столбца), подписи нужны ему
        if i + cols >= count:
            ax.tick_params(labelbottom=True)
        ax.grid(axis="y", alpha=0.3)
    for ax in axes[count:]:
        ax.set_visible(False)
    axes[0].set_ylim(0, top * 1.2 if top else None)
    axes[0].yaxis.set_major_formatter(
        FuncFormatter(lambda v, _: format_number(v, 0)))
    fig.supylabel("95 % ждут не дольше, мин", fontsize=9)
    if limits:
        common = _common(limits)
        fig.legend([Patch(color=OK_COLOR), Patch(color=LIMIT_COLOR),
                    Line2D([], [], color=LIMIT_COLOR, linestyle="--")],
                   ["норматив выполнен", "норматив нарушен",
                    f"норматив {common:g} мин" if common is not None
                    else "норматив сценария"],
                   loc="outside lower center", ncols=3, fontsize=8,
                   frameon=False)
    return _to_base64(fig)


def compare_chart(names: list, p95: list, costs: list,
                  errors: list | None = None,
                  limits: list | None = None) -> str:
    """Сравнение сценариев: качество обслуживания и затраты.

    p95 -- 95-й процентиль ожидания в ХУДШИЙ час (тот же критерий,
    по которому проверяется норматив); errors -- его погрешность
    (None -- неизвестна); limits -- норматив каждого сценария.
    """
    # Высота растёт с числом сценариев: одна полоса не должна занимать
    # весь график, а десять -- сливаться.
    fig = Figure(figsize=(10, 1.4 + 0.5 * len(names)))
    left, right = fig.subplots(1, 2)
    y = range(len(names))
    # Шкала -- не дальше CAP нормативов, как на графике по часам
    top = _cap(limits, p95)
    shown = [min(v, top) for v in p95] if top else p95
    # Цвет -- по нормативу своего сценария
    colors = ([state_color(v, limit) for v, limit in zip(p95, limits)]
              if limits else NEUTRAL_COLOR)
    left.barh(list(y), shown, height=0.6, color=colors)
    # «Усы» погрешности -- у необрезанных полос: у обрезанной её не видно
    marked = [k for k, e in enumerate(errors or [])
              if e and not (top and p95[k] > top)]
    if marked:
        values = [p95[k] for k in marked]
        left.errorbar(values, marked, fmt="none", ecolor=TEXT_COLOR,
                      xerr=_error_bars([errors[k] for k in marked], values),
                      elinewidth=1, capsize=3)
    for k, v in enumerate(p95 if top else []):
        if v > top:
            _mark_clipped(left, k, top, v, False, fontsize=8)
    if top:
        reach = [p95[k] + errors[k] for k in marked]
        left.set_xlim(0, max([top * 1.25, *reach]))
    common = _common(limits)
    if common is not None:
        left.axvline(common, color=LIMIT_COLOR, linestyle="--")
        # Подпись над графиком, а не легендой: легенда закрывала полосы.
        left.text(common, 1.01, f"норматив {common:g} мин",
                  transform=left.get_xaxis_transform(), ha="center",
                  va="bottom", fontsize=8, color=LIMIT_COLOR)
    elif limits:
        # Нормативы разные: у каждой полосы -- отметка своего
        for k, limit in enumerate(limits):
            left.plot([limit, limit], [k - 0.42, k + 0.42],
                      color=LIMIT_COLOR, linestyle="--", linewidth=1.2)
        left.text(0, 1.01, "пунктир — норматив сценария",
                  transform=left.transAxes, ha="left", va="bottom",
                  fontsize=8, color=LIMIT_COLOR)
    left.set_yticks(list(y), [series_label(n, i + 1)
                              for i, n in enumerate(names)])
    # Названия вводят пользователи: «$» в них -- обычный символ, а не
    # начало формулы matplotlib (иначе «$\foo$» уронил бы страницу).
    for label in left.get_yticklabels():
        label.set_parse_math(False)
    left.invert_yaxis()
    left.set_xlabel("худший интервал: 95 % ждут не дольше, мин")
    left.grid(axis="x", alpha=0.3)
    # При перегрузке процентиль доходит до сотен тысяч минут: числа
    # с пробелами и не больше пяти делений, иначе подписи слипаются
    left.xaxis.set_major_formatter(
        FuncFormatter(lambda x, _: format_number(x, 0)))
    left.xaxis.set_major_locator(MaxNLocator(nbins=5))
    right.barh(list(y), costs, height=0.6, color=NEUTRAL_COLOR)
    right.set_yticks(list(y), [""] * len(names))
    right.invert_yaxis()
    right.set_xlabel("затраты на персонал, руб./день")
    # 12000 -> «12 000», как в таблицах на странице; от 10 млн -- «40 млн»:
    # девятизначные подписи (перегрузка) слипались
    millions = max(costs) >= 1e7
    right.xaxis.set_major_formatter(FuncFormatter(
        lambda x, _: f"{format_number(x / 1e6, 0)} млн" if millions
        else format_number(x, 0)))
    # Не больше пяти делений: «10 000 12 000 14 000» иначе слипаются.
    # В миллионах -- без шага 2,5: «2,5 млн» округлилось бы в «2 млн»
    right.xaxis.set_major_locator(MaxNLocator(
        nbins=5, steps=[1, 2, 5, 10] if millions else None))
    right.grid(axis="x", alpha=0.3)
    return _to_base64(fig)
