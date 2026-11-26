import logging

from PySide6.QtCore import QThread, Signal, Slot
from PySide6.QtWidgets import QLabel, QProgressBar

from db import DatabaseManager
from importers.summary_xlsx_importer import SummaryXlsxError, import_summary_xlsx
from utils.dialog_base import BaseDialog
from utils.exceptions import ImportCancelledError


logger = logging.getLogger(__name__)


class SummaryImportThread(QThread):
    progress = Signal(int)

    def __init__(self, file_path):
        super().__init__()
        self.file_path = file_path
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = import_summary_xlsx(
                self.file_path,
                progress_callback=self.progress.emit,
                cancel_check=self.isInterruptionRequested,
            )
        except ImportCancelledError:
            pass
        except SummaryXlsxError as error:
            self.error = str(error)
        except Exception as error:
            logger.error("Summary XLSX import failed: %s", type(error).__name__)
            self.error = "Не удалось импортировать файл. Проверьте, что он не повреждён и соответствует шаблону."
        finally:
            DatabaseManager.close_thread_connection()


class SummaryImportDialog(BaseDialog):
    def __init__(self, thread, parent):
        super().__init__(parent, title="Импорт сотрудников из XLSX", min_height=160)
        self._thread = thread
        self._status = QLabel("Открываем файл…", self)
        self.body_layout().addWidget(self._status)
        progress = QProgressBar(self)
        progress.setRange(0, 0)
        self.body_layout().addWidget(progress)
        self._cancel_button = self.add_footer_button("Отменить импорт", self.reject)

    @Slot(int)
    def update_progress(self, row_number):
        if self._cancel_button.isEnabled():
            self._status.setText(f"Читаем строку Excel {row_number}…")

    def reject(self):
        self._thread.requestInterruption()
        self._cancel_button.setEnabled(False)
        self._status.setText("Отменяем импорт…")
