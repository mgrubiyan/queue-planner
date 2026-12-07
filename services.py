"""Прогон сценария: многократная имитация дня и обработка результатов.

Здесь соединяются ядро имитации (sim.py) и pandas: результаты всех дней
собираются в одну таблицу, по которой считаются показатели и данные для
графиков.
"""
from dataclasses import dataclass
from random import Random

import numpy as np
import pandas as pd

import staffing
from sim import simulate

# Выборки клиентов. Номер выборки задаёт начальное значение генератора
# случайных чисел: одна и та же выборка -- одни и те же клиенты, поэтому
# расчёт воспроизводим, а разные расписания сравниваются честно.
# Подобранное расписание дополнительно проверяется на другой выборке.
MAIN_SAMPLE = 1
CHECK_SAMPLE = 2


@dataclass
class Experiment:
    # Столбцы: day, arrival, wait и hour -- номер интервала прихода
    # (при шаге 60 мин -- часа; имя осталось от почасовой модели)
    waits: pd.DataFrame
    days: int
    hours: int           # число интервалов в дне
    busy_minutes: float  # суммарное занятое время окон за все дни
    overtimes: list      # сверхурочное время по дням, мин
    unserved: int        # необслуженные клиенты за все дни
    slot: int = 60       # длина интервала, мин


def run_days(arrivals, windows, mean_service, days,
             sample=MAIN_SAMPLE, service_cv=1.0, slot=60) -> Experiment:
    """Имитирует `days` рабочих дней подряд на выборке клиентов `sample`.
    arrivals -- клиентов за интервал длиной slot мин;
    service_cv -- разброс времени обслуживания (см. sim.simulate)."""
    rates = [count / slot for count in arrivals]
    rng = Random(sample)
    # Клиенты каждого дня -- массив NumPy (приход, ожидание), а не кортеж
    # Python на клиента: на крупном сценарии это сотни тысяч строк, и
    # пик памяти расчёта меньше примерно на 70 МБ.
    customers, day_numbers = [np.empty((0, 2))], [np.empty(0)]
    overtimes, busy, unserved = [], 0.0, 0
    for day in range(days):
        res = simulate(rates, windows, mean_service, rng, service_cv, slot)
        # Длительность обслуживания (третий столбец) здесь не нужна; копия,
        # а не срез, чтобы массив дня с ней не жил до concatenate
        today = np.array(res.customers, dtype=float).reshape(-1, 3)[:, :2]
        today = today.copy()
        customers.append(today)
        day_numbers.append(np.full(len(today), day, dtype=float))
        busy += res.area_busy
        overtimes.append(res.overtime)
        unserved += res.unserved
    table = np.concatenate(customers)
    frame = pd.DataFrame({"day": np.concatenate(day_numbers),
                          "arrival": table[:, 0], "wait": table[:, 1]})
    frame["hour"] = (frame["arrival"] // slot).astype(int)
    return Experiment(frame, days, len(rates), busy, overtimes, unserved,
                      slot)


def day_trace(arrivals, windows, mean_service, day=0, sample=MAIN_SAMPLE,
              service_cv=1.0, slot=60) -> list:
    """Клиенты одного дня для анимации: [приход, начало обслуживания,
    уход, номер окна] в минутах от открытия, по порядку начала.

    Это тот же день `day`, что в run_days: каждый вызов simulate берёт
    из общего генератора ровно два числа (sim.py:71-72), поэтому 2*day
    чисел пропускаются. При одних arrivals и выборке клиенты одинаковы
    при любых windows -- на этом строится показ «до и после подбора»."""
    rng = Random(sample)
    for _ in range(2 * day):
        rng.getrandbits(64)
    rates = [count / slot for count in arrivals]
    res = simulate(rates, windows, mean_service, rng, service_cv, slot)
    return assign_windows(res.customers, windows, slot)


def open_windows(windows, slot, t) -> int:
    """Сколько окон открыто в момент t. После закрытия действует
    расписание последнего интервала. Ровно на границе интервалов --
    большее из двух: уход клиента в этот момент модель обрабатывает
    раньше смены расписания (sim.py:35), и следующий клиент успевает
    начать обслуживание при старом числе окон (бывает при постоянном
    времени обслуживания)."""
    last = len(windows) - 1
    opened = windows[min(int(t // slot), last)]
    boundary = round(t / slot)
    if 0 < boundary <= last + 1 and abs(t - boundary * slot) < 1e-9:
        opened = max(opened, windows[boundary - 1],
                     windows[min(boundary, last)])
    return opened


def assign_windows(customers, windows, slot) -> list:
    """Модель считает только число занятых окон; для картинки клиенту
    нужно конкретное окно. Открыты окна 0..n-1 (n -- по расписанию
    интервала), клиент идёт в свободное с меньшим номером. Закрытое окно
    дослуживает своего клиента, как в модели, поэтому новые клиенты
    в окна с номером >= n не попадают."""
    free_at = [0.0] * max(windows)  # когда окно освободится
    rows = []
    for arrived, wait, service in customers:
        start = arrived + wait
        opened = open_windows(windows, slot, start)
        # Допуск: уход и начало следующего обслуживания -- одно событие
        window = next((i for i in range(opened)
                       if free_at[i] <= start + 1e-9), None)
        if window is None:  # совпадение моментов до последнего бита
            window = min(range(len(free_at)), key=free_at.__getitem__)
        free_at[window] = start + service
        rows.append([arrived, start, start + service, window])
    return rows


def hourly_stats(exp: Experiment) -> pd.DataFrame:
    """Показатели по интервалу прихода клиента (строка на каждый
    интервал; при шаге 60 мин -- на каждый час)."""
    grouped = exp.waits.groupby("hour")["wait"]
    table = pd.DataFrame({
        "customers": grouped.size() / exp.days,
        "mean_wait": grouped.mean(),
        "p95_wait": grouped.quantile(0.95),
    })
    # Интервалы без клиентов тоже должны попасть в таблицу, с нулями.
    return table.reindex(range(exp.hours), fill_value=0.0)


# Сколько минут после закрытия хранится профиль очереди. При перегрузке
# очередь расходится десятки часов, и полный профиль занимал бы мегабайты
# на сценарий; график всё равно показывает только 2 ч после закрытия.
# Одна лишняя минута -- признак, что очередь к этому времени не разошлась.
QUEUE_TAIL = 120


def queue_profile(exp: Experiment) -> np.ndarray:
    """Средняя длина очереди на каждой минуте от открытия (не дальше
    QUEUE_TAIL + 1 мин после закрытия).

    Клиент стоит в очереди с момента прихода до начала обслуживания.
    Вместо перебора минут используется разностный массив: +1 в минуту
    прихода, -1 в минуту начала обслуживания, затем накопленная сумма.
    """
    waiting = exp.waits[exp.waits["wait"] > 0]
    day = exp.hours * exp.slot  # длина рабочего дня, мин
    length = int(np.ceil(day + max(exp.overtimes, default=0)))
    length = min(length, day + QUEUE_TAIL + 1)
    diff = np.zeros(length + 2)
    start = np.ceil(waiting["arrival"].to_numpy()).astype(int)
    end = np.ceil((waiting["arrival"] + waiting["wait"]).to_numpy())
    # Ушедшие за обрезанный конец -- в последнюю ячейку, которая
    # отбрасывается ниже
    np.add.at(diff, np.minimum(start, length + 1), 1)
    np.add.at(diff, np.minimum(end.astype(int), length + 1), -1)
    return np.cumsum(diff)[:length + 1] / exp.days


def wait_histogram(exp: Experiment, bins: int = 30) -> dict:
    """Распределение ненулевых ожиданий (доли от всех клиентов)."""
    waits = exp.waits["wait"].to_numpy()
    positive = waits[waits > 0]
    if positive.size == 0:
        return {"edges": [], "shares": []}
    counts, edges = np.histogram(positive, bins=bins)
    return {"edges": edges.round(2).tolist(),
            "shares": (counts / waits.size).round(4).tolist()}


def summarize(exp: Experiment, windows, hourly_pay: float,
              shift_hours: int = 1) -> dict:
    """Итоговые показатели сценария за все дни."""
    waits = exp.waits["wait"]
    total = len(waits)
    mean_overtime = float(np.mean(exp.overtimes)) if exp.overtimes else 0.0
    # Доступное время окон: по расписанию плюс сверхурочные.
    available = (sum(windows) * exp.slot * exp.days
                 + sum(exp.overtimes) * windows[-1])
    # Оплачиваются целые смены, а после закрытия -- сверхурочная работа
    # окон последнего интервала, пока не уйдёт очередь.
    shift = staffing.shift_slots(shift_hours, exp.slot)
    paid_hours = (staffing.paid_hours(windows, shift, exp.slot)
                  + mean_overtime / 60 * windows[-1])
    return {
        "customers_per_day": total / exp.days,
        "mean_wait": float(waits.mean()) if total else 0.0,
        "p95_wait": float(waits.quantile(0.95)) if total else 0.0,
        "max_wait": float(waits.max()) if total else 0.0,
        "p_wait": float((waits > 0).mean()) if total else 0.0,
        "utilization": exp.busy_minutes / available if available else 0.0,
        "overtime": mean_overtime,
        "unserved_per_day": exp.unserved / exp.days,
        "cost_per_day": paid_hours * hourly_pay,
    }


def run_scenario(arrivals, windows, mean_service, days,
                 hourly_pay, shift_hours=1,
                 service_cv=1.0, slot=60) -> tuple[dict, dict]:
    """Полный прогон: (итоговые показатели, данные для графиков)."""
    exp = run_days(arrivals, windows, mean_service, days,
                   service_cv=service_cv, slot=slot)
    hourly = hourly_stats(exp)
    details = {
        "hourly": [
            # 4 знака: проверка норматива на странице должна совпадать
            # с проверкой в planner.py, грубое округление могло бы её сдвинуть
            {"hour": int(h), "customers": round(row.customers, 4),
             "mean_wait": round(row.mean_wait, 4),
             "p95_wait": round(row.p95_wait, 4)}
            for h, row in hourly.iterrows()
        ],
        "queue": queue_profile(exp).round(3).tolist(),
        "histogram": wait_histogram(exp),
        "ci": confidence(exp),
    }
    return summarize(exp, windows, hourly_pay, shift_hours), details


# Погрешность оценок -- 95 % доверительный интервал по методу независимых
# повторений. Каждый имитируемый день начинается с пустого зала и не
# зависит от остальных, то есть дни -- независимые повторения опыта.
# Дни делятся на GROUPS групп (по 20 при 200 днях, чтобы процентиль внутри
# группы был устойчивым), показатель считается отдельно по каждой группе,
# а разброс между группами даёт половину ширины интервала:
# t(0,975; g - 1) * s / sqrt(g).
GROUPS = 10
# Квантили t-распределения Стьюдента t(0,975) по числу степеней свободы.
T_975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447,
         7: 2.365, 8: 2.306, 9: 2.262}


def half_width(values) -> float | None:
    """Половина ширины 95 % интервала по значениям групп (None -- нет
    разброса: например, в этот час никто не ждал)."""
    values = np.asarray(values, dtype=float)
    # Меньше двух групп с клиентами (поток почти нулевой) -- разброс
    # оценить не по чему
    if values.size < 2:
        return None
    half = T_975[values.size - 1] * values.std(ddof=1) / np.sqrt(values.size)
    return round(float(half), 4) if half >= 0.005 else None


def confidence(exp: Experiment) -> dict:
    """Погрешность среднего ожидания, процентилей и доли ждавших."""
    groups = min(GROUPS, exp.days)
    if groups < 2:
        return {}
    # Остаток от деления, а не целая часть: при числе дней, не кратном
    # числу групп, ни один день не теряется.
    frame = exp.waits.assign(group=exp.waits["day"].astype(int) % groups)
    waits = frame.groupby("group")["wait"]
    # Группа, где в этом интервале никто не пришёл, не даёт значения (NaN):
    # нулём она сузила бы интервал, хотя ничего не измеряла
    hourly = (frame.groupby(["group", "hour"])["wait"].quantile(0.95)
              .unstack().reindex(columns=range(exp.hours)))
    return {
        "groups": groups,
        "days": exp.days,
        "mean_wait": half_width(waits.mean()),
        "p95_wait": half_width(waits.quantile(0.95)),
        "p_wait": half_width(waits.apply(lambda w: (w > 0).mean())),
        "hourly_p95": [half_width(hourly[h].dropna())
                       for h in hourly.columns],
    }
