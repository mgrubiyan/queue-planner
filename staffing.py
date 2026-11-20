"""Смены сотрудников.

Окно работает, пока за ним сидит сотрудник, а сотрудник выходит на смену
целиком: при сменах по 4 часа нельзя оплатить один час. Поэтому
расписание окон превращается в набор смен, и оплачиваются часы смен.

Смены задаются списком `starts`: starts[h] -- сколько сотрудников
начинают смену в час h (часы считаются от открытия). При длине смены 1 ч
starts совпадает с расписанием окон.
"""


def shift_length(shift_hours: int, hours: int) -> int:
    """Смена не может быть длиннее рабочего дня."""
    return max(1, min(shift_hours, hours))


def on_shift(starts, shift_hours: int) -> list:
    """Сколько сотрудников на месте в каждый час."""
    hours = len(starts)
    length = shift_length(shift_hours, hours)
    present = [0] * hours
    for start, count in enumerate(starts):
        for hour in range(start, min(hours, start + length)):
            present[hour] += count
    return present


def cover(need, shift_hours: int) -> list:
    """Наименьшее число смен, при котором в каждый час на месте
    не меньше need[h] сотрудников.

    Идём по часам слева направо. Если в час h людей не хватает, недостающие
    выходят на смену так, чтобы она началась как можно позже, но захватила
    час h: в начале h, а у конца дня -- за `length` часов до закрытия.
    Более поздняя смена покрывает больше будущих часов, поэтому такой
    жадный выбор даёт минимальное число смен.
    """
    hours = len(need)
    length = shift_length(shift_hours, hours)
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


def paid_hours(windows, shift_hours: int) -> int:
    """Оплачиваемые часы смен, нужных для расписания окон (без
    сверхурочных). При смене 1 ч равны числу окно-часов."""
    length = shift_length(shift_hours, len(windows))
    return sum(cover(windows, length)) * length


def describe(starts, shift_hours: int, open_hour: int) -> list:
    """[(сотрудников, 'чч:00–чч:00'), ...] для показа на странице."""
    length = shift_length(shift_hours, len(starts))
    return [(count, f"{open_hour + start:02d}:00–"
                    f"{open_hour + start + length:02d}:00")
            for start, count in enumerate(starts) if count]
