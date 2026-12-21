"""EXT-09.A: per-widget UTC-day message/cost caps. MR29_INTEGRATION=1 uses disposable PostgreSQL and
control Redis with deterministic models (the MR-29 widget fixture); no provider or external calls."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor

from redis import Redis

from test_widget import WidgetTests


@unittest.skipUnless(os.getenv("MR29_INTEGRATION") == "1", "requires disposable PostgreSQL and Redis")
class WidgetBudgetTests(WidgetTests):
    __unittest_skip__ = os.getenv("MR29_INTEGRATION") != "1"

    def limit(self, **body):
        self.config = self.configure(expected_revision=self.config["revision"], **body)
        return self.config

    def guest(self):
        return self.session()["session_token"]

    def refused(self, response):
        self.assertEqual(response.status_code, 429, response.text)
        self.assertEqual(response.json()["error"]["code"], "widget_daily_limit")

    def today(self):
        return self.client.get(self.widget_path, headers=self.headers).json()["today"]

    def test_new_widget_defaults_and_admin_validation(self):
        self.assertEqual((self.config["daily_message_limit"], self.config["daily_cost_limit_micro"]), (500, None))
        self.assertEqual(self.config["today"]["messages"], 0)
        for bad in ({"daily_message_limit": 0}, {"daily_message_limit": 1_000_001}, {"daily_message_limit": "5"},
                    {"daily_cost_limit_micro": 0}):
            response = self.client.patch(self.widget_path, headers=self.headers, json={"expected_revision": self.config["revision"], **bad})
            self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.limit(daily_cost_limit_micro=900)["daily_cost_limit_micro"], 900)
        self.assertEqual(self.limit(theme={"name": "Nour"})["daily_cost_limit_micro"], 900)  # omitted keeps it
        cleared = self.limit(daily_message_limit=None, daily_cost_limit_micro=None)  # explicit null removes caps
        self.assertEqual((cleared["daily_message_limit"], cleared["daily_cost_limit_micro"]), (None, None))
        user, editor, _, _ = self.account("budget-editor")
        self.sql(f"INSERT INTO memberships(org_id,user_id,role) VALUES ('{self.org}','{user}','EDITOR')")
        denied = self.client.patch(self.widget_path, headers={"Authorization": "Bearer " + editor},
                                   json={"expected_revision": cleared["revision"], "daily_message_limit": 1})
        self.assertEqual(denied.status_code, 403)

    def test_message_cap_refuses_before_model_and_replays_do_not_spend(self):
        self.limit(daily_message_limit=2)
        token = self.guest()
        first = self.ask(token, "m1")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(self.ask(token, "m1").json(), first.json())  # replay: no new spend
        self.assertEqual(self.ask(token, "m2").status_code, 200)
        events = self.sql("SELECT count(*) FROM usage_events")
        self.refused(self.ask(token, "m3"))
        self.assertEqual(self.model.ainvoke.await_count, 2)
        self.assertEqual(self.sql("SELECT count(*) FROM usage_events"), events)
        self.assertEqual(self.today()["messages"], 2)
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), "4")  # nothing persisted for the refused turn

    def test_cost_cap_uses_reserved_maximum_then_settles_actual_cost(self):
        reserved = self.limits["max_request_cost_micro"]
        self.assertGreater(reserved, 0)
        self.limit(daily_message_limit=None, daily_cost_limit_micro=reserved - 1)
        token = self.guest()
        self.refused(self.ask(token, "c1"))
        self.model.ainvoke.assert_not_called()
        self.limit(daily_cost_limit_micro=reserved * 10)
        token = self.guest()
        self.assertEqual(self.ask(token, "c2").status_code, 200)
        actual = int(self.sql("SELECT coalesce(sum(estimated_cost_micro),0) FROM usage_events"))
        self.assertEqual(self.today()["cost_micro"], actual)  # reservation released down to the actual estimate
        self.assertLess(actual, reserved)

    def test_usage_survives_edits_disable_enable_and_redis_loss(self):
        self.limit(daily_message_limit=1)
        self.assertEqual(self.ask(self.guest(), "s1").status_code, 200)
        self.limit(theme={"name": "Renamed"}, citations="none")
        self.limit(enabled=False)
        self.limit(enabled=True)
        client = Redis.from_url(self.settings.REDIS_CONTROL_URL.get_secret_value())
        try:
            client.flushdb()  # this test owns an isolated disposable Redis
        finally:
            client.close()
        self.refused(self.ask(self.guest(), "s2"))
        self.assertEqual(self.model.ainvoke.await_count, 1)

    def test_new_utc_day_starts_fresh_and_org_limits_still_apply(self):
        self.limit(daily_message_limit=1)
        self.assertEqual(self.ask(self.guest(), "d1").status_code, 200)
        self.refused(self.ask(self.guest(), "d2"))
        self.sql("UPDATE widget_usage_days SET day = day - 1")  # yesterday's usage
        self.assertEqual(self.ask(self.guest(), "d3").status_code, 200)
        self.assertEqual(self.sql("SELECT string_agg(messages::text, ',' ORDER BY day) FROM widget_usage_days"), "1,1")
        # The org cap is enforced too, and a message it refuses is not counted against the widget.
        self.sql("UPDATE widget_usage_days SET day = day - 2")
        self.set_policy(enabled=False)
        refused = self.ask(self.guest(), "d4")
        self.assertEqual((refused.status_code, refused.json()["error"]["code"]), (429, "quota_disabled"))
        self.assertEqual(self.today()["messages"], 0)

    def test_concurrent_messages_cannot_exceed_the_cap(self):
        self.limit(daily_message_limit=1)
        tokens = [self.guest(), self.guest()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda pair: self.ask(pair[0], pair[1]), zip(tokens, ("p1", "p2"))))
        self.assertEqual(sorted(r.status_code for r in replies), [200, 429])
        self.assertEqual(self.model.ainvoke.await_count, 1)
        self.assertEqual(self.today()["messages"], 1)


def load_tests(loader, tests, pattern):
    names = sorted(name for name in vars(WidgetBudgetTests) if name.startswith("test_"))
    return unittest.TestSuite(WidgetBudgetTests(name) for name in names)
