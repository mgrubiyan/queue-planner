"""Пояснения на странице сценария: почему окна не справляются, чего
не хватило подбору и что он изменил по часам."""
from forms import plural
from formatting import format_hours, format_number
from models import Scenario
from planner import MAX_WINDOWS, initial_schedule
from scenarios import find_scenario, is_pair, pair_of
from staffing import clock


def hour_ranges(scenario: Scenario, hours) -> str:
    """Номера интервалов от открытия -> «09:00–11:00, 14:00–15:00»:
    соседние интервалы сливаются в один промежуток."""
    spans = []
    for h in sorted(hours):
        if spans and spans[-1][1] == h:
            spans[-1][1] = h + 1
        else:
            spans.append([h, h + 1])
    start, slot = scenario.start_minute, scenario.slot
    return ", ".join(f"{clock(start + a * slot)}–{clock(start + b * slot)}"
                     for a, b in spans)


def overload_note(scenario: Scenario) -> str | None:
    """Часы, в которых окна не справляются с потоком даже в среднем.

    Загрузка окна rho = lambda * s / c (поток, чел/мин, на среднее время
    обслуживания и на число окон). При rho >= 1 клиентов приходит не
    меньше, чем окна успевают обслужить: очередь в такой час растёт и
    переходит в следующий, и никакой объём имитации это не исправит.
    """
    service = scenario.mean_service
    slot = scenario.slot
    hours = [h for h, (rate, open_) in enumerate(zip(scenario.arrivals,
                                                     scenario.windows))
             if rate > 0 and rate * service >= slot * open_]
    if not hours:
        return None
    where = hour_ranges(scenario, hours)
    these = "В эти часы" if scenario.hourly else "В эти интервалы"
    if any(scenario.arrivals[h] * service > slot * scenario.windows[h]
           for h in hours):
        text = (f"Окна не справляются с потоком: {where}. {these} "
                "клиентов приходит больше, чем открытые окна успевают "
                f"обслужить, поэтому очередь растёт весь {scenario.unit} "
                "и переходит в следующий.")
    else:  # загрузка ровно 100 %
        text = (f"Окна работают на пределе: {where}. {these} окна "
                "в среднем успевают обслужить ровно столько клиентов, "
                "сколько приходит: запаса нет, и любая случайная задержка "
                "копит очередь, которая переходит в следующий "
                f"{scenario.unit}.")
    staffed = [h for h in hours if scenario.windows[h] > 0]
    if staffed:
        h = max(staffed, key=lambda h: (scenario.arrivals[h]
                                        / scenario.windows[h]))
        open_ = scenario.windows[h]
        capacity = slot / service * open_
        unit = scenario.flow_unit
        windows = f"{open_} {plural(open_)}"
        windows += f" (по {format_number(service)} мин на клиента)"
        example = (f" Например, в {scenario.hour_labels[h]} приходит в "
                   f"среднем {scenario.arrivals[h]} {unit}")
        if scenario.arrivals[h] * service > slot * open_:
            serve = plural(open_, ("успевает", "успевают", "успевают"))
            text += (f"{example}, а {windows} {serve} обслужить только "
                     f"около {format_number(capacity, 0)} {unit}.")
        else:
            serve = plural(open_, ("обслуживает", "обслуживают",
                                   "обслуживают"))
            text += (f"{example}, и {windows} {serve} как раз "
                     f"{format_number(capacity, 0)} {unit}.")
    return text


def shortage_message(source: Scenario, hourly_p95) -> str:
    """Почему норматив недостижим: каких часов и скольких окон не хватает."""
    limit = source.wait_limit
    room = f"{source.max_windows} {plural(source.max_windows)}"
    bad = [h for h, p95 in enumerate(hourly_p95) if p95 > limit]
    if not bad:
        return (f"Норматив выполнить не удалось: в помещении {room}. "
                "Показано лучшее найденное расписание.")
    labels = ("весь день" if len(bad) == source.hours
              else hour_ranges(source, bad))
    opened = ("когда оно открыто" if source.max_windows == 1
              else "когда открыты все")
    text = (f"В помещении {room}, и даже {opened}, "
            f"норматив нарушен: {labels}.")
    # Оценка снизу по формуле Эрланга: сколько окон нужно в этих часах
    # без учёта очереди из соседних часов. Потолок на одно окно выше
    # MAX_WINDOWS: так видно, хватает ли ровно MAX_WINDOWS окон.
    erlang = initial_schedule(source.arrivals, source.mean_service, limit,
                              max_windows=MAX_WINDOWS + 1,
                              slot=source.slot)
    need = max(erlang[h] for h in bad)
    if source.service_cv < 1.0:
        # Формула Эрланга считает разброс обслуживания большим
        # (экспоненциальным); при меньшем она даёт окна с запасом и
        # нижней оценкой не служит
        if need > source.max_windows:
            count = (f"больше {MAX_WINDOWS} {plural(MAX_WINDOWS)}"
                     if need > MAX_WINDOWS else f"{need} {plural(need)}")
            text += (f" По формуле Эрланга там нужно {count}, но это с "
                     "запасом: формула считает разброс обслуживания "
                     "большим, а при вашем хватит и меньшего числа.")
    elif need > MAX_WINDOWS:
        text += (" По формуле Эрланга там нужно больше "
                 f"{MAX_WINDOWS} {plural(MAX_WINDOWS)}.")
    elif need > source.max_windows:
        text += (" По формуле Эрланга там нужно не меньше "
                 f"{need} {plural(need)}.")
    else:
        text += " Нужно больше окон, чем есть в помещении."
    return text + " Показано лучшее найденное расписание."


def plan_origin(scenario: Scenario) -> Scenario | None:
    """Вторая половина пары «сценарий -- подобранное расписание».

    Для подобранного -- исходный сценарий (ссылка на него и «Сравнить
    с исходным»): None, если его удалили, изменили (каждое изменение --
    новый расчёт) или у снимка нет номера (подобран до появления ссылки).
    Тот же номер мог достаться новому сценарию, поэтому сверяется и время
    создания. Для обычного сценария -- его подобранное расписание
    (scenarios.pair_of): панель «По часам» показывает его поверх текущего,
    и подбор не запускается заново."""
    source = scenario.plan_source
    if not source:
        return pair_of(scenario)
    if "id" not in source:
        return None
    current = find_scenario(source["id"])
    return current if current and is_pair(scenario, current) else None


def plan_changes(scenario: Scenario) -> list | None:
    """Строки таблицы «что изменил подбор»: по одной на интервал.

    Причина: окно лишнее для норматива (подбор это проверил) -- значит,
    его открыл сотрудник, вышедший на смену ради соседних часов; иначе,
    если в этот час норматив нарушался, окно добавлено ради него; если
    нет -- его потребовала очередь, переходящая из часа в час. Убрано
    окно -- там был запас.
    """
    source = scenario.plan_source
    run = scenario.latest
    if not source or not run or len(source["windows"]) != scenario.hours:
        return None
    limit = scenario.wait_limit
    spare = source.get("spare") or [False] * scenario.hours
    rows = []
    for h, label in enumerate(scenario.hour_labels):
        before, after = source["windows"][h], scenario.windows[h]
        p95_before = source["hourly_p95"][h]
        p95_after = run.details["hourly"][h]["p95_wait"]
        if after > before:
            if spare[h]:
                reason = (f"смена длится "
                          f"{format_hours(scenario.shift_length)} ч: "
                          f"сотрудник уже на месте")
            elif p95_before > limit:
                reason = "норматив нарушался"
            elif h and source["hourly_p95"][h - 1] > limit:
                previous = ("предыдущего часа" if scenario.hourly
                            else "предыдущего интервала")
                reason = f"очередь переходит из {previous}"
            else:
                reason = ("очередь из соседних часов" if scenario.hourly
                          else "очередь из соседних интервалов")
        elif after < before:
            reason = "был запас"
        else:
            reason = ""
        rows.append({"label": label, "before": before, "after": after,
                     "p95_before": p95_before, "p95_after": p95_after,
                     "reason": reason})
    return rows
