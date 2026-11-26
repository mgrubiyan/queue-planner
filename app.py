"""Точка входа веб-приложения «Планировщик окон обслуживания».

Запуск:  flask --app app run   (или python app.py)
На сервере: gunicorn "app:create_app()" (см. deploy/README.md).
База данных SQLite создаётся автоматически в папке instance/.
"""
import csv
import io
import json
import os
import queue
import secrets
import threading
import time
from datetime import datetime, timedelta

from flask import (Blueprint, Flask, Response, abort, current_app, flash,
                   redirect, render_template, request, stream_with_context,
                   url_for)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import generate_csrf
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import selectinload
from werkzeug.middleware.proxy_fix import ProxyFix

import charts
from forms import (MAX_ARRIVALS, MAX_HOURS, ActionForm, ScenarioForm,
                   parse_int_list, plural)
from models import Run, Scenario, db, upgrade_schema
from planner import MAX_WINDOWS, initial_schedule, plan_schedule
from services import run_scenario
from staffing import clock

bp = Blueprint("main", __name__)

# Сайт открыт всем, поэтому изменяющие запросы ограничены по IP-адресу.
# Счётчики хранятся в памяти процесса. На сервере процесс gunicorn один
# (несколько потоков, см. Dockerfile), поэтому лимиты действуют точно.
limiter = Limiter(get_remote_address, storage_uri="memory://")
WRITE_LIMIT = "30 per minute"
OPTIMIZE_LIMIT = "5 per minute"

# Подбор занимает процессор на секунды. Одновременно идёт один подбор:
# второй пользователь сразу получает объяснение, а сайт тем временем
# продолжает отвечать на остальные запросы.
PLANNER_SLOT = threading.BoundedSemaphore(1)
BUSY_MESSAGE = ("Сервер сейчас подбирает расписание для другого "
                "пользователя. Попробуйте через минуту.")
# Обычный расчёт сценария на 200 дней занимает до ~150 МБ памяти на
# время расчёта, а у контейнера 600 МБ. Расчёты идут по одному;
# остальные ждут своей очереди (расчёт длится секунды), а не падают.
CALC_SLOT = threading.BoundedSemaphore(1)
CALC_WAIT = 120  # с; дольше ждать -- ответ 503
# Сколько удалённых сценариев хранится ради «Вернуть». Новые удаления
# вытесняют самые старые: число строк в базе ограничено.
KEEP_DELETED = 50
# Сколько сценариев можно сравнить сразу: график растёт с каждым.
MAX_COMPARE = 12
PLAN_SUFFIX = " (подобранное расписание)"

DEMO_SCENARIO = {
    "name": "Демо: МФЦ с обеденным спадом",
    "description": "Утренний и вечерний пики, спад в обед. Три окна "
                   "весь день — так сделал бы руководитель «на глаз».",
    "open_hour": 9,
    "open_minute": 0,
    "slot_minutes": 60,
    "arrivals": [20, 35, 45, 30, 15, 40, 45, 25],
    "windows": [3] * 8,
    "mean_service": 4.0,
    "service_cv": 1.0,
    "wait_limit": 10.0,
    "window_cost": 500.0,
    "max_windows": 6,
    "shift_hours": 4,
}


def create_app(test_config=None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)
    # Без SECRET_KEY берётся случайный ключ, а не известный всем: подделать
    # токены форм нельзя, но после перезапуска открытые формы устареют,
    # а при нескольких процессах у каждого будет свой ключ -- на сервере
    # SECRET_KEY обязателен (deploy/.env).
    secret_key = os.environ.get("SECRET_KEY")
    app.config.from_mapping(
        SECRET_KEY=secret_key or secrets.token_hex(32),
        SQLALCHEMY_DATABASE_URI="sqlite:///"
        + os.path.join(app.instance_path, "queue.db"),
        # Сообщения об ошибках форм берём из встроенного перевода WTForms.
        WTF_I18N_ENABLED=False,
        # Потолок числа сценариев, чтобы открытый сайт нельзя было забить.
        MAX_SCENARIOS=int(os.environ.get("MAX_SCENARIOS", "300")),
        # Сколько рабочих дней имитируется для каждого сценария. Число
        # одно для всех и пользователем не задаётся: точность результата
        # не должна зависеть от того, что кто-то ввёл в форму.
        SIM_DAYS=200,
        # Сколько клиентов (поток за день * число дней) допускается в одной
        # проверке расписания при подборе. Больше -- подбор идёт по меньшему
        # числу дней, иначе он занимал бы процессор на минуты.
        # Замер на сервере: 60 тыс. -> подбор около 15 с в худшем случае.
        PLAN_MAX_CUSTOMERS=60_000,
        # Задаём явно: иначе Flask-Limiter берёт значение, оставшееся
        # от предыдущего приложения (важно в тестах).
        RATELIMIT_ENABLED=True,
        # Самая длинная форма -- несколько килобайт; больше -- ответ 413.
        MAX_CONTENT_LENGTH=64 * 1024,
        # Cookie сессии (в ней токен форм) не уходит с запросами,
        # начатыми чужими сайтами.
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if test_config:
        app.config.update(test_config)
    if not secret_key and not app.testing:
        app.logger.warning("SECRET_KEY не задан: используется случайный "
                           "ключ, после перезапуска формы устареют")

    # За обратным прокси (Caddy) настоящий IP клиента приходит
    # в заголовке X-Forwarded-For; без этого лимиты считались бы для прокси.
    if os.environ.get("TRUST_PROXY") == "1":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    db.init_app(app)
    with app.app_context():
        create_tables()
        upgrade_schema()  # база, созданная прежней версией приложения

    limiter.init_app(app)
    app.register_blueprint(bp)
    app.add_template_filter(format_number, "num")
    app.add_template_filter(format_wait, "wait")
    app.add_template_filter(format_hours, "hours")
    app.add_template_filter(charts.duration, "duration")
    # Токен для кнопки «Вернуть» в сообщениях base.html: шаблон страницы
    # может не передавать форму
    app.jinja_env.globals["csrf_token"] = generate_csrf
    for code, message in ERROR_MESSAGES.items():
        app.register_error_handler(code, error_page(code, message))
    app.after_request(security_headers)
    return app


def security_headers(response: Response) -> Response:
    """Страницы сайта нельзя встроить в чужой (кнопку «Удалить» не
    подсунуть под чужую), а браузер не угадывает тип ответа."""
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


def create_tables(attempts: int = 10) -> None:
    """db.create_all() с повтором.

    SQLite создаёт таблицы по одной, а несколько процессов gunicorn
    (например, --workers 2) делают это одновременно. Если другой процесс
    успел создать таблицу первым, create_all падает; через мгновение
    повторяем -- он увидит готовые таблицы и создаст только недостающие.
    """
    for attempt in range(attempts):
        try:
            db.create_all()
            return
        except OperationalError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.1)


# Страницы ошибок на русском вместо стандартных английских страниц Flask.
ERROR_MESSAGES = {
    400: ("Страница устарела или запрос повреждён. "
          "Обновите страницу и попробуйте снова."),
    404: "Страница не найдена",
    405: "Это действие выполняется только кнопкой на странице",
    413: "Слишком большой запрос.",
    429: "Слишком много запросов. Подождите минуту и попробуйте снова.",
    500: ("На сервере произошла ошибка. Попробуйте ещё раз, а если "
          "она повторится — откройте сценарий заново."),
    503: ("Сервер сейчас занят расчётами других пользователей. "
          "Попробуйте через минуту."),
}


def error_page(code: int, message: str):
    def handler(error):
        return render_template("error.html", message=message,
                               code=code), code
    return handler


def format_number(value, digits: int = 1) -> str:
    """12345.678 -> '12 345,7' (русский формат чисел)."""
    text = f"{value:,.{digits}f}"
    return text.replace(",", " ").replace(".", ",")


def format_hours(value) -> str:
    """Часы без лишних нулей: 4 -> '4', 2.5 -> '2,5', 2.25 -> '2,25'
    (при шаге 15 мин часы кратны четверти)."""
    text = format_number(value, 2)
    return text.removesuffix("0").removesuffix(",0")


def format_wait(value, limit) -> str:
    """Время ожидания рядом с нормативом: обычно один знак после запятой,
    но если округление скрыло бы превышение (10,04 при нормативе 10 --
    это «10,0», хотя норматив нарушен), то столько знаков, чтобы
    превышение было видно (не больше трёх)."""
    digits = 1
    while value > limit and round(value, digits) <= limit and digits < 3:
        digits += 1
    return format_number(value, digits)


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


def all_scenarios(limit=None) -> list:
    # Результаты загружаются одним запросом сразу для всех сценариев,
    # а не отдельным запросом на каждую строку таблицы.
    query = (live_scenarios().order_by(Scenario.created_at.desc())
             .options(selectinload(Scenario.results)).limit(limit))
    return db.session.execute(query).scalars().all()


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


@bp.route("/")
def index():
    return render_template("index.html", scenarios=all_scenarios(limit=5),
                           action_form=ActionForm())


@bp.post("/demo")
@limiter.limit(WRITE_LIMIT)
def demo():
    if not ActionForm().validate_on_submit():
        abort(400)
    if scenario_limit_reached():
        return redirect(url_for("main.scenario_list"))
    purge_deleted()
    scenario = Scenario(**DEMO_SCENARIO,
                        days=current_app.config["SIM_DAYS"])
    calculate(scenario)
    db.session.add(scenario)
    db.session.commit()
    flash("Создан демонстрационный сценарий", "success")
    return redirect(url_for("main.detail", scenario_id=scenario.id))


@bp.route("/scenarios")
def scenario_list():
    # Удалённые сценарии стираются и тогда, когда никто ничего не пишет:
    # чужие данные не лежат в базе дольше, чем их можно вернуть
    purge_deleted()
    db.session.commit()
    return render_template("scenarios.html", scenarios=all_scenarios())


@bp.route("/scenarios/new", methods=["GET", "POST"])
@limiter.limit(WRITE_LIMIT, methods=["POST"])
def create():
    # «Копировать» на странице сценария открывает эту форму, заполненную
    # его параметрами (?copy=<id>). В базу ничего не пишется, пока
    # пользователь не сохранит форму. Данные исходного сценария берутся
    # только при открытии: на POST форма заполняется из отправленных, а
    # исходный нужен лишь для заголовка и «Отмены» (форма уходит на тот
    # же адрес с ?copy=). Если его тем временем удалили -- это просто
    # новая форма.
    source = None
    copy_id = request.args.get("copy", type=int)
    opening = request.method == "GET"
    if copy_id is not None:
        source = get_scenario(copy_id) if opening else find_scenario(copy_id)
    form = ScenarioForm(data=copy_data(source)
                        if source and opening else None)
    # При пределе числа сценариев форма показывается снова, с
    # предупреждением: введённые данные не пропадают
    if form.validate_on_submit() and not scenario_limit_reached():
        purge_deleted()
        scenario = Scenario()
        fill_from_form(scenario, form)
        started = time.perf_counter()
        calculate(scenario)
        db.session.add(scenario)
        db.session.commit()
        flash("Сценарий создан, расчёт занял "
              f"{format_number(time.perf_counter() - started)} с", "success")
        return redirect(url_for("main.detail", scenario_id=scenario.id))
    if source:
        return form_page(form, f"Копия: {source.name}",
                         cancel_url=url_for("main.detail",
                                            scenario_id=source.id))
    return form_page(form, "Новый сценарий")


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


@bp.route("/scenarios/<int:scenario_id>")
def detail(scenario_id: int):
    scenario = get_scenario(scenario_id)
    run = scenario.latest
    images = {}
    if run:
        details = run.details
        images["hourly"] = charts.hourly_chart(
            details["hourly"], scenario.slot_starts, scenario.wait_limit,
            run.ci.get("hourly_p95"), scenario.hourly)
        images["queue"] = charts.queue_chart(
            details["queue"], scenario.start_minute / 60, scenario.hours,
            run.overtime, scenario.slot)
        images["histogram"] = charts.histogram_chart(
            details["histogram"], run.p_wait)
    return render_template("scenario_detail.html", scenario=scenario,
                           run=run, images=images,
                           changes=plan_changes(scenario),
                           overload=overload_note(scenario),
                           action_form=ActionForm())


@bp.route("/scenarios/<int:scenario_id>/edit", methods=["GET", "POST"])
@limiter.limit(WRITE_LIMIT, methods=["POST"])
def edit(scenario_id: int):
    scenario = get_scenario(scenario_id)
    # На GET форма заполняется из БД, на POST -- из отправленных данных.
    form = ScenarioForm(data=form_data(scenario))
    if form.validate_on_submit():
        fill_from_form(scenario, form)
        calculate(scenario)
        db.session.commit()
        flash("Изменения сохранены, результаты пересчитаны", "success")
        return redirect(url_for("main.detail", scenario_id=scenario.id))
    # «Отмена» возвращает к этому сценарию, а не в общий список
    return form_page(form, f"Изменение: {scenario.name}",
                     cancel_url=url_for("main.detail",
                                        scenario_id=scenario.id))


def form_page(form: ScenarioForm, title: str, **extra):
    """Страница формы сценария. Пределы формы нужны и редактору по
    часам в браузере (static/hours.js), чтобы не расходиться с сервером."""
    return render_template("scenario_form.html", form=form, title=title,
                           max_hours=MAX_HOURS, max_arrivals=MAX_ARRIVALS,
                           max_windows=MAX_WINDOWS, **extra)


@bp.post("/scenarios/<int:scenario_id>/delete")
@limiter.limit(WRITE_LIMIT)
def delete(scenario_id: int):
    scenario = get_scenario(scenario_id)
    if not ActionForm().validate_on_submit():
        abort(400)
    purge_deleted()
    scenario.deleted_at = datetime.now()
    db.session.commit()
    # Категория несёт номер сценария: base.html показывает у сообщения
    # кнопку «Вернуть»
    flash(f"Сценарий «{scenario.name}» удалён", f"undo:{scenario.id}")
    return redirect(url_for("main.scenario_list"))


@bp.post("/scenarios/<int:scenario_id>/restore")
@limiter.limit(WRITE_LIMIT)
def restore(scenario_id: int):
    """Возвращает недавно удалённый сценарий."""
    if not ActionForm().validate_on_submit():
        abort(400)
    scenario = any_scenario(scenario_id)
    if scenario is not None and scenario.deleted_at is None:
        # уже вернули (повторный клик)
        return redirect(url_for("main.detail", scenario_id=scenario.id))
    # Строки нет -- её уже стёрли окончательно
    if (scenario is None
            or scenario.deleted_at < datetime.now() - UNDO_WINDOW):
        flash("Сценарий удалён слишком давно, вернуть его нельзя",
              "warning")
        return redirect(url_for("main.scenario_list"))
    # Пока сценарий был удалён, его место могли занять новые
    if scenario_limit_reached():
        return redirect(url_for("main.scenario_list"))
    scenario.deleted_at = None
    db.session.commit()
    flash(f"Сценарий «{scenario.name}» возвращён", "success")
    return redirect(url_for("main.detail", scenario_id=scenario.id))


@bp.post("/scenarios/<int:scenario_id>/optimize")
@limiter.limit(OPTIMIZE_LIMIT)
def optimize(scenario_id: int):
    """Подбор расписания.

    Обычная отправка формы: подбор, сохранение, переход на страницу
    результата. Если страница просит поток событий (так делает
    static/planner.js), ход подбора передаётся по мере расчёта, чтобы
    показать его в окне прогресса.
    """
    source = get_scenario(scenario_id)
    if not ActionForm().validate_on_submit():
        abort(400)
    live = "text/event-stream" in request.headers.get("Accept", "")
    if source.plan_source:
        # Подбор зависит только от потока, обслуживания, норматива и
        # помещения -- не от текущих окон, поэтому для неизменённого
        # подобранного расписания он дал бы точную копию.
        message = ("Это расписание уже подобрано. Чтобы подобрать заново, "
                   "измените параметры сценария.")
        if live:
            return (message, 409,
                    {"Content-Type": "text/plain; charset=utf-8"})
        flash(message, "warning")
        return redirect(url_for("main.detail", scenario_id=source.id))
    if source.latest is None:
        # Подбор сравнивает с результатами исходного сценария.
        message = ("Сначала рассчитайте сценарий: откройте «Изменить» "
                   "и сохраните.")
        if live:
            return (message, 409,
                    {"Content-Type": "text/plain; charset=utf-8"})
        flash(message, "warning")
        return redirect(url_for("main.detail", scenario_id=source.id))
    if scenario_limit_reached(notify=not live):
        if live:
            return (LIMIT_MESSAGE, 409,
                    {"Content-Type": "text/plain; charset=utf-8"})
        return redirect(url_for("main.detail", scenario_id=source.id))
    if live:
        return stream_plan(source)
    if not PLANNER_SLOT.acquire(blocking=False):
        flash(BUSY_MESSAGE, "warning")
        return redirect(url_for("main.detail", scenario_id=source.id))
    key = (source.id, source.created_at)
    args = planner_args(source)
    try:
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
    problem = stale_source_message(current, key, args)
    if problem:
        flash(problem, "warning")
        if current is None:
            return redirect(url_for("main.scenario_list"))
        return redirect(url_for("main.detail", scenario_id=current.id))
    result = save_plan(current, plan, time.perf_counter() - started)
    return redirect(url_for("main.detail", scenario_id=result.id))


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
    events = queue.Queue()
    stop = threading.Event()
    args = planner_args(source)
    # Когда функция маршрута вернула ответ, Flask-SQLAlchemy закрыл сессию
    # запроса, и объекты из неё больше не подгружают связанные данные.
    # Поэтому в генераторе сценарий читается заново -- по id и времени
    # создания (id удалённого сценария SQLite может выдать новому).
    source_key = (source.id, source.created_at)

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
            current = find_scenario(source_key[0])
            problem = stale_source_message(current, source_key, args)
            if problem:
                yield sse("failed", {"message": problem})
                return
            result = save_plan(current, value, time.perf_counter() - started)
            yield sse("done", {"url": url_for("main.detail",
                                              scenario_id=result.id)})
        except Exception:
            current_app.logger.exception("Ошибка подбора расписания")
            yield sse("failed", {"message": "Ошибка на сервере при подборе. "
                                            "Попробуйте ещё раз."})
        finally:
            stop.set()

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache",
                             "X-Accel-Buffering": "no"})


def stale_source_message(current, key, args):
    """Почему подобранное расписание нельзя сохранить (или None).

    Подбор шёл по параметрам, снятым до его начала. Если за это время
    исходный сценарий удалили или изменили, расписание к нему не подходит.
    """
    if current is None or current.created_at != key[1]:
        return "Исходный сценарий удалён, результат не сохранён."
    if planner_args(current) != args:
        return ("Исходный сценарий изменили во время подбора, результат "
                "не сохранён. Запустите подбор ещё раз.")
    if scenario_limit_reached(notify=False):  # пока шёл подбор
        return LIMIT_MESSAGE
    return None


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
        single = open_ % 10 == 1 and open_ % 100 != 11
        windows += f" (по {format_number(service)} мин на клиента)"
        example = (f" Например, в {scenario.hour_labels[h]} приходит в "
                   f"среднем {scenario.arrivals[h]} {unit}")
        if scenario.arrivals[h] * service > slot * open_:
            serve = "успевает" if single else "успевают"
            text += (f"{example}, а {windows} {serve} обслужить только "
                     f"около {format_number(capacity, 0)} {unit}.")
        else:
            serve = "обслуживает" if single else "обслуживают"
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


# Столбцы выгрузки по интервалам. Тот же порядок понимает загрузка
# профиля в форме (static/hours.js): «Клиентов…» и «Окон открыто».
EXPORT_COLUMNS = ("Час", "Клиентов в час", "Окон открыто",
                  "Сотрудников на смене", "Среднее ожидание, мин",
                  "95 % ждут не дольше, мин", "Погрешность 95 %, ± мин",
                  "Норматив выполнен")


def export_columns(scenario: Scenario) -> tuple:
    """Заголовок выгрузки: при шаге меньше часа -- «Интервал» и
    «Клиентов за 30 мин»."""
    if scenario.hourly:
        return EXPORT_COLUMNS
    return ("Интервал", f"Клиентов за {scenario.slot} мин",
            *EXPORT_COLUMNS[2:])


def csv_number(value) -> str:
    """Число для русского Excel: десятичная запятая, без пробелов."""
    if value is None:
        return ""
    return f"{value:.2f}".replace(".", ",")


@bp.route("/scenarios/<int:scenario_id>/export.csv")
def export(scenario_id: int):
    """Таблица по часам в CSV для Excel: «;» между столбцами, десятичная
    запятая, UTF-8 с BOM (без него Excel показывает кириллицу кракозябрами).

    Название сценария в файл не пишется: его вводит кто угодно, и строка
    вида «=HYPERLINK(...)» стала бы в Excel формулой."""
    scenario = get_scenario(scenario_id)
    run = scenario.latest
    if not run:
        abort(404)
    errors = run.ci.get("hourly_p95") or [None] * scenario.hours
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(export_columns(scenario))
    rows = zip(scenario.hour_labels, scenario.arrivals, scenario.windows,
               scenario.staff_on_shift, run.details["hourly"], errors)
    for label, arrivals, windows, staff, hourly, error in rows:
        p95 = hourly["p95_wait"]
        writer.writerow([label, arrivals, windows, staff,
                         csv_number(hourly["mean_wait"]), csv_number(p95),
                         csv_number(error),
                         "да" if p95 <= scenario.wait_limit else "нет"])
    return Response(
        "\ufeff" + buffer.getvalue(), mimetype="text/csv",
        headers={"Content-Disposition":
                 f"attachment; filename=scenario-{scenario.id}.csv"})


@bp.route("/compare")
def compare():
    scenarios = all_scenarios()
    chosen_ids = set(request.args.getlist("ids", type=int))
    chosen = [s for s in scenarios if s.id in chosen_ids and s.latest]
    # График растёт с каждым сценарием: без потолка один запрос
    # с сотнями id занимал бы сервер на секунды.
    too_many = len(chosen) > MAX_COMPARE
    if too_many:
        chosen = chosen[:MAX_COMPARE]
        chosen_ids = {s.id for s in chosen}
    image = None
    if chosen:
        limits = {s.wait_limit for s in chosen}
        image = charts.compare_chart(
            [s.name for s in chosen],
            [s.latest.worst_hourly_p95 for s in chosen],
            [s.latest.cost_per_day for s in chosen],
            [s.latest.worst_hour_ci for s in chosen],
            limits.pop() if len(limits) == 1 else None)
    return render_template("compare.html", scenarios=scenarios,
                           chosen=chosen, chosen_ids=chosen_ids,
                           image=image, too_many=too_many,
                           max_compare=MAX_COMPARE)


if __name__ == "__main__":
    create_app().run(debug=True)
