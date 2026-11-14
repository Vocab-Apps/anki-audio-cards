import pprint
import time
import json
import datetime
import requests

import aqt
# import the main window object (mw) from aqt
from aqt import mw
# import the "show info" tool from utils.py
from aqt.utils import showInfo, showCritical, qconnect, askUser, tooltip
from aqt.errors import show_exception
from aqt.operations import QueryOp
# import all of the Qt GUI library
from aqt.qt import *

import anki.consts

from . import logging_utils
logger = logging_utils.get_child_logger(__name__)

from . import logic
from . import debug_data
from . import anki_interface
from . import constants
from . import dialogs


def _check_api_key() -> bool:
    if not anki_interface.get_api_key():
        showCritical(constants.API_KEY_MISSING_MESSAGE, title='AudioCards')
        return False
    return True


def _start_sync(title: str, pre_sync_fn=None):
    """run a full sync in the background:
    1. (optional) pre_sync_fn, e.g. registering a new deck
    2. plan the sync (count the cards), ask the user to confirm if there are many cards
    3. upload the cards. the user can press Stop at any point."""
    progress_dialog = dialogs.SyncProgressDialog(title, parent=mw)
    progress_dialog.show()

    def progress_callback(text: str):
        mw.taskman.run_on_main(lambda: progress_dialog.set_status(text))

    def on_failure(exception: Exception):
        progress_dialog.finish()
        show_exception(parent=mw, exception=exception)

    def on_sync_done(result: logic.SyncResult):
        progress_dialog.finish()
        if result.cancelled:
            tooltip(f'AudioCards sync stopped ({result.cards_uploaded} cards uploaded).', parent=mw)
        else:
            tooltip(f'AudioCards sync finished ({result.cards_uploaded} cards uploaded).', parent=mw)

    def plan_op(col):
        if pre_sync_fn is not None:
            pre_sync_fn(progress_callback)
        return logic.plan_sync(progress_callback, progress_dialog.is_cancelled)

    def on_planned(plan: logic.SyncPlan):
        if progress_dialog.is_cancelled():
            on_sync_done(logic.SyncResult(cancelled=True, cards_uploaded=0))
            return

        def confirm_deck(deck_plan: logic.DeckSyncPlan) -> bool:
            progress_dialog.set_status(f'Waiting for confirmation: {deck_plan.deck_name}')
            message = (f'Deck "{deck_plan.deck_name}" is about to be synced with AudioCards.\n\n'
                       f'It has {len(deck_plan.card_ids)} cards to upload '
                       f'(more than {constants.SYNC_CONFIRMATION_CARD_THRESHOLD}). Sync this deck?')
            return askUser(message, parent=progress_dialog, title='AudioCards')

        confirmed_plan = logic.confirm_decks(plan, confirm_deck)
        if plan.deck_plans and not confirmed_plan.deck_plans:
            # the user declined every deck, nothing left to sync
            on_sync_done(logic.SyncResult(cancelled=True, cards_uploaded=0))
            return
        QueryOp(
            parent=mw,
            op=lambda col: logic.run_sync(confirmed_plan, progress_callback, progress_dialog.is_cancelled),
            success=on_sync_done,
        ).failure(on_failure).run_in_background()

    QueryOp(
        parent=mw,
        op=plan_op,
        success=on_planned,
    ).failure(on_failure).run_in_background()

def sync_all_decks_fn(browser):
    return sync_all_decks_action

def sync_all_decks_action():
    logger.info('starting to sync all decks')
    if not _check_api_key():
        return
    _start_sync('Syncing all decks with AudioCards')

def register_new_deck():
    logger.info('registering new deck')
    if not _check_api_key():
        return
    new_deck_subset = logic.get_new_deck_subset_from_dialog()
    if new_deck_subset is None:
        return

    def register(progress_callback):
        logic.create_deck_subset(new_deck_subset, progress_callback)

    _start_sync('Registering new deck with AudioCards', pre_sync_fn=register)

def show_settings_action():
    logger.info('opening settings dialog')
    from . import dialogs
    dialogs.show_settings(parent=aqt.mw)


def browerMenusInit(browser: aqt.browser.Browser):
    menu = aqt.qt.QMenu('AudioCards', browser.form.menubar)
    browser.form.menubar.addMenu(menu)

    action = aqt.qt.QAction(f'card debug info', browser)
    action.triggered.connect(debug_data.get_card_data_fn(browser))
    menu.addAction(action)

    action = aqt.qt.QAction(f'sync all decks with audiocards', browser)
    action.triggered.connect(sync_all_decks_fn(browser))
    menu.addAction(action)    


def setup_gui():
    # browser menus
    aqt.gui_hooks.browser_menus_did_init.append(browerMenusInit)

    # tools menu
    action = aqt.qt.QAction(f'AudioCards: Sync All Decks', aqt.mw)
    action.triggered.connect(sync_all_decks_action)
    aqt.mw.form.menuTools.addAction(action)    

    action = aqt.qt.QAction(f'AudioCards: Register New Deck', aqt.mw)
    action.triggered.connect(register_new_deck)
    aqt.mw.form.menuTools.addAction(action)

    action = aqt.qt.QAction('AudioCards: Settings', aqt.mw)
    action.triggered.connect(show_settings_action)
    aqt.mw.form.menuTools.addAction(action)