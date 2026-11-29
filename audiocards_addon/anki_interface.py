import datetime
import random
from dataclasses import dataclass
from typing import List, Dict

import aqt
import anki

from . import api
from . import logging_utils
from . import constants

logger = logging_utils.get_child_logger(__name__)

@dataclass
class Deck:
    id: int
    name: str

@dataclass(frozen=True) # required for hashing
class CardFormat:
    note_type_id: int
    card_ord: int

def get_api_key():
    config = aqt.mw.addonManager.getConfig(constants.ADDON_PACKAGE_NAME) or {}
    return config.get('api_key')

def get_auto_sync_after_anki_sync() -> bool:
    config = aqt.mw.addonManager.getConfig(constants.ADDON_PACKAGE_NAME) or {}
    return config.get('auto_sync_after_anki_sync') is True

def save_settings(api_key: str, auto_sync_after_anki_sync: bool):
    config = aqt.mw.addonManager.getConfig(constants.ADDON_PACKAGE_NAME) or {}
    config['api_key'] = api_key
    config['auto_sync_after_anki_sync'] = auto_sync_after_anki_sync
    aqt.mw.addonManager.writeConfig(constants.ADDON_PACKAGE_NAME, config)

def get_deck_list() -> List[Deck]:
    deck_list = aqt.mw.col.decks.all_names_and_ids()
    decks = []
    for deck in deck_list:
        deck = Deck(id=deck.id, name=deck.name)
        decks.append(deck)
    return decks

def get_deck_map():
    deck_list = aqt.mw.col.decks.all_names_and_ids()
    deck_map = {}
    for deck in deck_list:
        deck_map[deck.id] = deck.name
    return deck_map

# same threshold as is_unix_epoch_timestamp() in rslib/src/scheduler/timing.rs
UNIX_EPOCH_TIMESTAMP_THRESHOLD = 1_000_000_000

def get_card_due_time_dt(card):
    # port of due_date() in rslib/src/stats/card.rs
    if card.type not in (anki.consts.CARD_TYPE_LRN,
                         anki.consts.CARD_TYPE_RELEARNING,
                         anki.consts.CARD_TYPE_REV):
        raise Exception(f"unknown card type: {card.type}")
    # cards in a filtered deck have card.due replaced by a position starting at -100000,
    # their real due is kept in card.odue (rslib/src/scheduler/filtered/card.rs)
    due = card.odue if card.odue != 0 else card.due
    if due > UNIX_EPOCH_TIMESTAMP_THRESHOLD:
        # intraday learning / relearning: unix timestamp
        return datetime.datetime.fromtimestamp(due, tz=datetime.timezone.utc)
    # review cards and day-scale learning steps: days since the collection creation time
    days_elapsed = aqt.mw.col._backend.sched_timing_today().days_elapsed
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=due - days_elapsed)


def get_card_reviews(card_id):
    reviews = aqt.mw.col.get_review_logs(card_id)
    review_times = []
    review_ratings = []
    for review in reviews:
        if review.button_chosen != 0:
            review_time = datetime.datetime.fromtimestamp(review.time)
            review_times.append(review_time.isoformat())
            review_ratings.append(review.button_chosen)
    # pprint.pprint(reviews)
    # reverse arrays
    review_times.reverse()
    review_ratings.reverse()
    return {
        'review_times': review_times,
        'review_ratings': review_ratings
    }

def build_card_data(card_id, card_format_map):
    card = aqt.mw.col.get_card(card_id)
    reviews = get_card_reviews(card_id)
    note = card.note()
    # fields = note._fmap

    card_format = CardFormat(note_type_id=note.mid, card_ord=card.ord)
    card_format_id = card_format_map[card_format]

    fields_dict = dict(zip(note.keys(), note.values()))
    card_data = {
        'anki_card_id': card.id,
        'card_format': card_format_id,
        'fields': fields_dict,
        'card_type': card.type,
        'review_times': reviews['review_times'],
        'review_ratings': reviews['review_ratings']
    }

    if card.type != anki.consts.CARD_TYPE_NEW:
        due_time_dt = get_card_due_time_dt(card)
        due_time_iso = due_time_dt.isoformat()
        card_data['due_time'] = due_time_iso
    else:
        # new card, populate new_rank
        card_data['new_rank'] = card.due

    return card_data

def get_card_format_map(card_formats: List[api.DeckCardFormat]) -> dict:
    card_format_map = {}
    for card_format in card_formats:
        card_format_map[CardFormat(
            note_type_id=card_format.anki_note_type_id, 
            card_ord=card_format.anki_card_ord)] = card_format.id
    return card_format_map

def get_due_cards_browser_query(deck_name: str, days_ahead: int) -> str:
    # this retrieves due cards and new cards, and excludes suspended/buried cards
    # deck:Cantonese (is:due OR is:new OR prop:due<=0) -is:suspended -is:buried
    return f"\"deck:{deck_name}\" (is:due OR is:new OR prop:due<={days_ahead}) -is:suspended -is:buried"


def get_card_filter_browser_query(deck_name: str, card_filter: str) -> str:
    # custom filter configured by the user, restricted to the deck
    return f"\"deck:{deck_name}\" ({card_filter})"

def find_filtered_card_ids(deck_name: str, card_filter: str) -> List[int]:
    browser_query = get_card_filter_browser_query(deck_name, card_filter)
    logger.info(f'fetching filtered cards with query: {browser_query}')
    return list(aqt.mw.col.find_cards(browser_query))

def find_due_card_ids(deck_name: str) -> List[int]:
    # find due cards, expanding days_ahead until we have at least MIN_CARDS or reach MAX_DAYS_AHEAD
    # the idea is we always want to have at least 100 cards, otherwise it will be too little to generate
    # audio, and we'll have too much repetition.
    days_ahead = 0
    while True:
        browser_query = get_due_cards_browser_query(deck_name, days_ahead)
        logger.info(f'fetching due cards with query: {browser_query}')
        card_ids = aqt.mw.col.find_cards(browser_query)
        if len(card_ids) >= constants.MIN_CARDS or days_ahead >= constants.MAX_DAYS_AHEAD:
            return list(card_ids)
        days_ahead += 1

def iterate_card_data_slices(card_ids: List[int], card_format_map, max_items):
    for i in range(0, len(card_ids), max_items):
        card_ids_slice = card_ids[i:i + max_items]
        yield [build_card_data(card_id, card_format_map) for card_id in card_ids_slice]

def iterate_unkown_card_formats(card_ids: List[int], card_format_map):
    reported_unknown_format_map = {}

    logger.info(f'iterating unknown card formats for {len(card_ids)} cards')
    for card_id in card_ids:
        card = aqt.mw.col.get_card(card_id)
        note = card.note()
        card_format = CardFormat(note_type_id=note.mid, card_ord=card.ord)
        if card_format not in card_format_map:
            # found unknown card format
            if card_format not in reported_unknown_format_map:
                logger.info(f'unknown card format: {card_format}')
                reported_unknown_format_map[card_format] = True
                yield card_format

def get_card_templates(card_format: CardFormat):
    note_type = aqt.mw.col.models.get(card_format.note_type_id)
    template = note_type['tmpls'][card_format.card_ord]
    return template['name'], template['qfmt'], template['afmt']

def get_card_samples(deck_name: str, card_format: CardFormat) -> List[Dict[str, str]]:
    browser_query = f'mid:{card_format.note_type_id} deck:"{deck_name}"'
    card_ids = aqt.mw.col.find_cards(browser_query)
    max_samples = 100
    selected_card_ids = random.sample(card_ids, min(max_samples, len(card_ids)))

    field_samples = []
    for card_id in selected_card_ids:
        card = aqt.mw.col.get_card(card_id)
        note = card.note()
        sample = dict(zip(note.keys(), note.values()))
        field_samples.append(sample)

    return field_samples


