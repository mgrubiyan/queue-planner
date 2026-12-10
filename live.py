"""Данные для «живого дня»: анимации одного рабочего дня на странице
сценария (static/live.js).

У подобранного расписания показываются два зала: исходное расписание
и подобранное. Клиенты в них одни и те же (метод общих случайных чисел,
см. services.day_trace), поэтому разница на экране вызвана только
расписанием.
"""
from models import Scenario
from scenarios import pair_of, parse_windows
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


def day_payload(scenario: Scenario, args) -> dict | None:
    """Один день выборки, на которой считаются показатели сценария.

    args -- параметры запроса: day (номер дня, по умолчанию 0) и windows
    (окна с ползунков таблицы «По часам»: тогда залы «Сейчас» и «Ваш
    вариант» или «Подобранное»). Ошибка в параметрах -- None."""
    day = args.get("day", "0")
    if not (day.isascii() and day.isdigit()) or int(day) >= scenario.days:
        return None
    day = int(day)
    trial = None
    if "windows" in args:
        trial = parse_windows(args["windows"], scenario)
        if trial is None:
            return None
    halls = []
    source = scenario.plan_source
    if trial:
        halls.append(hall(scenario, "Сейчас", scenario.windows, day))
        # С ползунков могло прийти подобранное расписание этого сценария
        pair = pair_of(scenario)
        title = ("Подобранное" if pair and pair.windows == trial
                 else "Ваш вариант")
        halls.append(hall(scenario, title, trial, day))
    # Снимок исходного стирается при изменении сценария (scenarios.py),
    # так что поток и параметры у него те же, отличаются только окна
    elif source and len(source.get("windows", [])) == scenario.hours:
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
