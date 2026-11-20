"""Тесты веб-приложения через тестовый клиент Flask."""
import re
import unittest

from app import create_app
from models import DEFAULT_SEED, Scenario, db

VALID = {
    "name": "Тестовый пункт",
    "description": "",
    "open_hour": "9",
    "arrivals": "20, 40, 20",
    "windows": "2, 3, 2",
    "mean_service": "4",
    "days": "20",
    "wait_limit": "10",
    "window_cost": "500",
}


class AppTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",  # БД в памяти
        })
        self.client = self.app.test_client()

    def tearDown(self):
        # Закрываем соединения с БД в памяти, иначе Python предупреждает
        # о незакрытых ресурсах.
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()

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

    def test_same_input_gives_same_result(self):
        # Seed не вводится, но фиксирован: расчёт воспроизводим.
        first, second = self.create(), self.create()
        with self.app.app_context():
            a = db.session.get(Scenario, first)
            b = db.session.get(Scenario, second)
            self.assertEqual(a.seed, DEFAULT_SEED)
            self.assertEqual(a.latest.mean_wait, b.latest.mean_wait)
            self.assertEqual(a.latest.details_json, b.latest.details_json)
        form = self.client.get("/scenarios/new").get_data(as_text=True)
        self.assertNotIn("seed", form.lower())

    def test_windows_count_must_match_hours(self):
        page = self.client.post("/scenarios/new",
                                data={**VALID, "windows": "2, 3"})
        self.assertEqual(page.status_code, 200)
        self.assertIn("Нужно 3 чисел", page.get_data(as_text=True))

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

    def test_optimize_creates_scenario_meeting_limit(self):
        source_id = self.create(windows="1, 1, 1")
        response = self.client.post(f"/scenarios/{source_id}/optimize")
        self.assertEqual(response.status_code, 302)
        new_id = int(response.headers["Location"].rsplit("/", 1)[-1])
        self.assertNotEqual(new_id, source_id)
        with self.app.app_context():
            new = db.session.get(Scenario, new_id)
            self.assertTrue(new.latest.meets_limit())

    def test_compare(self):
        first, second = self.create(), self.create(windows="3, 3, 3")
        page = self.client.get(f"/compare?ids={first}&ids={second}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"data:image/svg+xml;base64,", page.data)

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
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()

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


class LimitsTest(unittest.TestCase):
    """Защита открытого сайта: лимит запросов, потолок, бюджет подбора."""

    def make_app(self, **config):
        app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False,
                          "SQLALCHEMY_DATABASE_URI": "sqlite://", **config})
        self.addCleanup(self.close, app)
        return app

    @staticmethod
    def close(app):
        with app.app_context():
            db.session.remove()
            db.engine.dispose()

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

    def test_planning_days_respects_budget(self):
        from app import planning_days
        app = self.make_app(RATELIMIT_ENABLED=False)
        with app.app_context():
            big = Scenario(arrivals=[200] * 14, days=500)
            small = Scenario(arrivals=[20, 30], days=200)
            self.assertEqual(planning_days(big), 60_000 // 2800)
            self.assertEqual(planning_days(small), 200)


if __name__ == "__main__":
    unittest.main()
