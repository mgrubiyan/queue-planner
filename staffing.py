"""Смены сотрудников.

Окно работает, пока за ним сидит сотрудник, а сотрудник выходит на смену
целиком: при сменах по 4 часа нельзя оплатить один час. Поэтому
расписание окон превращается в набор смен, и оплачиваются часы смен.

День делится на интервалы одной длины (час или его часть). Смены
задаются списком `starts`: starts[k] -- сколько сотрудников начинают
смену в интервале k (от открытия); длина смены -- в интервалах. Когда
смена равна одному интервалу, starts совпадает с расписанием окон.
"""


def clock(minute: int) -> str:
    """Минуты от полуночи -> 'чч:мм' (510 -> '08:30')."""
    return f"{minute // 60:02d}:{minute % 60:02d}"


def shift_slots(shift_hours: int, slot: int = 60) -> int:
    """Длина смены в интервалах: смена в часах, интервал делит час."""
    return shift_hours * 60 // slot


def shift_length(shift: int, slots: int) -> int:
    """Смена (в интервалах) не может быть длиннее рабочего дня."""
    return max(1, min(shift, slots))


def on_shift(starts, shift: int) -> list:
    """Сколько сотрудников на месте в каждом интервале."""
    hours = len(starts)
    length = shift_length(shift, hours)
    present = [0] * hours
    for start, count in enumerate(starts):
        for hour in range(start, min(hours, start + length)):
            present[hour] += count
    return present


def cover(need, shift: int) -> list:
    """Наименьшее число смен, при котором в каждом интервале на месте
    не меньше need[h] сотрудников.

    Идём по интервалам слева направо. Если в интервале h людей не хватает,
    недостающие выходят на смену так, чтобы она началась как можно позже,
    но захватила h: в начале h, а у конца дня -- за `length` интервалов до
    закрытия. Более поздняя смена покрывает больше будущих интервалов,
    поэтому такой жадный выбор даёт минимальное число смен.
    """
    hours = len(need)
    length = shift_length(shift, hours)
    starts = [0] * hours
    present = [0] * hours
    for hour in range(hours):
        missing = need[hour] - present[hour]
        if missing <= 0:
            continue
        start = min(hour, hours - length)
        starts[start] += missing
        for covered in range(start, start + length):
            present[covered] += missing
    return starts


def hours(minutes: int):
    """Минуты -> часы: целое число, если часы целые."""
    return minutes // 60 if minutes % 60 == 0 else minutes / 60


def paid_hours(windows, shift: int, slot: int = 60):
    """Оплачиваемые часы смен, нужных для расписания окон (без
    сверхурочных). При смене в один интервал равны числу окно-часов."""
    length = shift_length(shift, len(windows))
    return hours(sum(cover(windows, length)) * length * slot)


def describe(starts, shift: int, open_hour: int, slot: int = 60,
             open_minute: int = 0) -> list:
    """[(сотрудников, 'чч:мм–чч:мм'), ...] для показа на странице."""
    length = shift_length(shift, len(starts))
    opening = open_hour * 60 + open_minute
    return [(count, f"{clock(opening + start * slot)}–"
                    f"{clock(opening + (start + length) * slot)}")
            for start, count in enumerate(starts) if count]
