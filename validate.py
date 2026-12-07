"""Верификация имитационной модели по формуле Эрланга C.

Запуск: python validate.py   (около 25 секунд)

Часть A. Установившийся режим: постоянный поток, длинный прогон, разогрев
         отброшен, 50 прогонов с разными seed -> среднее и 95 %
         доверительный интервал сравниваются с Эрлангом (и по Wq,
         и по P(ожидание > 0)).
Часть B. Внутренняя проверка: интеграл длины очереди равен сумме ожиданий
         (закон Литтла в точной форме: прогон начинается и заканчивается
         с пустой очередью).
Часть C. Суточный профиль с пиком: «Эрланг по часам» против симуляции.
         Очередь переходит из часа в час, формула этого не видит.
Часть D. Калибровка погрешности, которую показывает сайт («±»): 100
         независимых опытов по 200 дней; 95 % интервал должен накрывать
         эталон (5000 дней) примерно в 95 % опытов.
"""
import statistics
from collections import defaultdict
from random import Random

from erlang import erlang_c
from services import confidence, hourly_stats, run_days
from sim import simulate, summarize

MEAN_SERVICE = 4.0   # мин
WINDOWS = 3
RUNS = 50            # при загрузке 0,9 оценка очень шумная, 20 мало
T_95 = 2.010         # квантиль Стьюдента для 50 прогонов (df = 49)


def ci95(values):
    mean = statistics.fmean(values)
    half = T_95 * statistics.stdev(values) / len(values) ** 0.5
    return mean, half


def part_a(hours=2000, warmup_hours=100, runs=RUNS):
    print("A. Установившийся режим (3 окна, обслуживание 4 мин)")
    print(f"{'lam/мин':>8} {'rho':>5} | {'Wq Эрланг':>9} "
          f"{'Wq сим. ±95%':>17} | {'P(w>0) Эр.':>10} {'P(w>0) сим.':>12}")
    for lam in (0.5, 0.6, 0.675):
        p_theory, wq_theory = erlang_c(lam, MEAN_SERVICE, WINDOWS)
        waits, probs = [], []
        for seed in range(runs):
            res = simulate([lam] * hours, [WINDOWS] * hours, MEAN_SERVICE,
                           Random(seed))
            stats = summarize(res, warmup=warmup_hours * 60.0)
            waits.append(stats["mean_wait"])
            probs.append(stats["p_wait"])
        mean, half = ci95(waits)
        rho = lam * MEAN_SERVICE / WINDOWS
        print(f"{lam:8.3f} {rho:5.2f} | {wq_theory:9.2f} "
              f"{mean:9.2f} ±{half:5.2f}   | {p_theory:10.3f} "
              f"{statistics.fmean(probs):12.3f}")


def part_b():
    print("\nB. Закон Литтла: интеграл очереди = сумма ожиданий")
    res = simulate([0.6] * 500, [WINDOWS] * 500, MEAN_SERVICE, Random(1))
    total_wait = sum(w for _, w, _ in res.customers)
    print(f"   интеграл очереди = {res.area_queue:.6f}, "
          f"сумма ожиданий = {total_wait:.6f}, "
          f"расхождение = {abs(res.area_queue - total_wait):.2e}")


def part_c(days=3000):
    print("\nC. Суточный профиль: Эрланг по часам против симуляции "
          "(3 окна весь день)")
    profile = [20, 30, 40, 40, 25, 25, 30, 30]  # клиентов в ЧАС, 9:00-17:00
    rates = [x / 60.0 for x in profile]
    by_hour = defaultdict(list)
    for seed in range(days):
        res = simulate(rates, [WINDOWS] * len(rates), MEAN_SERVICE,
                       Random(seed))
        for arrived, wait, _ in res.customers:
            by_hour[int(arrived // 60)].append(wait)
    print(f"{'час':>7} {'чел/ч':>6} {'rho':>5} | {'Wq Эрланг':>9} "
          f"{'Wq сим.':>8}")
    for hour, per_hour in enumerate(profile):
        lam = per_hour / 60.0
        rho = lam * MEAN_SERVICE / WINDOWS
        wq_theory = erlang_c(lam, MEAN_SERVICE, WINDOWS)[1]
        sim_wq = statistics.fmean(by_hour[hour])
        print(f"{9 + hour:>3}-{10 + hour:<3} {per_hour:6d} {rho:5.2f} | "
              f"{wq_theory:9.2f} {sim_wq:8.2f}")


def part_d(experiments=100, days=200, reference_days=5000):
    print("\nD. Погрешность на сайте: доля опытов, где 95 % интервал "
          "накрывает эталон")
    # Демо-сценарий сайта: пики утром и вечером, 3 окна весь день.
    profile = [20, 35, 45, 30, 15, 40, 45, 25]
    windows = [WINDOWS] * len(profile)
    reference = run_days(profile, windows, MEAN_SERVICE, reference_days,
                         sample=10_000)
    ref_mean = reference.waits["wait"].mean()
    ref_hourly = hourly_stats(reference)["p95_wait"].tolist()
    mean_hits, hourly_hits = 0, [0] * len(profile)
    for sample in range(100, 100 + experiments):
        exp = run_days(profile, windows, MEAN_SERVICE, days, sample=sample)
        ci = confidence(exp)
        mean_error = abs(exp.waits["wait"].mean() - ref_mean)
        mean_hits += mean_error <= ci["mean_wait"]
        for hour, value in enumerate(hourly_stats(exp)["p95_wait"]):
            error = ci["hourly_p95"][hour] or 0.0
            hourly_hits[hour] += abs(value - ref_hourly[hour]) <= error
    # При 100 опытах доля сама случайна: около 95 % +- 4 %.
    print(f"   среднее ожидание: {mean_hits / experiments:.0%}")
    print("   95-й процентиль по часам: "
          + ", ".join(f"{hits / experiments:.0%}" for hits in hourly_hits))


if __name__ == "__main__":
    part_a()
    part_b()
    part_c()
    part_d()
