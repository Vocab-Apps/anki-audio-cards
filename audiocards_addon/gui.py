from html import escape
from threading import Event

import requests

import aqt
from aqt.utils import showInfo, showCritical, showWarning, askUser, closeTooltip, tooltip
from aqt.errors import show_exception
from aqt.operations import QueryOp
from aqt.theme import theme_manager

from . import logging_utils
logger = logging_utils.get_child_logger(__name__)

from . import logic
from . import debug_data
from . import anki_interface
from . import constants
from . import dialogs

# The automatic tooltip leaves menus accessible, so both entry points share this guard.
_sync_in_progress = False


def _check_api_key() -> bool:
    if not anki_interface.get_api_key():
        showCritical(constants.API_KEY_MISSING_MESSAGE, title='AudioCards')
        return False
    return True


def _start_sync(title: str, pre_sync_fn=None, *, automatic: bool = False):
    """Plan and upload in separate background jobs so the UI can review deck sizes.

    Manual sync opens a progress dialog with a Stop button. Automatic sync
    uses a tooltip and skips decks above the manual confirmation threshold.
    """
    global _sync_in_progress
    if _sync_in_progress:
        return

    mw = aqt.mw
    collection = mw.col
    progress_dialog = None if automatic else dialogs.SyncProgressDialog(title, parent=mw)
    profile_closing = Event()
    _sync_in_progress = True
    skipped_decks = []

    def show_sync_tooltip(text: str, *, colors=('#174b8a', '#a8ceff'), period: int = 3000):
        # Anki renders tooltip text as HTML, including any deck names we pass in.
        light, dark = colors
        color = dark if theme_manager.night_mode else light
        tooltip(
            f'<b style="color: {color}">AudioCards</b> · {escape(text)}',
            period=period, parent=mw,
        )

    def show_progress(text: str):
        if progress_dialog is not None:
            progress_dialog.set_status(text)
        elif not is_cancelled() and mw.isEnabled():
            # Keep progress visible while the current API request is pending.
            show_sync_tooltip(text, period=constants.REQUEST_TIMEOUT_SECONDS * 1000)

    def progress_callback(text: str):
        # QueryOp runs the sync work on a worker thread. Qt updates run on the main thread.
        mw.taskman.run_on_main(lambda: show_progress(text))

    def is_cancelled() -> bool:
        # A delayed job must stop if Anki switches to another collection.
        return profile_closing.is_set() or mw.col is not collection or (
            progress_dialog is not None and progress_dialog.is_cancelled()
        )

    if progress_dialog is not None:
        progress_dialog.show()
    else:
        # A profile can close while the tooltip is visible. Signal the worker before unload.
        aqt.gui_hooks.profile_will_close.append(profile_closing.set)
        show_progress(title)

    def finish():
        global _sync_in_progress
        if progress_dialog is not None:
            progress_dialog.finish()
        else:
            aqt.gui_hooks.profile_will_close.remove(profile_closing.set)
            closeTooltip()
        _sync_in_progress = False

    def can_notify() -> bool:
        # A background job can finish after automatic sync has been cancelled by profile close.
        return not automatic or (not is_cancelled() and mw.isEnabled())

    def show_skipped_decks():
        if skipped_decks:
            deck_list = '\n'.join(skipped_decks)
            showInfo(
                f'Automatic AudioCards sync skipped these decks because they have more than '
                f'{constants.SYNC_CONFIRMATION_CARD_THRESHOLD} cards to upload:\n\n{deck_list}',
                parent=mw, title='AudioCards', textFormat='plain',
            )

    def on_failure(exception: Exception):
        finish()
        if not can_notify():
            logger.warning('AudioCards sync failed while the profile was closing: %s', exception)
            return
        if isinstance(exception, requests.exceptions.RequestException):
            logger.warning('AudioCards request failed: %s', exception)
            showWarning(f'AudioCards sync failed.\n\n{exception}',
                        parent=mw, title='AudioCards', textFormat='plain')
        else:
            show_exception(parent=mw, exception=exception)
        show_skipped_decks()

    def on_sync_done(result: logic.SyncResult):
        finish()
        if not can_notify():
            return
        if result.cancelled:
            show_sync_tooltip(f'Sync stopped ({result.cards_uploaded} cards uploaded).',
                              colors=('#783d00', '#ffd48f'))
        else:
            show_sync_tooltip(f'Sync finished ({result.cards_uploaded} cards uploaded).',
                              colors=('#1c5c33', '#a3e6b6'))
        show_skipped_decks()

    def plan_op(col):
        if pre_sync_fn is not None:
            pre_sync_fn(progress_callback)
        return logic.plan_sync(progress_callback, is_cancelled)

    def on_planned(plan: logic.SyncPlan):
        if is_cancelled() or (automatic and not mw.isEnabled()):
            on_sync_done(logic.SyncResult(cancelled=True, cards_uploaded=0))
            return

        def confirm_deck(deck_plan: logic.DeckSyncPlan) -> bool:
            progress_dialog.set_status(f'Waiting for confirmation: {deck_plan.deck_name}')
            message = (f'Deck "{deck_plan.deck_name}" is about to be synced with AudioCards.\n\n'
                       f'It has {len(deck_plan.card_ids)} cards to upload '
                       f'(more than {constants.SYNC_CONFIRMATION_CARD_THRESHOLD}). Sync this deck?')
            return askUser(message, parent=progress_dialog, title='AudioCards')

        if automatic:
            # Collect skipped decks for a single popup after the eligible decks finish.
            accepted_decks = []
            for deck_plan in plan.deck_plans:
                if logic.requires_confirmation(deck_plan):
                    skipped_decks.append(f'{deck_plan.deck_name} ({len(deck_plan.card_ids)} cards)')
                else:
                    accepted_decks.append(deck_plan)
            if not accepted_decks:
                finish()
                show_skipped_decks()
                return
            upload_plan = logic.SyncPlan(audiocards_api=plan.audiocards_api, deck_plans=accepted_decks)
        else:
            upload_plan = logic.confirm_decks(plan, confirm_deck)
            if plan.deck_plans and not upload_plan.deck_plans:
                on_sync_done(logic.SyncResult(cancelled=True, cards_uploaded=0))
                return

        QueryOp(
            parent=mw,
            op=lambda col: logic.run_sync(upload_plan, progress_callback, is_cancelled),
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

def on_anki_sync_did_finish():
    # Anki disables its main window before syncing during profile unload.
    mw = aqt.mw
    if _sync_in_progress or not mw or not mw.col or not mw.isEnabled():
        return
    if anki_interface.get_auto_sync_after_anki_sync() and _check_api_key():
        _start_sync('Starting automatic sync...', automatic=True)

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
    aqt.gui_hooks.sync_did_finish.append(on_anki_sync_did_finish)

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
