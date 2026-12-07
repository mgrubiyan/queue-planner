"""Данные для «живого дня»: анимации одного рабочего дня на странице
сценария (static/live.js).

У подобранного расписания показываются два зала: исходное расписание
и подобранное. Клиенты в них одни и те же (метод общих случайных чисел,
см. services.day_trace), поэтому разница на экране вызвана только
расписанием.
"""
from models import Scenario
from services import day_trace


def hall(scenario: Scenario, title: str, windows: list, day: int) -> dict:
    customers = day_trace(scenario.arrivals, windows, scenario.mean_service,
                          day, service_cv=scenario.service_cv,
                          slot=scenario.slot)
    return {
        "title": title,
        "windows": windows,
        # Сотые доли минуты: точнее анимации не нужно, а ответ вдвое короче
        "customers": [[round(arrived, 2), round(start, 2), round(end, 2),
                       window]
                      for arrived, start, end, window in customers],
    }


def day_payload(scenario: Scenario, day: int) -> dict:
    """Один день выборки, на которой считаются показатели сценария."""
    halls = []
    source = scenario.plan_source
    # Снимок исходного стирается при изменении сценария (scenarios.py),
    # так что поток и параметры у него те же, отличаются только окна
    if source and len(source.get("windows", [])) == scenario.hours:
        halls.append(hall(scenario, "До подбора", source["windows"], day))
        halls.append(hall(scenario, "После подбора", scenario.windows, day))
    else:
        halls.append(hall(scenario, scenario.name, scenario.windows, day))
    return {
        "day": day,
        "days": scenario.days,
        "start": scenario.start_minute,
        "slot": scenario.slot,
        "limit": scenario.wait_limit,
        "room": scenario.max_windows,
        "halls": halls,
    }
