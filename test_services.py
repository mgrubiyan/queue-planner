"""Тесты погрешности оценок (services.confidence)."""
import unittest

from services import confidence, half_width, run_days


class ConfidenceTest(unittest.TestCase):
    def test_busy_hour_has_error_quiet_hour_has_none(self):
        # Первый час: 5 чел/ч на 5 окон -- почти никто не ждёт, процентиль
        # во всех группах нулевой. Второй: 60 чел/ч на 3 окна -- очередь.
        exp = run_days([5, 60], [5, 3], 4.0, 40)
        ci = confidence(exp)
        self.assertEqual(ci["groups"], 10)
        self.assertIsNone(ci["hourly_p95"][0])
        self.assertGreater(ci["hourly_p95"][1], 0)
        self.assertGreater(ci["mean_wait"], 0)

    def test_more_days_narrower_interval(self):
        # Погрешность убывает примерно как 1 / sqrt(числа дней):
        # вчетверо больше дней -- интервал примерно вдвое уже.
        short = confidence(run_days([30, 45], [2, 3], 4.0, 50))
        long = confidence(run_days([30, 45], [2, 3], 4.0, 200))
        self.assertLess(long["mean_wait"] / short["mean_wait"], 0.8)

    def test_days_not_divisible_by_groups(self):
        exp = run_days([30], [2], 4.0, 21)
        ci = confidence(exp)
        self.assertEqual(ci["groups"], 10)
        self.assertEqual(ci["days"], 21)
        self.assertEqual(confidence(run_days([30], [2], 4.0, 1)), {})

    def test_too_few_groups_have_no_interval(self):
        # Ни одного или один клиент на все дни: групп с данными меньше
        # двух, разброс не оценить -- None, а не ошибка
        self.assertIsNone(half_width([]))
        self.assertIsNone(half_width([3.0]))
        ci = confidence(run_days([0, 0], [1, 1], 4.0, 20))
        self.assertIsNone(ci["mean_wait"])


if __name__ == "__main__":
    unittest.main()
