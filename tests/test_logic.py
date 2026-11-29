"""regression tests for audiocards_addon/logic.py

anki_interface (Anki collection access) and api (AudioCards HTTP API) are mocked out,
so these tests don't need a running Anki or network access.

run from the repository root:
    python -m unittest discover -s tests -t . -v
"""
import sys
import types
import unittest
from unittest import mock

# skip GUI / sentry / logging setup in audiocards_addon/__init__.py
sys._pytest_mode = True

# logic imports anki_interface and dialogs, which pull in aqt / Qt. install lightweight
# stand-ins before importing logic; each test patches logic.anki_interface with a fresh mock.
for _module_name in ['audiocards_addon.anki_interface', 'audiocards_addon.dialogs']:
    sys.modules.setdefault(_module_name, types.ModuleType(_module_name))

from audiocards_addon import logic
from audiocards_addon import api
from audiocards_addon import constants


def make_deck_subset(id='subset-1', deck='deck-1', deck_name='Cantonese', anki_deck_id=1001, anki_due_cards=True, anki_card_filter=None):
    return api.DeckSubset(
        id=id,
        deck=deck,
        deck_name=deck_name,
        anki_deck_id=anki_deck_id,
        name=f'{deck_name} due',
        anki_due_cards=anki_due_cards,
        anki_card_filter=anki_card_filter,
        anki_static_cards=False,
    )


class FakeCardFormat:
    """stands in for anki_interface.CardFormat"""
    def __init__(self, note_type_id, card_ord):
        self.note_type_id = note_type_id
        self.card_ord = card_ord


def fake_iterate_card_data_slices(card_ids, card_format_map, max_items):
    for i in range(0, len(card_ids), max_items):
        yield [{'anki_card_id': card_id} for card_id in card_ids[i:i + max_items]]


class LogicTestBase(unittest.TestCase):
    def setUp(self):
        # mock anki_interface
        self.anki = mock.MagicMock(name='anki_interface')
        self.anki.get_api_key.return_value = 'test-api-key'
        self.anki.get_deck_map.return_value = {}
        self.anki.find_due_card_ids.return_value = []
        self.anki.find_filtered_card_ids.return_value = []
        self.anki.get_card_format_map.return_value = {}
        self.anki.iterate_unkown_card_formats.return_value = iter([])
        self.anki.iterate_card_data_slices.side_effect = fake_iterate_card_data_slices
        patcher = mock.patch.object(logic, 'anki_interface', self.anki)
        patcher.start()
        self.addCleanup(patcher.stop)

        # mock the API client class, keep the real dataclasses / constants from api
        self.api_instance = mock.MagicMock(name='AudioCardsAPI()')
        self.api_instance.list_deck_subsets.return_value = []
        self.api_instance.list_deck_card_formats.return_value = []
        self.api_class = mock.MagicMock(name='AudioCardsAPI', return_value=self.api_instance)
        self.api_class.UPDATE_MAX_CARD_NUM = api.AudioCardsAPI.UPDATE_MAX_CARD_NUM
        patcher = mock.patch.object(api, 'AudioCardsAPI', self.api_class)
        patcher.start()
        self.addCleanup(patcher.stop)

    def setup_decks(self, decks):
        """decks: list of (deck_subset, card_ids)"""
        self.api_instance.list_deck_subsets.return_value = [d for d, _ in decks]
        self.anki.get_deck_map.return_value = {d.anki_deck_id: d.deck_name for d, _ in decks}
        card_ids_by_name = {d.deck_name: list(ids) for d, ids in decks}
        self.anki.find_due_card_ids.side_effect = lambda deck_name: card_ids_by_name[deck_name]

    def uploaded_card_ids(self):
        result = []
        for c in self.api_instance.create_update_cards.call_args_list:
            result.extend(card['anki_card_id'] for card in c.args[2])
        return result

    def deck_update_statuses(self):
        return [c.args[0] for c in self.api_instance.deck_update.call_args_list]


class TestPlanSync(LogicTestBase):
    def test_uses_api_key_from_config(self):
        logic.plan_sync()
        self.api_class.assert_called_once_with('test-api-key')

    def test_no_deck_subsets(self):
        plan = logic.plan_sync()
        self.assertEqual(plan.deck_plans, [])
        self.assertEqual(plan.total_cards, 0)
        self.assertIs(plan.audiocards_api, self.api_instance)

    def test_counts_cards_across_decks(self):
        subset_1 = make_deck_subset(id='s1', deck_name='Cantonese', anki_deck_id=1)
        subset_2 = make_deck_subset(id='s2', deck_name='French', anki_deck_id=2)
        self.setup_decks([(subset_1, range(0, 30)), (subset_2, range(100, 150))])

        plan = logic.plan_sync()

        self.assertEqual([p.deck_name for p in plan.deck_plans], ['Cantonese', 'French'])
        self.assertEqual([p.deck_subset for p in plan.deck_plans], [subset_1, subset_2])
        self.assertEqual(plan.total_cards, 80)
        self.anki.find_due_card_ids.assert_has_calls([mock.call('Cantonese'), mock.call('French')])

    def test_skips_deck_missing_from_anki(self):
        present = make_deck_subset(id='s1', deck_name='Cantonese', anki_deck_id=1)
        missing = make_deck_subset(id='s2', deck_name='Deleted', anki_deck_id=999)
        self.api_instance.list_deck_subsets.return_value = [present, missing]
        self.anki.get_deck_map.return_value = {1: 'Cantonese'}
        self.anki.find_due_card_ids.side_effect = lambda deck_name: [1, 2, 3]

        plan = logic.plan_sync()

        self.assertEqual([p.deck_name for p in plan.deck_plans], ['Cantonese'])
        self.anki.find_due_card_ids.assert_called_once_with('Cantonese')

    def test_uses_local_deck_name(self):
        # deck renamed in anki: the local name is what we must query with
        subset = make_deck_subset(deck_name='Old Name', anki_deck_id=1)
        self.api_instance.list_deck_subsets.return_value = [subset]
        self.anki.get_deck_map.return_value = {1: 'New Name'}
        self.anki.find_due_card_ids.return_value = [1]

        plan = logic.plan_sync()

        self.assertEqual(plan.deck_plans[0].deck_name, 'New Name')
        self.anki.find_due_card_ids.assert_called_once_with('New Name')

    def test_due_cards_deck_does_not_use_filter(self):
        subset = make_deck_subset(anki_due_cards=True, anki_card_filter='tag:ignored')
        self.setup_decks([(subset, [1, 2])])

        plan = logic.plan_sync()

        self.assertEqual(plan.deck_plans[0].card_ids, [1, 2])
        self.anki.find_filtered_card_ids.assert_not_called()

    def test_card_filter_deck(self):
        subset = make_deck_subset(deck_name='Cantonese', anki_due_cards=False, anki_card_filter='tag:verbs')
        self.api_instance.list_deck_subsets.return_value = [subset]
        self.anki.get_deck_map.return_value = {subset.anki_deck_id: 'Cantonese'}
        self.anki.find_filtered_card_ids.return_value = [11, 12, 13]

        plan = logic.plan_sync()

        self.anki.find_filtered_card_ids.assert_called_once_with('Cantonese', 'tag:verbs')
        self.anki.find_due_card_ids.assert_not_called()
        self.assertEqual(plan.deck_plans[0].card_ids, [11, 12, 13])
        self.assertIs(plan.deck_plans[0].deck_subset, subset)

    def test_card_filter_is_stripped(self):
        subset = make_deck_subset(anki_due_cards=False, anki_card_filter='  is:new  ')
        self.api_instance.list_deck_subsets.return_value = [subset]
        self.anki.get_deck_map.return_value = {subset.anki_deck_id: 'Cantonese'}

        logic.plan_sync()

        self.anki.find_filtered_card_ids.assert_called_once_with('Cantonese', 'is:new')

    def test_mixed_due_and_filter_decks(self):
        due = make_deck_subset(id='s-due', deck_name='Due', anki_deck_id=1, anki_due_cards=True)
        filtered = make_deck_subset(id='s-filter', deck_name='Filtered', anki_deck_id=2,
                                    anki_due_cards=False, anki_card_filter='rated:7')
        self.api_instance.list_deck_subsets.return_value = [due, filtered]
        self.anki.get_deck_map.return_value = {1: 'Due', 2: 'Filtered'}
        self.anki.find_due_card_ids.side_effect = lambda deck_name: [1, 2]
        self.anki.find_filtered_card_ids.side_effect = lambda deck_name, card_filter: [100, 101, 102]

        plan = logic.plan_sync()

        self.assertEqual([(p.deck_name, p.card_ids) for p in plan.deck_plans],
                         [('Due', [1, 2]), ('Filtered', [100, 101, 102])])
        self.assertEqual(plan.total_cards, 5)

    def test_skips_deck_without_due_cards_or_filter(self):
        for card_filter in [None, '', '   ']:
            with self.subTest(card_filter=card_filter):
                subset = make_deck_subset(anki_due_cards=False, anki_card_filter=card_filter)
                self.api_instance.list_deck_subsets.return_value = [subset]
                self.anki.get_deck_map.return_value = {subset.anki_deck_id: 'Cantonese'}

                plan = logic.plan_sync()

                self.assertEqual(plan.deck_plans, [])
                self.anki.find_due_card_ids.assert_not_called()
                self.anki.find_filtered_card_ids.assert_not_called()

    def test_plan_does_not_upload_or_signal(self):
        self.setup_decks([(make_deck_subset(), range(10))])
        logic.plan_sync()
        self.api_instance.deck_update.assert_not_called()
        self.api_instance.create_update_cards.assert_not_called()
        self.api_instance.create_deck_card_format.assert_not_called()

    def test_cancel_during_planning_stops_counting(self):
        subset_1 = make_deck_subset(id='s1', deck_name='A', anki_deck_id=1)
        subset_2 = make_deck_subset(id='s2', deck_name='B', anki_deck_id=2)
        self.setup_decks([(subset_1, [1]), (subset_2, [2])])
        cancelled = {'value': False}

        def find_due_card_ids(deck_name):
            cancelled['value'] = True
            return [1]
        self.anki.find_due_card_ids.side_effect = find_due_card_ids

        plan = logic.plan_sync(is_cancelled=lambda: cancelled['value'])

        self.anki.find_due_card_ids.assert_called_once_with('A')
        self.assertEqual(len(plan.deck_plans), 1)

    def test_progress_callback(self):
        self.setup_decks([(make_deck_subset(deck_name='Cantonese'), [1])])
        progress = mock.MagicMock()
        logic.plan_sync(progress)
        messages = [c.args[0] for c in progress.call_args_list]
        self.assertIn('Fetching deck list from AudioCards...', messages)
        self.assertIn('Cantonese: counting cards...', messages)


class TestConfirmation(LogicTestBase):
    THRESHOLD = constants.SYNC_CONFIRMATION_CARD_THRESHOLD

    def make_deck_plan(self, deck_name, card_count):
        return logic.DeckSyncPlan(deck_subset=make_deck_subset(id=deck_name, deck_name=deck_name),
                                  deck_name=deck_name, card_ids=list(range(card_count)))

    def make_plan(self, *deck_plans):
        return logic.SyncPlan(audiocards_api=self.api_instance, deck_plans=list(deck_plans))

    def test_threshold_constant(self):
        self.assertEqual(constants.SYNC_CONFIRMATION_CARD_THRESHOLD, 3000)

    def test_at_threshold_no_confirmation(self):
        self.assertFalse(logic.requires_confirmation(self.make_deck_plan('A', self.THRESHOLD)))

    def test_above_threshold_requires_confirmation(self):
        self.assertTrue(logic.requires_confirmation(self.make_deck_plan('A', self.THRESHOLD + 1)))

    def test_threshold_is_per_deck_not_total(self):
        # two decks just under the threshold: total is above it, but no deck needs confirmation
        small_1 = self.make_deck_plan('A', self.THRESHOLD)
        small_2 = self.make_deck_plan('B', self.THRESHOLD)
        confirm = mock.MagicMock()

        confirmed = logic.confirm_decks(self.make_plan(small_1, small_2), confirm)

        confirm.assert_not_called()
        self.assertEqual(confirmed.deck_plans, [small_1, small_2])

    def test_asks_only_for_large_decks_with_deck_info(self):
        small = self.make_deck_plan('Small', 10)
        large_1 = self.make_deck_plan('Large 1', self.THRESHOLD + 1)
        large_2 = self.make_deck_plan('Large 2', self.THRESHOLD + 500)
        confirm = mock.MagicMock(return_value=True)

        confirmed = logic.confirm_decks(self.make_plan(small, large_1, large_2), confirm)

        # each large deck is asked about individually, so the dialog can name the deck and its card count
        self.assertEqual(confirm.call_args_list, [mock.call(large_1), mock.call(large_2)])
        self.assertEqual(confirmed.deck_plans, [small, large_1, large_2])
        self.assertIs(confirmed.audiocards_api, self.api_instance)

    def test_declined_deck_is_skipped_others_kept(self):
        small = self.make_deck_plan('Small', 10)
        declined = self.make_deck_plan('Declined', self.THRESHOLD + 1)
        accepted = self.make_deck_plan('Accepted', self.THRESHOLD + 1)
        confirm = lambda deck_plan: deck_plan.deck_name == 'Accepted'

        confirmed = logic.confirm_decks(self.make_plan(small, declined, accepted), confirm)

        self.assertEqual([p.deck_name for p in confirmed.deck_plans], ['Small', 'Accepted'])

    def test_all_declined(self):
        plan = self.make_plan(self.make_deck_plan('A', self.THRESHOLD + 1))
        confirmed = logic.confirm_decks(plan, lambda deck_plan: False)
        self.assertEqual(confirmed.deck_plans, [])
        # original plan untouched
        self.assertEqual(len(plan.deck_plans), 1)

    def test_large_card_filter_deck_requires_confirmation(self):
        subset = make_deck_subset(deck_name='Big Filter', anki_due_cards=False, anki_card_filter='deck:*')
        self.api_instance.list_deck_subsets.return_value = [subset]
        self.anki.get_deck_map.return_value = {subset.anki_deck_id: 'Big Filter'}
        self.anki.find_filtered_card_ids.return_value = list(range(self.THRESHOLD + 1))
        confirm = mock.MagicMock(return_value=False)

        confirmed = logic.confirm_decks(logic.plan_sync(), confirm)

        confirm.assert_called_once()
        self.assertEqual(confirm.call_args.args[0].deck_name, 'Big Filter')
        self.assertEqual(confirmed.deck_plans, [])

    def test_declined_deck_is_not_uploaded(self):
        small = make_deck_subset(id='s-small', deck_name='Small', anki_deck_id=1)
        large = make_deck_subset(id='s-large', deck_name='Large', anki_deck_id=2)
        self.setup_decks([(small, range(5)), (large, range(self.THRESHOLD + 1))])
        plan = logic.plan_sync()

        confirmed = logic.confirm_decks(plan, lambda deck_plan: False)
        result = logic.run_sync(confirmed)

        self.assertEqual(result.cards_uploaded, 5)
        subset_ids = {c.args[0] for c in self.api_instance.create_update_cards.call_args_list}
        self.assertEqual(subset_ids, {'s-small'})
        self.api_instance.list_deck_card_formats.assert_called_with(small.deck)


class TestRunSync(LogicTestBase):
    def plan_and_run(self, decks, **kwargs):
        self.setup_decks(decks)
        plan = logic.plan_sync()
        return logic.run_sync(plan, **kwargs)

    def test_uploads_all_cards_in_batches(self):
        subset = make_deck_subset(id='subset-xyz')
        result = self.plan_and_run([(subset, range(250))])

        self.assertFalse(result.cancelled)
        self.assertEqual(result.cards_uploaded, 250)
        batch_sizes = [len(c.args[2]) for c in self.api_instance.create_update_cards.call_args_list]
        self.assertEqual(batch_sizes, [100, 100, 50])
        self.assertEqual(self.uploaded_card_ids(), list(range(250)))
        for c in self.api_instance.create_update_cards.call_args_list:
            self.assertEqual(c.args[0], 'subset-xyz')

    def test_status_sequence(self):
        self.plan_and_run([(make_deck_subset(), range(5))])
        self.assertEqual(self.deck_update_statuses(), [api.DeckUpdateStatus.IN_PROGRESS, api.DeckUpdateStatus.DONE])

    def test_same_update_version_everywhere(self):
        subset_1 = make_deck_subset(id='s1', deck_name='A', anki_deck_id=1)
        subset_2 = make_deck_subset(id='s2', deck_name='B', anki_deck_id=2)
        self.plan_and_run([(subset_1, range(150)), (subset_2, range(10))])

        versions = {c.args[1] for c in self.api_instance.deck_update.call_args_list}
        versions |= {c.args[1] for c in self.api_instance.create_update_cards.call_args_list}
        self.assertEqual(len(versions), 1)
        self.assertIsInstance(versions.pop(), int)

    def test_multiple_decks(self):
        subset_1 = make_deck_subset(id='s1', deck='d1', deck_name='A', anki_deck_id=1)
        subset_2 = make_deck_subset(id='s2', deck='d2', deck_name='B', anki_deck_id=2)
        result = self.plan_and_run([(subset_1, range(0, 3)), (subset_2, range(10, 12))])

        self.assertEqual(result.cards_uploaded, 5)
        subset_ids = [c.args[0] for c in self.api_instance.create_update_cards.call_args_list]
        self.assertEqual(subset_ids, ['s1', 's2'])
        self.api_instance.list_deck_card_formats.assert_any_call('d1')
        self.api_instance.list_deck_card_formats.assert_any_call('d2')

    def test_deck_with_no_cards(self):
        result = self.plan_and_run([(make_deck_subset(), [])])
        self.assertEqual(result.cards_uploaded, 0)
        self.api_instance.create_update_cards.assert_not_called()
        self.assertEqual(self.deck_update_statuses(), [api.DeckUpdateStatus.IN_PROGRESS, api.DeckUpdateStatus.DONE])

    def test_uploads_planned_card_ids(self):
        # the cards uploaded are the ones counted (and confirmed by the user) during planning
        self.setup_decks([(make_deck_subset(), [7, 8, 9])])
        plan = logic.plan_sync()
        self.anki.find_due_card_ids.side_effect = AssertionError('should not re-query due cards')
        logic.run_sync(plan)
        self.assertEqual(self.uploaded_card_ids(), [7, 8, 9])

    def test_unknown_card_format_is_registered(self):
        subset = make_deck_subset(deck='deck-abc', deck_name='Cantonese')
        unknown = FakeCardFormat(note_type_id=555, card_ord=1)
        self.anki.iterate_unkown_card_formats.return_value = iter([unknown])
        self.anki.get_card_templates.return_value = ('Card 2', '{{Front}}', '{{Back}}')
        self.anki.get_card_samples.return_value = [{'Front': 'a', 'Back': 'b'}]
        initial_formats = []
        refreshed_formats = [api.DeckCardFormat(id='fmt-1', anki_note_type_id=555, anki_card_ord=1, template_name='Card 2')]
        self.api_instance.list_deck_card_formats.side_effect = [initial_formats, refreshed_formats]
        self.anki.get_card_format_map.side_effect = lambda formats: {'map_of': len(formats)}

        self.plan_and_run([(subset, [1])])

        # format discovery runs on exactly the cards being uploaded
        self.anki.iterate_unkown_card_formats.assert_called_once_with([1], {'map_of': 0})
        self.anki.get_card_templates.assert_called_once_with(unknown)
        self.anki.get_card_samples.assert_called_once_with('Cantonese', unknown)
        self.api_instance.create_deck_card_format.assert_called_once_with(api.NewCardFormat(
            deck='deck-abc',
            anki_note_type_id=555,
            anki_card_ord=1,
            template_name='Card 2',
            front_card_template='{{Front}}',
            back_card_template='{{Back}}',
            field_samples=[{'Front': 'a', 'Back': 'b'}],
        ))
        # cards are built with the refreshed card format map
        self.anki.iterate_card_data_slices.assert_called_once_with(
            [1], {'map_of': 1}, api.AudioCardsAPI.UPDATE_MAX_CARD_NUM)

    def test_card_filter_deck_uploads_filtered_cards(self):
        subset = make_deck_subset(id='s-filter', deck_name='Cantonese', anki_due_cards=False, anki_card_filter='tag:verbs')
        self.api_instance.list_deck_subsets.return_value = [subset]
        self.anki.get_deck_map.return_value = {subset.anki_deck_id: 'Cantonese'}
        self.anki.find_filtered_card_ids.return_value = list(range(1000, 1150))

        result = logic.run_sync(logic.plan_sync())

        self.assertFalse(result.cancelled)
        self.assertEqual(result.cards_uploaded, 150)
        self.assertEqual(self.uploaded_card_ids(), list(range(1000, 1150)))
        self.anki.iterate_unkown_card_formats.assert_called_once_with(list(range(1000, 1150)), mock.ANY)
        self.assertEqual(self.deck_update_statuses(), [api.DeckUpdateStatus.IN_PROGRESS, api.DeckUpdateStatus.DONE])

    def test_no_unknown_formats(self):
        self.plan_and_run([(make_deck_subset(), [1])])
        self.api_instance.create_deck_card_format.assert_not_called()

    def test_error_reports_error_status_and_reraises(self):
        self.api_instance.create_update_cards.side_effect = RuntimeError('server exploded')
        with self.assertRaises(RuntimeError):
            self.plan_and_run([(make_deck_subset(), range(5))])
        self.assertEqual(self.deck_update_statuses(), [api.DeckUpdateStatus.IN_PROGRESS, api.DeckUpdateStatus.ERROR])
        self.assertEqual(self.api_instance.deck_update.call_args_list[-1].args[2], 'server exploded')

    def test_error_in_anki_interface(self):
        self.anki.iterate_card_data_slices.side_effect = KeyError('missing format')
        with self.assertRaises(KeyError):
            self.plan_and_run([(make_deck_subset(), range(5))])
        self.assertEqual(self.deck_update_statuses()[-1], api.DeckUpdateStatus.ERROR)

    def test_error_reporting_failure_preserves_upload_error(self):
        upload_error = api.requests.exceptions.Timeout('upload timed out')
        self.api_instance.create_update_cards.side_effect = upload_error
        self.api_instance.deck_update.side_effect = [None, api.requests.exceptions.Timeout('status update timed out')]

        with mock.patch.object(logic, 'logger') as logger:
            with self.assertRaises(api.requests.exceptions.Timeout) as raised:
                self.plan_and_run([(make_deck_subset(), [1])])

        self.assertIs(raised.exception, upload_error)
        self.assertEqual(self.deck_update_statuses(), [api.DeckUpdateStatus.IN_PROGRESS, api.DeckUpdateStatus.ERROR])
        logger.exception.assert_called_with('Failed to report sync error to AudioCards')

    def test_progress_callback(self):
        progress = mock.MagicMock()
        self.plan_and_run([(make_deck_subset(deck_name='Cantonese'), range(150))], progress_callback=progress)
        messages = [c.args[0] for c in progress.call_args_list]
        self.assertIn('Syncing deck: Cantonese', messages)
        self.assertIn('Cantonese: uploaded 100 / 150 cards...', messages)
        self.assertIn('Cantonese: uploaded 150 / 150 cards...', messages)
        self.assertEqual(messages[-1], 'Finalizing sync with AudioCards...')


class TestRunSyncCancellation(LogicTestBase):
    def test_cancelled_before_start_sends_nothing(self):
        self.setup_decks([(make_deck_subset(), range(10))])
        plan = logic.plan_sync()

        result = logic.run_sync(plan, is_cancelled=lambda: True)

        self.assertTrue(result.cancelled)
        self.assertEqual(result.cards_uploaded, 0)
        self.api_instance.deck_update.assert_not_called()
        self.api_instance.create_update_cards.assert_not_called()

    def test_cancel_mid_upload_stops_after_current_batch(self):
        self.setup_decks([(make_deck_subset(), range(500))])
        plan = logic.plan_sync()
        cancelled = {'value': False}

        def create_update_cards(deck_subset_id, update_version, card_data_list):
            # user presses stop while the second batch is uploading
            if self.api_instance.create_update_cards.call_count == 2:
                cancelled['value'] = True
        self.api_instance.create_update_cards.side_effect = create_update_cards

        result = logic.run_sync(plan, is_cancelled=lambda: cancelled['value'])

        self.assertTrue(result.cancelled)
        self.assertEqual(result.cards_uploaded, 200)
        self.assertEqual(self.api_instance.create_update_cards.call_count, 2)
        self.assertEqual(self.deck_update_statuses(), [api.DeckUpdateStatus.IN_PROGRESS, api.DeckUpdateStatus.ERROR])
        self.assertEqual(self.api_instance.deck_update.call_args_list[-1].args[2], logic.SYNC_CANCELLED_MESSAGE)

    def test_cancel_between_decks(self):
        subset_1 = make_deck_subset(id='s1', deck_name='A', anki_deck_id=1)
        subset_2 = make_deck_subset(id='s2', deck_name='B', anki_deck_id=2)
        self.setup_decks([(subset_1, range(50)), (subset_2, range(50))])
        plan = logic.plan_sync()
        cancelled = {'value': False}

        def create_update_cards(deck_subset_id, update_version, card_data_list):
            cancelled['value'] = True
        self.api_instance.create_update_cards.side_effect = create_update_cards

        result = logic.run_sync(plan, is_cancelled=lambda: cancelled['value'])

        self.assertTrue(result.cancelled)
        self.assertEqual(result.cards_uploaded, 50)
        subset_ids = [c.args[0] for c in self.api_instance.create_update_cards.call_args_list]
        self.assertEqual(subset_ids, ['s1'])
        self.assertNotIn(api.DeckUpdateStatus.DONE, self.deck_update_statuses())

    def test_cancel_during_card_format_registration(self):
        formats = [FakeCardFormat(1, 0), FakeCardFormat(2, 0)]
        self.anki.iterate_unkown_card_formats.return_value = iter(formats)
        self.anki.get_card_templates.return_value = ('Card 1', 'q', 'a')
        self.anki.get_card_samples.return_value = []
        self.setup_decks([(make_deck_subset(), range(10))])
        plan = logic.plan_sync()
        cancelled = {'value': False}

        def create_deck_card_format(new_card_format):
            cancelled['value'] = True
        self.api_instance.create_deck_card_format.side_effect = create_deck_card_format

        result = logic.run_sync(plan, is_cancelled=lambda: cancelled['value'])

        self.assertTrue(result.cancelled)
        self.api_instance.create_deck_card_format.assert_called_once()
        self.api_instance.create_update_cards.assert_not_called()
        self.assertEqual(self.deck_update_statuses()[-1], api.DeckUpdateStatus.ERROR)

    def test_cancel_after_last_batch_does_not_report_done(self):
        self.setup_decks([(make_deck_subset(), range(100))])
        plan = logic.plan_sync()
        cancelled = {'value': False}

        def create_update_cards(deck_subset_id, update_version, card_data_list):
            cancelled['value'] = True
        self.api_instance.create_update_cards.side_effect = create_update_cards

        result = logic.run_sync(plan, is_cancelled=lambda: cancelled['value'])

        self.assertTrue(result.cancelled)
        self.assertEqual(result.cards_uploaded, 100)
        self.assertEqual(self.deck_update_statuses()[-1], api.DeckUpdateStatus.ERROR)


class TestCreateDeckSubset(LogicTestBase):
    def test_create_deck_subset(self):
        new_deck_subset = api.NewDeckSubset(deck_name='Cantonese', deck_subset_name='Cantonese due',
                                            anki_deck_id=1, anki_due_cards=True)
        self.api_instance.new_deck_subset.return_value = {'id': 'new-subset'}
        progress = mock.MagicMock()

        result = logic.create_deck_subset(new_deck_subset, progress)

        self.assertEqual(result, {'id': 'new-subset'})
        self.api_instance.new_deck_subset.assert_called_once_with(new_deck_subset)
        self.assertTrue(progress.called)


class TestGetNewDeckSubsetFromDialog(LogicTestBase):
    def test_passes_deck_list_to_dialog(self):
        deck_list = [mock.sentinel.deck_1, mock.sentinel.deck_2]
        self.anki.get_deck_list.return_value = deck_list
        dialogs = mock.MagicMock()
        dialogs.create_deck_subset.return_value = mock.sentinel.new_deck_subset
        with mock.patch.object(logic, 'dialogs', dialogs):
            result = logic.get_new_deck_subset_from_dialog()
        dialogs.create_deck_subset.assert_called_once_with(deck_list)
        self.assertIs(result, mock.sentinel.new_deck_subset)


if __name__ == '__main__':
    unittest.main()
