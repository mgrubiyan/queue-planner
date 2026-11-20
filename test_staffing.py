"""Тесты расчёта смен. Запуск: python -m unittest -v"""
import itertools
import unittest

from staffing import cover, describe, on_shift, paid_hours


def brute_force_min_shifts(need, length):
    """Минимум смен полным перебором (для маленьких примеров)."""
    hours = len(need)
    starts_range = range(hours - length + 1)
    for total in range(sum(need) + 1):
        for combo in itertools.combinations_with_replacement(starts_range,
                                                             total):
            starts = [0] * hours
            for s in combo:
                starts[s] += 1
            if all(p >= n for p, n in zip(on_shift(starts, length), need)):
                return total
    return None


class StaffingTest(unittest.TestCase):
    def test_hourly_shifts_equal_windows(self):
        windows = [2, 4, 4, 4, 2, 4, 4, 3]
        self.assertEqual(cover(windows, 1), windows)
        self.assertEqual(paid_hours(windows, 1), sum(windows))

    def test_cover_meets_need(self):
        need = [2, 4, 4, 4, 2, 4, 4, 3]
        starts = cover(need, 4)
        self.assertTrue(all(p >= n for p, n in
                            zip(on_shift(starts, 4), need)))
        self.assertEqual(starts, [2, 2, 0, 0, 4, 0, 0, 0])

    def test_cover_is_minimal(self):
        # Жадный выбор совпадает с полным перебором.
        for need in ([1, 3, 0, 2, 2], [2, 0, 0, 2, 1], [3, 1, 2, 1, 3],
                     [0, 2, 2, 0, 1]):
            for length in (1, 2, 3):
                with self.subTest(need=need, length=length):
                    self.assertEqual(sum(cover(need, length)),
                                     brute_force_min_shifts(need, length))

    def test_shift_longer_than_day(self):
        # Смена 8 ч при 3 часах работы -- это смена на весь день.
        self.assertEqual(cover([1, 3, 2], 8), [3, 0, 0])
        self.assertEqual(paid_hours([1, 3, 2], 8), 9)

    def test_describe(self):
        self.assertEqual(describe([2, 0, 1, 0], 2, 9),
                         [(2, "09:00–11:00"), (1, "11:00–13:00")])


if __name__ == "__main__":
    unittest.main()
