"""Подбор расписания для сценария: в запросе или с ходом расчёта.

Сам алгоритм -- в planner.py. Здесь то, что нужно веб-приложению:
один подбор на сервер, передача хода подбора браузеру (Server-Sent
Events), проверка, что исходный сценарий не изменился, и сохранение
результата новым сценарием -- парой к исходному (scenarios.pair_of):
пока исходный не изменили, повторный подбор отдаёт уже сохранённый.
"""
import json
import queue
import threading
import time

from flask import Response, current_app, stream_with_context, url_for
from werkzeug.exceptions import ServiceUnavailable

from explain import shortage_message
from models import Scenario, db
from planner import plan_schedule
from scenarios import (BUSY_CALC_MESSAGE, LIMIT_MESSAGE, calculate,
                       find_scenario, form_data, live_scenarios,
                       pair_of, planning_days, scenario_limit_reached)

# Подбор занимает процессор на секунды. Одновременно идёт один подбор:
# второй пользователь сразу получает объяснение, а сайт тем временем
# продолжает отвечать на остальные запросы.
PLANNER_SLOT = threading.BoundedSemaphore(1)
BUSY_MESSAGE = ("Сервер сейчас подбирает расписание для другого "
                "пользователя. Попробуйте через минуту.")
PLAN_SUFFIX = " (подобранное расписание)"
# Проверка «пары ещё нет» и сохранение -- под одной блокировкой: слот
# подбора освобождается раньше сохранения (оно считает расчёт секунды),
# и второй подбор того же сценария иначе сохранил бы вторую пару.
# Процесс на сервере один, поэтому блокировки в памяти достаточно.
SAVE_LOCK = threading.Lock()


class PlanRejected(Exception):
    """Расписание не подобрано или не сохранено; текст -- для пользователя."""

    def __init__(self, message: str, source_gone: bool = False):
        super().__init__(message)
        self.source_gone = source_gone  # исходного сценария больше нет


def plan_now(source: Scenario) -> Scenario:
    """Подбор целиком внутри запроса (обычная отправка формы).

    Возвращает сохранённый подобранный сценарий -- уже имеющийся, если
    этот сценарий с тех пор не меняли. Если сервер занят другим
    подбором или исходный сценарий за это время изменили, поднимает
    PlanRejected с объяснением.
    """
    existing = pair_of(source)
    if existing is not None:
        return existing
    if not PLANNER_SLOT.acquire(blocking=False):
        raise PlanRejected(BUSY_MESSAGE)
    try:
        created_at = source.created_at
        args = planner_args(source)
        started = time.perf_counter()
        plan = plan_schedule(**args)
    finally:
        PLANNER_SLOT.release()
    # Пока шёл подбор, сценарий могли изменить или удалить, а другие
    # пользователи -- добавить сценарии. Сценарий читается из базы
    # заново: объект этого запроса хранит значения до подбора.
    db.session.expire_all()
    current = db.session.scalars(
        live_scenarios().where(Scenario.id == source.id)).first()
    problem = stale_source_message(current, created_at, args)
    if problem:
        raise PlanRejected(problem,
                           source_gone=source_gone(current, created_at))
    with SAVE_LOCK:
        # Пока шёл подбор, пару мог сохранить другой запрос
        return pair_of(current) or save_plan(
            current, plan, time.perf_counter() - started)


def planner_args(source: Scenario) -> dict:
    """Параметры подбора -- обычные значения, а не объекты базы данных,
    поэтому их можно передать в другой поток."""
    # Подбор идёт на основной выборке клиентов, а результат проверяется
    # на второй, независимой выборке, чтобы расписание не было подогнано
    # под случайности одной выборки.
    return {"arrivals": source.arrivals,
            "slot": source.slot,
            "mean_service": source.mean_service,
            "service_cv": source.service_cv,
            "limit": source.wait_limit,
            "days": planning_days(source),
            "max_windows": source.max_windows,
            "shift_hours": source.shift_hours}


def save_plan(source: Scenario, plan, elapsed: float) -> Scenario:
    """Сохраняет подобранное расписание новым сценарием.

    Всё, что нужно сказать о подборе (сколько длился, что не удалось),
    записывается в снимок исходного сценария и показывается на странице
    результата -- одинаково при обычной отправке формы и в окне прогресса.
    """
    days = planning_days(source)
    result = Scenario(**{**form_data(source),
                         "arrivals": source.arrivals,
                         "windows": plan.windows,
                         "days": days})
    # Если подбирают для изменённого подобранного расписания, суффикс
    # не должен повторяться: «… (подобранное расписание) (подобранное …)».
    base_name = source.name.removesuffix(PLAN_SUFFIX)
    result.name = f"{base_name[:70]}{PLAN_SUFFIX}"
    result.description = (
        f"Подобрано автоматически для сценария «{source.name}» "
        f"и проверено на второй, независимой выборке клиентов.")[:500]
    shortage = None
    if not plan.feasible:
        # Норматив мог быть нарушен только на проверочной выборке,
        # поэтому смотрим худшее из двух значений в каждом часе.
        worst = plan.hourly_p95
        if plan.check_p95:
            worst = [max(a, b) for a, b in zip(worst, plan.check_p95)]
        shortage = shortage_message(source, worst)
    run = source.latest
    result.plan_source = {
        # По номеру и времени создания страница результата находит
        # исходный сценарий для ссылки и сравнения, а по номеру расчёта
        # видит, что его с тех пор изменили (explain.plan_origin)
        "id": source.id,
        "created_at": source.created_at.isoformat(),
        "run_id": run.id,
        "name": source.name,
        "windows": source.windows,
        "hourly_p95": [h["p95_wait"] for h in run.details["hourly"]],
        "paid_hours": run.paid_hours,
        "cost_per_day": run.cost_per_day,
        "spare": plan.spare,
        "elapsed": round(elapsed, 1),
        "evaluations": plan.evaluations,
        "days": days,
        "source_days": current_app.config["SIM_DAYS"],
        "shortage": shortage,
    }
    calculate(result)
    db.session.add(result)
    db.session.commit()
    return result


class PlanCancelled(Exception):
    """Пользователь закрыл окно подбора -- расчёт больше не нужен."""


def sse(event: str, data) -> str:
    """Одно событие в формате Server-Sent Events."""
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


def stream_plan(source: Scenario) -> Response:
    """Подбор с передачей хода расчёта браузеру по мере работы.

    Подбор идёт в отдельном потоке и кладёт сообщения в очередь, а ответ
    сервера читает очередь и сразу отправляет их браузеру. Если браузер
    закрыл соединение (кнопка «Отменить»), отправка очередного сообщения
    не удаётся, генератор закрывается и поднимает флаг stop, а подбор
    останавливается на следующем сообщении: процессор не тратится
    на расчёт, результат которого никто не увидит.
    """
    # Готовый результат окно показывает панелью «По часам» исходного
    # сценария: подобранное -- поверх текущего, на одной странице
    shown = url_for("main.detail", scenario_id=source.id, show="plan",
                    _anchor="hours")
    if pair_of(source) is not None:
        # Уже подобрано для этого расчёта: повторять подбор незачем
        return Response(sse("done", {"url": shown}),
                        mimetype="text/event-stream")
    events = queue.Queue()
    stop = threading.Event()
    args = planner_args(source)
    # Когда функция маршрута вернула ответ, Flask-SQLAlchemy закрыл сессию
    # запроса, и объекты из неё больше не подгружают связанные данные.
    # Поэтому в генераторе сценарий читается заново -- по id и времени
    # создания (id удалённого сценария SQLite может выдать новому).
    source_id, created_at = source.id, source.created_at

    def on_progress(state):
        if stop.is_set():
            raise PlanCancelled
        events.put(("progress", state))

    def work():
        try:
            events.put(("plan", plan_schedule(**args,
                                              on_progress=on_progress)))
        except PlanCancelled:
            pass
        except Exception as error:  # передаём в ответ, а не теряем в потоке
            events.put(("error", error))
        finally:
            # Место освобождает сам подбор, когда он действительно
            # закончился: после отмены он ещё дорабатывает текущую
            # проверку расписания, и новый подбор не должен идти
            # одновременно с ним
            PLANNER_SLOT.release()

    @stream_with_context
    def generate():
        # Место для подбора занимается здесь, а не в функции маршрута:
        # тогда оно гарантированно освобождается в finally ниже.
        if not PLANNER_SLOT.acquire(blocking=False):
            yield sse("failed", {"message": BUSY_MESSAGE})
            return
        started = time.perf_counter()
        try:
            threading.Thread(target=work, daemon=True).start()
        except BaseException:
            PLANNER_SLOT.release()
            raise
        try:
            yield ": start\n\n"  # заголовки ответа уходят сразу
            while True:
                try:
                    kind, value = events.get(timeout=1)
                except queue.Empty:
                    yield ": ping\n\n"  # соединение живо, расчёт идёт
                    continue
                if kind == "error":
                    raise value
                if kind == "plan":
                    break
                yield sse("progress", value)
            yield sse("progress", {"step": 5})
            # Отмену в последний момент видно только по неудачной записи
            # в закрытое соединение: первая запись после закрытия ещё
            # проходит (в ответ на неё браузер сбрасывает соединение),
            # следующая -- уже нет. Поэтому перед сохранением пишем дважды
            # с паузой; если браузер ушёл, генератор закроется на второй
            # записи и сценарий не сохранится.
            for _ in range(2):
                time.sleep(0.15)
                yield ": saving\n\n"
            current = find_scenario(source_id)
            problem = stale_source_message(current, created_at, args)
            if problem:
                yield sse("failed", {"message": problem})
                return
            with SAVE_LOCK:
                # Пока шёл подбор, пару мог сохранить другой запрос
                if pair_of(current) is None:
                    save_plan(current, value, time.perf_counter() - started)
            yield sse("done", {"url": shown})
        except ServiceUnavailable:
            # calculate() не дождался очереди расчётов: это занятость,
            # а не ошибка, -- без трейсбека в логе и с понятным текстом
            yield sse("failed", {"message": BUSY_CALC_MESSAGE})
        except Exception:
            current_app.logger.exception("Ошибка подбора расписания")
            yield sse("failed", {"message": "Ошибка на сервере при подборе. "
                                            "Попробуйте ещё раз."})
        finally:
            stop.set()

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache",
                             "X-Accel-Buffering": "no"})


def source_gone(current, created_at) -> bool:
    """Исходного сценария больше нет. Тот же номер мог достаться новому
    сценарию (created_at другой): вести на чужую страницу нельзя."""
    return current is None or current.created_at != created_at


def stale_source_message(current, created_at, args):
    """Почему подобранное расписание нельзя сохранить (или None).

    Подбор шёл по параметрам, снятым до его начала. Если за это время
    исходный сценарий удалили или изменили, расписание к нему не подходит.
    """
    if source_gone(current, created_at):
        return "Исходный сценарий удалён, результат не сохранён."
    if planner_args(current) != args:
        return ("Исходный сценарий изменили во время подбора, результат "
                "не сохранён. Запустите подбор ещё раз.")
    if scenario_limit_reached(notify=False):  # пока шёл подбор
        return LIMIT_MESSAGE
    return None
