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
    arrivals = StringField(
        "Поток клиентов по часам, чел/ч",
        default="20, 35, 45, 30, 15, 40, 45, 25",
        description="По одному числу на каждый час работы, через запятую",
        validators=[DataRequired()])
    windows = StringField(
        "Открытых окон по часам",
        default="3, 3, 3, 3, 3, 3, 3, 3",
        description="Столько же чисел, сколько часов в потоке",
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
        description="95 % клиентов в каждый час должны ждать не дольше",
        validators=[InputRequired(), NumberRange(0.5, 120)])
    window_cost = FloatField(
        "Оплата часа работы сотрудника, руб.", default=500.0,
        validators=[InputRequired(), NumberRange(0, 100_000)])
    submit = SubmitField("Сохранить и рассчитать")

    def validate_arrivals(self, field):
        values = parse_int_list(field.data)
        if not 1 <= len(values) <= MAX_HOURS:
            raise ValidationError(
                f"Нужно от 1 до {MAX_HOURS} чисел, по одному на час")
        if any(v < 0 or v > MAX_ARRIVALS for v in values):
            raise ValidationError(
                f"Поток в час должен быть от 0 до {MAX_ARRIVALS}")
        if not any(values):
            raise ValidationError("Хотя бы в один час должны приходить "
                                  "клиенты — иначе моделировать нечего")
        # Час открытия вне 0-23 уже отмечен у своего поля: вторая ошибка
        # «за полночь» здесь только запутала бы
        start = self.open_hour.data
        if start is not None and 0 <= start <= 23 \
                and start + len(values) > 24:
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
        if len(values) != hours:
            word = plural(hours, ("число", "числа", "чисел"))
            raise ValidationError(
                f"Нужно {hours} {word} — столько же, сколько часов "
                "в потоке")
        if values and values[-1] == 0:
            raise ValidationError(
                "В последний час должно работать хотя бы одно окно, "
                "иначе очередь останется необслуженной")


class ActionForm(RussianForm):
    """Пустая форма для кнопок удаления и подбора (только CSRF-токен)."""
