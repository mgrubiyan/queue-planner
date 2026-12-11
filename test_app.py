"""Тесты веб-приложения через тестовый клиент Flask."""
import base64
import os
import re
import sqlite3
import tempfile
import unittest

import app as app_module
import planning
from models import Scenario, db


def create_app(config):
    """Приложение для тестов: 20 дней моделирования вместо 200 -- для
    проверки логики точность не нужна, а тесты идут в разы быстрее."""
    return app_module.create_app({"SIM_DAYS": 20, **config})


# Обычная конфигурация тестов: без CSRF и лимита запросов, БД в памяти.
TEST_CONFIG = {"TESTING": True, "WTF_CSRF_ENABLED": False,
               "RATELIMIT_ENABLED": False,
               "SQLALCHEMY_DATABASE_URI": "sqlite://"}


def close(app):
    """Закрывает соединения с БД, иначе Python предупреждает
    о незакрытых ресурсах."""
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


VALID = {
    "name": "Тестовый пункт",
    "description": "",
    "open_hour": "9",
    "arrivals": "20, 40, 20",
    "windows": "2, 3, 2",
    "max_windows": "6",
    "shift_hours": "1",
    "mean_service": "4",
    "wait_limit": "10",
    "window_cost": "500",
}


class AppTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TEST_CONFIG)
        self.client = self.app.test_client()

    def tearDown(self):
        close(self.app)

    def create(self, **overrides) -> int:
        response = self.client.post("/scenarios/new",
                                    data={**VALID, **overrides})
        self.assertEqual(response.status_code, 302)
        return int(response.headers["Location"].rsplit("/", 1)[-1])

    def get_scenario(self, scenario_id):
        with self.app.app_context():
            scenario = db.session.get(Scenario, scenario_id)
            return scenario.windows, len(scenario.results)

    def test_pages_open(self):
        for url in ("/", "/scenarios", "/scenarios/new", "/compare"):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_create_and_view(self):
        scenario_id = self.create()
        page = self.client.get(f"/scenarios/{scenario_id}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"data:image/svg+xml;base64,", page.data)
        self.assertIn("Норматив", page.get_data(as_text=True))

    def test_error_margins_shown(self):
        scenario_id = self.create()
        text = self.client.get(f"/scenarios/{scenario_id}").get_data(
            as_text=True)
        self.assertIn('class="ci"', text)
        self.assertIn("Как получены эти цифры", text)
        self.assertIn("методом независимых повторений", text)

    def test_old_result_without_errors_still_renders(self):
        # Результаты, посчитанные до появления погрешностей, хранятся
        # без ключа ci: страница открывается, «±» просто не показывается.
        import json
        scenario_id = self.create()
        with self.app.app_context():
            run = db.session.get(Scenario, scenario_id).latest
            details = json.loads(run.details_json)
            del details["ci"]
            run.details_json = json.dumps(details)
            db.session.commit()
        page = self.client.get(f"/scenarios/{scenario_id}")
        self.assertEqual(page.status_code, 200)
        text = page.get_data(as_text=True)
        self.assertNotIn('class="ci"', text)
        self.assertNotIn("методом независимых повторений", text)

    def test_error_margin_hidden_when_rounds_to_zero(self):
        with self.app.test_request_context():
            macros = self.app.jinja_env.get_template(
                "_macros.html").module
            self.assertIn("0,4", str(macros.error_margin(0.4)))
            self.assertEqual(str(macros.error_margin(0.03)), "")
            self.assertEqual(str(macros.error_margin(0.004, 100, 0)), "")
            self.assertEqual(str(macros.error_margin(None)), "")

    def test_near_limit(self):
        # Худший час 10,4 мин при нормативе 10 и погрешности ±0,6 --
        # «на границе»; при погрешности ±0,3 -- уже нет.
        import json

        from models import Run
        hourly = [{"p95_wait": 3.0}, {"p95_wait": 10.4}]
        scenario = Scenario(wait_limit=10.0)
        for error, near in ((0.6, True), (0.3, False), (None, False)):
            details = {"hourly": hourly,
                       "ci": {"hourly_p95": [0.2, error]}}
            run = Run(details_json=json.dumps(details), scenario=scenario)
            self.assertEqual(run.near_limit(), near, error)

    def test_days_not_asked_and_fixed(self):
        # Число дней моделирования одно для всех сценариев: в форме его нет,
        # а лишнее поле в запросе ничего не меняет.
        form = self.client.get("/scenarios/new").get_data(as_text=True)
        self.assertNotIn('name="days"', form)
        scenario_id = self.create(days="500")
        page = self.client.get(f"/scenarios/{scenario_id}")
        self.assertNotIn("Прогонов", page.get_data(as_text=True))
        with self.app.app_context():
            scenario = db.session.get(Scenario, scenario_id)
            self.assertEqual(scenario.days, 20)  # SIM_DAYS этих тестов
        self.client.post("/demo")
        with self.app.app_context():
            demo = db.session.execute(
                db.select(Scenario).order_by(Scenario.id.desc())).scalar()
            self.assertEqual(demo.days, 20)

    def test_same_input_gives_same_result(self):
        # Выборка клиентов фиксирована: расчёт воспроизводим.
        first, second = self.create(), self.create()
        with self.app.app_context():
            a = db.session.get(Scenario, first)
            b = db.session.get(Scenario, second)
            self.assertEqual(a.latest.mean_wait, b.latest.mean_wait)
            self.assertEqual(a.latest.details_json, b.latest.details_json)
        form = self.client.get("/scenarios/new").get_data(as_text=True)
        self.assertNotIn("seed", form.lower())

    def test_windows_above_room_rejected(self):
        page = self.client.post("/scenarios/new",
                                data={**VALID, "max_windows": "2"})
        self.assertEqual(page.status_code, 200)
        self.assertIn("В помещении 2 окна", page.get_data(as_text=True))

    def test_shifts_shown_and_paid(self):
        # Окна 2, 3, 2 при сменах по 3 ч: нужно 3 сотрудника на весь день,
        # оплачивается 9 ч, хотя окна открыты 7 ч.
        scenario_id = self.create(shift_hours="3")
        page = self.client.get(f"/scenarios/{scenario_id}")
        text = page.get_data(as_text=True)
        self.assertIn("3&nbsp;чел. 09:00–12:00", text)
        self.assertIn("ещё 2&nbsp;ч", text)
        with self.app.app_context():
            scenario = db.session.get(Scenario, scenario_id)
            self.assertEqual(scenario.paid_hours, 9)
            run = scenario.latest
            self.assertAlmostEqual(run.cost_per_day,
                                   run.paid_hours * 500, places=6)

    def test_windows_count_must_match_hours(self):
        page = self.client.post("/scenarios/new",
                                data={**VALID, "windows": "2, 3"})
        self.assertEqual(page.status_code, 200)
        self.assertIn("Нужно 3 числа", page.get_data(as_text=True))

    def test_count_word_agrees_with_number(self):
        for arrivals, expected in (("20", "Нужно 1 число"),
                                   ("20, 30", "Нужно 2 числа"),
                                   ("1, 2, 3, 4, 5", "Нужно 5 чисел")):
            page = self.client.post("/scenarios/new", data={
                **VALID, "arrivals": arrivals, "windows": "1, 1, 1, 1, 1, 1"})
            self.assertIn(expected, page.get_data(as_text=True))

    def test_zero_flow_rejected_not_500(self):
        # Раньше поток из одних нулей ронял расчёт погрешности (500)
        page = self.client.post("/scenarios/new",
                                data={**VALID, "arrivals": "0, 0, 0"})
        self.assertEqual(page.status_code, 200)
        self.assertIn("моделировать нечего", page.get_data(as_text=True))

    def test_lists_pasted_from_spreadsheet(self):
        # Строка из Excel приходит через табуляцию, из заметок -- через
        # пробел; запятая и точка с запятой работают как раньше
        page = self.client.post("/scenarios/new", data={
            **VALID, "arrivals": "20\t40\t20", "windows": "2 3;2"},
            follow_redirects=True)
        self.assertEqual(page.status_code, 200)
        with self.app.app_context():
            scenario = db.session.scalars(db.select(Scenario)).one()
            self.assertEqual(scenario.arrivals, [20, 40, 20])
            self.assertEqual(scenario.windows, [2, 3, 2])

    def test_form_has_hour_editor_and_plain_fields(self):
        # Редактор по часам строится скриптом поверх обычных полей: без
        # JavaScript форма работает с текстовыми списками
        html = self.client.get("/scenarios/new").get_data(as_text=True)
        self.assertIn('data-max-hours="14"', html)
        self.assertIn('data-max-arrivals="200"', html)
        self.assertIn('name="arrivals"', html)
        self.assertIn('name="windows"', html)
        self.assertIn("hours.js", html)
        # Час закрытия -- только для редактора, серверу не отправляется
        self.assertNotIn('name="close_hour"', html)
        # Загрузка CSV читается в браузере: поле файла без name (форма не
        # multipart, иначе на сервер ушло бы имя файла вместо данных)
        file_input = re.search(r"<input[^>]*type=\"file\"[^>]*>", html)
        self.assertIsNotNone(file_input)
        self.assertNotIn("name=", file_input.group(0))
        self.assertIn('data-role="preset"', html)

    def test_tiny_flow_has_no_nan(self):
        scenario_id = self.create(arrivals="0, 0, 1", windows="1, 1, 1")
        page = self.client.get(f"/scenarios/{scenario_id}")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("nan", page.get_data(as_text=True).lower())

    def test_bad_open_hour_gives_one_error(self):
        page = self.client.post("/scenarios/new",
                                data={**VALID, "open_hour": "25"})
        text = page.get_data(as_text=True)
        self.assertIn("между 0 и 23", text)
        self.assertNotIn("за полночь", text)

    def test_shift_longer_than_day_explained(self):
        # Смена 4 ч при дне 3 ч считается сменой на весь день -- так и
        # должно быть написано, а не «4 ч»
        scenario_id = self.create(shift_hours="4")
        text = self.client.get(f"/scenarios/{scenario_id}").get_data(
            as_text=True)
        self.assertIn("задано 4&nbsp;ч, но рабочий день", text)
        self.assertIn("смена длится весь день, 3&nbsp;ч", text)
        # Смена короче дня -- просто длина
        scenario_id = self.create(shift_hours="2")
        text = self.client.get(f"/scenarios/{scenario_id}").get_data(
            as_text=True)
        self.assertNotIn("но рабочий день", text)
        self.assertIn("<dd>2&nbsp;ч</dd>", text)

    def test_copy_opens_prefilled_form(self):
        source_id = self.create(name="Утро", arrivals="20, 40, 20",
                                windows="2, 3, 2", shift_hours="2")
        page = self.client.get(f"/scenarios/new?copy={source_id}")
        text = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Копия: Утро", text)
        self.assertIn('value="Утро (копия)"', text)
        self.assertIn('value="20, 40, 20"', text)
        self.assertIn('value="2, 3, 2"', text)
        # «Отмена» возвращает к исходному сценарию
        self.assertIn(f'href="/scenarios/{source_id}"', text)
        # Открытие формы ничего не создаёт
        with self.app.app_context():
            self.assertEqual(db.session.scalar(
                db.select(db.func.count(Scenario.id))), 1)

    def test_copy_is_independent_scenario(self):
        source_id = self.create()
        with self.app.app_context():
            source = db.session.get(Scenario, source_id)
            source.plan_source = {"name": "исходный"}
            db.session.commit()
        copy_id = self.create(name="Копия")
        self.assertNotEqual(copy_id, source_id)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Scenario, copy_id).plan_source)
            self.assertIsNotNone(
                db.session.get(Scenario, source_id).plan_source)

    def test_copy_name_fits_limit(self):
        source_id = self.create(name="Я" * 100)
        text = self.client.get(f"/scenarios/new?copy={source_id}").get_data(
            as_text=True)
        name = re.search(r'id="name"[^>]*value="([^"]*)"', text) or \
            re.search(r'value="([^"]*)"[^>]*id="name"', text)
        self.assertEqual(len(name.group(1)), 100)
        self.assertTrue(name.group(1).endswith(" (копия)"))

    def test_copy_form_error_stays_a_copy(self):
        source_id = self.create(name="Исходный")
        page = self.client.post(f"/scenarios/new?copy={source_id}",
                                data={**VALID, "wait_limit": ""})
        text = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Копия: Исходный", text)
        self.assertIn(f'href="/scenarios/{source_id}"', text)

    def test_copy_of_planned_drops_auto_description(self):
        source_id = self.create(windows="1, 1, 1")
        plan = self.client.post(f"/scenarios/{source_id}/optimize")
        plan_id = int(plan.headers["Location"].rsplit("/", 1)[-1])
        page = self.client.get(f"/scenarios/new?copy={plan_id}")
        self.assertNotIn("Подобрано автоматически",
                         page.get_data(as_text=True))

    def test_copy_of_missing_scenario_is_404(self):
        self.assertEqual(
            self.client.get("/scenarios/new?copy=999").status_code, 404)

    def test_service_spread_saved_and_used(self):
        exp_id = self.create(arrivals="40, 40, 40", windows="3, 3, 3")
        const_id = self.create(arrivals="40, 40, 40", windows="3, 3, 3",
                               service_cv="0")
        with self.app.app_context():
            exp = db.session.get(Scenario, exp_id)
            const = db.session.get(Scenario, const_id)
            self.assertEqual(exp.service_cv, 1.0)  # по умолчанию
            self.assertEqual(const.service_cv, 0.0)
            # Те же окна, постоянное обслуживание -- очередь короче
            self.assertLess(const.latest.mean_wait, exp.latest.mean_wait)
        text = self.client.get(f"/scenarios/{const_id}").get_data(
            as_text=True)
        self.assertIn("ровно 4,0 мин", text)
        self.assertIn("Поллачека", text)
        self.assertNotIn("экспоненциальное распределение, в среднем", text)
        # Копия переносит разброс
        form = self.client.get(f"/scenarios/new?copy={const_id}").get_data(
            as_text=True)
        self.assertRegex(form, r'<option selected value="0.0">|'
                               r'<option value="0.0" selected>')

    def test_bad_service_spread_rejected(self):
        page = self.client.post("/scenarios/new",
                                data={**VALID, "service_cv": "0.3"})
        self.assertEqual(page.status_code, 200)
        self.assertIn("field--error", page.get_data(as_text=True))

    def test_overload_explained(self):
        # 60 чел/ч по 4 мин на 2 окна: окна принимают 30 чел/ч -- очередь
        # растёт, и страница должна сказать почему
        scenario_id = self.create(arrivals="60, 60, 10",
                                  windows="2, 2, 2")
        text = self.client.get(f"/scenarios/{scenario_id}").get_data(
            as_text=True)
        self.assertIn("Окна не справляются с потоком: 09:00–11:00", text)
        self.assertIn("в 09:00–10:00 приходит в среднем 60 чел/ч, а 2 окна "
                      "(по 4,0 мин на клиента) успевают обслужить только "
                      "около 30 чел/ч", text)
        calm = self.create()
        text = self.client.get(f"/scenarios/{calm}").get_data(as_text=True)
        self.assertNotIn("не справляются", text)
        self.assertNotIn("на пределе", text)
        # Загрузка ровно 100 % (30 чел/ч по 4 мин на 2 окна) -- «на
        # пределе», а не «не справляются»
        edge = self.create(arrivals="30, 20, 20", windows="2, 2, 2")
        text = self.client.get(f"/scenarios/{edge}").get_data(as_text=True)
        self.assertIn("Окна работают на пределе: 09:00–10:00", text)
        self.assertIn("приходит в среднем 30 чел/ч, и 2 окна (по 4,0 мин "
                      "на клиента) обслуживают как раз 30 чел/ч", text)
        self.assertNotIn("хватает примерно", text)
        # Одно окно: «успевает», а не «успевают»
        one = self.create(arrivals="15, 5, 5", windows="1, 1, 1")
        text = self.client.get(f"/scenarios/{one}").get_data(as_text=True)
        self.assertIn("1 окно (по 4,0 мин на клиента) обслуживает как раз "
                      "15 чел/ч", text)

    def test_hour_ranges_merge_neighbours(self):
        from explain import hour_ranges
        scenario_id = self.create(arrivals="1, 1, 1, 1, 1",
                                  windows="1, 1, 1, 1, 1")
        with self.app.app_context():
            scenario = db.session.get(Scenario, scenario_id)
            text = hour_ranges(scenario, [0, 1, 3])
        self.assertEqual(text, "09:00–11:00, 12:00–13:00")

    def test_no_histogram_when_nobody_waits(self):
        import charts
        self.assertIsNone(charts.histogram_chart(
            {"edges": [0.0, 0.1], "shares": [0.0]}, 0.0))

    def test_stored_queue_is_cropped(self):
        # Перегрузка: очередь расходится много часов, а хранится только
        # QUEUE_TAIL мин после закрытия и одна минута -- признак обрезки
        import charts
        from services import QUEUE_TAIL
        scenario_id = self.create(arrivals="60, 60, 60", windows="1, 1, 1")
        with self.app.app_context():
            run = db.session.get(Scenario, scenario_id).latest
            queue = run.details["queue"]
            self.assertGreater(run.overtime, QUEUE_TAIL)
        self.assertEqual(len(queue), 3 * 60 + QUEUE_TAIL + 2)
        self.assertTrue(charts.crop_tail(queue, 3)[1])
        # Обрезанный профиль -- точное начало полного
        from unittest import mock

        import services
        exp = services.run_days([60, 60, 60], [1, 1, 1], 4.0, 20)
        cropped = services.queue_profile(exp)
        with mock.patch("services.QUEUE_TAIL", 10**6):
            full = services.queue_profile(exp)
        self.assertGreater(len(full), len(cropped))
        self.assertEqual(cropped.tolist(), full[:len(cropped)].tolist())

    def test_queue_tail_cropped(self):
        # Перегрузка: очередь дослуживается 100 ч. График показывает
        # 2 ч после закрытия, а длительность хвоста -- подписью
        import charts
        queue, cut = charts.crop_tail([1.0] * (3 * 60 + 6000), 3)
        self.assertTrue(cut)
        self.assertEqual(len(queue), 3 * 60 + 120 + 1)
        queue, cut = charts.crop_tail([1.0] * (3 * 60 + 30), 3)
        self.assertFalse(cut)
        self.assertEqual(len(queue), 3 * 60 + 30)
        # С обрезкой и подписью график строится
        self.assertTrue(charts.queue_chart([1.0] * (3 * 60 + 6000), 9, 3,
                                           overtime=6000.0))
        self.assertEqual(charts.duration(6000.0), "100,0 ч")
        self.assertEqual(charts.duration(45.2), "45 мин")

    def test_export_csv_for_excel(self):
        scenario_id = self.create(name="=HYPERLINK(\"x\")",
                                  arrivals="20, 40, 20", windows="2, 3, 2")
        response = self.client.get(f"/scenarios/{scenario_id}/export.csv")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertIn(f"filename=scenario-{scenario_id}.csv",
                      response.headers["Content-Disposition"])
        text = response.get_data(as_text=True)
        self.assertTrue(text.startswith("\ufeff"))  # BOM для Excel
        lines = text.lstrip("\ufeff").splitlines()
        self.assertEqual(len(lines), 4)  # заголовок + 3 часа
        self.assertTrue(lines[0].startswith("Час;Клиентов в час;Окон"))
        cells = lines[2].split(";")
        self.assertEqual(cells[:3], ["10:00–11:00", "40", "3"])
        self.assertRegex(cells[4], r"^\d+,\d{2}$")  # десятичная запятая
        self.assertIn(cells[7], ("да", "нет"))
        # Название (его вводит кто угодно) в файл не попадает: строка
        # с «=» стала бы в Excel формулой
        self.assertNotIn("HYPERLINK", text)

    def test_live_day_json(self):
        scenario_id = self.create(arrivals="20, 40, 20", windows="2, 3, 2")
        data = self.client.get(f"/scenarios/{scenario_id}/day.json").json
        self.assertEqual(data["day"], 0)
        self.assertEqual(data["days"], 20)
        self.assertEqual(data["slot"], 60)
        self.assertEqual(len(data["halls"]), 1)
        hall = data["halls"][0]
        self.assertEqual(hall["windows"], [2, 3, 2])
        self.assertTrue(hall["customers"])
        arrived, start, end, window = hall["customers"][0]
        self.assertLessEqual(arrived, start)
        self.assertLess(start, end)
        # Другой день -- другие клиенты
        other = self.client.get(f"/scenarios/{scenario_id}/day.json?day=7")
        self.assertNotEqual(other.json["halls"][0]["customers"],
                            hall["customers"])
        for day in ("-1", "20", "abc", "1.5", "²"):
            self.assertEqual(self.client.get(
                f"/scenarios/{scenario_id}/day.json?day={day}").status_code,
                400)
        self.assertEqual(
            self.client.get("/scenarios/999/day.json").status_code, 404)

    def test_live_day_before_and_after_plan(self):
        source_id = self.create(windows="1, 1, 1")
        response = self.client.post(f"/scenarios/{source_id}/optimize")
        new_id = int(response.headers["Location"].rsplit("/", 1)[-1])
        halls = self.client.get(f"/scenarios/{new_id}/day.json").json["halls"]
        self.assertEqual([h["title"] for h in halls],
                         ["До подбора", "После подбора"])
        self.assertEqual(halls[0]["windows"], [1, 1, 1])
        self.assertNotEqual(halls[1]["windows"], [1, 1, 1])
        # Те же клиенты в обоих залах
        self.assertEqual(sorted(c[0] for c in halls[0]["customers"]),
                         sorted(c[0] for c in halls[1]["customers"]))
        page = self.client.get(f"/scenarios/{new_id}").get_data(as_text=True)
        self.assertIn(f'data-day-url="/scenarios/{new_id}/day.json"', page)

    def test_try_schedule(self):
        scenario_id = self.create(arrivals="20, 40, 20", windows="2, 3, 2")

        def latest():
            with self.app.app_context():
                run = db.session.get(Scenario, scenario_id).latest
                return (run.id, run.cost_per_day,
                        [h["p95_wait"] for h in run.details["hourly"]])

        run_id, cost, p95 = latest()
        url = f"/scenarios/{scenario_id}/try.json?windows="
        # Окна не трогали -- ровно цифры страницы
        same = self.client.get(url + "2,3,2").json
        self.assertEqual(same["hourly_p95"], p95)
        self.assertEqual(same["cost"], cost)
        self.assertEqual(same["base_cost"], cost)
        # Другие окна -- новый расчёт на той же выборке
        more = self.client.get(url + "3,4,3").json
        self.assertEqual(more["days"], 20)
        self.assertEqual(more["base_cost"], cost)
        self.assertEqual(len(more["hourly_p95"]), 3)
        self.assertLess(max(more["hourly_p95"]), max(same["hourly_p95"]))
        self.assertGreater(more["cost"], same["cost"])
        # Ничего не сохраняется
        self.assertEqual(latest(), (run_id, cost, p95))
        self.assertEqual(self.client.get("/scenarios").get_data(
            as_text=True).count('class="name-cell"'), 1)
        for bad in ("", "2,3", "2,3,2,2", "2,3,0", "2,99,2", "a,b,c",
                    "2,-1,2", "2, 3, 2", "２,3,2"):
            self.assertEqual(self.client.get(url + bad).status_code, 400,
                             bad)
        self.assertEqual(
            self.client.get("/scenarios/999/try.json?windows=1").status_code,
            404)

    def test_try_schedule_big_scenario_same_days(self):
        # Большой сценарий считается по меньшему числу дней; тогда и
        # текущие окна пересчитываются на них, а не берутся со страницы
        scenario_id = self.create(arrivals="20, 40, 20", windows="2, 3, 2")
        self.app.config["PLAN_MAX_CUSTOMERS"] = 1
        url = f"/scenarios/{scenario_id}/try.json?windows="
        same = self.client.get(url + "2,3,2").json
        other = self.client.get(url + "3,4,3").json
        self.assertEqual((same["days"], other["days"]), (10, 10))
        # База сравнения -- текущие окна на тех же 10 днях
        self.assertEqual(other["base_cost"], same["cost"])

    def test_try_schedule_busy_server(self):
        import scenarios
        import sandbox
        scenario_id = self.create(arrivals="20, 40, 20", windows="2, 3, 2")
        sandbox._cache.clear()  # посчитанное раньше ответило бы без расчёта
        old_wait, sandbox.TRY_WAIT = sandbox.TRY_WAIT, 0.01
        scenarios.CALC_SLOT.acquire()
        try:
            response = self.client.get(
                f"/scenarios/{scenario_id}/try.json?windows=3,3,3")
        finally:
            scenarios.CALC_SLOT.release()
            sandbox.TRY_WAIT = old_wait
        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.json["busy"])

    def test_live_day_with_trial_windows(self):
        scenario_id = self.create(arrivals="20, 40, 20", windows="2, 3, 2")
        url = f"/scenarios/{scenario_id}/day.json?windows="
        data = self.client.get(url + "1,2,1").json
        self.assertEqual([h["title"] for h in data["halls"]],
                         ["Сейчас", "Ваш вариант"])
        self.assertEqual([h["windows"] for h in data["halls"]],
                         [[2, 3, 2], [1, 2, 1]])
        self.assertEqual(self.client.get(url + "1,2").status_code, 400)
        plain = self.client.get(f"/scenarios/{scenario_id}/day.json").json
        self.assertEqual(len(plain["halls"]), 1)

    def test_copy_with_trial_windows(self):
        # «Сохранить как новый сценарий»: форма копии с окнами с ползунков
        scenario_id = self.create(arrivals="20, 40, 20", windows="2, 3, 2")
        url = f"/scenarios/new?copy={scenario_id}&windows="
        self.assertIn('value="1, 2, 1"',
                      self.client.get(url + "1,2,1").get_data(as_text=True))
        # Неверные окна пропускаются -- остаются окна исходного сценария
        self.assertIn('value="2, 3, 2"',
                      self.client.get(url + "1,99").get_data(as_text=True))

    def test_export_missing_scenario_is_404(self):
        self.assertEqual(
            self.client.get("/scenarios/999/export.csv").status_code, 404)

    def test_number_range_validated(self):
        page = self.client.post("/scenarios/new",
                                data={**VALID, "mean_service": "0"})
        self.assertEqual(page.status_code, 200)
        self.assertIn('class="error"', page.get_data(as_text=True))

    def test_edit_recalculates(self):
        scenario_id = self.create()
        response = self.client.post(f"/scenarios/{scenario_id}/edit",
                                    data={**VALID, "windows": "3, 3, 3"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.get_scenario(scenario_id), ([3, 3, 3], 1))

    def test_delete(self):
        scenario_id = self.create()
        response = self.client.post(f"/scenarios/{scenario_id}/delete")
        self.assertEqual(response.status_code, 302)
        missing = self.client.get(f"/scenarios/{scenario_id}")
        self.assertEqual(missing.status_code, 404)

    def test_delete_can_be_undone(self):
        scenario_id = self.create(name="Утро")
        page = self.client.post(f"/scenarios/{scenario_id}/delete",
                                follow_redirects=True)
        text = page.get_data(as_text=True)
        self.assertIn("Сценарий «Утро» удалён", text)
        self.assertIn(f'action="/scenarios/{scenario_id}/restore"', text)
        # Удалённый нигде не виден
        self.assertNotIn(f'href="/scenarios/{scenario_id}"', text)
        for url in (f"/scenarios/{scenario_id}",
                    f"/scenarios/{scenario_id}/edit",
                    f"/scenarios/{scenario_id}/export.csv",
                    f"/scenarios/new?copy={scenario_id}"):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        compare = self.client.get(f"/compare?ids={scenario_id}")
        self.assertNotIn("Утро", compare.get_data(as_text=True))
        # «Вернуть» -- снова на месте, с результатами
        response = self.client.post(f"/scenarios/{scenario_id}/restore")
        self.assertEqual(response.headers["Location"],
                         f"/scenarios/{scenario_id}")
        page = self.client.get(f"/scenarios/{scenario_id}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Норматив", page.get_data(as_text=True))

    def test_undo_expires_and_old_deleted_are_purged(self):
        from datetime import datetime, timedelta
        old_id = self.create()
        self.client.post(f"/scenarios/{old_id}/delete")
        with self.app.app_context():
            old = db.session.get(Scenario, old_id)
            old.deleted_at = datetime.now() - timedelta(minutes=11)
            db.session.commit()
        page = self.client.post(f"/scenarios/{old_id}/restore",
                                follow_redirects=True)
        self.assertIn("вернуть его нельзя", page.get_data(as_text=True))
        # Список сценариев (сюда вёл редирект) вычищает его из базы.
        # Проверяем по числу удалённых строк: SQLite может отдать его
        # номер новому сценарию.
        with self.app.app_context():
            self.assertEqual(self.deleted_rows(), 0)

    def deleted_rows(self):
        return db.session.scalar(db.select(db.func.count(Scenario.id))
                                 .where(Scenario.deleted_at.is_not(None)))

    def test_deleted_rows_are_capped(self):
        # Удалять можно быстрее, чем истекает окно отмены: в базе остаются
        # только KEEP_DELETED последних удалённых
        from unittest import mock
        ids = [self.create() for _ in range(4)]
        with mock.patch("scenarios.KEEP_DELETED", 2):
            for scenario_id in ids:
                self.client.post(f"/scenarios/{scenario_id}/delete")
            self.client.get("/scenarios")
        with self.app.app_context():
            self.assertEqual(self.deleted_rows(), 2)
        # Вернуть можно последний удалённый, но не вытесненный
        self.client.post(f"/scenarios/{ids[-1]}/restore")
        self.assertEqual(self.client.get(f"/scenarios/{ids[-1]}")
                         .status_code, 200)
        page = self.client.post(f"/scenarios/{ids[0]}/restore",
                                follow_redirects=True)
        self.assertIn("вернуть его нельзя", page.get_data(as_text=True))

    def test_restore_of_live_or_missing_scenario(self):
        scenario_id = self.create()
        response = self.client.post(f"/scenarios/{scenario_id}/restore")
        self.assertEqual(response.headers["Location"],
                         f"/scenarios/{scenario_id}")
        # Строку уже стёрли окончательно -- объяснение, а не 404
        page = self.client.post("/scenarios/999/restore",
                                follow_redirects=True)
        self.assertEqual(page.status_code, 200)
        self.assertIn("вернуть его нельзя", page.get_data(as_text=True))

    def test_huge_id_is_404_not_500(self):
        huge = 10**20
        for url in (f"/scenarios/{huge}", f"/scenarios/{huge}/export.csv",
                    f"/scenarios/{huge}/edit", f"/scenarios/new?copy={huge}",
                    f"/scenarios/{2**63}"):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual(self.client.post(f"/scenarios/{huge}/restore")
                         .status_code, 302)

    def test_security_headers(self):
        response = self.client.get("/")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["X-Content-Type-Options"],
                         "nosniff")

    def test_too_large_request_is_413(self):
        response = self.client.post("/scenarios/new",
                                    data={"name": "x" * 100_000})
        self.assertEqual(response.status_code, 413)
        self.assertIn("Слишком большой", response.get_data(as_text=True))

    def test_optimize_creates_scenario_meeting_limit(self):
        source_id = self.create(windows="1, 1, 1")
        response = self.client.post(f"/scenarios/{source_id}/optimize")
        self.assertEqual(response.status_code, 302)
        new_id = int(response.headers["Location"].rsplit("/", 1)[-1])
        self.assertNotEqual(new_id, source_id)
        with self.app.app_context():
            new = db.session.get(Scenario, new_id)
            self.assertTrue(new.latest.meets_limit())
            self.assertEqual(new.plan_source["windows"], [1, 1, 1])
        # Страница объясняет, что изменилось и почему.
        page = self.client.get(f"/scenarios/{new_id}").get_data(as_text=True)
        self.assertIn("Что изменил подбор", page)
        self.assertIn("норматив нарушался", page)

    def test_planned_page_links_source(self):
        source_id = self.create(windows="1, 1, 1")
        response = self.client.post(f"/scenarios/{source_id}/optimize")
        new_id = int(response.headers["Location"].rsplit("/", 1)[-1])
        page = self.client.get(f"/scenarios/{new_id}").get_data(as_text=True)
        # Итог подбора сразу под вердиктом: окон стало больше -- дороже
        self.assertIn("до и после подбора", page)
        self.assertRegex(page, r'class="versus__delta">\+')
        self.assertIn(f'href="/scenarios/{source_id}">«Тестовый пункт»</a>',
                      page)
        self.assertIn(f'href="/compare?ids={source_id}&amp;ids={new_id}"',
                      page)

        # Снимок без номера (подобран до появления ссылки) -- без ссылки
        with self.app.app_context():
            plan = db.session.get(Scenario, new_id)
            snapshot = plan.plan_source
            plan.plan_source = {k: v for k, v in snapshot.items()
                                if k not in ("id", "created_at")}
            db.session.commit()
        page = self.client.get(f"/scenarios/{new_id}").get_data(as_text=True)
        self.assertNotIn("Сравнить с исходным", page)
        self.assertIn("до и после подбора", page)

        # Исходный удалён -- ни ссылки, ни кнопки, итог остаётся
        with self.app.app_context():
            plan = db.session.get(Scenario, new_id)
            plan.plan_source = snapshot
            db.session.commit()
        self.client.post(f"/scenarios/{source_id}/delete")
        page = self.client.get(f"/scenarios/{new_id}").get_data(as_text=True)
        self.assertNotIn("Сравнить с исходным", page)
        self.assertNotIn(f'href="/scenarios/{source_id}"', page)
        self.assertIn("«Тестовый пункт»", page)

    def test_planned_page_drops_link_to_edited_source(self):
        source_id = self.create(windows="1, 1, 1")
        response = self.client.post(f"/scenarios/{source_id}/optimize")
        new_id = int(response.headers["Location"].rsplit("/", 1)[-1])
        self.client.post(f"/scenarios/{source_id}/edit",
                         data={**VALID, "windows": "4, 4, 4"})
        page = self.client.get(f"/scenarios/{new_id}").get_data(as_text=True)
        # Исходный уже другой: сравнение с ним ничего не скажет о подборе
        self.assertNotIn("Сравнить с исходным", page)
        self.assertNotIn(f'href="/scenarios/{source_id}"', page)
        self.assertIn("до и после подбора", page)

    def test_optimize_respects_room(self):
        # 40 чел/ч по 4 мин -- нужно хотя бы 3 окна, а в помещении 2.
        source_id = self.create(windows="1, 1, 1", max_windows="2")
        page = self.client.post(f"/scenarios/{source_id}/optimize",
                                follow_redirects=True)
        text = page.get_data(as_text=True)
        self.assertIn("В помещении 2 окна", text)
        self.assertIn("10:00–11:00", text)
        with self.app.app_context():
            newest = db.session.execute(
                db.select(Scenario).order_by(Scenario.id.desc())).scalar()
            self.assertLessEqual(max(newest.windows), 2)

    def test_shortage_message_without_failing_hours(self):
        # Нарушение могло быть только на проверочной выборке: в этом
        # случае по основной все часы в норме, но сообщение должно быть.
        from explain import shortage_message
        scenario_id = self.create(max_windows="3")
        with self.app.app_context():
            scenario = db.session.get(Scenario, scenario_id)
            ok = shortage_message(scenario, [1.0, 2.0, 3.0])
            bad = shortage_message(scenario, [1.0, 30.0, 3.0])
        self.assertIn("в помещении 3 окна", ok)
        self.assertIn("10:00–11:00", bad)

    def test_shortage_when_exactly_max_windows_needed(self):
        # 105 чел/ч по 15 мин: по Эрлангу нужно ровно 30 окон -- это
        # «не меньше 30», а не «больше 30».
        from explain import shortage_message
        scenario_id = self.create(arrivals="105", windows="6",
                                  mean_service="15")
        with self.app.app_context():
            scenario = db.session.get(Scenario, scenario_id)
            text = shortage_message(scenario, [30.0])
        self.assertIn("В помещении 6 окон", text)
        self.assertIn("нужно не меньше 30 окон", text)

    def test_plural(self):
        from forms import plural
        words = {n: plural(n) for n in (1, 2, 5, 11, 12, 21, 22, 25, 111)}
        self.assertEqual(words, {1: "окно", 2: "окна", 5: "окон",
                                 11: "окон", 12: "окон", 21: "окно",
                                 22: "окна", 25: "окон", 111: "окон"})

    def test_wait_shows_hidden_violation(self):
        from formatting import format_wait
        self.assertEqual(format_wait(10.04, 10), "10,04")
        self.assertEqual(format_wait(10.004, 10), "10,004")
        self.assertEqual(format_wait(9.96, 10), "10,0")
        self.assertEqual(format_wait(12.34, 10), "12,3")

    def test_long_waits_in_hours_and_days(self):
        # Перегрузка: 103 597,5 мин не читается -- часы и сутки
        template = self.app.jinja_env.from_string(
            '{% from "_macros.html" import minutes %}'
            "{{ minutes(v, 10) }}|{{ minutes(v, 10, false) }}")
        shown = {v: template.render(v=v).replace("&nbsp;", " ")
                 for v in (27.5, 999.9, 1067.6, 2880, 103597.5)}
        self.assertEqual(shown, {
            27.5: "27,5 мин|27,5", 999.9: "999,9 мин|999,9",
            1067.6: "17,8 ч|17,8 ч", 2880: "2,0 сут|2,0 сут",
            103597.5: "72 сут|72 сут"})
        # Подписи графиков -- по тем же порогам
        from formatting import format_wait_text
        for v in (1067.6, 2880, 103597.5):
            self.assertEqual(format_wait_text(v), shown[v].split("|")[0])
        # Погрешность -- в единицах самого ожидания; ноль не показан
        margin = self.app.jinja_env.from_string(
            '{% from "_macros.html" import wait_margin %}'
            "{{ wait_margin(v, m)|striptags }}")

        def show(v, m):
            return margin.render(v=v, m=m).replace("\xa0", " ")
        self.assertEqual(show(27.5, 1.94), "± 1,9")
        self.assertEqual(show(103597.5, 430), "")
        self.assertEqual(show(103597.5, 900), "± 1 сут")
        self.assertEqual(show(1067.6, 12), "± 0,2 ч")
        self.assertEqual(show(27.5, 0.02), "")

    def test_compare_name_with_dollar_signs(self):
        # «$» в названии -- не формула matplotlib.
        scenario_id = self.create(name=r"Касса $\foo$ и $x^$")
        page = self.client.get(f"/compare?ids={scenario_id}")
        self.assertEqual(page.status_code, 200)

    def test_compare_against_first(self):
        # Старый сценарий -- первый, с ним сравниваются остальные
        base = self.create(name="Было", windows="1, 1, 1")
        more = self.create(name="Стало", windows="3, 3, 3")
        text = self.client.get(f"/compare?ids={more}&ids={base}").get_data(
            as_text=True)
        self.assertLess(text.index(">Было</a>"), text.index(">Стало</a>"))
        self.assertIn("с ним сравниваются остальные", text)
        # Окон больше -- дороже (у исходного часть разницы съедают
        # сверхурочные: очередь с одним окном расходится долго), ждут меньше
        self.assertRegex(text, r'class="delta">\+\d')
        self.assertRegex(text, r'class="delta">−[\d,]+&nbsp;мин')
        # Часы работы одинаковые -- есть и график по часам
        self.assertIn("Ожидание по часам у выбранных", text)

    def test_compare_hourly_needs_same_hours(self):
        first = self.create(name=r"Касса $\foo$")
        other = self.create(name=r"Касса $x^$", arrivals="20, 40",
                            windows="2, 3")
        same = self.create(name="Та же смена")
        text = self.client.get(f"/compare?ids={first}&ids={other}").get_data(
            as_text=True)
        self.assertNotIn("Ожидание по часам у выбранных", text)
        # Один интервал, но разный шаг: час и полчаса на одну точку
        # не кладутся
        half = self.create(name="Полчаса", arrivals="20", windows="2",
                           slot_minutes="30")
        hour = self.create(name="Час", arrivals="20", windows="2")
        text = self.client.get(f"/compare?ids={half}&ids={hour}").get_data(
            as_text=True)
        self.assertNotIn("Ожидание по часам у выбранных", text)
        # «$» в легенде графика по часам -- не формула
        page = self.client.get(f"/compare?ids={first}&ids={same}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Ожидание по часам у выбранных",
                      page.get_data(as_text=True))

    def test_compare_capped(self):
        from unittest import mock
        ids = [self.create(name=f"Пункт {n}") for n in range(3)]
        query = "&".join(f"ids={i}" for i in ids)
        with mock.patch("app.MAX_COMPARE", 2):
            page = self.client.get(f"/compare?{query}")
        text = page.get_data(as_text=True)
        self.assertIn("не больше 2 сценариев", text)
        self.assertEqual(text.count('type="checkbox" name="ids"'), 3)
        self.assertEqual(text.count(" checked"), 2)
        # Остаются самые новые из отмеченных, первым -- старший из них
        self.assertNotIn(f'href="/scenarios/{ids[0]}"', text)
        self.assertLess(text.index(f'href="/scenarios/{ids[1]}"'),
                        text.index(f'href="/scenarios/{ids[2]}"'))

    def test_one_planner_at_a_time(self):
        # Пока идёт чужой подбор, второй сразу получает объяснение,
        # а не занимает ещё один поток сервера.
        from planning import PLANNER_SLOT
        source_id = self.create(windows="1, 1, 1")
        PLANNER_SLOT.acquire()
        try:
            plain = self.client.post(f"/scenarios/{source_id}/optimize",
                                     follow_redirects=True)
            live = self.client.post(
                f"/scenarios/{source_id}/optimize",
                headers={"Accept": "text/event-stream"})
            live_text = live.get_data(as_text=True)
        finally:
            PLANNER_SLOT.release()
        self.assertIn("для другого пользователя",
                      plain.get_data(as_text=True))
        self.assertIn("event: failed", live_text)
        self.assertIn("для другого пользователя", live_text)
        with self.app.app_context():
            count = db.session.scalar(db.select(db.func.count(Scenario.id)))
        self.assertEqual(count, 1)

    def test_optimize_streams_progress(self):
        # Так подбор запускает окно прогресса (static/planner.js).
        source_id = self.create(windows="1, 1, 1")
        response = self.client.post(f"/scenarios/{source_id}/optimize",
                                    headers={"Accept": "text/event-stream"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/event-stream")
        text = response.get_data(as_text=True)
        self.assertIn("event: progress", text)
        self.assertIn('"step": 5', text)
        self.assertNotIn("event: failed", text)
        # Готовое подобранное окно показывает на странице исходного:
        # в панели «По часам», поверх текущего расписания
        url = f"/scenarios/{source_id}?show=plan#hours"
        self.assertIn(f'event: done\ndata: {{"url": "{url}"}}', text)
        page = self.client.get(url).get_data(as_text=True)
        self.assertIn('"show": true', page)
        plan_id = int(re.search(r'data-role="pair" href="/scenarios/(\d+)"',
                                page).group(1))
        text = self.client.get(f"/scenarios/{plan_id}").get_data(as_text=True)
        self.assertIn("Что изменил подбор", text)
        self.assertIn("Подбор занял", text)

    def test_plain_optimize_reports_time(self):
        # Без JavaScript -- тот же результат и те же пояснения.
        source_id = self.create(windows="1, 1, 1")
        page = self.client.post(f"/scenarios/{source_id}/optimize",
                                follow_redirects=True)
        text = page.get_data(as_text=True)
        self.assertIn("Подбор занял", text)
        self.assertIn('id="plan-dialog"', text)

    def test_optimize_needs_results(self):
        # Сценарий без расчёта: подбор объясняет, что делать, а не падает.
        source_id = self.create()
        with self.app.app_context():
            scenario = db.session.get(Scenario, source_id)
            scenario.results.clear()
            db.session.commit()
        page = self.client.post(f"/scenarios/{source_id}/optimize",
                                follow_redirects=True)
        self.assertIn("Сначала рассчитайте сценарий",
                      page.get_data(as_text=True))
        live = self.client.post(f"/scenarios/{source_id}/optimize",
                                headers={"Accept": "text/event-stream"})
        self.assertEqual(live.status_code, 409)

    def test_error_pages_in_russian(self):
        get = self.client.get(f"/scenarios/{self.create()}/optimize")
        self.assertEqual(get.status_code, 405)
        self.assertIn("только кнопкой", get.get_data(as_text=True))
        app = create_app({"TESTING": True, "PROPAGATE_EXCEPTIONS": False,
                          "SQLALCHEMY_DATABASE_URI": "sqlite://"})
        app.add_url_rule("/boom", "boom", lambda: 1 / 0)
        # Ошибка уходит в журнал сервера (а не только на страницу)
        with self.assertLogs(app.logger, "ERROR"):
            page = app.test_client().get("/boom")
        self.assertEqual(page.status_code, 500)
        self.assertIn("На сервере произошла ошибка",
                      page.get_data(as_text=True))
        with app.app_context():
            db.engine.dispose()

    def test_edit_drops_plan_comparison(self):
        source_id = self.create(windows="1, 1, 1")
        response = self.client.post(f"/scenarios/{source_id}/optimize")
        new_id = int(response.headers["Location"].rsplit("/", 1)[-1])
        self.client.post(f"/scenarios/{new_id}/edit",
                         data={**VALID, "windows": "3, 3, 3"})
        page = self.client.get(f"/scenarios/{new_id}").get_data(as_text=True)
        self.assertNotIn("Что изменил подбор", page)

    def test_planned_schedule_not_replanned(self):
        # Подбор не зависит от текущих окон: для неизменённого
        # подобранного расписания он дал бы точную копию.
        source_id = self.create(windows="1, 1, 1")
        response = self.client.post(f"/scenarios/{source_id}/optimize")
        plan_id = int(response.headers["Location"].rsplit("/", 1)[-1])
        page = self.client.get(f"/scenarios/{plan_id}").get_data(as_text=True)
        self.assertNotIn(f"/scenarios/{plan_id}/optimize", page)
        with self.app.app_context():
            count = db.session.query(Scenario).count()
        again = self.client.post(f"/scenarios/{plan_id}/optimize",
                                 follow_redirects=True)
        self.assertIn("уже подобрано", again.get_data(as_text=True))
        live = self.client.post(f"/scenarios/{plan_id}/optimize",
                                headers={"Accept": "text/event-stream"})
        self.assertEqual(live.status_code, 409)
        self.assertIn("уже подобрано", live.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(db.session.query(Scenario).count(), count)

    def test_plan_is_kept_as_pair(self):
        # Подбор сохраняется парой к сценарию: пока сценарий не изменили,
        # повторный подбор отдаёт тот же результат, а не новую копию
        source_id = self.create(windows="1, 1, 1")
        first = self.client.post(f"/scenarios/{source_id}/optimize")
        plan_id = int(first.headers["Location"].rsplit("/", 1)[-1])
        with self.app.app_context():
            count = db.session.query(Scenario).count()
        again = self.client.post(f"/scenarios/{source_id}/optimize")
        self.assertEqual(again.headers["Location"], f"/scenarios/{plan_id}")
        live = self.client.post(f"/scenarios/{source_id}/optimize",
                                headers={"Accept": "text/event-stream"})
        text = live.get_data(as_text=True)
        self.assertNotIn("event: progress", text)
        self.assertIn(f"/scenarios/{source_id}?show=plan#hours", text)
        with self.app.app_context():
            self.assertEqual(db.session.query(Scenario).count(), count)

        # Страница исходного: вместо подбора -- подобранное и сравнение
        page = self.client.get(f"/scenarios/{source_id}").text
        self.assertIn(f'data-role="pair" href="/scenarios/{plan_id}"', page)
        self.assertIn("data-pair=", page)
        self.assertIn(f'href="/compare?ids={source_id}&amp;ids={plan_id}"',
                      page)
        self.assertIn("Сравнить с подобранным", page)
        self.assertNotIn(f'action="/scenarios/{source_id}/optimize"', page)
        # Рядом с итогом -- карточка пары: «сейчас» и подобранное, ссылка
        # на него поверх таблицы «По часам»
        self.assertIn('class="versus"', page)
        self.assertIn(f'href="/scenarios/{source_id}?show=plan#hours"', page)

        # Список: подобранное -- строкой сразу под исходным
        rows = self.client.get("/scenarios").get_data(as_text=True)
        source_at = rows.index(f'href="/scenarios/{source_id}"')
        pair_at = rows.index(f'href="/scenarios/{plan_id}"')
        self.assertLess(source_at, pair_at)
        self.assertIn('class="row--pair"', rows[source_at:pair_at])
        # Флажки строк отправляют отмеченные сценарии на сравнение
        self.assertIn('id="compare-pick" method="get" action="/compare"', rows)
        self.assertIn(f'name="ids" value="{plan_id}" form="compare-pick"',
                      rows)

        # «Живой день»: подобранное с ползунков -- зал «Подобранное»
        with self.app.app_context():
            windows = db.session.get(Scenario, plan_id).windows
        halls = self.client.get(
            f"/scenarios/{source_id}/day.json?windows="
            + ",".join(map(str, windows))).json["halls"]
        self.assertEqual([h["title"] for h in halls],
                         ["Сейчас", "Подобранное"])

        # Сценарий изменили -- пара распалась: подбор снова доступен,
        # а прежнее подобранное в списке -- отдельной строкой
        self.client.post(f"/scenarios/{source_id}/edit",
                         data={**VALID, "windows": "2, 2, 2"})
        page = self.client.get(f"/scenarios/{source_id}").text
        self.assertIn(f'action="/scenarios/{source_id}/optimize"', page)
        self.assertNotIn('data-role="pair"', page)
        self.assertNotIn("Сравнить с подобранным", page)
        rows = self.client.get("/scenarios").get_data(as_text=True)
        self.assertNotIn('class="row--pair"', rows)
        third = self.client.post(f"/scenarios/{source_id}/optimize")
        self.assertNotEqual(third.headers["Location"], f"/scenarios/{plan_id}")

    def test_replan_after_edit_keeps_single_suffix(self):
        source_id = self.create(windows="1, 1, 1")
        response = self.client.post(f"/scenarios/{source_id}/optimize")
        plan_id = int(response.headers["Location"].rsplit("/", 1)[-1])
        with self.app.app_context():
            name = db.session.get(Scenario, plan_id).name
        self.assertTrue(name.endswith(planning.PLAN_SUFFIX))
        # После правки подобранное расписание -- обычный сценарий,
        # подбор для него снова доступен.
        self.client.post(f"/scenarios/{plan_id}/edit",
                         data={**VALID, "name": name, "windows": "2, 2, 2"})
        response = self.client.post(f"/scenarios/{plan_id}/optimize")
        again_id = int(response.headers["Location"].rsplit("/", 1)[-1])
        self.assertNotEqual(again_id, plan_id)
        with self.app.app_context():
            self.assertEqual(db.session.get(Scenario, again_id).name, name)

    def test_compare(self):
        first, second = self.create(), self.create(windows="3, 3, 3")
        page = self.client.get(f"/compare?ids={first}&ids={second}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"data:image/svg+xml;base64,", page.data)
        text = page.get_data(as_text=True)
        self.assertIn('class="ci"', text)
        self.assertIn("общих случайных чисел", text)

    def test_chart_labels_shortened(self):
        from charts import short_label
        self.assertEqual(short_label("МФЦ"), "МФЦ")
        two = short_label("Демо: МФЦ с обеденным спадом "
                          "(подобранное расписание)")
        self.assertEqual(two.count("\n"), 1)
        self.assertNotIn("…", two)
        long = short_label("слово " * 30)
        self.assertEqual(long.count("\n"), 1)
        self.assertTrue(long.endswith("…"))
        self.assertLessEqual(max(len(x) for x in long.split("\n")), 30)

    def test_chart_labels_drop_emoji(self):
        # В шрифте графиков эмодзи нет: вместо них были бы пустые квадраты
        from charts import short_label
        self.assertEqual(short_label("Почта 📮 отделение 🎄"),
                         "Почта отделение")
        self.assertEqual(short_label("Филиал № 3 — «Север»"),
                         "Филиал № 3 — «Север»")
        self.assertEqual(short_label("⭐ Касса ✅"), "Касса")

    def test_hourly_compare_legend_keeps_every_line(self):
        # Подписи из одних эмодзи или с «_» в начале matplotlib опускал
        import charts
        svg = base64.b64decode(charts.compare_hourly_chart(
            ["_b", "🎄", "Касса"], [540, 600], [[1, 2], [2, 3], [3, 4]],
            [10, 10, 10])).decode("utf-8")
        for label in ("_b", "сценарий 2", "Касса"):
            self.assertIn(label, svg)
        # И на основном графике сравнения у такой полосы есть подпись
        svg = base64.b64decode(charts.compare_chart(
            ["🎄", "Касса"], [1, 2], [100, 200], [None, None])).decode()
        self.assertIn("сценарий 1", svg)

    def test_hourly_compare_caps_overload(self):
        # Перегруженный сценарий не сплющивает остальные: шкала -- до трёх
        # нормативов, обрезанный столбик подписан своим значением
        import charts
        svg = base64.b64decode(charts.compare_hourly_chart(
            ["Норма", "Перегрузка"], [540, 600],
            [[4, 8], [5000, 103597.5]], [10, 10])).decode("utf-8")
        self.assertIn("72 сут", svg)
        self.assertIn("3,5 сут", svg)
        # И у полос «худший интервал» на общем графике сравнения
        svg = base64.b64decode(charts.compare_chart(
            ["Норма", "Перегрузка"], [8, 103597.5], [100, 200],
            [1, 500], [10, 10])).decode("utf-8")
        self.assertIn("72 сут", svg)

    def test_compare_with_mixed_limits(self):
        # Нормативы разные: потолок -- CAP наибольших, цвет -- по своему
        # нормативу. Раньше шкала шла до 72 суток и прятала остальных.
        import charts
        self.assertEqual(charts._cap([10, 15], [8, 103597.5]), 45)
        self.assertIsNone(charts._cap([10, 15], [0.5, 10]))
        self.assertIsNone(charts._cap(None, [8, 103597.5]))
        svg = base64.b64decode(charts.compare_chart(
            ["Норма", "Перегрузка", "Тоже"], [8, 103597.5, 90000],
            [100, 200, 300], [1, 500, 400], [10, 15, 30])).decode("utf-8")
        self.assertIn("72 сут", svg)
        self.assertIn("норматив сценария", svg)
        self.assertIsNone(charts._common([10, 15]))
        self.assertEqual(charts._common([15, 15]), 15)
        svg = base64.b64decode(charts.compare_hourly_chart(
            ["Норма", "Перегрузка"], [540, 600],
            [[4, 8], [5000, 103597.5]], [10, 15])).decode("utf-8")
        self.assertIn("72 сут", svg)
        self.assertIn("норматив сценария", svg)

    def test_compare_tells_same_names_apart(self):
        first = self.create(name="Пункт")
        second = self.create(name="Пункт", windows="3, 3, 3")
        with self.app.app_context():
            date = db.session.get(Scenario, first).created_at
        page = self.client.get(f"/compare?ids={first}&ids={second}")
        svg = base64.b64decode(re.findall(
            r'base64,([^"]+)', page.get_data(as_text=True))[-1]).decode()
        self.assertIn(f"{date:%d.%m %H:%M} · Пункт", svg)

    def test_scenario_charts_are_memoised(self):
        # Расчёт не меняется: повторный показ страницы -- готовая картинка,
        # а кэш не растёт без предела
        import charts
        first = charts.queue_chart([1.0] * 20, 9, 1)
        self.assertIs(charts.queue_chart([1.0] * 20, 9, 1), first)
        self.assertIsNot(charts.queue_chart([2.0] * 20, 9, 1), first)
        for k in range(charts.MEMO_SIZE + 5):
            charts.queue_chart([float(k)] * 20, 9, 1)
        self.assertLessEqual(len(charts._memo_store), charts.MEMO_SIZE)

    def test_charts_follow_dark_theme(self):
        import charts
        svg = base64.b64decode(charts.queue_chart(
            [1.0] * 200, 9, 3)).decode("utf-8")
        self.assertIn("prefers-color-scheme: dark", svg)
        # Ни одного цвета, который тёмная тема не подменяет: текст без
        # явного цвета был бы чёрным на тёмной панели
        drawn = svg.split("</style>", 1)[1]
        self.assertNotIn("fill: #000000", drawn)
        self.assertIn(f"fill: {charts.TEXT_COLOR}", drawn)  # заголовок

    def test_short_day_axis_in_minutes(self):
        # День в один час: деления «9:15», а не дробные часы «9.2»
        import charts
        svg = base64.b64decode(charts.queue_chart(
            [1.0] * 100, 9, 1)).decode("utf-8")
        self.assertIn("<!-- 9:15 -->", svg)
        self.assertNotIn("<!-- 9.2 -->", svg)

    def test_window_hours_plural(self):
        for arrivals, windows, words in (
                ("20, 40, 20", "2, 3, 2", "всего 7 окно-часов"),
                ("20", "1", "всего 1 окно-час"),
                ("20, 20", "1, 1", "всего 2 окно-часа")):
            scenario_id = self.create(arrivals=arrivals, windows=windows)
            text = self.client.get(f"/scenarios/{scenario_id}").get_data(
                as_text=True)
            self.assertIn(words, text)

    def test_demo(self):
        response = self.client.post("/demo")
        self.assertEqual(response.status_code, 302)


class CsrfFlowTest(unittest.TestCase):
    """Путь реального пользователя: CSRF-защита включена."""

    def setUp(self):
        self.app = create_app({"TESTING": True,
                               "SQLALCHEMY_DATABASE_URI": "sqlite://"})
        self.client = self.app.test_client()

    def tearDown(self):
        close(self.app)

    def test_demo_button_then_pages_with_data(self):
        home = self.client.get("/").get_data(as_text=True)
        token = re.search(r'name="csrf_token" type="hidden" value="([^"]+)"',
                          home).group(1)
        # Без токена запрос отклоняется, с токеном -- проходит.
        self.assertEqual(self.client.post("/demo").status_code, 400)
        response = self.client.post("/demo", data={"csrf_token": token})
        self.assertEqual(response.status_code, 302)
        for url in ("/", "/scenarios"):
            page = self.client.get(url).get_data(as_text=True)
            self.assertIn("Демо: МФЦ с обеденным спадом", page, url)
            self.assertIn('class="num bad"', page, url)  # норматив нарушен

    def test_undo_button_carries_valid_token(self):
        home = self.client.get("/").get_data(as_text=True)
        token = re.search(r'name="csrf_token" type="hidden" value="([^"]+)"',
                          home).group(1)
        self.client.post("/demo", data={"csrf_token": token})
        page = self.client.post("/scenarios/1/delete",
                                data={"csrf_token": token},
                                follow_redirects=True).get_data(as_text=True)
        undo = re.search(r'action="/scenarios/1/restore">\s*<input '
                         r'type="hidden" name="csrf_token" value="([^"]+)"',
                         page)
        self.assertIsNotNone(undo)
        self.assertEqual(self.client.post("/scenarios/1/restore").status_code,
                         400)
        response = self.client.post("/scenarios/1/restore",
                                    data={"csrf_token": undo.group(1)})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/scenarios/1").status_code, 200)

    def test_stale_form_explained(self):
        # Токен устарел: форма показывается снова и объясняет почему.
        page = self.client.post("/scenarios/new",
                                data={**VALID, "csrf_token": "old"})
        self.assertEqual(page.status_code, 200)
        self.assertIn("Страница устарела", page.get_data(as_text=True))
        bad = self.client.post("/demo", data={"csrf_token": "old"})
        self.assertIn("Обновите страницу", bad.get_data(as_text=True))


class UpgradeSchemaTest(unittest.TestCase):
    """База, созданная прежней версией (со столбцом seed, без смен)."""

    OLD_SCHEMA = """
        CREATE TABLE scenario (
            id INTEGER NOT NULL PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            description VARCHAR(500) NOT NULL,
            open_hour INTEGER NOT NULL,
            arrivals_json TEXT NOT NULL,
            windows_json TEXT NOT NULL,
            mean_service FLOAT NOT NULL,
            days INTEGER NOT NULL,
            seed INTEGER NOT NULL,
            wait_limit FLOAT NOT NULL,
            window_cost FLOAT NOT NULL,
            created_at DATETIME NOT NULL)"""

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.path = os.path.join(folder, "old.db")
        self.addCleanup(lambda: (os.remove(self.path), os.rmdir(folder)))
        with sqlite3.connect(self.path) as conn:
            conn.execute(self.OLD_SCHEMA)
            conn.execute(
                "INSERT INTO scenario VALUES (1, 'Старый', '', 9, '[20, 40]',"
                " '[2, 2]', 4.0, 20, 1, 10.0, 500.0, '2026-11-19 10:00:00')")
        conn.close()

    def make_app(self):
        app = create_app({**TEST_CONFIG,
                          "SQLALCHEMY_DATABASE_URI": f"sqlite:///{self.path}"})
        self.addCleanup(close, app)
        return app

    def columns(self):
        conn = sqlite3.connect(self.path)
        try:
            rows = conn.execute("PRAGMA table_info(scenario)")
            return {row[1] for row in rows}
        finally:
            conn.close()

    def test_old_database_upgraded(self):
        client = self.make_app().test_client()
        columns = self.columns()
        self.assertNotIn("seed", columns)
        self.assertTrue({"max_windows", "shift_hours", "plan_source_json",
                         "deleted_at", "service_cv", "open_minute",
                         "slot_minutes"} <= columns)
        # Старый сценарий открывается и пересчитывается с прежними
        # значениями: 30 окон в помещении и смена 1 ч.
        page = client.get("/scenarios/1")
        self.assertEqual(page.status_code, 200)
        # Старый сценарий -- по часам, с открытием в начале часа
        self.assertIn("09:00–11:00", page.get_data(as_text=True))
        response = client.post("/scenarios/1/edit", data=VALID)
        self.assertEqual(response.status_code, 302)
        # Новые сценарии сохраняются (seed больше не нужен).
        response = client.post("/scenarios/new", data=VALID)
        self.assertEqual(response.status_code, 302)
        # Повторный запуск ничего не ломает.
        self.make_app()
        self.assertEqual(columns, self.columns())

    def test_second_worker_does_not_crash(self):
        # Два процесса gunicorn: второй прочитал старую схему, а первый
        # уже успел её изменить. Повтор изменений не должен падать.
        from unittest import mock

        from models import upgrade_schema
        app = self.make_app()  # первый процесс: схема уже обновлена
        stale = {"id", "name", "seed"}
        with app.app_context(), mock.patch("models.scenario_columns",
                                           return_value=stale):
            upgrade_schema()  # все ALTER повторные -- ошибки не выходят
        self.assertNotIn("seed", self.columns())
        self.assertIn("shift_hours", self.columns())

    def test_real_upgrade_error_not_hidden(self):
        # Ошибка, не связанная с другим процессом, должна быть видна сразу,
        # а не всплывать потом при каждом сохранении.
        from unittest import mock

        from flask import appcontext_pushed
        from sqlalchemy.exc import OperationalError
        bad = {"broken": "INTEGER NOT NULL"}  # без DEFAULT SQLite откажет
        # create_app падает и приложение не возвращает -- запоминаем его,
        # чтобы закрыть соединения с базой
        apps = []

        def remember(app, **_):
            apps.append(app)
        with appcontext_pushed.connected_to(remember), \
                mock.patch.dict("models.NEW_SCENARIO_COLUMNS", bad), \
                self.assertRaises(OperationalError):
            self.make_app()
        with apps[0].app_context():
            db.engine.dispose()


class StaleSourceTest(unittest.TestCase):
    """Подбор идёт секунды: исходный сценарий за это время могут изменить
    или удалить, и тогда расписание к нему уже не подходит."""

    def setUp(self):
        self.app = create_app(TEST_CONFIG)
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.addCleanup(self.close)
        client = self.app.test_client()
        client.post("/scenarios/new", data=VALID)
        self.scenario = db.session.get(Scenario, 1)

    def close(self):
        db.session.remove()
        db.engine.dispose()
        self.ctx.pop()

    def check(self):
        from planning import planner_args, stale_source_message
        created_at = self.scenario.created_at
        args = planner_args(self.scenario)
        return lambda current: stale_source_message(current, created_at,
                                                    args)

    def test_unchanged_source_saved(self):
        self.assertIsNone(self.check()(self.scenario))

    def test_edited_source_rejected(self):
        check = self.check()
        self.scenario.arrivals = [20, 40, 60]
        self.assertIn("изменили", check(self.scenario))

    def test_changed_service_spread_rejected(self):
        # Расписание подобрано для одного разброса обслуживания -- к
        # другому оно не подходит
        check = self.check()
        self.scenario.service_cv = 0.0
        self.assertIn("изменили", check(self.scenario))

    def test_plain_optimize_checks_source(self):
        # Подбор без окна прогресса тоже не сохраняет расписание, если
        # исходный сценарий изменили, пока он шёл
        from unittest import mock

        import planner
        client = self.app.test_client()

        def plan_and_edit(**args):
            db.session.execute(db.update(Scenario).where(
                Scenario.id == 1).values(mean_service=5.0))
            db.session.commit()
            return planner.plan_schedule(**args)

        before = db.session.scalar(db.select(db.func.count(Scenario.id)))
        with mock.patch("planning.plan_schedule", plan_and_edit):
            page = client.post("/scenarios/1/optimize",
                               follow_redirects=True)
        self.assertIn("изменили во время подбора",
                      page.get_data(as_text=True))
        self.assertEqual(
            db.session.scalar(db.select(db.func.count(Scenario.id))), before)

    def test_replaced_source_redirects_to_list(self):
        # Номер исходного сценария достался новому (другой created_at):
        # после «исходный сценарий удалён» нельзя вести на чужую страницу
        from datetime import datetime
        from unittest import mock

        import planner
        client = self.app.test_client()

        def plan_and_replace(**args):
            db.session.execute(db.update(Scenario).where(
                Scenario.id == 1).values(created_at=datetime(2000, 1, 1)))
            db.session.commit()
            return planner.plan_schedule(**args)

        with mock.patch("planning.plan_schedule", plan_and_replace):
            response = client.post("/scenarios/1/optimize")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/scenarios"))

    def test_busy_calc_in_stream_is_not_server_error(self):
        # calculate() не дождался очереди расчётов (abort(503)): в окне
        # прогресса -- «сервер занят», а не «ошибка», и без трейсбека
        from unittest import mock

        from werkzeug.exceptions import ServiceUnavailable
        client = self.app.test_client()
        with mock.patch("planning.calculate",
                        side_effect=ServiceUnavailable()), \
                self.assertNoLogs(self.app.logger, level="ERROR"):
            text = client.post("/scenarios/1/optimize",
                               headers={"Accept": "text/event-stream"}
                               ).get_data(as_text=True)
        self.assertIn("event: failed", text)
        self.assertIn("занят расчётами", text)
        self.assertNotIn("Ошибка на сервере", text)

    def test_shortage_with_small_spread_is_not_lower_bound(self):
        # При постоянном времени обслуживания формула Эрланга завышает
        # число окон: «не меньше N» было бы неправдой
        from explain import shortage_message
        self.scenario.arrivals = [120]
        self.scenario.windows = [11]
        self.scenario.mean_service = 4.0
        self.scenario.wait_limit = 1.0
        self.scenario.max_windows = 11
        self.scenario.service_cv = 0.0
        text = shortage_message(self.scenario, [1.2])
        self.assertNotIn("не меньше", text)
        self.assertIn("с запасом", text)
        self.scenario.service_cv = 1.0
        self.assertIn("не меньше", shortage_message(self.scenario, [1.2]))

    def test_deleted_or_replaced_source_rejected(self):
        # SQLite может выдать id удалённого сценария новому -- его отличает
        # время создания.
        from datetime import timedelta
        check = self.check()
        self.assertIn("удалён", check(None))
        self.scenario.created_at += timedelta(seconds=1)
        self.assertIn("удалён", check(self.scenario))


class CreateTablesTest(unittest.TestCase):
    def test_retries_while_other_worker_creates_tables(self):
        # Второй процесс gunicorn может столкнуться с первым несколько раз:
        # таблицы SQLite создаются по одной.
        from unittest import mock

        from sqlalchemy.exc import OperationalError
        clash = OperationalError("CREATE TABLE", {}, Exception("exists"))
        real = db.create_all
        calls = mock.Mock(side_effect=[clash, clash, None])

        def create_all(*args, **kwargs):
            calls()
            return real(*args, **kwargs)

        with mock.patch.object(db, "create_all", create_all), \
                mock.patch("app.time.sleep"):
            app = create_app({"TESTING": True,
                              "SQLALCHEMY_DATABASE_URI": "sqlite://"})
        self.assertEqual(calls.call_count, 3)
        with app.app_context():
            db.engine.dispose()


class LimitsTest(unittest.TestCase):
    """Защита открытого сайта: лимит запросов, потолок, бюджет подбора."""

    def make_app(self, **config):
        # Лимит запросов здесь включён: его и проверяют.
        app = create_app({**TEST_CONFIG, "RATELIMIT_ENABLED": True,
                          **config})
        self.addCleanup(close, app)
        return app

    def test_too_many_writes_get_429(self):
        client = self.make_app().test_client()
        # Отдельный адрес, чтобы счётчики других тестов не мешали.
        env = {"REMOTE_ADDR": "10.9.9.9"}
        codes = [client.post("/scenarios/999/delete",
                             environ_base=env).status_code
                 for _ in range(31)]
        self.assertEqual(codes[:30], [404] * 30)
        self.assertEqual(codes[30], 429)

    def test_scenario_cap(self):
        app = self.make_app(MAX_SCENARIOS=1, RATELIMIT_ENABLED=False)
        client = app.test_client()
        self.assertEqual(client.post("/demo").status_code, 302)
        page = client.post("/demo", follow_redirects=True)
        self.assertIn("предел числа сценариев", page.get_data(as_text=True))
        with app.app_context():
            count = db.session.scalar(db.select(db.func.count(Scenario.id)))
        self.assertEqual(count, 1)

    def test_form_kept_at_scenario_cap(self):
        # Заполненная форма не пропадает: её показывают снова с
        # предупреждением, а не уводят на список
        app = self.make_app(MAX_SCENARIOS=1, RATELIMIT_ENABLED=False)
        client = app.test_client()
        client.post("/demo")
        page = client.post("/scenarios/new",
                           data={**VALID, "name": "Мой пункт"})
        text = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 200)
        self.assertIn("предел числа сценариев", text)
        self.assertIn('value="Мой пункт"', text)

    def test_deleted_do_not_count_but_restore_checks_cap(self):
        app = self.make_app(MAX_SCENARIOS=1, RATELIMIT_ENABLED=False)
        client = app.test_client()
        client.post("/demo")
        # Удалённый место не занимает: новый создаётся
        client.post("/scenarios/1/delete")
        response = client.post("/scenarios/new", data=VALID)
        self.assertEqual(response.status_code, 302)
        # А вернуть удалённый уже некуда
        page = client.post("/scenarios/1/restore", follow_redirects=True)
        self.assertIn("предел числа сценариев", page.get_data(as_text=True))
        self.assertEqual(client.get("/scenarios/1").status_code, 404)

    def test_stream_respects_scenario_cap(self):
        app = self.make_app(MAX_SCENARIOS=1, RATELIMIT_ENABLED=False)
        client = app.test_client()
        client.post("/demo")
        response = client.post("/scenarios/1/optimize",
                               headers={"Accept": "text/event-stream"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("предел числа сценариев",
                      response.get_data(as_text=True))

    def test_cap_rechecked_after_planning(self):
        # Пока шёл подбор, другие пользователи добавили сценарии до предела:
        # результат не сохраняется, пользователь видит объяснение.
        from unittest import mock
        app = self.make_app(RATELIMIT_ENABLED=False)
        client = app.test_client()
        client.post("/scenarios/new", data={**VALID, "windows": "1, 1, 1"})
        # До подбора предел не достигнут, после -- достигнут
        with mock.patch("app.scenario_limit_reached", return_value=False), \
                mock.patch("planning.scenario_limit_reached",
                           return_value=True):
            response = client.post("/scenarios/1/optimize")
        self.assertTrue(response.headers["Location"].endswith("/scenarios/1"))
        with app.app_context():
            count = db.session.scalar(db.select(db.func.count(Scenario.id)))
        self.assertEqual(count, 1)

    def test_planning_days_respects_budget(self):
        from scenarios import planning_days
        app = self.make_app(RATELIMIT_ENABLED=False)
        with app.app_context():
            # Число дней сценария не важно: подбор ориентируется на общее
            # SIM_DAYS и сокращает его только для больших сценариев.
            big = Scenario(arrivals=[200] * 14, days=500)
            small = Scenario(arrivals=[20, 30], days=7)
            app.config["SIM_DAYS"] = 200
            self.assertEqual(planning_days(big), 60_000 // 2800)
            self.assertEqual(planning_days(small), 200)


if __name__ == "__main__":
    unittest.main()
