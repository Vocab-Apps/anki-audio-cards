import pprint
import datetime
from dataclasses import dataclass, field
from typing import List

from . import anki_interface
from . import api
from . import dialogs
from . import constants

from . import logging_utils

logger = logging_utils.get_child_logger(__name__)

SYNC_CANCELLED_MESSAGE = 'Sync cancelled by user'

def get_api_instance():
    api_key = anki_interface.get_api_key()
    audiocards_api = api.AudioCardsAPI(api_key)
    return audiocards_api    

def _noop_progress(_text: str):
    pass

def _never_cancelled() -> bool:
    return False


class SyncCancelled(Exception):
    """raised internally when the user asks to stop the sync"""
    def __init__(self, cards_uploaded: int = 0):
        super().__init__('sync cancelled')
        # cards uploaded by the interrupted sync_deck call before the stop
        self.cards_uploaded = cards_uploaded


@dataclass
class DeckSyncPlan:
    deck_subset: api.DeckSubset
    deck_name: str
    card_ids: List[int]


@dataclass
class SyncPlan:
    audiocards_api: api.AudioCardsAPI
    deck_plans: List[DeckSyncPlan] = field(default_factory=list)

    @property
    def total_cards(self) -> int:
        return sum(len(deck_plan.card_ids) for deck_plan in self.deck_plans)


@dataclass
class SyncResult:
    cancelled: bool
    cards_uploaded: int


def _check_cancelled(is_cancelled):
    if is_cancelled():
        raise SyncCancelled()


def _report_sync_error(audiocards_api, update_version: int, message: str):
    # Reporting can fail during the same outage. Preserve the original error or cancellation result.
    try:
        audiocards_api.deck_update(api.DeckUpdateStatus.ERROR, update_version, message)
    except Exception:
        logger.exception('Failed to report sync error to AudioCards')



def plan_sync(progress_callback=None, is_cancelled=None) -> SyncPlan:
    """figure out which decks and cards will be synced, without uploading anything.
    the caller can inspect plan.total_cards and ask the user for confirmation before calling run_sync."""
    progress_callback = progress_callback or _noop_progress
    is_cancelled = is_cancelled or _never_cancelled

    # first, query the audiocards api for the list of decks
    progress_callback('Fetching deck list...')
    audiocards_api = get_api_instance()
    plan = SyncPlan(audiocards_api=audiocards_api)
    if is_cancelled():
        return plan

    deck_subset_list: List[api.DeckSubset] = audiocards_api.list_deck_subsets()
    logger.info(f'retrieved deck subset list: {pprint.pformat(deck_subset_list)}')

    # The profile may have closed while the request was in flight.
    if is_cancelled():
        return plan

    deck_map = anki_interface.get_deck_map()
    for deck_subset in deck_subset_list:
        if is_cancelled():
            break
        anki_deck_id = deck_subset.anki_deck_id
        if anki_deck_id not in deck_map:
            logger.info(f'anki deck {anki_deck_id} not found locally, skipping deck subset: {deck_subset}')
            continue
        deck_name = deck_map[anki_deck_id]
        if deck_subset.anki_due_cards:
            logger.info(f'deck {deck_name}: configured to sync due cards')
            progress_callback(f'{deck_name}: counting cards...')
            card_ids = anki_interface.find_due_card_ids(deck_name)
        elif deck_subset.anki_card_filter and deck_subset.anki_card_filter.strip():
            card_filter = deck_subset.anki_card_filter.strip()
            logger.info(f'deck {deck_name}: configured to sync cards matching filter [{card_filter}]')
            progress_callback(f'{deck_name}: counting cards...')
            card_ids = anki_interface.find_filtered_card_ids(deck_name, card_filter)
        else:
            logger.warning(f'deck subset has neither due cards nor a card filter configured, skipping: {deck_subset}')
            continue
        logger.info(f'deck {deck_name}: {len(card_ids)} cards to sync')
        plan.deck_plans.append(DeckSyncPlan(deck_subset=deck_subset, deck_name=deck_name, card_ids=card_ids))

    return plan


def requires_confirmation(deck_plan: DeckSyncPlan) -> bool:
    return len(deck_plan.card_ids) > constants.SYNC_CONFIRMATION_CARD_THRESHOLD


def confirm_decks(plan: SyncPlan, confirm_deck_fn) -> SyncPlan:
    """ask confirm_deck_fn(deck_plan) -> bool for every deck with too many cards,
    returns a plan containing only the decks which don't need confirmation or were accepted."""
    accepted_deck_plans = []
    for deck_plan in plan.deck_plans:
        if requires_confirmation(deck_plan) and not confirm_deck_fn(deck_plan):
            logger.info(f'user declined to sync deck {deck_plan.deck_name} ({len(deck_plan.card_ids)} cards)')
            continue
        accepted_deck_plans.append(deck_plan)
    return SyncPlan(audiocards_api=plan.audiocards_api, deck_plans=accepted_deck_plans)


def run_sync(plan: SyncPlan, progress_callback=None, is_cancelled=None) -> SyncResult:
    progress_callback = progress_callback or _noop_progress
    is_cancelled = is_cancelled or _never_cancelled
    audiocards_api = plan.audiocards_api

    if is_cancelled():
        # stopped before anything was sent, nothing to report to the API
        return SyncResult(cancelled=True, cards_uploaded=0)

    # compute update_version once for all decks for consistency
    update_version = int(datetime.datetime.now().timestamp())

    # signal in_progress status before starting
    audiocards_api.deck_update(api.DeckUpdateStatus.IN_PROGRESS, update_version)

    cards_uploaded = 0
    try:
        for deck_plan in plan.deck_plans:
            _check_cancelled(is_cancelled)
            logger.info(f'syncing deck subset: {deck_plan.deck_subset}')
            progress_callback(f'Syncing deck: {deck_plan.deck_name}')
            cards_uploaded += sync_deck(audiocards_api, deck_plan, update_version, progress_callback, is_cancelled)
            logger.info(f'finished syncing deck subset: {deck_plan.deck_subset}')

        _check_cancelled(is_cancelled)
        # signal done status after all decks are synced
        progress_callback('Finalizing sync...')
        audiocards_api.deck_update(api.DeckUpdateStatus.DONE, update_version)
    except SyncCancelled as cancelled:
        cards_uploaded += cancelled.cards_uploaded
        logger.info(f'sync cancelled by user after uploading {cards_uploaded} cards')
        _report_sync_error(audiocards_api, update_version, SYNC_CANCELLED_MESSAGE)
        return SyncResult(cancelled=True, cards_uploaded=cards_uploaded)
    except Exception as e:
        logger.exception(f'error syncing decks: {e}')
        _report_sync_error(audiocards_api, update_version, str(e))
        raise

    return SyncResult(cancelled=False, cards_uploaded=cards_uploaded)


def sync_deck(audiocards_api, deck_plan: DeckSyncPlan, update_version: int, progress_callback=None, is_cancelled=None) -> int:
    """upload the cards of one deck, returns the number of cards uploaded"""
    progress_callback = progress_callback or _noop_progress
    is_cancelled = is_cancelled or _never_cancelled
    deck_name = deck_plan.deck_name
    deck_subset = deck_plan.deck_subset

    # query existing card formats
    progress_callback(f'{deck_name}: querying card formats...')
    card_formats = audiocards_api.list_deck_card_formats(deck_subset.deck)
    _check_cancelled(is_cancelled)
    card_format_map = anki_interface.get_card_format_map(card_formats)

    # do we have any unknown card formats among the cards we're about to upload?
    for card_format in anki_interface.iterate_unkown_card_formats(deck_plan.card_ids, card_format_map):
        _check_cancelled(is_cancelled)
        logger.info(f'unknown card format: {card_format}, need to create the format')
        progress_callback(f'{deck_name}: registering new card format...')
        template_name, front_template, back_template = anki_interface.get_card_templates(card_format)
        field_samples = anki_interface.get_card_samples(deck_name, card_format)
        new_card_format: api.NewCardFormat = api.NewCardFormat(
            deck=deck_subset.deck,
            anki_note_type_id=card_format.note_type_id,
            anki_card_ord=card_format.card_ord,
            template_name=template_name,
            front_card_template=front_template,
            back_card_template=back_template,
            field_samples=field_samples
        )
        logger.info(f'creating new card format: {pprint.pformat(new_card_format)}')
        response = audiocards_api.create_deck_card_format(new_card_format)
        logger.info(f'created card format: {response}')
        _check_cancelled(is_cancelled)

    # now, refresh the card formats
    card_formats = audiocards_api.list_deck_card_formats(deck_subset.deck)
    _check_cancelled(is_cancelled)
    card_format_map = anki_interface.get_card_format_map(card_formats)

    # upload cards in slices
    uploaded = 0
    total = len(deck_plan.card_ids)
    for card_data_list in anki_interface.iterate_card_data_slices(deck_plan.card_ids, card_format_map, api.AudioCardsAPI.UPDATE_MAX_CARD_NUM):
        if is_cancelled():
            raise SyncCancelled(cards_uploaded=uploaded)
        logger.debug(f'detailed card data: {pprint.pformat(card_data_list)}')
        audiocards_api.create_update_cards(deck_subset.id, update_version, card_data_list)
        uploaded += len(card_data_list)
        progress_callback(f'{deck_name}: uploaded {uploaded} / {total} cards...')

    return uploaded


def get_new_deck_subset_from_dialog():
    logger.info('registering new deck')
    deck_list: List[anki_interface.Deck] = anki_interface.get_deck_list()
    return dialogs.create_deck_subset(deck_list)

def create_deck_subset(new_deck_subset, progress_callback=None):
    progress_callback = progress_callback or _noop_progress
    logger.info(f'create deck subset result: {pprint.pformat(new_deck_subset)}')

    progress_callback('Connecting to AudioCards...')
    audiocards_api = get_api_instance()

    progress_callback(f'Sending registration for deck "{new_deck_subset.deck_name}"...')
    query_result = audiocards_api.new_deck_subset(new_deck_subset)
    logger.info(f'created deck subset: {query_result}')

    progress_callback(f'Deck "{new_deck_subset.deck_name}" registered, preparing full sync...')
    return query_result
