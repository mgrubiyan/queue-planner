"""Тесты подбора расписания. Запуск: python -m unittest -v"""
import unittest

from planner import MAX_WINDOWS, initial_schedule, plan_schedule
from services import hourly_stats, run_days
from staffing import on_shift

PROFILE = [20, 35, 45, 30, 15, 40, 45, 25]
LIMIT = 10.0
DAYS = 100


def worst_p95(windows):
    exp = run_days(PROFILE, windows, 4.0, DAYS)
    return max(hourly_stats(exp)["p95_wait"])


class PlannerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = plan_schedule(PROFILE, 4.0, LIMIT, DAYS, check=False)

    def test_initial_schedule_is_stable(self):
        # Загрузка каждого окна по Эрлангу должна быть меньше 1.
        for per_hour, windows in zip(PROFILE,
                                     initial_schedule(PROFILE, 4.0, LIMIT)):
            self.assertLess(per_hour / 60 * 4.0, windows)

    def test_plan_meets_limit_in_every_hour(self):
        self.assertTrue(self.plan.feasible)
        self.assertTrue(all(v <= LIMIT for v in self.plan.hourly_p95))
        self.assertLessEqual(worst_p95(self.plan.windows), LIMIT)

    def test_plan_is_locally_minimal(self):
        # Убрать любое окно нельзя: норматив будет нарушен.
        for hour, count in enumerate(self.plan.windows):
            if count <= 1:
                continue
            trial = self.plan.windows.copy()
            trial[hour] -= 1
            self.assertGreater(worst_p95(trial), LIMIT, f"час {hour}")

    def test_plan_checked_on_independent_sample(self):
        # Расписание должно выполнять норматив и на других клиентах.
        plan = plan_schedule(PROFILE, 4.0, LIMIT, DAYS)
        self.assertTrue(plan.feasible)
        self.assertTrue(all(v <= LIMIT for v in plan.hourly_p95))
        self.assertTrue(all(v <= LIMIT for v in plan.check_p95))
        # Проверка может только добавить окна к обычному подбору.
        self.assertTrue(all(a >= b for a, b in
                            zip(plan.windows, self.plan.windows)))

    def test_shifts_cover_windows(self):
        # При сменах по 4 ч окна открыты сотрудниками смен, а снять
        # любую смену нельзя без нарушения норматива.
        plan = plan_schedule(PROFILE, 4.0, LIMIT, DAYS, max_windows=6,
                             shift_hours=4, check=False)
        self.assertTrue(plan.feasible)
        self.assertEqual(plan.windows,
                         [min(n, 6) for n in on_shift(plan.starts, 4)])
        for start, count in enumerate(plan.starts):
            if count:
                trial = plan.starts.copy()
                trial[start] -= 1
                windows = [min(n, 6) for n in on_shift(trial, 4)]
                self.assertGreater(worst_p95(windows), LIMIT, f"смена {start}")
        # Отмеченные «лишними» окна действительно не нужны для норматива.
        for hour, spare in enumerate(plan.spare):
            if spare:
                trial = plan.windows.copy()
                trial[hour] -= 1
                self.assertLessEqual(worst_p95(trial), LIMIT, f"час {hour}")

    def test_room_limits_windows(self):
        plan = plan_schedule(PROFILE, 4.0, LIMIT, DAYS, max_windows=3,
                             check=False)
        self.assertFalse(plan.feasible)
        self.assertLessEqual(max(plan.windows), 3)

    def test_progress_does_not_change_plan(self):
        # Окно прогресса только наблюдает: результат тот же, шаги идут
        # по порядку, а расписание в отчётах ограничено помещением.
        states = []
        plan = plan_schedule(PROFILE, 4.0, LIMIT, DAYS, max_windows=6,
                             shift_hours=4, on_progress=states.append)
        same = plan_schedule(PROFILE, 4.0, LIMIT, DAYS, max_windows=6,
                             shift_hours=4)
        self.assertEqual((plan.windows, plan.starts, plan.evaluations),
                         (same.windows, same.starts, same.evaluations))
        steps = [s["step"] for s in states]
        self.assertEqual(steps, sorted(steps))
        self.assertEqual((steps[0], steps[-1]), (1, 4))
        self.assertEqual(states[-1]["windows"], plan.windows)
        self.assertEqual(states[-1]["evaluations"], plan.evaluations)
        self.assertTrue(all(max(s["windows"]) <= 6 for s in states))

    def test_progress_can_cancel(self):
        class Stop(Exception):
            pass

        calls = []

        def cancel_after_three(state):
            calls.append(state)
            if len(calls) == 3:
                raise Stop

        with self.assertRaises(Stop):
            plan_schedule(PROFILE, 4.0, LIMIT, DAYS,
                          on_progress=cancel_after_three)
        self.assertEqual(len(calls), 3)

    def test_infeasible_limit_reported(self):
        # 200 чел/ч по 60 мин требуют 200 окон, а максимум -- 30.
        plan = plan_schedule([200], 60.0, 5.0, days=10)
        self.assertFalse(plan.feasible)
        self.assertEqual(plan.windows, [MAX_WINDOWS])


if __name__ == "__main__":
    unittest.main()
