"""Шаг таблицы 30 и 15 мин и открытие не в начале часа (8:30)."""
import re
import unittest
from random import Random

from models import Scenario, db
from services import run_scenario
from sim import simulate
from staffing import clock, describe, paid_hours, shift_slots
from test_app import VALID, create_app

HALF = {**VALID, "open_hour": "8", "open_minute": "30", "slot_minutes": "30",
        "arrivals": "10, 20, 20, 20, 10, 10",
        "windows": "2, 3, 3, 3, 2, 2"}


class SlotCoreTest(unittest.TestCase):
    def test_windows_change_at_slot_boundary(self):
        # Окна открываются только со второго получасового интервала:
        # раньше 30-й минуты никого не обслуживают
        res = simulate([0.5, 0.5], [0, 2], 4.0, Random(1), slot=30)
        self.assertTrue(res.customers)
        self.assertTrue(all(a + w >= 30 - 1e-9 for a, w in res.customers))

    def test_day_length_follows_slot(self):
        # 0,5 чел/мин * 4 интервала по 15 мин = 30 клиентов в среднем
        counts = [len(simulate([0.5] * 4, [5] * 4, 4.0, Random(s),
                               slot=15).customers) for s in range(60)]
        self.assertAlmostEqual(sum(counts) / len(counts), 30, delta=3)

    def test_staffing_in_slots(self):
        self.assertEqual(clock(510), "08:30")
        self.assertEqual(shift_slots(4, 30), 8)
        self.assertEqual(shift_slots(4, 15), 16)
        # Окно на 1 интервал по 30 мин -- полчаса оплаты
        self.assertEqual(paid_hours([1], 1, 30), 0.5)
        self.assertEqual(paid_hours([2, 2], 1, 30), 2)
        self.assertEqual(describe([1, 0, 0, 0], 2, 8, slot=30,
                                  open_minute=30),
                         [(1, "08:30–09:30")])

    def test_hours_keep_quarters(self):
        from formatting import format_hours
        self.assertEqual([format_hours(v) for v in (4, 2.5, 2.25, 7.75)],
                         ["4", "2,5", "2,25", "7,75"])

    def test_ticks_when_no_interval_starts_on_the_hour(self):
        # Открытие в 8:15, шаг 30 мин: ни один интервал не начинается
        # в начале часа -- подписи идут каждый час от открытия
        from charts import tick_labels
        s = Scenario(open_hour=8, open_minute=15, slot_minutes=30,
                     arrivals=[1] * 20, windows=[1] * 20)
        self.assertEqual(s.ticks[:4], ["8:15", "", "9:15", ""])
        self.assertEqual(tick_labels(s.slot_starts)[:3], ["8:15", "", "9:15"])

    def test_same_day_in_half_hours(self):
        # Тот же поток, записанный по получасам: столько же клиентов
        # и оплаченных часов
        hourly, _ = run_scenario([20, 40, 20], [2, 3, 2], 4.0, 40, 500)
        half, details = run_scenario([10, 10, 20, 20, 10, 10],
                                     [2, 2, 3, 3, 2, 2], 4.0, 40, 500,
                                     slot=30)
        # Затраты -- те же 7 оплаченных часов плюс случайная сверхурочная
        # работа после закрытия
        self.assertAlmostEqual(half["cost_per_day"], hourly["cost_per_day"],
                               delta=0.05 * hourly["cost_per_day"])
        self.assertAlmostEqual(half["customers_per_day"],
                               hourly["customers_per_day"], delta=6)
        self.assertEqual(len(details["hourly"]), 6)


class SlotAppTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
        })
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()

    def post(self, **overrides):
        return self.client.post("/scenarios/new", data={**HALF, **overrides})

    def create(self, **overrides) -> int:
        response = self.post(**overrides)
        self.assertEqual(response.status_code, 302)
        return int(response.headers["Location"].rsplit("/", 1)[-1])

    def errors(self, **overrides) -> str:
        response = self.post(**overrides)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_half_hour_scenario_page(self):
        scenario_id = self.create()
        with self.app.app_context():
            scenario = db.session.get(Scenario, scenario_id)
            self.assertEqual((scenario.slot, scenario.start_minute),
                             (30, 510))
            self.assertEqual(scenario.window_hours, 7.5)
        text = self.client.get(f"/scenarios/{scenario_id}").get_data(
            as_text=True)
        self.assertIn("08:30–11:30", text)        # часы работы
        self.assertIn('<th scope="col">08:30</th>', text)
        self.assertIn("По интервалам", text)
        self.assertIn("Шаг таблицы", text)
        self.assertIn("всего 7,5 окно-часов", text)
        self.assertIn('data-slot="30"', text)

    def test_edit_form_keeps_slot_and_minutes(self):
        scenario_id = self.create()
        text = self.client.get(f"/scenarios/{scenario_id}/edit").get_data(
            as_text=True)
        for name in ("slot_minutes", "open_minute"):
            select = re.search(rf'<select[^>]*name="{name}".*?</select>',
                               text, re.S).group(0)
            self.assertIn('selected value="30"', select, name)
        self.assertIn("Клиентов за&nbsp;30&nbsp;мин", text)

    def test_export_has_intervals(self):
        scenario_id = self.create()
        text = self.client.get(
            f"/scenarios/{scenario_id}/export.csv").get_data(as_text=True)
        lines = text.lstrip("﻿").splitlines()
        self.assertEqual(len(lines), 7)
        self.assertTrue(lines[0].startswith("Интервал;Клиентов за 30 мин;"))
        self.assertTrue(lines[1].startswith("08:30–09:00;10;2;"))

    def test_limits_scale_with_slot(self):
        # 14 ч по 15 мин -- 56 интервалов; поток -- 200 в час, т. е. 50
        text = self.errors(slot_minutes="15", open_hour="7", open_minute="0",
                           arrivals=", ".join(["5"] * 57),
                           windows=", ".join(["1"] * 57))
        self.assertIn("Нужно от 1 до 56 чисел, по одному на интервал", text)
        text = self.errors(slot_minutes="15", arrivals="51, 10",
                           windows="2, 2")
        self.assertIn("Поток за 15 мин должен быть от 0 до 50", text)

    def test_midnight_counts_minutes(self):
        text = self.errors(open_hour="23", open_minute="30",
                           arrivals="10, 10", windows="2, 2")
        self.assertIn("за полночь", text)
        self.create(open_hour="23", open_minute="30", arrivals="10",
                    windows="2")

    def test_unknown_slot_rejected(self):
        self.errors(slot_minutes="45")
        self.errors(open_minute="20")

    def test_plan_with_half_hour_shifts(self):
        # Смена 2 ч = 4 интервала по 30 мин; смены начинаются в :30
        source_id = self.create(windows="1, 1, 1, 1, 1, 1", shift_hours="2")
        page = self.client.post(f"/scenarios/{source_id}/optimize",
                                follow_redirects=True)
        text = page.get_data(as_text=True)
        self.assertIn("Что изменил подбор", text)
        gantt = re.search(r'<div class="gantt".*?</div>\s*</div>', text,
                          re.S).group(0)
        # Шкала подписана только целыми часами
        self.assertIn('gantt__tick">9<', gantt)
        self.assertNotIn('gantt__tick">8:30<', gantt)
        bars = re.findall(r"(\d\d):(\d\d)–(\d\d):(\d\d)</span>", gantt)
        self.assertTrue(bars)
        for h1, m1, h2, m2 in bars:
            start, end = int(h1) * 60 + int(m1), int(h2) * 60 + int(m2)
            self.assertEqual(end - start, 120)
            self.assertTrue(510 <= start and end <= 690)

    def test_planning_budget_scales_with_slots(self):
        # Подбор проверяет расписание примерно столько раз, сколько
        # интервалов: при 56 интервалах дней меньше, по часам -- как было
        from scenarios import planning_days
        self.app.config["SIM_DAYS"] = 200
        with self.app.app_context():
            hourly = Scenario(open_hour=7, arrivals=[200] * 14,
                              windows=[1] * 14)
            quarter = Scenario(open_hour=7, slot_minutes=15,
                               arrivals=[50] * 56, windows=[1] * 56)
            half = Scenario(open_hour=9, slot_minutes=30,
                            arrivals=[10] * 16, windows=[1] * 16)
            self.assertEqual(planning_days(hourly), 21)    # 60 000 // 2800
            self.assertEqual(planning_days(quarter), 10)   # не меньше 10
            self.assertEqual(planning_days(half), 200)

    def test_hourly_scenario_texts_unchanged(self):
        scenario_id = self.create(**{k: VALID[k] for k in
                                     ("open_hour", "arrivals", "windows")},
                                  open_minute="0", slot_minutes="60")
        text = self.client.get(f"/scenarios/{scenario_id}").get_data(
            as_text=True)
        self.assertIn("09:00–12:00", text)
        self.assertIn("По часам", text)
        # «доверительный интервал» в пояснениях -- не про шаг таблицы
        for word in ("По интервалам", "худший интервал", "Шаг таблицы"):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
