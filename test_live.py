"""Тесты данных для «живого дня» (services.day_trace, assign_windows)."""
import unittest

from services import assign_windows, day_trace, open_windows, run_days

ARRIVALS = [20, 35, 45, 30, 15, 40, 45, 25]
BEFORE = [3] * 8
AFTER = [3, 4, 4, 4, 5, 4, 4, 4]


class DayTraceTest(unittest.TestCase):
    def test_same_day_as_in_calculation(self):
        # День d анимации -- ровно день d расчёта показателей
        exp = run_days(ARRIVALS, AFTER, 4.0, 5)
        for day in (0, 3, 4):
            trace = day_trace(ARRIVALS, AFTER, 4.0, day)
            frame = exp.waits[exp.waits["day"] == day]
            self.assertEqual(
                [round(start - arrived, 9) for arrived, start, _, _ in trace],
                [round(w, 9) for w in frame["wait"]])

    def test_same_customers_under_both_schedules(self):
        # Общие случайные числа: те же приходы и те же длительности
        before = day_trace(ARRIVALS, BEFORE, 4.0, 2)
        after = day_trace(ARRIVALS, AFTER, 4.0, 2)
        self.assertEqual(sorted(c[0] for c in before),
                         sorted(c[0] for c in after))
        self.assertEqual(
            sorted((a, round(e - s, 9)) for a, s, e, _ in before),
            sorted((a, round(e - s, 9)) for a, s, e, _ in after))
        # А ждут по-разному: в этот день исходному расписанию тяжело
        self.assertGreater(max(s - a for a, s, _, _ in before),
                           max(s - a for a, s, _, _ in after))

    def test_windows_are_open_and_never_double_booked(self):
        for cv in (1.0, 0.5, 0.0):
            for windows in (BEFORE, AFTER, [1, 5, 2, 0, 4, 1, 3, 1]):
                trace = day_trace(ARRIVALS, windows, 4.0, 1, service_cv=cv)
                busy_until = {}
                for arrived, start, end, window in trace:
                    self.assertLess(window, open_windows(windows, 60, start))
                    self.assertLessEqual(arrived, start)
                    self.assertGreaterEqual(start,
                                            busy_until.get(window, 0) - 1e-9)
                    busy_until[window] = end

    def test_boundary_tie_uses_previous_schedule(self):
        # Постоянное обслуживание 4 мин: окна открылись на границе часа,
        # и уходы попадают ровно на следующую границу -- там модель
        # ещё успевает начать обслуживание при прежнем числе окон
        self.assertEqual(open_windows([4, 1], 60, 60.0), 4)
        self.assertEqual(open_windows([4, 1], 60, 60.5), 1)
        self.assertEqual(open_windows([4, 1], 60, 59.5), 4)
        self.assertEqual(open_windows([4, 1], 60, 130.0), 1)  # после закрытия
        trace = day_trace(ARRIVALS, [1, 5, 2, 0, 4, 1, 3, 1], 4.0, 1,
                          service_cv=0.0)
        self.assertTrue(trace)

    def test_closing_window_finishes_its_customer(self):
        # Два окна, потом одно: клиент второго окна дослуживается
        # после границы, новые клиенты идут только в первое окно
        customers = [(0.0, 0.0, 70.0), (1.0, 0.0, 10.0), (65.0, 5.0, 1.0)]
        rows = assign_windows(customers, [2, 1], 60)
        self.assertEqual([r[3] for r in rows], [0, 1, 0])
        self.assertEqual(rows[2][1], 70.0)


if __name__ == "__main__":
    unittest.main()
