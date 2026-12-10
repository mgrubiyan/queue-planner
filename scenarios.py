"""Сценарии в базе данных: поиск, сохранение, расчёт и пределы сервера.

Ими пользуются маршруты в app.py и подбор в planning.py.
"""
import json
import re
import threading
from datetime import datetime, timedelta

from flask import abort, current_app, flash
from sqlalchemy.orm import selectinload

from forms import MAX_HOURS, ScenarioForm, parse_int_list
from models import Run, Scenario, db
from services import run_scenario

# Обычный расчёт сценария на 200 дней занимает до ~150 МБ памяти на
# время расчёта, а у контейнера 600 МБ. Расчёты идут по одному;
# остальные ждут своей очереди (расчёт длится секунды), а не падают.
CALC_SLOT = threading.BoundedSemaphore(1)
CALC_WAIT = 120  # с; дольше ждать -- ответ 503
BUSY_CALC_MESSAGE = ("Сервер сейчас занят расчётами других "
                     "пользователей. Попробуйте через минуту.")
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
    """Как db.get_or_404, но удалённый сценарий тоже даёт 404."""
    scenario = find_scenario(scenario_id)
    if scenario is None:
        abort(404)
    return scenario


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


def is_pair(plan: Scenario, source: Scenario) -> bool:
    """Подобранное расписание и его исходный сценарий -- пара: подбор
    сделан для этого сценария (номер и время создания: номер удалённого
    может достаться новому) и для его текущего расчёта (после изменения
    сценария -- новый расчёт, и прежний подбор к нему уже не относится)."""
    snapshot = plan.plan_source
    run = source.latest
    return bool(snapshot and run and not source.plan_source
                and snapshot.get("id") == source.id
                and snapshot.get("created_at") == source.created_at.isoformat()
                and snapshot.get("run_id") == run.id)


def pair_of(source: Scenario):
    """Подобранное расписание сценария (новейшее, если их несколько)
    или None. Подбор не повторяется: пока сценарий не изменили, его
    результат -- этот сценарий."""
    if source.plan_source or source.latest is None:
        return None
    query = (live_scenarios().where(Scenario.plan_source_json.is_not(None),
                                    Scenario.created_at >= source.created_at)
             .order_by(Scenario.created_at.desc()))
    return next((plan for plan in db.session.scalars(query)
                 if is_pair(plan, source)), None)


class ScenarioList(list):
    """Сценарии для таблиц: подобранное расписание идёт строкой сразу
    под своим исходным (scenario_table в _macros.html), а не отдельно."""

    def __init__(self, scenarios):
        super().__init__(scenarios)
        by_id = {s.id: s for s in self}
        self._plans = {}
        for plan in self:
            source = by_id.get((plan.plan_source or {}).get("id"))
            if source is not None and is_pair(plan, source):
                self._plans.setdefault(source.id, []).append(plan)
        self._paired = {p.id for plans in self._plans.values() for p in plans}

    def plans_of(self, source: Scenario) -> list:
        """Подобранные расписания сценария из этого же списка."""
        return self._plans.get(source.id, [])

    def paired(self, scenario: Scenario) -> bool:
        """Подобранное, которое выводится под своим исходным."""
        return scenario.id in self._paired


def all_scenarios(limit=None) -> ScenarioList:
    # Результаты загружаются одним запросом сразу для всех сценариев,
    # а не отдельным запросом на каждую строку таблицы.
    query = (live_scenarios().order_by(Scenario.created_at.desc())
             .options(selectinload(Scenario.results)).limit(limit))
    return ScenarioList(db.session.execute(query).scalars().all())


LIMIT_MESSAGE = ("Достигнут предел числа сценариев на сервере. "
                 "Удалите ненужные сценарии и попробуйте снова.")


def scenario_limit_reached(notify: bool = True) -> bool:
    """True (и сообщение пользователю), если сценариев уже слишком много."""
    count = db.session.scalar(db.select(db.func.count(Scenario.id))
                              .where(Scenario.deleted_at.is_(None)))
    if count >= current_app.config["MAX_SCENARIOS"]:
        if notify:
            flash(LIMIT_MESSAGE, "warning")
        return True
    return False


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


def parse_windows(text: str | None, scenario: Scenario) -> list | None:
    """Окна из адреса ('3,4,4' -> [3, 4, 4]) по правилам формы: столько
    чисел, сколько интервалов, каждое от 0 до числа мест в зале,
    в последнем интервале хотя бы одно окно. Ошибка -- None."""
    if not text or not re.fullmatch(r"[0-9]{1,3}(,[0-9]{1,3})*", text):
        return None
    windows = [int(part) for part in text.split(",")]
    if (len(windows) != scenario.hours or windows[-1] < 1
            or max(windows) > scenario.max_windows):
        return None
    return windows


def copy_data(source: Scenario, windows: str | None = None) -> dict:
    """Параметры сценария для формы новой копии: название с пометкой
    «(копия)», не длиннее, чем допускает форма. windows -- окна с ползунков
    таблицы «По часам» ('3,4,4'); неверные пропускаются."""
    data = form_data(source)
    trial = parse_windows(windows, source)
    if trial:
        data["windows"] = ", ".join(map(str, trial))
    if source.plan_source:
        # «Подобрано автоматически и проверено…» относится к подобранному
        # расписанию; копия -- обычный сценарий, ручной
        data["description"] = ""
    data["name"] = (source.name[:NAME_MAX - len(COPY_SUFFIX)].rstrip()
                    + COPY_SUFFIX)
    return data
