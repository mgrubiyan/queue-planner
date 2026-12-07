"""Тесты ядра симуляции. Запуск: python3 -m unittest -v"""
import statistics
import unittest
from random import Random

from erlang import erlang_c, wait_quantile
from sim import simulate, summarize


class ErlangTest(unittest.TestCase):
    def test_reference_values(self):
        # Эталонные значения: 3 окна, обслуживание 4 мин
        self.assertAlmostEqual(erlang_c(0.5, 4, 3)[1], 1.7778, places=3)
        self.assertAlmostEqual(erlang_c(0.6, 4, 3)[1], 4.3146, places=3)
        self.assertAlmostEqual(erlang_c(0.675, 4, 3)[1], 10.8941, places=3)

    def test_overload_rejected(self):
        with self.assertRaises(ValueError):
            erlang_c(0.75, 4, 3)  # rho = 1


class SimulationTest(unittest.TestCase):
    def test_reproducible_with_same_seed(self):
        a = simulate([0.5] * 4, [2] * 4, 4.0, Random(42))
        b = simulate([0.5] * 4, [2] * 4, 4.0, Random(42))
        self.assertEqual(a.customers, b.customers)

    def test_no_arrivals_when_rate_zero(self):
        res = simulate([0.0] * 3, [1] * 3, 4.0, Random(1))
        self.assertEqual(res.customers, [])

    def test_littles_law_exact(self):
        res = simulate([0.6] * 200, [3] * 200, 4.0, Random(7))
        total_wait = sum(w for _, w, _ in res.customers)
        self.assertAlmostEqual(res.area_queue, total_wait, places=6)

    def test_all_served_when_windows_open(self):
        res = simulate([0.3] * 10, [2] * 10, 4.0, Random(3))
        self.assertEqual(res.unserved, 0)

    def test_nobody_served_without_windows(self):
        res = simulate([0.5] * 3, [0] * 3, 4.0, Random(5))
        self.assertEqual(res.customers, [])
        self.assertGreater(res.unserved, 0)

    def test_arrival_count_matches_rate(self):
        # В среднем 30 чел/ч * 10 ч = 300 клиентов
        counts = [
            len(simulate([0.5] * 10, [5] * 10, 4.0, Random(s)).customers)
            for s in range(40)
        ]
        self.assertAlmostEqual(statistics.fmean(counts), 300, delta=15)

    def test_steady_state_matches_erlang(self):
        # rho = 0.67: быстро выходит в установившийся режим
        waits = []
        for seed in range(8):
            res = simulate([0.5] * 1500, [3] * 1500, 4.0, Random(seed))
            waits.append(summarize(res, warmup=100 * 60.0)["mean_wait"])
        self.assertAlmostEqual(
            statistics.fmean(waits), erlang_c(0.5, 4.0, 3)[1], delta=0.25
        )

    def test_more_windows_means_shorter_wait(self):
        few = simulate([0.6] * 300, [3] * 300, 4.0, Random(1))
        many = simulate([0.6] * 300, [4] * 300, 4.0, Random(1))
        self.assertLess(summarize(many, 6000)["mean_wait"],
                        summarize(few, 6000)["mean_wait"])

    def test_p95_matches_erlang_quantile(self):
        values = []
        for seed in range(8):
            res = simulate([0.5] * 1500, [3] * 1500, 4.0, Random(seed))
            values.append(summarize(res, warmup=100 * 60.0)["p95_wait"])
        self.assertAlmostEqual(statistics.fmean(values),
                               wait_quantile(0.5, 4.0, 3), delta=0.3)

    def test_common_random_numbers(self):
        # При одном seed клиенты одни и те же, меняется только расписание.
        a = simulate([0.5] * 8, [2] * 8, 4.0, Random(9))
        b = simulate([0.5] * 8, [4] * 8, 4.0, Random(9))
        self.assertEqual(sorted(t for t, _, _ in a.customers),
                         sorted(t for t, _, _ in b.customers))


class ServiceSpreadTest(unittest.TestCase):
    """Разброс времени обслуживания (коэффициент вариации cv)."""

    def test_pollaczek_khinchine(self):
        # Одно окно, постоянный поток: формула Поллачека -- Хинчина
        # Wq = rho * s * (1 + cv^2) / (2 * (1 - rho)) точна для любого
        # распределения обслуживания. rho = 0,5: 2,0 / 2,5 / 4,0 мин.
        s, lam = 4.0, 0.125
        rho = lam * s
        for cv in (0.0, 0.5, 1.0):
            exact = rho * s * (1 + cv ** 2) / (2 * (1 - rho))
            rng = Random(7)
            means = [summarize(simulate([lam] * 14, [1] * 14, s, rng, cv),
                               warmup=60)["mean_wait"]
                     for _ in range(150)]
            # Дни независимы: интервал по разбросу между днями
            half = 2.0 * statistics.stdev(means) / len(means) ** 0.5
            self.assertAlmostEqual(statistics.fmean(means), exact,
                                   delta=half, msg=f"cv={cv}")

    def test_exponential_unchanged(self):
        # cv = 1 -- те же случайные числа, что и до появления параметра
        a = simulate([0.5] * 3, [3] * 3, 4.0, Random(11))
        b = simulate([0.5] * 3, [3] * 3, 4.0, Random(11), 1.0)
        self.assertEqual(a.customers, b.customers)


if __name__ == "__main__":
    unittest.main()
