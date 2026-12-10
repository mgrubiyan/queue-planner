"""Числа в русском формате для страниц сайта и выгрузки CSV."""


def format_number(value, digits: int = 1) -> str:
    """12345.678 -> '12 345,7' (русский формат чисел)."""
    text = f"{value:,.{digits}f}"
    return text.replace(",", " ").replace(".", ",")


def format_hours(value) -> str:
    """Часы без лишних нулей: 4 -> '4', 2.5 -> '2,5', 2.25 -> '2,25'
    (при шаге 15 мин часы кратны четверти)."""
    text = format_number(value, 2)
    return text.removesuffix("0").removesuffix(",0")


def format_wait_text(minutes: float) -> str:
    """Ожидание с единицей для подписи на графике: «27 мин», «17,8 ч»,
    «72 сут». Пороги -- как у макроса minutes в _macros.html (тест
    test_long_waits_in_hours_and_days сверяет их)."""
    if minutes >= 2880:
        digits = 0 if minutes >= 14400 else 1
        return f"{format_number(minutes / 1440, digits)} сут"
    if minutes >= 1000:
        return f"{format_number(minutes / 60)} ч"
    return f"{format_number(minutes, 0)} мин"


def format_wait(value, limit) -> str:
    """Время ожидания рядом с нормативом: обычно один знак после запятой,
    но если округление скрыло бы превышение (10,04 при нормативе 10 --
    это «10,0», хотя норматив нарушен), то столько знаков, чтобы
    превышение было видно (не больше трёх)."""
    digits = 1
    while value > limit and round(value, digits) <= limit and digits < 3:
        digits += 1
    return format_number(value, digits)


def csv_number(value) -> str:
    """Число для русского Excel: десятичная запятая, без пробелов."""
    if value is None:
        return ""
    return f"{value:.2f}".replace(".", ",")
