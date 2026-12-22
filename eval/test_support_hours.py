"""EXT-03.D working hours and away message. Unit tests run anywhere; integration needs MR22_INTEGRATION=1."""
import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from pydantic import ValidationError

from services.support_hours import AWAY, SupportSettingsBody, away_text, is_open

# Monday 2026-12-21 10:30 in Cairo (UTC+2) is 08:30 UTC.
MONDAY_MORNING = datetime(2026, 12, 21, 8, 30, tzinfo=timezone.utc)


def row(**changes):
    values = dict(hours_enabled=True, timezone="Africa/Cairo", weekly={"mon": [{"open": "09:00", "close": "17:00"}]},
                  away_message_ar=None, away_message_en=None, overdue_minutes=15)
    values.update(changes)
    return SimpleNamespace(**values)


class HoursTests(unittest.TestCase):
    def test_open_follows_local_time_days_and_periods(self):
        self.assertTrue(is_open(None, MONDAY_MORNING))  # nothing configured: always open
        self.assertTrue(is_open(row(hours_enabled=False, weekly={}), MONDAY_MORNING))
        self.assertTrue(is_open(row(), MONDAY_MORNING))
        self.assertFalse(is_open(row(timezone="UTC"), MONDAY_MORNING))  # 08:30 UTC is before 09:00 UTC
        self.assertFalse(is_open(row(weekly={"tue": [{"open": "00:00", "close": "24:00"}]}), MONDAY_MORNING))
        self.assertFalse(is_open(row(), datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)))  # 17:00 Cairo: closed
        split = row(weekly={"mon": [{"open": "08:00", "close": "10:00"}, {"open": "10:30", "close": "12:00"}]})
        self.assertTrue(is_open(split, MONDAY_MORNING))
        self.assertTrue(is_open(row(weekly={"mon": [{"open": "10:30", "close": "24:00"}]}), MONDAY_MORNING))

    def test_settings_are_validated(self):
        good = SupportSettingsBody(expected_revision=0, hours_enabled=True, timezone="Africa/Cairo",
            weekly={"sat": [{"open": "09:00", "close": "13:00"}]}, away_message_ar="  ", overdue_minutes=30)
        self.assertIsNone(good.away_message_ar)  # blank means the built-in message
        for bad in ({"timezone": "Mars/Base"}, {"weekly": {"funday": []}},
                    {"weekly": {"mon": [{"open": "17:00", "close": "09:00"}]}},
                    {"weekly": {"mon": [{"open": "09:00", "close": "12:00"}, {"open": "11:00", "close": "13:00"}]}},
                    {"weekly": {"mon": [{"open": "9:00", "close": "12:00"}]}}, {"overdue_minutes": 0},
                    {"away_message_en": "x" * 501}, {"extra": True}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                SupportSettingsBody(expected_revision=0, **bad)

    def test_custom_or_built_in_away_text(self):
        self.assertEqual(away_text(None, "ar"), AWAY["ar"])
        self.assertEqual(away_text(row(away_message_en="Back at 9"), "en"), "Back at 9")
        self.assertEqual(away_text(row(away_message_en="Back at 9"), "ar"), AWAY["ar"])


if os.getenv("MR22_INTEGRATION") == "1":
    import test_handoff
    Base = test_handoff.HandoffTests
else:
    Base = unittest.TestCase


@unittest.skipUnless(os.getenv("MR22_INTEGRATION") == "1", "requires disposable PostgreSQL")
class AwayTests(Base):
    __unittest_skip__ = False

    def setUp(self):
        super().setUp()
        from routes import support_settings
        self.client.app.include_router(support_settings.router)
        self.settings_path = f"/api/v1/organizations/{self.org}/support-settings"
        self.sql("DELETE FROM staff_presence")  # nobody has the dashboard open

    def save(self, headers=None, **body):
        return self.client.put(self.settings_path, headers=headers or self.headers, json={"expected_revision": 0, **body})

    def test_absent_team_gets_the_away_message_once_per_period(self):
        conversation = self.ask("When does the library open?")["conversation_id"]
        handed = self.ask("عايز أكلم موظف", conversation)
        self.assertEqual((handed["status"], handed["answer"]), ("handed_off", AWAY["ar"]))
        self.assertEqual(self.model.ainvoke.await_count, 1)  # no model call for the handoff
        self.assertEqual(self.sql(f"SELECT away_notified_at IS NOT NULL FROM conversations WHERE id = '{conversation}'"), "t")
        self.assertEqual(self.ask("في حد؟", conversation)["status"], "with_staff")  # not repeated right away
        self.sql(f"UPDATE conversations SET away_notified_at = now() - interval '5 hours' WHERE id = '{conversation}'")
        reminder = self.ask("لسه مستني", conversation)
        self.assertEqual((reminder["status"], reminder["answer"]), ("away", AWAY["ar"]))
        self.assertEqual(self.ask("تاني", conversation)["status"], "with_staff")
        self.assertEqual(self.model.ainvoke.await_count, 1)
        self.assertEqual(self.roles(conversation), "user,assistant,user,assistant,user,user,user")

    def test_present_team_in_hours_gets_the_regular_notice_and_closed_hours_the_custom_message(self):
        self.sql(f"INSERT INTO staff_presence (org_id, user_id) VALUES ('{self.org}', '{self.user}')")
        handed = self.ask("عايز أكلم موظف")
        self.assertIn("موظف", handed["answer"])
        self.assertNotEqual(handed["answer"], AWAY["ar"])
        # Closed every day: the custom away message applies even with staff present.
        saved = self.save(hours_enabled=True, timezone="Africa/Cairo", weekly={}, away_message_ar="بنرد من 9 الصبح")
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertFalse(saved.json()["open_now"])
        later = self.ask("عايز أكلم موظف", external_user_id="customer-b")
        self.assertEqual((later["status"], later["answer"]), ("handed_off", "بنرد من 9 الصبح"))
        # A staff-owned conversation never gets away reminders.
        self.sql(f"UPDATE conversations SET handoff_state = 'staff', away_notified_at = NULL "
                 f"WHERE id = '{later['conversation_id']}'")
        self.assertEqual(self.ask("ألو", later["conversation_id"], external_user_id="customer-b")["status"], "with_staff")

    def test_settings_api_is_for_owners_and_admins_with_revisions(self):
        initial = self.client.get(self.settings_path, headers=self.headers).json()
        self.assertEqual((initial["revision"], initial["hours_enabled"], initial["overdue_minutes"], initial["open_now"]),
                         (0, False, 15, True))
        first = self.save(hours_enabled=False, overdue_minutes=20)
        self.assertEqual((first.status_code, first.json()["revision"]), (200, 1), first.text)
        self.assertEqual(self.save(overdue_minutes=25).status_code, 409)  # stale revision
        self.assertEqual(self.save(expected_revision=1, timezone="Nowhere/City").status_code, 422)
        self.assertEqual(self.save(expected_revision=1, overdue_minutes=25).json()["overdue_minutes"], 25)
        for role in ("AGENT", "EDITOR"):
            user, token, _, _ = self.account(role.lower())
            self.client.put(f"/api/v1/organizations/{self.org}/members/{user}", headers=self.headers, json={"role": role})
            headers = {"Authorization": "Bearer " + token}
            with self.subTest(role=role):
                self.assertEqual(self.client.get(self.settings_path, headers=headers).status_code, 403)
                self.assertEqual(self.save(headers, expected_revision=2).status_code, 403)
        _, outsider, _, _ = self.account("outsider")
        self.assertEqual(self.client.get(self.settings_path, headers={"Authorization": "Bearer " + outsider}).status_code, 404)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite(loader.loadTestsFromTestCase(HoursTests))
    if os.getenv("MR22_INTEGRATION") == "1":
        suite.addTests(AwayTests(name) for name in sorted(vars(AwayTests)) if name.startswith("test_"))
    return suite
