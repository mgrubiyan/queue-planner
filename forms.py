"""Формы Flask-WTF с валидацией."""
import re

from flask_wtf import FlaskForm
from wtforms import (FloatField, IntegerField, SelectChoice, SelectField,
                     StringField, SubmitField, TextAreaField)
from wtforms.validators import (DataRequired, InputRequired, Length,
                                NumberRange, Optional, ValidationError)

from planner import MAX_WINDOWS

MAX_HOURS = 14       # максимальная длительность рабочего дня, ч
MAX_ARRIVALS = 200   # максимум клиентов в час (ограничивает время расчёта)
# Шаг таблицы потока и окон, мин: каждый делит час
SLOTS = (60, 30, 15)
SLOT_CHOICES = [
    SelectChoice(60, "60 мин — по часам"),
    SelectChoice(30, "30 мин"),
    SelectChoice(15, "15 мин"),
]
OPEN_MINUTES = [SelectChoice(m, f"{m:02d}") for m in (0, 15, 30, 45)]


def max_slots(slot: int) -> int:
    """Сколько интервалов помещается в самый длинный рабочий день."""
    return MAX_HOURS * 60 // slot


def max_arrivals(slot: int) -> int:
    """Предел клиентов за интервал: тот же поток, что MAX_ARRIVALS в час."""
    return MAX_ARRIVALS * slot // 60


# Варианты разброса времени обслуживания: коэффициент вариации и подпись
SERVICE_SPREADS = [
    SelectChoice(1.0, "Большой — экспоненциальное распределение (M/M/c)"),
    SelectChoice(0.5, "Умеренный — гамма-распределение, вариация 0,5"),
    SelectChoice(0.0, "Нет — каждый клиент ровно среднее время"),
]


def plural(n: int, forms=("окно", "окна", "окон")) -> str:
    """Слово в нужной форме для числа: 1 окно, 2 окна, 5 окон, 21 окно."""
    one, few, many = forms
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def parse_int_list(text: str) -> list:
    """'20, 30; 40' -> [20, 30, 40]. Ошибка формата -> ValidationError.

    Числа можно разделять запятой, точкой с запятой, пробелом или
    табуляцией: так подходит и строка, скопированная из таблицы Excel."""
    parts = [p for p in re.split(r"[,;\s]+", text or "") if p]
    try:
        return [int(p) for p in parts]
    except ValueError:
        raise ValidationError("Введите целые числа через запятую")


class RussianForm(FlaskForm):
    class Meta:
        # Встроенные сообщения WTForms об ошибках -- на русском.
        locales = ("ru_RU", "ru")


class ScenarioForm(RussianForm):
    name = StringField("Название", validators=[DataRequired(),
                                               Length(max=100)])
    description = TextAreaField("Описание",
                                validators=[Optional(), Length(max=500)])
    open_hour = IntegerField(
        "Час открытия", default=9,
        validators=[InputRequired(), NumberRange(0, 23)])
    # Минуты открытия: пункт может открываться, например, в 8:30
    open_minute = SelectField("Минуты", coerce=int, default=0,
                              choices=OPEN_MINUTES)
    slot_minutes = SelectField(
        "Шаг таблицы", coerce=int, default=60, choices=SLOT_CHOICES,
        description="На какие интервалы делится день в таблице потока "
                    "и окон. Мельче шаг — точнее видны пики, но оценка "
                    "по каждому интервалу шумнее (шире «±»)")
    arrivals = StringField(
        "Поток клиентов по интервалам, клиентов за интервал",
        default="20, 35, 45, 30, 15, 40, 45, 25",
        description="По одному числу на каждый интервал (при шаге 60 мин "
                    "— на каждый час), через запятую",
        validators=[DataRequired()])
    windows = StringField(
        "Открытых окон по интервалам",
        default="3, 3, 3, 3, 3, 3, 3, 3",
        description="Столько же чисел, сколько интервалов в потоке",
        validators=[DataRequired()])
    max_windows = IntegerField(
        "Окон в помещении", default=6,
        description="Больше окон одновременно не открыть — подбор "
                    "расписания тоже не выйдет за этот предел",
        validators=[InputRequired(), NumberRange(1, MAX_WINDOWS)])
    shift_hours = IntegerField(
        "Длина смены сотрудника, ч", default=4,
        description="Сотрудник выходит на смену целиком и получает оплату "
                    "за все её часы. 1 — почасовой график",
        validators=[InputRequired(), NumberRange(1, MAX_HOURS)])
    mean_service = FloatField(
        "Среднее время обслуживания, мин", default=4.0,
        validators=[InputRequired(), NumberRange(0.5, 60)])
    # Коэффициент вариации времени обслуживания (см. sim.simulate)
    service_cv = SelectField(
        "Разброс времени обслуживания", coerce=float, default=1.0,
        choices=SERVICE_SPREADS,
        description="Насколько клиенты отличаются друг от друга. Чем "
                    "меньше разброс, тем короче очередь при тех же окнах")
    wait_limit = FloatField(
        "Норматив ожидания, мин", default=10.0,
        description="95 % клиентов в каждом интервале таблицы (при шаге "
                    "60 мин — в каждый час) должны ждать не дольше",
        validators=[InputRequired(), NumberRange(0.5, 120)])
    window_cost = FloatField(
        "Оплата часа работы сотрудника, руб.", default=500.0,
        validators=[InputRequired(), NumberRange(0, 100_000)])
    submit = SubmitField("Сохранить и рассчитать")

    def slot(self) -> int:
        """Шаг таблицы, мин; если поле испорчено -- час (ошибку покажет
        само поле)."""
        value = self.slot_minutes.data
        return value if value in SLOTS else 60

    def validate_arrivals(self, field):
        values = parse_int_list(field.data)
        slot = self.slot()
        unit = "час" if slot == 60 else "интервал"
        most = max_slots(slot)
        if not 1 <= len(values) <= most:
            raise ValidationError(
                f"Нужно от 1 до {most} чисел, по одному на {unit}")
        top = max_arrivals(slot)
        if any(v < 0 or v > top for v in values):
            what = "в час" if slot == 60 else f"за {slot} мин"
            raise ValidationError(f"Поток {what} должен быть от 0 до {top}")
        if not any(values):
            raise ValidationError(f"Хотя бы в один {unit} должны приходить "
                                  "клиенты — иначе моделировать нечего")
        # Час открытия вне 0-23 уже отмечен у своего поля: вторая ошибка
        # «за полночь» здесь только запутала бы
        start = self.open_hour.data
        minute = self.open_minute.data or 0
        if start is not None and 0 <= start <= 23 \
                and start * 60 + minute + len(values) * slot > 24 * 60:
            raise ValidationError("Рабочий день не должен заходить "
                                  "за полночь")

    def validate_windows(self, field):
        values = parse_int_list(field.data)
        if any(v < 0 or v > MAX_WINDOWS for v in values):
            raise ValidationError(
                f"Число окон должно быть от 0 до {MAX_WINDOWS}")
        room = self.max_windows.data
        if room is not None and any(v > room for v in values):
            raise ValidationError(
                f"В помещении {room} {plural(room)} — больше открыть "
                "нельзя")
        try:
            hours = len(parse_int_list(self.arrivals.data))
        except ValidationError:
            return  # ошибку уже показали у поля «Поток»
        hourly = self.slot() == 60
        if len(values) != hours:
            word = plural(hours, ("число", "числа", "чисел"))
            units = "часов" if hourly else "интервалов"
            raise ValidationError(
                f"Нужно {hours} {word} — столько же, сколько {units} "
                "в потоке")
        if values and values[-1] == 0:
            unit = "час" if hourly else "интервал"
            raise ValidationError(
                f"В последний {unit} должно работать хотя бы одно окно, "
                "иначе очередь останется необслуженной")


class ActionForm(RussianForm):
    """Пустая форма для кнопок удаления и подбора (только CSRF-токен)."""
