"""Модели базы данных (SQLAlchemy).

Scenario -- входные параметры моделирования (то, что вводит пользователь).
Run      -- результаты расчёта сценария. При изменении параметров старые
            результаты удаляются и считаются заново.
"""
import json
from datetime import datetime

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

# Начальное значение генератора случайных чисел. Пользователь его не
# вводит: фиксированное значение делает расчёт воспроизводимым
# (те же параметры -- те же числа) и позволяет сравнивать расписания
# на одних и тех же клиентах.
DEFAULT_SEED = 1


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
    days = db.Column(db.Integer, nullable=False)        # число прогонов
    seed = db.Column(db.Integer, nullable=False,        # не вводится
                     default=DEFAULT_SEED)              # пользователем
    wait_limit = db.Column(db.Float, nullable=False)    # мин, для 95 %
    window_cost = db.Column(db.Float, nullable=False)   # руб. за окно-час
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    results = db.relationship(
        "Run", back_populates="scenario", cascade="all, delete-orphan",
        order_by="Run.created_at.desc()",
    )

    def __init__(self, **kwargs):
        # default у колонки срабатывает только при записи в БД, а расчёт
        # выполняется раньше -- поэтому seed задаём уже при создании.
        kwargs.setdefault("seed", DEFAULT_SEED)
        super().__init__(**kwargs)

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
    def window_hours(self) -> int:
        return sum(self.windows)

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

    @property
    def details(self) -> dict:
        return json.loads(self.details_json)

    @property
    def worst_hourly_p95(self) -> float:
        """Норматив проверяется по каждому часу, поэтому важен худший."""
        hourly = self.details["hourly"]
        return max((h["p95_wait"] for h in hourly), default=0.0)

    def meets_limit(self) -> bool:
        return self.worst_hourly_p95 <= self.scenario.wait_limit
