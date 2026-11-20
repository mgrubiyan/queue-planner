"""Точка входа веб-приложения «Планировщик окон обслуживания».

Запуск:  flask --app app run   (или python app.py)
На сервере: gunicorn "app:create_app()" (см. deploy/README.md).
База данных SQLite создаётся автоматически в папке instance/.
"""
import json
import os
import time

from flask import (Blueprint, Flask, abort, current_app, flash, redirect,
                   render_template, request, url_for)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix

import charts
from forms import ActionForm, ScenarioForm, parse_int_list
from models import Run, Scenario, db, upgrade_schema
from planner import MAX_WINDOWS, initial_schedule, plan_schedule
from services import run_scenario

bp = Blueprint("main", __name__)

# Сайт открыт всем, поэтому изменяющие запросы ограничены по IP-адресу.
# Счётчики хранятся в памяти процесса: для учебного сервиса этого хватает.
limiter = Limiter(get_remote_address, storage_uri="memory://")
WRITE_LIMIT = "30 per minute"
OPTIMIZE_LIMIT = "5 per minute"

DEMO_SCENARIO = {
    "name": "Демо: МФЦ с обеденным спадом",
    "description": "Утренний и вечерний пики, спад в обед. Три окна "
                   "весь день — так сделал бы руководитель «на глаз».",
    "open_hour": 9,
    "arrivals": [20, 35, 45, 30, 15, 40, 45, 25],
    "windows": [3] * 8,
    "mean_service": 4.0,
    "days": 200,
    "wait_limit": 10.0,
    "window_cost": 500.0,
    "max_windows": 6,
    "shift_hours": 4,
}


def create_app(test_config=None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-change-me"),
        SQLALCHEMY_DATABASE_URI="sqlite:///"
        + os.path.join(app.instance_path, "queue.db"),
        # Сообщения об ошибках форм берём из встроенного перевода WTForms.
        WTF_I18N_ENABLED=False,
        # Потолок числа сценариев, чтобы открытый сайт нельзя было забить.
        MAX_SCENARIOS=int(os.environ.get("MAX_SCENARIOS", "300")),
        # Сколько клиентов (поток за день * число дней) допускается в одной
        # проверке расписания при подборе. Больше -- подбор идёт по меньшему
        # числу прогонов, иначе он занимал бы процессор на минуты.
        # Замер на сервере: 60 тыс. -> подбор около 15 с в худшем случае.
        PLAN_MAX_CUSTOMERS=60_000,
        # Задаём явно: иначе Flask-Limiter берёт значение, оставшееся
        # от предыдущего приложения (важно в тестах).
        RATELIMIT_ENABLED=True,
    )
    if test_config:
        app.config.update(test_config)

    # За обратным прокси (Caddy) настоящий IP клиента приходит
    # в заголовке X-Forwarded-For; без этого лимиты считались бы для прокси.
    if os.environ.get("TRUST_PROXY") == "1":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    db.init_app(app)
    with app.app_context():
        db.create_all()
        upgrade_schema()  # база, созданная прежней версией приложения

    limiter.init_app(app)
    app.register_blueprint(bp)
    app.add_template_filter(format_number, "num")
    app.register_error_handler(404, lambda e: (
        render_template("error.html", message="Страница не найдена"), 404))
    app.register_error_handler(429, lambda e: (
        render_template("error.html",
                        message="Слишком много запросов. "
                                "Подождите минуту и попробуйте снова."),
        429))
    return app


def format_number(value, digits: int = 1) -> str:
    """12345.678 -> '12 345,7' (русский формат чисел)."""
    text = f"{value:,.{digits}f}"
    return text.replace(",", " ").replace(".", ",")


def calculate(scenario: Scenario) -> None:
    """Запускает моделирование и сохраняет результат вместо старого."""
    summary, details = run_scenario(
        scenario.arrivals, scenario.windows, scenario.mean_service,
        scenario.days, scenario.window_cost, scenario.shift_hours)
    scenario.results.clear()  # старые результаты относятся к старым данным
    scenario.results.append(Run(**summary, details_json=json.dumps(details)))


def fill_from_form(scenario: Scenario, form: ScenarioForm) -> None:
    scenario.name = form.name.data.strip()
    scenario.description = (form.description.data or "").strip()
    scenario.open_hour = form.open_hour.data
    scenario.arrivals = parse_int_list(form.arrivals.data)
    scenario.windows = parse_int_list(form.windows.data)
    scenario.mean_service = form.mean_service.data
    scenario.days = form.days.data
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
        "arrivals": ", ".join(map(str, scenario.arrivals)),
        "windows": ", ".join(map(str, scenario.windows)),
        "mean_service": scenario.mean_service,
        "days": scenario.days,
        "wait_limit": scenario.wait_limit,
        "window_cost": scenario.window_cost,
        "max_windows": scenario.max_windows,
        "shift_hours": scenario.shift_hours,
    }


def all_scenarios() -> list:
    query = db.select(Scenario).order_by(Scenario.created_at.desc())
    return db.session.execute(query).scalars().all()


def scenario_limit_reached() -> bool:
    """True и сообщение пользователю, если сценариев уже слишком много."""
    count = db.session.scalar(db.select(db.func.count(Scenario.id)))
    if count >= current_app.config["MAX_SCENARIOS"]:
        flash("Достигнут предел числа сценариев на сервере. "
              "Удалите ненужные сценарии и попробуйте снова.", "warning")
        return True
    return False


def planning_days(scenario: Scenario) -> int:
    """Число прогонов для подбора с учётом ограничения нагрузки."""
    per_day = max(1, sum(scenario.arrivals))
    budget = current_app.config["PLAN_MAX_CUSTOMERS"] // per_day
    return min(scenario.days, max(10, budget))


@bp.route("/")
def index():
    return render_template("index.html", scenarios=all_scenarios()[:5],
                           action_form=ActionForm())


@bp.post("/demo")
@limiter.limit(WRITE_LIMIT)
def demo():
    if not ActionForm().validate_on_submit():
        abort(400)
    if scenario_limit_reached():
        return redirect(url_for("main.scenario_list"))
    scenario = Scenario(**DEMO_SCENARIO)
    calculate(scenario)
    db.session.add(scenario)
    db.session.commit()
    flash("Создан демонстрационный сценарий", "success")
    return redirect(url_for("main.detail", scenario_id=scenario.id))


@bp.route("/scenarios")
def scenario_list():
    return render_template("scenarios.html", scenarios=all_scenarios())


@bp.route("/scenarios/new", methods=["GET", "POST"])
@limiter.limit(WRITE_LIMIT, methods=["POST"])
def create():
    form = ScenarioForm()
    if form.validate_on_submit():
        if scenario_limit_reached():
            return redirect(url_for("main.scenario_list"))
        scenario = Scenario()
        fill_from_form(scenario, form)
        started = time.perf_counter()
        calculate(scenario)
        db.session.add(scenario)
        db.session.commit()
        flash(f"Сценарий создан, расчёт занял "
              f"{time.perf_counter() - started:.1f} с", "success")
        return redirect(url_for("main.detail", scenario_id=scenario.id))
    return render_template("scenario_form.html", form=form,
                           title="Новый сценарий")


@bp.route("/scenarios/<int:scenario_id>")
def detail(scenario_id: int):
    scenario = db.get_or_404(Scenario, scenario_id)
    run = scenario.latest
    images = {}
    if run:
        details = run.details
        images["hourly"] = charts.hourly_chart(
            details["hourly"], scenario.open_hour, scenario.wait_limit)
        images["queue"] = charts.queue_chart(
            details["queue"], scenario.open_hour, scenario.hours)
        images["histogram"] = charts.histogram_chart(
            details["histogram"], run.p_wait)
    return render_template("scenario_detail.html", scenario=scenario,
                           run=run, images=images,
                           changes=plan_changes(scenario),
                           action_form=ActionForm())


@bp.route("/scenarios/<int:scenario_id>/edit", methods=["GET", "POST"])
@limiter.limit(WRITE_LIMIT, methods=["POST"])
def edit(scenario_id: int):
    scenario = db.get_or_404(Scenario, scenario_id)
    # На GET форма заполняется из БД, на POST -- из отправленных данных.
    form = ScenarioForm(data=form_data(scenario))
    if form.validate_on_submit():
        fill_from_form(scenario, form)
        calculate(scenario)
        db.session.commit()
        flash("Изменения сохранены, результаты пересчитаны", "success")
        return redirect(url_for("main.detail", scenario_id=scenario.id))
    return render_template("scenario_form.html", form=form,
                           title=f"Изменение: {scenario.name}")


@bp.post("/scenarios/<int:scenario_id>/delete")
@limiter.limit(WRITE_LIMIT)
def delete(scenario_id: int):
    scenario = db.get_or_404(Scenario, scenario_id)
    if not ActionForm().validate_on_submit():
        abort(400)
    name = scenario.name  # после commit объект удалён, читаем заранее
    db.session.delete(scenario)
    db.session.commit()
    flash(f"Сценарий «{name}» удалён", "success")
    return redirect(url_for("main.scenario_list"))


@bp.post("/scenarios/<int:scenario_id>/optimize")
@limiter.limit(OPTIMIZE_LIMIT)
def optimize(scenario_id: int):
    source = db.get_or_404(Scenario, scenario_id)
    if not ActionForm().validate_on_submit():
        abort(400)
    if scenario_limit_reached():
        return redirect(url_for("main.detail", scenario_id=source.id))
    days = planning_days(source)
    started = time.perf_counter()
    # Подбор идёт на основной выборке клиентов, а результат проверяется
    # на второй, независимой выборке, чтобы расписание не было подогнано
    # под случайности одной выборки.
    plan = plan_schedule(source.arrivals, source.mean_service,
                         source.wait_limit, days,
                         max_windows=source.max_windows,
                         shift_hours=source.shift_hours)
    result = Scenario(**{**form_data(source),
                         "arrivals": source.arrivals,
                         "windows": plan.windows,
                         "days": days})
    result.name = f"{source.name[:70]} (подобранное расписание)"
    result.description = (
        f"Подобрано автоматически для сценария «{source.name}» "
        f"и проверено на второй, независимой выборке клиентов.")[:500]
    run = source.latest
    result.plan_source = {
        "name": source.name,
        "windows": source.windows,
        "hourly_p95": [h["p95_wait"] for h in run.details["hourly"]],
        "paid_hours": run.paid_hours,
        "cost_per_day": run.cost_per_day,
        "spare": plan.spare,
    }
    calculate(result)
    db.session.add(result)
    db.session.commit()
    elapsed = time.perf_counter() - started
    if days < source.days:
        flash(f"Сценарий большой, поэтому подбор выполнен по {days} "
              f"прогонам вместо {source.days}.", "warning")
    if plan.feasible:
        flash(f"Расписание подобрано за {elapsed:.1f} с "
              f"(проверено {plan.evaluations} вариантов). Что изменилось "
              f"и почему — в таблице ниже.", "success")
    else:
        # Норматив мог быть нарушен только на проверочной выборке,
        # поэтому смотрим худшее из двух значений в каждом часе.
        worst = plan.hourly_p95
        if plan.check_p95:
            worst = [max(a, b) for a, b in zip(worst, plan.check_p95)]
        flash(shortage_message(source, worst), "warning")
    return redirect(url_for("main.detail", scenario_id=result.id))


def shortage_message(source: Scenario, hourly_p95) -> str:
    """Почему норматив недостижим: каких часов и скольких окон не хватает."""
    limit = source.wait_limit
    bad = [h for h, p95 in enumerate(hourly_p95) if p95 > limit]
    if not bad:
        return ("Норматив выполнить не удалось: в помещении "
                f"{source.max_windows} окон. Показано лучшее найденное "
                "расписание.")
    labels = ", ".join(source.hour_labels[h] for h in bad)
    text = (f"В помещении {source.max_windows} окон, и даже когда открыты "
            f"все, норматив нарушен: {labels}.")
    # Оценка снизу по формуле Эрланга: сколько окон нужно в этих часах
    # без учёта очереди из соседних часов.
    erlang = initial_schedule(source.arrivals, source.mean_service, limit)
    need = max(erlang[h] for h in bad)
    if need > source.max_windows:
        more = "не меньше" if need < MAX_WINDOWS else "больше"
        text += f" По формуле Эрланга там нужно {more} {need} окон."
    else:
        text += " Нужно больше окон, чем есть в помещении."
    return text + " Показано лучшее найденное расписание."


def plan_changes(scenario: Scenario) -> list | None:
    """Строки таблицы «что изменил подбор»: по одной на час.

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
                reason = (f"смена длится {scenario.shift_length} ч: "
                          f"сотрудник уже на месте")
            elif p95_before > limit:
                reason = "норматив нарушался"
            elif h and source["hourly_p95"][h - 1] > limit:
                reason = "очередь переходит из предыдущего часа"
            else:
                reason = "очередь из соседних часов"
        elif after < before:
            reason = "был запас"
        else:
            reason = ""
        rows.append({"label": label, "before": before, "after": after,
                     "p95_before": p95_before, "p95_after": p95_after,
                     "reason": reason})
    return rows


@bp.route("/compare")
def compare():
    scenarios = all_scenarios()
    chosen_ids = set(request.args.getlist("ids", type=int))
    chosen = [s for s in scenarios if s.id in chosen_ids and s.latest]
    image = None
    if chosen:
        image = charts.compare_chart(
            [s.name for s in chosen],
            [s.latest.worst_hourly_p95 for s in chosen],
            [s.latest.cost_per_day for s in chosen])
    return render_template("compare.html", scenarios=scenarios,
                           chosen=chosen, chosen_ids=chosen_ids,
                           image=image)


if __name__ == "__main__":
    create_app().run(debug=True)
