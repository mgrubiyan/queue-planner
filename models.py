"""Модели базы данных (SQLAlchemy).

Scenario -- входные параметры моделирования (то, что вводит пользователь).
Run      -- результаты расчёта сценария. При изменении параметров старые
            результаты удаляются и считаются заново.
"""
import json
import re
from datetime import datetime
from functools import cached_property

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.exc import OperationalError

import staffing

db = SQLAlchemy()

# Столбцы, появившиеся после первого запуска сайта, и их значения для уже
# сохранённых сценариев: 30 окон и смена 1 ч -- прежнее поведение.
NEW_SCENARIO_COLUMNS = {
    "max_windows": "INTEGER NOT NULL DEFAULT 30",
    "shift_hours": "INTEGER NOT NULL DEFAULT 1",
    "plan_source_json": "TEXT",
    "deleted_at": "DATETIME",
    "service_cv": "REAL NOT NULL DEFAULT 1.0",
}


def scenario_columns() -> set:
    """Имена столбцов таблицы scenario в базе."""
    with db.engine.connect() as conn:
        rows = conn.exec_driver_sql("PRAGMA table_info(scenario)")
        return {row[1] for row in rows}


# Ошибки SQLite, когда то же изменение схемы уже сделал другой процесс.
SCHEMA_RACE = re.compile(r"duplicate column name|no such column")


def upgrade_schema() -> None:
    """Приводит существующую базу SQLite к текущим моделям.

    db.create_all() создаёт только недостающие таблицы, но не меняет уже
    созданные. Поэтому новые столбцы добавляются здесь, а больше не нужный
    столбец seed удаляется (DROP COLUMN есть в SQLite с версии 3.35).
    Повторный вызов ничего не меняет.
    """
    columns = scenario_columns()
    changes = [f"ALTER TABLE scenario ADD COLUMN {name} {definition}"
               for name, definition in NEW_SCENARIO_COLUMNS.items()
               if name not in columns]
    if "seed" in columns:
        changes.append("ALTER TABLE scenario DROP COLUMN seed")
    for sql in changes:
        try:
            with db.engine.begin() as conn:
                conn.exec_driver_sql(sql)
        except OperationalError as error:
            # Если процессов несколько (например, gunicorn с --workers 2),
            # изменение уже мог сделать другой. Любая другая ошибка --
            # настоящая: без неё база осталась бы в старом виде, и каждое
            # сохранение падало бы позже с непонятной ошибкой.
            if not SCHEMA_RACE.search(str(error.orig)):
                raise


class Scenario(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.String(500), nullable=False, default="")
    open_hour = db.Column(db.Integer, nullable=False)
    # Списки по часам храним как JSON-строки: их длина зависит от того,
    # сколько часов работает пункт, а отдельная таблица здесь избыточна.
    arrivals_json = db.Column(db.Text, nullable=False)  # клиентов в час
    windows_json = db.Column(db.Text, nullable=False)   # открытых окон
    mean_service = db.Column(db.Float, nullable=False)  # мин
    # Коэффициент вариации времени обслуживания: 1 -- экспоненциальное
    # (так считались все сценарии до появления параметра), 0 -- постоянное
    service_cv = db.Column(db.Float, nullable=False, default=1.0)
    # Сколько дней имитировать: SIM_DAYS из настроек приложения, меньше --
    # только у подобранного расписания большого сценария (planning_days).
    days = db.Column(db.Integer, nullable=False)
    wait_limit = db.Column(db.Float, nullable=False)    # мин, для 95 %
    # Оплата часа работы сотрудника, руб. (имя столбца осталось с тех пор,
    # когда считалась стоимость окно-часа; при смене 1 ч это одно и то же).
    window_cost = db.Column(db.Float, nullable=False)
    max_windows = db.Column(db.Integer, nullable=False, default=30)  # окон
    shift_hours = db.Column(db.Integer, nullable=False, default=1)   # ч
    # Для подобранного расписания -- снимок исходного сценария (название,
    # окна и процентили по часам), чтобы показать, что и почему изменилось.
    # Снимок, а не ссылка: он не пропадёт, если исходный сценарий удалят.
    plan_source_json = db.Column(db.Text)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
    # Удалённый сценарий несколько минут можно вернуть (кнопка «Вернуть»
    # в сообщении об удалении), поэтому сначала он только помечается.
    # Совсем он удаляется позже (app.purge_deleted).
    deleted_at = db.Column(db.DateTime)

    results = db.relationship(
        "Run", back_populates="scenario", cascade="all, delete-orphan",
        order_by="Run.created_at.desc()",
    )

    @property
    def arrivals(self) -> list:
        return json.loads(self.arrivals_json)

    @arrivals.setter
    def arrivals(self, values) -> None:
        self.arrivals_json = json.dumps([int(v) for v in values])

    @property
    def windows(self) -> list:
        return json.loads(self.windows_json)

    @windows.setter
    def windows(self, values) -> None:
        self.windows_json = json.dumps([int(v) for v in values])

    @property
    def hours(self) -> int:
        return len(self.arrivals)

    @property
    def close_hour(self) -> int:
        return self.open_hour + self.hours

    @property
    def hour_labels(self) -> list:
        return [f"{h:02d}:00–{h + 1:02d}:00"
                for h in range(self.open_hour, self.close_hour)]

    @property
    def exponential_service(self) -> bool:
        return self.service_cv >= 1.0

    @property
    def window_hours(self) -> int:
        return sum(self.windows)

    @property
    def shift_length(self) -> int:
        return staffing.shift_length(self.shift_hours, self.hours)

    @property
    def shift_starts(self) -> list:
        """Сколько сотрудников начинают смену в каждый час."""
        return staffing.cover(self.windows, self.shift_length)

    @property
    def staff_on_shift(self) -> list:
        return staffing.on_shift(self.shift_starts, self.shift_length)

    @property
    def shifts(self) -> list:
        """[(сотрудников, 'чч:00–чч:00'), ...]"""
        return staffing.describe(self.shift_starts, self.shift_length,
                                 self.open_hour)

    @property
    def staff_count(self) -> int:
        return sum(self.shift_starts)

    @property
    def paid_hours(self) -> int:
        """Оплачиваемые часы смен без сверхурочных."""
        return self.staff_count * self.shift_length

    @property
    def plan_source(self):
        return (json.loads(self.plan_source_json)
                if self.plan_source_json else None)

    @plan_source.setter
    def plan_source(self, value) -> None:
        self.plan_source_json = json.dumps(value, ensure_ascii=False)

    @property
    def latest(self):
        return self.results[0] if self.results else None


class Run(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    scenario_id = db.Column(db.Integer, db.ForeignKey("scenario.id"),
                            nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
    customers_per_day = db.Column(db.Float, nullable=False)
    mean_wait = db.Column(db.Float, nullable=False)
    p95_wait = db.Column(db.Float, nullable=False)
    max_wait = db.Column(db.Float, nullable=False)
    p_wait = db.Column(db.Float, nullable=False)       # доля ждавших
    utilization = db.Column(db.Float, nullable=False)  # загрузка окон
    overtime = db.Column(db.Float, nullable=False)     # мин в день
    unserved_per_day = db.Column(db.Float, nullable=False)
    cost_per_day = db.Column(db.Float, nullable=False)
    # Почасовая таблица, профиль очереди и гистограмма для графиков.
    details_json = db.Column(db.Text, nullable=False)

    scenario = db.relationship("Scenario", back_populates="results")

    # Результаты не меняются после расчёта (при правке сценария они
    # создаются заново), поэтому разобранный JSON запоминается: в списке
    # сценариев к нему обращаются по нескольку раз на строку.
    @cached_property
    def details(self) -> dict:
        return json.loads(self.details_json)

    @cached_property
    def worst_hourly_p95(self) -> float:
        """Норматив проверяется по каждому часу, поэтому важен худший."""
        hourly = self.details["hourly"]
        return max((h["p95_wait"] for h in hourly), default=0.0)

    def meets_limit(self) -> bool:
        return self.worst_hourly_p95 <= self.scenario.wait_limit

    @property
    def ci(self) -> dict:
        """Погрешности оценок (services.confidence); у результатов,
        посчитанных до их появления, -- пустой словарь."""
        return self.details.get("ci") or {}

    @property
    def worst_hour_ci(self) -> float | None:
        """Погрешность процентиля в худшем часе."""
        hourly = self.details["hourly"]
        errors = self.ci.get("hourly_p95")
        if not hourly or not errors:
            return None
        worst = max(range(len(hourly)), key=lambda h: hourly[h]["p95_wait"])
        return errors[worst]

    def near_limit(self) -> bool:
        """Худший час отличается от норматива меньше, чем на погрешность:
        вывод о нормативе на границе точности моделирования."""
        error = self.worst_hour_ci
        return (error is not None and
                abs(self.worst_hourly_p95 - self.scenario.wait_limit) < error)

    @property
    def overtime_hours(self) -> float:
        """Сверхурочные часы сотрудников: после закрытия очередь
        дослуживают окна последнего часа."""
        return self.overtime / 60 * self.scenario.windows[-1]

    @property
    def paid_hours(self) -> float:
        return self.scenario.paid_hours + self.overtime_hours
