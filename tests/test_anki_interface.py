"""tests for audiocards_addon/anki_interface.py

aqt.mw (the Anki main window / collection) is mocked out, so these tests don't need a running Anki.

run from the repository root:
    python -m unittest discover -s tests -t . -v
"""
import datetime
import sys
import types
import unittest
from unittest import mock

# skip GUI / sentry / logging setup in audiocards_addon/__init__.py
sys._pytest_mode = True

import anki.consts

# test_logic.py may have installed a stand-in module for anki_interface, load the real one
_stub = sys.modules.get('audiocards_addon.anki_interface')
if isinstance(_stub, types.ModuleType) and not hasattr(_stub, 'get_card_due_time_dt'):
    del sys.modules['audiocards_addon.anki_interface']
from audiocards_addon import anki_interface


DAYS_ELAPSED = 1500
# 2026-11-14 12:00:00 UTC
INTRADAY_TIMESTAMP = 1794657600
# first position anki assigns to cards moved into a filtered deck (rslib/src/scheduler/filtered/mod.rs)
FILTERED_POSITION = -100_000


def make_card(card_type, due, odue=0):
    return types.SimpleNamespace(type=card_type, due=due, odue=odue)


class GetCardDueTimeTests(unittest.TestCase):
    def setUp(self):
        mw = mock.MagicMock(name='mw')
        mw.col._backend.sched_timing_today.return_value = types.SimpleNamespace(days_elapsed=DAYS_ELAPSED)
        patcher = mock.patch.object(anki_interface.aqt, 'mw', mw, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_due_in_days(self, due_time_dt, days):
        expected = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)
        self.assertIsNotNone(due_time_dt.tzinfo)
        self.assertLess(abs((due_time_dt - expected).total_seconds()), 60)

    def assert_due_at_timestamp(self, due_time_dt, timestamp):
        self.assertIsNotNone(due_time_dt.tzinfo)
        self.assertEqual(due_time_dt.timestamp(), timestamp)

    # regular decks

    def test_review_card(self):
        card = make_card(anki.consts.CARD_TYPE_REV, due=DAYS_ELAPSED + 3)
        self.assert_due_in_days(anki_interface.get_card_due_time_dt(card), 3)

    def test_overdue_review_card(self):
        card = make_card(anki.consts.CARD_TYPE_REV, due=DAYS_ELAPSED - 5)
        self.assert_due_in_days(anki_interface.get_card_due_time_dt(card), -5)

    def test_intraday_learning_card(self):
        card = make_card(anki.consts.CARD_TYPE_LRN, due=INTRADAY_TIMESTAMP)
        self.assert_due_at_timestamp(anki_interface.get_card_due_time_dt(card), INTRADAY_TIMESTAMP)

    def test_intraday_relearning_card(self):
        card = make_card(anki.consts.CARD_TYPE_RELEARNING, due=INTRADAY_TIMESTAMP)
        self.assert_due_at_timestamp(anki_interface.get_card_due_time_dt(card), INTRADAY_TIMESTAMP)

    def test_day_learning_card(self):
        # learning step >= 1 day: queue 3, due is a day number, not a timestamp
        card = make_card(anki.consts.CARD_TYPE_LRN, due=DAYS_ELAPSED + 1)
        self.assert_due_in_days(anki_interface.get_card_due_time_dt(card), 1)

    def test_day_relearning_card(self):
        card = make_card(anki.consts.CARD_TYPE_RELEARNING, due=DAYS_ELAPSED + 2)
        self.assert_due_in_days(anki_interface.get_card_due_time_dt(card), 2)

    # filtered decks: due is replaced by a negative position, the real due is in odue

    def test_filtered_deck_review_card(self):
        card = make_card(anki.consts.CARD_TYPE_REV, due=FILTERED_POSITION, odue=DAYS_ELAPSED + 1)
        self.assert_due_in_days(anki_interface.get_card_due_time_dt(card), 1)

    def test_filtered_deck_intraday_learning_card(self):
        # this is the case which raised OSError [Errno 22] on Windows
        card = make_card(anki.consts.CARD_TYPE_LRN, due=FILTERED_POSITION + 7, odue=INTRADAY_TIMESTAMP)
        self.assert_due_at_timestamp(anki_interface.get_card_due_time_dt(card), INTRADAY_TIMESTAMP)

    def test_filtered_deck_intraday_relearning_card(self):
        card = make_card(anki.consts.CARD_TYPE_RELEARNING, due=FILTERED_POSITION + 8, odue=INTRADAY_TIMESTAMP)
        self.assert_due_at_timestamp(anki_interface.get_card_due_time_dt(card), INTRADAY_TIMESTAMP)

    def test_filtered_deck_day_learning_card(self):
        card = make_card(anki.consts.CARD_TYPE_LRN, due=FILTERED_POSITION + 9, odue=DAYS_ELAPSED)
        self.assert_due_in_days(anki_interface.get_card_due_time_dt(card), 0)

    def test_filtered_deck_never_calls_fromtimestamp_with_position(self):
        # windows rejects negative timestamps; make sure the position is never used as one
        card = make_card(anki.consts.CARD_TYPE_LRN, due=FILTERED_POSITION, odue=INTRADAY_TIMESTAMP)
        real_datetime = datetime.datetime
        with mock.patch.object(anki_interface.datetime, 'datetime', wraps=real_datetime) as dt:
            dt.now = real_datetime.now
            anki_interface.get_card_due_time_dt(card)
            for call in dt.fromtimestamp.call_args_list:
                self.assertGreater(call.args[0], 0)

    # other

    def test_new_card_raises(self):
        card = make_card(anki.consts.CARD_TYPE_NEW, due=42)
        with self.assertRaises(Exception):
            anki_interface.get_card_due_time_dt(card)

    def test_learning_and_review_due_times_are_both_utc(self):
        lrn = anki_interface.get_card_due_time_dt(make_card(anki.consts.CARD_TYPE_LRN, due=INTRADAY_TIMESTAMP))
        rev = anki_interface.get_card_due_time_dt(make_card(anki.consts.CARD_TYPE_REV, due=DAYS_ELAPSED))
        self.assertEqual(lrn.utcoffset(), datetime.timedelta(0))
        self.assertEqual(rev.utcoffset(), datetime.timedelta(0))


if __name__ == '__main__':
    unittest.main()
