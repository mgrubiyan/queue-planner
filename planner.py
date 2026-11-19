"""Подбор расписания окон.

Задача: найти расписание (число окон по часам) с минимальным числом
окно-часов, при котором в КАЖДЫЙ час 95 % клиентов ждут не дольше
заданного предела.

Алгоритм (эвристика, глобальный минимум не гарантируется):
  1. Старт по формуле Эрланга: для каждого часа отдельно берётся
     наименьшее число окон, при котором аналитический 95-й процентиль
     ожидания укладывается в предел.
  2. Жадное добавление: симуляция показывает реальные ожидания с учётом
     очереди, переходящей из часа в час. Пока есть нарушения, добавляем
     окно в час с наибольшим превышением.
  3. Локальный спуск: пробуем убрать по одному окну; если критерий
     по-прежнему выполняется, оставляем расписание без этого окна.

Все варианты проверяются на одних и тех же клиентах (один seed, метод
общих случайных чисел), поэтому сравнение расписаний честное.
"""
from dataclasses import dataclass

from erlang import wait_quantile
from services import hourly_stats, run_days

MAX_WINDOWS = 30


@dataclass
class Plan:
    windows: list      # найденное расписание
    hourly_p95: list   # 95-й процентиль ожидания по часам, мин
    feasible: bool     # выполнен ли критерий во всех часах
    evaluations: int   # сколько расписаний пришлось просимулировать


def initial_schedule(arrivals_per_hour, mean_service, limit,
                     min_windows=1) -> list:
    """Стартовое расписание по формуле Эрланга (каждый час отдельно)."""
    schedule = []
    for per_hour in arrivals_per_hour:
        lam = per_hour / 60.0
        windows = min_windows
        while windows < MAX_WINDOWS:
            stable = lam * mean_service < windows
            if stable and wait_quantile(lam, mean_service, windows) <= limit:
                break
            windows += 1
        schedule.append(windows)
    return schedule


def plan_schedule(arrivals_per_hour, mean_service, limit, days, seed,
                  min_windows=1) -> Plan:
    cache = {}

    def evaluate(windows):
        # Одно и то же расписание не симулируем дважды.
        key = tuple(windows)
        if key not in cache:
            exp = run_days(arrivals_per_hour, list(windows), mean_service,
                           days, seed)
            cache[key] = hourly_stats(exp)["p95_wait"].tolist()
        return cache[key]

    def acceptable(p95_by_hour):
        return all(value <= limit for value in p95_by_hour)

    windows = initial_schedule(arrivals_per_hour, mean_service, limit,
                               min_windows)

    # Шаг 2: жадно добавляем окна туда, где превышение больше всего.
    while not acceptable(evaluate(windows)):
        p95_by_hour = evaluate(windows)
        open_hours = [h for h in range(len(windows))
                      if windows[h] < MAX_WINDOWS]
        if not open_hours:
            break
        worst = max(open_hours, key=lambda h: p95_by_hour[h])
        if p95_by_hour[worst] <= limit:
            break  # нарушения остались только там, где окон уже максимум
        windows[worst] += 1

    feasible = acceptable(evaluate(windows))

    # Шаг 3: убираем лишние окна, начиная с часов, где их больше всего.
    if feasible:
        improved = True
        while improved:
            improved = False
            for hour in sorted(range(len(windows)),
                               key=lambda h: -windows[h]):
                if windows[hour] <= min_windows:
                    continue
                trial = windows.copy()
                trial[hour] -= 1
                if acceptable(evaluate(trial)):
                    windows = trial
                    improved = True

    return Plan(windows, evaluate(windows), feasible, len(cache))
