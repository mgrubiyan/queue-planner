"""«Попробуйте сами»: проверка расписания с ползунков, без сохранения.

Ползунки на странице сценария (static/sandbox.js) задают окна по
интервалам. Пока ползунок двигают, браузер сам считает оценку по формуле
Эрланга; когда отпускают -- сервер прогоняет имитацию на той же выборке
клиентов, что и страница. Поэтому при неизменных окнах цифры совпадают
с цифрами страницы, а разница при изменённых вызвана только расписанием.
"""
from flask import jsonify

from models import Scenario
from scenarios import CALC_SLOT, parse_windows, planning_days
from services import run_scenario

# Ползунки дёргают часто, а сервер -- один процесс на 4 потока: ждать
# свободного расчёта долго нельзя, иначе ждущие запросы займут все потоки
# и сайт перестанет отвечать. Не дождались -- 503, браузер повторит.
TRY_WAIT = 1  # с

# Уже посчитанные расписания: (параметры сценария, окна, дни) ->
# (p95 по интервалам, затраты в день). Те же окна с другой вкладки не
# считаются заново; у большого сценария здесь же хранится база сравнения --
# текущие окна на укороченной выборке. Пишется только под CALC_SLOT.
CACHE_SIZE = 64
_cache: dict = {}


class Busy(Exception):
    """Расчёт занят дольше TRY_WAIT."""


def outcome(scenario: Scenario, windows: list, days: int) -> tuple:
    """(95-й процентиль ожидания по интервалам, затраты в день)."""
    run = scenario.latest
    if run and windows == scenario.windows and days == scenario.days:
        return ([h["p95_wait"] for h in run.details["hourly"]],
                run.cost_per_day)
    key = (tuple(scenario.arrivals), scenario.mean_service,
           scenario.service_cv, scenario.slot, scenario.window_cost,
           scenario.shift_hours, tuple(windows), days)
    hit = _cache.get(key)
    if hit is None:
        if not CALC_SLOT.acquire(timeout=TRY_WAIT):
            raise Busy
        try:
            # Тот же прогон, что у сохранённого расчёта: цифры сравнимы
            summary, details = run_scenario(
                scenario.arrivals, windows, scenario.mean_service, days,
                scenario.window_cost, scenario.shift_hours,
                scenario.service_cv, scenario.slot)
            hit = ([h["p95_wait"] for h in details["hourly"]],
                   summary["cost_per_day"])
            if len(_cache) >= CACHE_SIZE:
                _cache.pop(next(iter(_cache)))
            _cache[key] = hit
        finally:
            CALC_SLOT.release()
    return hit


def evaluate(scenario: Scenario, args):
    """Ответ для /scenarios/<id>/try.json?windows=3,4,4; неверные
    окна -- None."""
    windows = parse_windows(args.get("windows"), scenario)
    if windows is None:
        return None
    # Те же дни, что у страницы. У большого сценария -- меньше, как
    # у подбора (иначе расчёт шёл бы слишком долго); тогда и текущие окна
    # считаются заново на этих днях: сравнение -- на одной выборке
    days = min(scenario.days, planning_days(scenario))
    try:
        p95, cost = outcome(scenario, windows, days)
        base_cost = outcome(scenario, scenario.windows, days)[1]
    except Busy:
        return jsonify(busy=True), 503
    return jsonify(days=days, hourly_p95=p95, cost=cost, base_cost=base_cost)
