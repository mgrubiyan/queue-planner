"""Аналитическая модель M/M/c (формула Эрланга C).

Применима только в установившемся режиме: поток постоянный, обслуживание
экспоненциальное, загрузка окон rho < 1. Используется для проверки
имитационной модели и как стартовая точка подбора расписания.
"""
from math import factorial, log


def erlang_c(lam: float, mean_service: float,
             windows: int) -> tuple[float, float]:
    """Возвращает (P(ожидание > 0), среднее ожидание в очереди Wq, мин).

    lam          -- интенсивность потока, клиентов в минуту
    mean_service -- среднее время обслуживания, мин
    windows      -- число окон c
    """
    mu = 1.0 / mean_service
    offered = lam / mu  # предложенная нагрузка a = lam / mu, Эрл
    if windows <= 0 or offered >= windows:
        raise ValueError("rho >= 1: очередь растёт неограниченно")
    top = (offered ** windows / factorial(windows)
           * windows / (windows - offered))
    bottom = sum(offered ** k / factorial(k) for k in range(windows)) + top
    p_wait = top / bottom
    return p_wait, p_wait / (windows * mu - lam)


def wait_quantile(lam: float, mean_service: float, windows: int,
                  q: float = 0.95) -> float:
    """Квантиль времени ожидания в очереди, мин.

    Для M/M/c: P(W > t) = C * exp(-(c*mu - lam) * t), где C -- вероятность
    ожидания по Эрлангу. Отсюда t_q = ln(C / (1 - q)) / (c*mu - lam).
    """
    p_wait, _ = erlang_c(lam, mean_service, windows)
    if p_wait <= 1 - q:
        return 0.0  # больше q клиентов вообще не ждут
    return log(p_wait / (1 - q)) / (windows / mean_service - lam)
