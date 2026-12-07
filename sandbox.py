"""«Попробуйте сами»: проверка расписания с ползунков, без сохранения.

Ползунки на странице сценария (static/sandbox.js) задают окна по
интервалам. Пока ползунок двигают, браузер сам считает оценку по формуле
Эрланга; когда отпускают -- сервер прогоняет имитацию на той же выборке
клиентов, что и страница. Поэтому при неизменных окнах цифры совпадают
с цифрами страницы, а разница при изменённых вызвана только расписанием.
"""
import re

from flask import jsonify

import staffing
from models import Scenario
from scenarios import CALC_SLOT, planning_days
from services import confidence, hourly_stats, run_days, summarize

# Ползунки дёргают часто, а сервер -- один процесс на 4 потока: ждать
# свободного расчёта долго нельзя, иначе ждущие запросы займут все потоки
# и сайт перестанет отвечать. Не дождались -- 503, браузер повторит.
TRY_WAIT = 1  # с


def parse_windows(text: str | None, scenario: Scenario) -> list | None:
    """'3,4,4' -> [3, 4, 4] по правилам формы: столько чисел, сколько
    интервалов, каждое от 0 до числа мест в зале, в последнем интервале
    хотя бы одно окно. Ошибка -- None."""
    if not text or not re.fullmatch(r"[0-9]{1,3}(,[0-9]{1,3})*", text):
        return None
    windows = [int(part) for part in text.split(",")]
    if (len(windows) != scenario.hours or windows[-1] < 1
            or max(windows) > scenario.max_windows):
        return None
    return windows


def stored(scenario: Scenario) -> dict:
    """Ответ по сохранённому расчёту: окна не трогали."""
    run = scenario.latest
    return {
        "days": scenario.days,
        "hourly_p95": [h["p95_wait"] for h in run.details["hourly"]],
        "ci": run.ci.get("hourly_p95"),
        "mean_wait": run.mean_wait,
        "cost": run.cost_per_day,
        "paid_hours": run.paid_hours,
    }


def evaluate(scenario: Scenario, windows: list):
    """JSON-ответ для /scenarios/<id>/try.json."""
    if windows == scenario.windows and scenario.latest:
        return jsonify(stored(scenario))
    # Те же дни, что у страницы (у большого сценария -- меньше, как
    # у подбора: иначе расчёт шёл бы слишком долго)
    days = min(scenario.days, planning_days(scenario))
    if not CALC_SLOT.acquire(timeout=TRY_WAIT):
        return jsonify(busy=True), 503
    try:
        exp = run_days(scenario.arrivals, windows, scenario.mean_service,
                       days, service_cv=scenario.service_cv,
                       slot=scenario.slot)
        hourly = hourly_stats(exp)
        ci = confidence(exp)
        summary = summarize(exp, windows, scenario.window_cost,
                            scenario.shift_hours)
    finally:
        CALC_SLOT.release()
    # Как Run.paid_hours: смены плюс сверхурочные окон последнего интервала
    paid = (staffing.paid_hours(windows, scenario.shift_slots, scenario.slot)
            + summary["overtime"] / 60 * windows[-1])
    return jsonify({
        "days": days,
        # 4 знака, как в сохранённом расчёте (services.run_scenario)
        "hourly_p95": [round(float(v), 4) for v in hourly["p95_wait"]],
        "ci": ci.get("hourly_p95"),
        "mean_wait": summary["mean_wait"],
        "cost": summary["cost_per_day"],
        "paid_hours": paid,
    })
