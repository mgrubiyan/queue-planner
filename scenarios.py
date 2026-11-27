"""Сценарии в базе данных: поиск, сохранение, расчёт и пределы сервера.

Ими пользуются маршруты в app.py и подбор в planning.py.
"""
import json
import secrets
import threading
from datetime import datetime, timedelta

from flask import abort, current_app, flash, session
from sqlalchemy import false
from sqlalchemy.orm import selectinload

from forms import MAX_HOURS, ScenarioForm, parse_int_list
from models import Run, Scenario, db
from services import run_scenario

# Обычный расчёт сценария на 200 дней занимает до ~150 МБ памяти на
# время расчёта, а у контейнера 600 МБ. Расчёты идут по одному;
# остальные ждут своей очереди (расчёт длится секунды), а не падают.
CALC_SLOT = threading.BoundedSemaphore(1)
CALC_WAIT = 120  # с; дольше ждать -- ответ 503
# Сколько удалённых сценариев хранится ради «Вернуть». Новые удаления
# вытесняют самые старые: число строк в базе ограничено.
KEEP_DELETED = 50


def calculate(scenario: Scenario) -> None:
    """Запускает моделирование и сохраняет результат вместо старого."""
    if not CALC_SLOT.acquire(timeout=CALC_WAIT):
        abort(503)
    try:
        summary, details = run_scenario(
            scenario.arrivals, scenario.windows, scenario.mean_service,
            scenario.days, scenario.window_cost, scenario.shift_hours,
            scenario.service_cv, scenario.slot)
    finally:
        CALC_SLOT.release()
    scenario.results.clear()  # старые результаты относятся к старым данным
    scenario.results.append(Run(**summary, details_json=json.dumps(details)))


def fill_from_form(scenario: Scenario, form: ScenarioForm) -> None:
    scenario.name = form.name.data.strip()
    scenario.description = (form.description.data or "").strip()
    scenario.open_hour = form.open_hour.data
    scenario.open_minute = form.open_minute.data
    scenario.slot_minutes = form.slot_minutes.data
    scenario.arrivals = parse_int_list(form.arrivals.data)
    scenario.windows = parse_int_list(form.windows.data)
    scenario.mean_service = form.mean_service.data
    scenario.service_cv = form.service_cv.data
    scenario.days = current_app.config["SIM_DAYS"]
    scenario.wait_limit = form.wait_limit.data
    scenario.window_cost = form.window_cost.data
    scenario.max_windows = form.max_windows.data
    scenario.shift_hours = form.shift_hours.data
    # Параметры изменили вручную -- сравнение с исходным сценарием
    # подбора больше не относится к этому расписанию.
    scenario.plan_source_json = None


def form_data(scenario: Scenario) -> dict:
    """Данные сценария в виде, который понимает ScenarioForm."""
    return {
        "name": scenario.name,
        "description": scenario.description,
        "open_hour": scenario.open_hour,
        "open_minute": scenario.open_minute or 0,
        "slot_minutes": scenario.slot,
        "arrivals": ", ".join(map(str, scenario.arrivals)),
        "windows": ", ".join(map(str, scenario.windows)),
        "mean_service": scenario.mean_service,
        "service_cv": scenario.service_cv,
        "wait_limit": scenario.wait_limit,
        "window_cost": scenario.window_cost,
        "max_windows": scenario.max_windows,
        "shift_hours": scenario.shift_hours,
    }


# Сколько времени удалённый сценарий можно вернуть
UNDO_WINDOW = timedelta(minutes=10)


def live_scenarios():
    """Запрос сценариев без удалённых."""
    return db.select(Scenario).where(Scenario.deleted_at.is_(None))


# Номер больше 2**63 - 1 SQLite не принимает (OverflowError -> 500)
MAX_ID = 2**63 - 1


def any_scenario(scenario_id: int):
    """Сценарий по номеру, в том числе удалённый, или None."""
    if not 0 < scenario_id <= MAX_ID:
        return None
    return db.session.get(Scenario, scenario_id)


def find_scenario(scenario_id: int):
    """Сценарий по номеру или None, если его нет или он удалён."""
    scenario = any_scenario(scenario_id)
    return scenario if scenario and scenario.deleted_at is None else None


def get_scenario(scenario_id: int) -> Scenario:
    """Как db.get_or_404, но удалённый сценарий тоже даёт 404.

    Смотреть (и копировать себе) можно любой сценарий: ссылкой на него
    делятся с коллегами. Менять -- только свой (get_own_scenario)."""
    scenario = find_scenario(scenario_id)
    if scenario is None:
        abort(404)
    return scenario


def current_owner(create: bool = False) -> str | None:
    """Случайный номер этого браузера -- владельца его сценариев.

    Регистрации на сайте нет: номер хранится в подписанной cookie сессии,
    подделать его нельзя. Создаётся он при первом сохранении сценария,
    а не при просмотре, и cookie живёт год, а не до закрытия браузера.
    """
    owner = session.get("owner")
    if owner is None and create:
        owner = secrets.token_hex(16)
        session["owner"] = owner
        session.permanent = True
    return owner


def is_own(scenario: Scenario) -> bool:
    owner = current_owner()
    return owner is not None and scenario.owner == owner


def get_own_scenario(scenario_id: int) -> Scenario:
    """Сценарий этого браузера; чужой -- ответ 403 с объяснением."""
    scenario = get_scenario(scenario_id)
    if not is_own(scenario):
        abort(403)
    return scenario


def own_scenarios():
    """Запрос своих сценариев без удалённых. Пока браузер ничего не
    сохранял, своих сценариев нет (а не «все ничьи»)."""
    owner = current_owner()
    if owner is None:
        return live_scenarios().where(false())
    return live_scenarios().where(Scenario.owner == owner)


def purge_deleted() -> None:
    """Окончательно удаляет сценарии, которые уже нельзя вернуть: старше
    UNDO_WINDOW и сверх KEEP_DELETED самых свежих."""
    deleted = db.select(Scenario).where(Scenario.deleted_at.is_not(None))
    old = db.session.scalars(deleted.where(
        Scenario.deleted_at < datetime.now() - UNDO_WINDOW)).all()
    extra = db.session.scalars(deleted.order_by(
        Scenario.deleted_at.desc(), Scenario.id.desc())
        .offset(KEEP_DELETED)).all()
    for scenario in {*old, *extra}:
        db.session.delete(scenario)  # вместе с результатами (cascade)


def all_scenarios(limit=None) -> list:
    """Свои сценарии, новые сверху."""
    # Результаты загружаются одним запросом сразу для всех сценариев,
    # а не отдельным запросом на каждую строку таблицы.
    query = (own_scenarios().order_by(Scenario.created_at.desc())
             .options(selectinload(Scenario.results)).limit(limit))
    return db.session.execute(query).scalars().all()


LIMIT_MESSAGE = ("Достигнут предел числа сценариев на сервере. "
                 "Удалите ненужные сценарии и попробуйте снова.")
OWN_LIMIT_MESSAGE = ("У вас уже {count} сценариев — это предел. Удалите "
                     "ненужные и попробуйте снова.")


def count_scenarios(query) -> int:
    return db.session.scalar(
        db.select(db.func.count()).select_from(query.subquery()))


def limit_message() -> str | None:
    """Почему новый сценарий сохранить нельзя (или None).

    Предел на один браузер не даёт одному посетителю занять весь сервер;
    общий предел защищает сервер от тех, кто сбрасывает cookie."""
    own = current_app.config["MAX_OWN_SCENARIOS"]
    if count_scenarios(own_scenarios()) >= own:
        return OWN_LIMIT_MESSAGE.format(count=own)
    total = current_app.config["MAX_SCENARIOS"]
    if count_scenarios(live_scenarios()) >= total:
        return LIMIT_MESSAGE
    return None


def scenario_limit_reached(notify: bool = True) -> bool:
    """True (и сообщение пользователю), если сценариев уже слишком много."""
    message = limit_message()
    if message and notify:
        flash(message, "warning")
    return message is not None


def planning_days(scenario: Scenario) -> int:
    """Число имитируемых дней для подбора с учётом ограничения нагрузки.

    У обычного сценария это SIM_DAYS; у большого -- меньше, и тогда
    подобранное расписание тоже считается по этому числу дней, чтобы
    результат совпадал с тем, что проверял подбор.
    """
    per_day = max(1, sum(scenario.arrivals))
    # Подбор проверяет расписание примерно столько раз, сколько в дне
    # интервалов: при шаге 15 мин -- вчетверо чаще, чем по часам. Бюджет
    # одной проверки делится так, чтобы весь подбор шёл не дольше, чем
    # для самого длинного дня по часам (MAX_HOURS интервалов).
    slots = max(MAX_HOURS, scenario.hours)
    budget = (current_app.config["PLAN_MAX_CUSTOMERS"] * MAX_HOURS
              // (per_day * slots))
    return min(current_app.config["SIM_DAYS"], max(10, budget))


COPY_SUFFIX = " (копия)"
NAME_MAX = 100  # Length(max=100) у поля name


def copy_data(source: Scenario) -> dict:
    """Параметры сценария для формы новой копии: название с пометкой
    «(копия)», не длиннее, чем допускает форма."""
    data = form_data(source)
    if source.plan_source:
        # «Подобрано автоматически и проверено…» относится к подобранному
        # расписанию; копия -- обычный сценарий, ручной
        data["description"] = ""
    data["name"] = (source.name[:NAME_MAX - len(COPY_SUFFIX)].rstrip()
                    + COPY_SUFFIX)
    return data
