"""Дискретно-событийная имитация системы массового обслуживания.

Модель: клиенты приходят по неоднородному пуассоновскому потоку
(интенсивность постоянна внутри интервала -- часа или его части, -- и
меняется от интервала к интервалу), встают
в единую очередь FIFO и обслуживаются любым свободным окном. Время
обслуживания по умолчанию экспоненциальное (M/M/c); разброс можно
уменьшить: гамма-распределение с коэффициентом вариации cv (0 < cv < 1)
или постоянное время (cv = 0). Число открытых окон задаётся по тем же
интервалам.

Принятые допущения (их нужно уметь объяснить на защите):
  * Поток внутри интервала пуассоновский. Если разыгранная пауза между
    приходами «перескакивает» границу интервала, она отбрасывается
    и разыгрывается заново с новой интенсивностью: это точно в силу
    отсутствия памяти у экспоненциального распределения.
  * Окно при закрытии дослуживает текущего клиента и новых не берёт.
    Открывшееся окно сразу забирает клиента из очереди.
  * После закрытия новые клиенты не принимаются, остаток очереди
    обслуживается при расписании последнего интервала (сверхурочно).
  * Метод общих случайных чисел: приходы и длительности обслуживания
    берутся из двух независимых генераторов, а длительность разыгрывается
    в момент прихода. Поэтому при одном начальном значении генератора
    (одной выборке клиентов) разные расписания проверяются
    на одних и тех же клиентах, и разница в результатах вызвана только
    расписанием, а не случайностью.
"""
import heapq
import statistics
from collections import deque
from dataclasses import dataclass, field
from random import Random

# Порядок событий при равном времени: уход, смена расписания, приход.
_DEPARTURE, _BOUNDARY, _ARRIVAL = 0, 1, 2


@dataclass
class Result:
    # (приход, ожидание, обслуживание) в минутах от открытия
    customers: list = field(default_factory=list)
    area_queue: float = 0.0  # интеграл длины очереди, чел*мин
    area_busy: float = 0.0   # интеграл числа занятых окон, окно*мин
    day_end: float = 0.0     # момент закрытия, мин
    end_time: float = 0.0    # уход последнего клиента, мин
    unserved: int = 0        # остались необслуженными (окна закрыты)

    @property
    def overtime(self) -> float:
        return max(0.0, self.end_time - self.day_end)


def simulate(rates, windows, mean_service: float, rng: Random,
             service_cv: float = 1.0, slot: float = 60.0) -> Result:
    """Один прогон рабочего дня.

    rates      -- интенсивность потока по интервалам, клиентов в МИНУТУ
    windows    -- число открытых окон по интервалам
    rng        -- экземпляр random.Random(seed) для воспроизводимости
    service_cv -- коэффициент вариации времени обслуживания
                  (стандартное отклонение / среднее): 1 -- экспоненциальное
                  распределение, меньше -- гамма, 0 -- постоянное время
    slot       -- длина интервала, мин (по умолчанию час)
    """
    slots = len(rates)
    if len(windows) != slots:
        raise ValueError("rates и windows должны быть одной длины")
    slot = float(slot)
    day_end = slots * slot
    service_rate = 1.0 / mean_service
    arrival_rng = Random(rng.getrandbits(64))
    service_rng = Random(rng.getrandbits(64))

    def service_time() -> float:
        if service_cv >= 1.0:
            # Тот же вызов, что и до появления параметра: прежние
            # сценарии считаются на тех же случайных числах
            return service_rng.expovariate(service_rate)
        if service_cv <= 0.0:
            return mean_service
        # Гамма с формой k = 1/cv^2 и масштабом mean/k: среднее mean,
        # коэффициент вариации cv
        shape = 1.0 / service_cv ** 2
        return service_rng.gammavariate(shape, mean_service / shape)

    def next_arrival(t: float):
        # Следующий приход после t или None, если день закончился.
        while True:
            k = int(t // slot)
            if k >= slots:
                return None
            lam = rates[k]
            if lam <= 0:
                t = (k + 1) * slot
                continue
            candidate = t + arrival_rng.expovariate(lam)
            if candidate < (k + 1) * slot:
                return candidate
            t = (k + 1) * slot  # перескочили границу интервала

    events = []
    for k in range(slots):
        heapq.heappush(events, (k * slot, _BOUNDARY, k))
    first = next_arrival(0.0)
    if first is not None:
        heapq.heappush(events, (first, _ARRIVAL, 0))

    result = Result(day_end=day_end)
    queue = deque()  # элементы: (время прихода, длительность обслуживания)
    busy = 0
    capacity = 0
    last = 0.0

    def start_service(now: float) -> None:
        nonlocal busy
        while queue and busy < capacity:
            arrived, service = queue.popleft()
            result.customers.append((arrived, now - arrived, service))
            busy += 1
            heapq.heappush(events, (now + service, _DEPARTURE, 0))

    while events:
        now, kind, payload = heapq.heappop(events)
        result.area_queue += len(queue) * (now - last)
        result.area_busy += busy * (now - last)
        last = now
        if kind == _BOUNDARY:
            capacity = windows[payload]
            start_service(now)
        elif kind == _DEPARTURE:
            busy -= 1
            start_service(now)
        else:
            queue.append((now, service_time()))
            start_service(now)
            nxt = next_arrival(now)
            if nxt is not None:
                heapq.heappush(events, (nxt, _ARRIVAL, 0))

    result.end_time = last
    result.unserved = len(queue)
    return result


def p95(values) -> float:
    """95-й процентиль (линейная интерполяция, как в pandas по умолчанию)."""
    if not values:
        return 0.0
    if len(values) == 1:
        return float(values[0])
    return statistics.quantiles(values, n=20, method="inclusive")[18]


def summarize(result: Result, warmup: float = 0.0) -> dict:
    """Показатели по клиентам, пришедшим не раньше warmup (мин)."""
    waits = [w for arrived, w, _ in result.customers if arrived >= warmup]
    if not waits:
        return {"customers": 0, "mean_wait": 0.0, "p95_wait": 0.0,
                "max_wait": 0.0, "p_wait": 0.0}
    return {
        "customers": len(waits),
        "mean_wait": statistics.fmean(waits),
        "p95_wait": p95(waits),
        "max_wait": max(waits),
        "p_wait": sum(1 for w in waits if w > 0) / len(waits),
    }
