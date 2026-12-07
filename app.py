"""Точка входа веб-приложения «Планировщик окон обслуживания».

Запуск:  flask --app app run   (или python app.py)
На сервере: gunicorn "app:create_app()" (см. deploy/README.md).
База данных SQLite создаётся автоматически в папке instance/.
"""
import csv
import io
import os
import secrets
import time
from datetime import datetime

from flask import (Blueprint, Flask, Response, abort, current_app, flash,
                   redirect, render_template, request, url_for)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import generate_csrf
from sqlalchemy.exc import OperationalError
from werkzeug.middleware.proxy_fix import ProxyFix

import charts
import live
import sandbox
from explain import overload_note, plan_changes, plan_origin
from formatting import csv_number, format_hours, format_number, format_wait
from forms import MAX_ARRIVALS, MAX_HOURS, ActionForm, ScenarioForm
from models import Scenario, db, upgrade_schema
from planner import MAX_WINDOWS
from planning import PlanRejected, plan_now, stream_plan
from scenarios import (BUSY_CALC_MESSAGE, LIMIT_MESSAGE, UNDO_WINDOW,
                       all_scenarios, any_scenario, calculate, copy_data,
                       fill_from_form, find_scenario, form_data,
                       get_scenario, purge_deleted, scenario_limit_reached)

bp = Blueprint("main", __name__)

# Сайт открыт всем, поэтому изменяющие запросы ограничены по IP-адресу.
# Счётчики хранятся в памяти процесса. На сервере процесс gunicorn один
# (несколько потоков, см. Dockerfile), поэтому лимиты действуют точно.
limiter = Limiter(get_remote_address, storage_uri="memory://")
WRITE_LIMIT = "30 per minute"
OPTIMIZE_LIMIT = "5 per minute"
# День для анимации -- одна-две короткие имитации, но всё же расчёт;
# расписание с ползунков -- полный расчёт (см. sandbox.TRY_WAIT)
DAY_LIMIT = "60 per minute"
TRY_LIMIT = "40 per minute"

# Сколько сценариев можно сравнить сразу: график растёт с каждым.
MAX_COMPARE = 12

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
    503: BUSY_CALC_MESSAGE,
}


def error_page(code: int, message: str):
    def handler(error):
        return render_template("error.html", message=message,
                               code=code), code
    return handler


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
    form = ScenarioForm(data=copy_data(source, request.args.get("windows"))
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
                           origin=plan_origin(scenario),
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

    def reject(message: str):
        """Отказ: окну прогресса -- текст с кодом 409, иначе сообщение
        на странице сценария."""
        if live:
            return (message, 409,
                    {"Content-Type": "text/plain; charset=utf-8"})
        flash(message, "warning")
        return redirect(url_for("main.detail", scenario_id=source.id))

    if source.plan_source:
        # Подбор зависит только от потока, обслуживания, норматива и
        # помещения -- не от текущих окон, поэтому для неизменённого
        # подобранного расписания он дал бы точную копию.
        return reject("Это расписание уже подобрано. Чтобы подобрать "
                      "заново, измените параметры сценария.")
    if source.latest is None:
        # Подбор сравнивает с результатами исходного сценария.
        return reject("Сначала рассчитайте сценарий: откройте «Изменить» "
                      "и сохраните.")
    if scenario_limit_reached(notify=False):
        return reject(LIMIT_MESSAGE)
    if live:
        return stream_plan(source)
    try:
        result = plan_now(source)
    except PlanRejected as rejected:
        flash(str(rejected), "warning")
        if rejected.source_gone:
            return redirect(url_for("main.scenario_list"))
        return redirect(url_for("main.detail", scenario_id=scenario_id))
    return redirect(url_for("main.detail", scenario_id=result.id))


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


@bp.route("/scenarios/<int:scenario_id>/day.json")
@limiter.limit(DAY_LIMIT)
def live_day(scenario_id: int):
    """Один день выборки для анимации «живой день» (static/live.js)."""
    payload = live.day_payload(get_scenario(scenario_id), request.args)
    if payload is None:
        abort(400)
    return payload


@bp.route("/scenarios/<int:scenario_id>/try.json")
@limiter.limit(TRY_LIMIT)
def try_schedule(scenario_id: int):
    """Расписание с ползунков «Попробуйте сами» (static/sandbox.js)."""
    scenario = get_scenario(scenario_id)
    windows = sandbox.parse_windows(request.args.get("windows"), scenario)
    if windows is None:
        abort(400)
    return sandbox.evaluate(scenario, windows)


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
    # От старых к новым: первым идёт исходный вариант, с ним сравниваются
    # остальные (разница -- в таблице под каждым значением)
    chosen.reverse()
    image = hourly = None
    if chosen:
        limits = {s.wait_limit for s in chosen}
        limit = limits.pop() if len(limits) == 1 else None
        # Одинаковые названия (копии демо) различаются датой, как в таблице
        names = [s.name for s in chosen]
        names = [f"{s.created_at:%d.%m %H:%M} · {s.name}"
                 if names.count(s.name) > 1 else s.name for s in chosen]
        image = charts.compare_chart(
            names, [s.latest.worst_hourly_p95 for s in chosen],
            [s.latest.cost_per_day for s in chosen],
            [s.latest.worst_hour_ci for s in chosen], limit)
        # По часам -- только если часы работы и шаг у всех одинаковые
        if len(chosen) > 1 and len({(s.slot, tuple(s.slot_starts))
                                    for s in chosen}) == 1:
            hourly = charts.compare_hourly_chart(
                names, chosen[0].slot_starts,
                [[h["p95_wait"] for h in s.latest.details["hourly"]]
                 for s in chosen], limit)
    return render_template("compare.html", scenarios=scenarios,
                           chosen=chosen, chosen_ids=chosen_ids,
                           image=image, hourly=hourly, too_many=too_many,
                           max_compare=MAX_COMPARE)


if __name__ == "__main__":
    create_app().run(debug=True)
