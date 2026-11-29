import threading

import aqt
from aqt import (QCheckBox, QDialog, QComboBox, QVBoxLayout, QHBoxLayout,
                           QRadioButton, QLineEdit, QLabel, QPushButton,
                           QButtonGroup, QProgressBar, Qt)

from . import logging_utils
from . import api

from typing import List, Optional
from . import anki_interface
from . import api
from . import version

logger = logging_utils.get_child_logger(__name__)

class CreateDeckSubsetDialog(QDialog):
    def __init__(self, decks: List[anki_interface.Deck], parent=None):
        super().__init__(parent)
        self.decks = decks
        logger.info(f'decks: {decks}')
        self.result_deck_subset: Optional[api.NewDeckSubset] = None
        self.setup_ui()

    def setup_ui(self):
        self.setWindowTitle("Create Deck Subset")
        layout = QVBoxLayout()

        # Deck selection
        deck_layout = QHBoxLayout()
        deck_label = QLabel("Select deck:")
        self.deck_combo = QComboBox()
        for deck in self.decks:
            self.deck_combo.addItem(deck.name, deck)
        self.deck_combo.currentIndexChanged.connect(self.update_subset_name)
        deck_layout.addWidget(deck_label)
        deck_layout.addWidget(self.deck_combo)
        layout.addLayout(deck_layout)

        # Deck subset name
        name_layout = QHBoxLayout()
        name_label = QLabel("Deck Subset name:")
        self.name_edit = QLineEdit()
        name_layout.addWidget(name_label)
        name_layout.addWidget(self.name_edit)
        layout.addLayout(name_layout)

        # Set initial deck subset name
        if self.decks:
            self.name_edit.setText(f"{self.decks[0].name} Due Cards")

        # Card selection method
        self.due_cards_radio = QRadioButton("Due cards")
        self.filter_radio = QRadioButton("Card filter")
        self.button_group = QButtonGroup()
        self.button_group.addButton(self.due_cards_radio)
        self.button_group.addButton(self.filter_radio)
        self.due_cards_radio.setChecked(True)
        layout.addWidget(self.due_cards_radio)
        layout.addWidget(self.filter_radio)

        # Filter input
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Enter card filter")
        self.filter_edit.setEnabled(False)
        layout.addWidget(self.filter_edit)

        # Connect radio buttons to enable/disable filter input
        self.due_cards_radio.toggled.connect(self.update_subset_name)
        self.filter_radio.toggled.connect(self.update_subset_name)


        # Buttons
        button_layout = QHBoxLayout()
        self.ok_button = QPushButton("OK")
        cancel_button = QPushButton("Cancel")
        self.ok_button.clicked.connect(self.accept)
        cancel_button.clicked.connect(self.reject)
        button_layout.addWidget(self.ok_button)
        button_layout.addWidget(cancel_button)
        layout.addLayout(button_layout)

        self.setLayout(layout)

        self.name_edit.textChanged.connect(self.update_ok_button_state)

        # Connect filter input to enable/disable OK button
        self.filter_edit.textChanged.connect(self.update_ok_button_state)        

        # Initial OK button state
        self.update_ok_button_state()

    def update_subset_name(self):
        selected_deck = self.deck_combo.currentData()
        if selected_deck:
            if self.due_cards_radio.isChecked():
                self.name_edit.setText(f"{selected_deck.name} Due Cards")
            elif self.filter_radio.isChecked():
                self.name_edit.setText(f"{selected_deck.name} Filtered")

    def update_ok_button_state(self):
        if self.filter_radio.isChecked() and not self.filter_edit.text():
            self.ok_button.setEnabled(False)
        elif not self.name_edit.text():
            self.ok_button.setEnabled(False)
        else:
            self.ok_button.setEnabled(True)
        self.filter_edit.setEnabled(self.filter_radio.isChecked())

    def accept(self):
        selected_deck = self.deck_combo.currentData()
        self.result_deck_subset = api.NewDeckSubset(
            deck_name=selected_deck.name,
            deck_subset_name=self.name_edit.text(),
            anki_deck_id=selected_deck.id,
            anki_due_cards=self.due_cards_radio.isChecked(),
            anki_card_filter=self.filter_edit.text() if self.filter_radio.isChecked() else None
        )
        super().accept()

def create_deck_subset(decks: List[anki_interface.Deck], parent=None) -> Optional[api.NewDeckSubset]:
    dialog = CreateDeckSubsetDialog(decks, parent)
    return_value = dialog.exec()
    if return_value: # accepted
        return dialog.result_deck_subset
    return None


class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setup_ui()

    def setup_ui(self):
        self.setWindowTitle("AudioCards: Settings")
        self.setMinimumWidth(500)
        layout = QVBoxLayout()

        version_label = QLabel(f"Version: {version.AUDIOCARDS_VERSION}")
        version_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        layout.addWidget(version_label)

        api_key_layout = QHBoxLayout()
        api_key_label = QLabel("API key:")
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setText(anki_interface.get_api_key() or "")
        self.validate_button = QPushButton("Validate")
        self.validate_button.clicked.connect(self._on_validate)
        api_key_layout.addWidget(api_key_label)
        api_key_layout.addWidget(self.api_key_edit, 1)
        api_key_layout.addWidget(self.validate_button)
        layout.addLayout(api_key_layout)

        self.status_label = QLabel("")
        layout.addWidget(self.status_label)

        self.auto_sync_checkbox = QCheckBox("Automatically sync AudioCards after Anki sync")
        self.auto_sync_checkbox.setChecked(anki_interface.get_auto_sync_after_anki_sync())
        layout.addWidget(self.auto_sync_checkbox)

        button_layout = QHBoxLayout()
        ok_button = QPushButton("OK")
        cancel_button = QPushButton("Cancel")
        ok_button.clicked.connect(self.accept)
        cancel_button.clicked.connect(self.reject)
        button_layout.addStretch()
        button_layout.addWidget(ok_button)
        button_layout.addWidget(cancel_button)
        button_layout.addStretch()
        layout.addLayout(button_layout)

        self.setLayout(layout)

    def _on_validate(self):
        self.validate_button.setEnabled(False)
        self.status_label.setStyleSheet("")
        self.status_label.setText("Validating…")
        aqt.mw.app.processEvents()
        try:
            ok, message = api.validate_api_key(self.api_key_edit.text().strip())
        finally:
            self.validate_button.setEnabled(True)
        color = "green" if ok else "red"
        self.status_label.setStyleSheet(f"color: {color};")
        self.status_label.setText(message)

    def accept(self):
        anki_interface.save_settings(
            self.api_key_edit.text().strip(), self.auto_sync_checkbox.isChecked()
        )
        super().accept()


def show_settings(parent=None):
    dialog = SettingsDialog(parent)
    dialog.exec()


class SyncProgressDialog(QDialog):
    """non-modal progress window with a Stop button.
    is_cancelled() is thread-safe and can be polled from the background sync thread."""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self._cancel_event = threading.Event()
        self._finished = False
        self.setWindowTitle(title)
        self.setMinimumWidth(400)
        # block other Anki actions (e.g. starting a second sync) while syncing
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        layout = QVBoxLayout()
        self.status_label = QLabel('Starting...')
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        # min == max == 0 gives an indeterminate (busy) progress bar
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        layout.addWidget(self.progress_bar)
        button_layout = QHBoxLayout()
        button_layout.addStretch()
        self.stop_button = QPushButton('Stop')
        self.stop_button.clicked.connect(self.request_stop)
        button_layout.addWidget(self.stop_button)
        layout.addLayout(button_layout)
        self.setLayout(layout)

    def set_status(self, text: str):
        if not self._cancel_event.is_set():
            self.status_label.setText(text)

    def request_stop(self):
        logger.info('user requested sync stop')
        self._cancel_event.set()
        self.stop_button.setEnabled(False)
        self.status_label.setText('Stopping, please wait...')

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def finish(self):
        """close the dialog once the sync is over (not a stop request)"""
        self._finished = True
        self.close()

    def _stop_if_running(self):
        if not self._finished and not self._cancel_event.is_set():
            self.request_stop()

    def closeEvent(self, event):
        # closing the window while syncing is treated as a stop request
        self._stop_if_running()
        super().closeEvent(event)

    def reject(self):
        # escape key
        self._stop_if_running()
        super().reject()
