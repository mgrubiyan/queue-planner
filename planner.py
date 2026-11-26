"""Подбор расписания окон и смен сотрудников.

Задача: найти смены с наименьшим числом оплачиваемых часов, при которых
в КАЖДОМ интервале (часе или его части -- шаг задаёт пользователь) 95 %
клиентов ждут не дольше норматива. Окон в каждом интервале открыто
столько, сколько сотрудников на смене, но не больше, чем окон
в помещении. Ниже «час» -- это интервал при шаге 60 мин.

Алгоритм (эвристика, глобальный минимум не гарантируется):
  1. Старт по формуле Эрланга: для каждого часа отдельно берётся
     наименьшее число окон, при котором аналитический 95-й процентиль
     ожидания укладывается в норматив. Эти окна закрываются сменами.
     Формула точна для экспоненциального времени обслуживания; при
     меньшем разбросе она даёт окна с запасом, и лишнее снимает шаг 3.
  2. Жадное добавление: имитация показывает реальные ожидания с учётом
     очереди, переходящей из часа в час. Пока есть нарушения, добавляем
     смену, которая захватывает час с наибольшим 95-м процентилем.
  3. Локальный спуск: пробуем снять по одной смене; если норматив
     по-прежнему выполняется, оставляем расписание без неё.
  4. Проверка на независимой выборке клиентов: подбор мог подогнать
     расписание под случайности одной выборки. Если на другой выборке
     норматив нарушен, смены добавляются в худший час, пока норматив
     не выполнится на обеих.

Все варианты проверяются на одних и тех же клиентах (основная выборка,
метод общих случайных чисел), поэтому сравнение расписаний честное.
"""
from dataclasses import dataclass

import staffing
from erlang import wait_quantile
from services import CHECK_SAMPLE, MAIN_SAMPLE, hourly_stats, run_days

MAX_WINDOWS = 30


@dataclass
class Plan:
    windows: list      # открытых окон по часам
    starts: list       # сколько сотрудников начинают смену в каждый час
    hourly_p95: list   # 95-й процентиль ожидания по часам, мин
    feasible: bool     # выполнен ли норматив во всех часах
    evaluations: int   # сколько расписаний пришлось просимулировать
    # 95-й процентиль по часам на проверочной выборке (None -- без неё)
    check_p95: list | None = None
    # По часам: True -- окно в этот час открыто только потому, что
    # сотрудник уже на смене; для норматива оно не нужно.
    spare: list | None = None


def initial_schedule(arrivals, mean_service, limit,
                     min_windows=1, max_windows=MAX_WINDOWS,
                     slot=60) -> list:
    """Стартовое расписание по формуле Эрланга (каждый интервал
    отдельно). arrivals -- клиентов за интервал длиной slot мин."""
    schedule = []
    for count in arrivals:
        lam = count / slot
        windows = min_windows
        while windows < max_windows:
            stable = lam * mean_service < windows
            if stable and wait_quantile(lam, mean_service, windows) <= limit:
                break
            windows += 1
        schedule.append(windows)
    return schedule


def plan_schedule(arrivals, mean_service, limit, days,
                  max_windows=MAX_WINDOWS, shift_hours=1, min_windows=1,
                  check=True, on_progress=None, service_cv=1.0,
                  slot=60) -> Plan:
    """on_progress(state) -- необязательная функция, которой подбор
    сообщает о ходе работы (для живого индикатора на странице): номер
    шага, текущее расписание, его процентили и число расчётов. Если она
    выбросит исключение, подбор прервётся (так работает отмена)."""
    hours = len(arrivals)
    length = staffing.shift_length(
        staffing.shift_slots(shift_hours, slot), hours)
    cache = {}

    def windows_of(starts):
        # Окно открыто, если за ним есть сотрудник; окон не больше,
        # чем в помещении.
        return [min(n, max_windows)
                for n in staffing.on_shift(starts, length)]

    def evaluate_windows(windows, sample=MAIN_SAMPLE):
        # Одно и то же расписание на одной выборке не симулируем дважды.
        key = (sample, tuple(windows))
        if key not in cache:
            exp = run_days(arrivals, list(windows), mean_service,
                           days, sample, service_cv, slot)
            cache[key] = hourly_stats(exp)["p95_wait"].tolist()
        return cache[key]

    def evaluate(starts, sample=MAIN_SAMPLE):
        return evaluate_windows(windows_of(starts), sample)

    def acceptable(p95_by_hour):
        return all(value <= limit for value in p95_by_hour)

    def report(step, starts):
        # Отчёт берёт процентили только тех расписаний, которые подбор
        # считает и без него (повторно они берутся из cache), поэтому
        # не добавляет расчётов и не меняет результат.
        if on_progress:
            on_progress({"step": step, "windows": windows_of(starts),
                         "p95": evaluate(starts), "evaluations": len(cache)})

    def add_shift(starts, p95_by_hour) -> bool:
        """Добавляет смену в худший час. False -- добавить некуда."""
        windows = windows_of(starts)
        open_hours = [h for h in range(hours) if windows[h] < max_windows]
        if not open_hours:
            return False
        worst = max(open_hours, key=lambda h: p95_by_hour[h])
        if p95_by_hour[worst] <= limit:
            return False  # нарушения остались там, где все окна уже открыты
        # Смена должна захватить худший час и не выйти за закрытие.
        starts[min(worst, hours - length)] += 1
        return True

    # Шаг 1: старт по Эрлангу, окна закрываются сменами.
    need = initial_schedule(arrivals, mean_service, limit,
                            min_windows, max_windows, slot)
    starts = staffing.cover(need, length)
    report(1, starts)

    # Шаг 2: жадно добавляем смены туда, где превышение больше всего.
    while not acceptable(evaluate(starts)):
        report(2, starts)
        if not add_shift(starts, evaluate(starts)):
            break

    feasible = acceptable(evaluate(starts))
    report(2, starts)

    # Шаг 3: снимаем лишние смены, начиная с часов, где их больше всего.
    if feasible:
        improved = True
        while improved:
            improved = False
            for start in sorted(range(hours), key=lambda s: -starts[s]):
                if starts[start] == 0:
                    continue
                trial = starts.copy()
                trial[start] -= 1
                if min(windows_of(trial)) < min_windows:
                    continue
                if acceptable(evaluate(trial)):
                    starts = trial
                    improved = True
                report(3, starts)

    # Шаг 4: проверка на независимой выборке клиентов.
    check_p95 = None
    if feasible and check:
        while True:
            main = evaluate(starts)
            other = evaluate(starts, CHECK_SAMPLE)
            report(4, starts)
            if acceptable(main) and acceptable(other):
                break
            # Худший час -- по большему из двух процентилей.
            excess = [max(a, b) for a, b in zip(main, other)]
            if not add_shift(starts, excess):
                feasible = False
                break
        check_p95 = evaluate(starts, CHECK_SAMPLE)

    # Какие окна открыты только из-за длины смены: если убрать одно окно
    # в этот час (без учёта смен), норматив всё равно выполняется --
    # на основной выборке и, если она была, на проверочной.
    windows = windows_of(starts)
    samples = [MAIN_SAMPLE, CHECK_SAMPLE] if check else [MAIN_SAMPLE]
    spare = [False] * hours
    if feasible and length > 1:
        for hour in range(hours):
            if windows[hour] <= min_windows:
                continue
            trial = windows.copy()
            trial[hour] -= 1
            spare[hour] = all(acceptable(evaluate_windows(trial, s))
                              for s in samples)
            report(4, starts)

    return Plan(windows, starts, evaluate(starts), feasible, len(cache),
                check_p95, spare)
