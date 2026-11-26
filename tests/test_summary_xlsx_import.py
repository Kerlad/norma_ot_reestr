import sqlite3
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock

import pytest
from openpyxl import Workbook
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication

from db.database import DatabaseManager
from db.employee_programs_repo import EmployeeProgramsRepo
from db.employees_repo import EmployeesRepo
from db.schema import create_schema
from importers import summary_xlsx_importer
from tabs import employee_summary_tab as summary


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def db(tmp_path):
    db = DatabaseManager.get_instance(str(tmp_path / "summary.db"))
    db.initialize()
    create_schema()
    yield db
    db.close_all()


@pytest.fixture
def tab(app, db):
    widget = summary.EmployeeSummaryTab()
    widget.refresh_table = Mock()
    yield widget
    widget.cleanup_threads()
    widget.deleteLater()
    app.processEvents()


def _wait_for(app, condition, timeout=5):
    deadline = monotonic() + timeout
    while not condition() and monotonic() < deadline:
        app.processEvents()
        sleep(0.01)
    assert condition()


@pytest.mark.parametrize("program_headers, program_values", [
    ([], []),
    (["программа #1 Потребность"], [None]),
    (["Потребность в обучении по программам"], [None]),
])
def test_import_employee_list_preserves_training(
    tab, app, tmp_path, monkeypatch, program_headers, program_values,
):
    existing_id = EmployeesRepo.upsert({
        "snils": "112-233-445 95", "position": "Стажёр", "required_programs": "1",
    })
    EmployeeProgramsRepo.upsert(existing_id, {
        "program_id": 1, "need_training": 1, "exam_date": "01.10.2026",
        "protocol": "101", "base_no": "202", "result": 1,
    })
    training = EmployeeProgramsRepo.get_by_employee(existing_id)

    path = tmp_path / "employees.xlsx"
    workbook = Workbook()
    workbook.active.append(["Должность", "ФИО", "СНИЛС", *program_headers])
    workbook.active.append(["Мастер", "Тестов Иван", "112-233-445 95", *program_values])
    workbook.active.append(["Инженер", "Примерова Анна Львовна", 1234567890, *program_values])
    workbook.active.append(["Инженер", "Примеров Пётр", "123", *program_values])
    workbook.save(path)
    workbook.close()

    monkeypatch.setattr(summary.QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    message = Mock()
    monkeypatch.setattr(summary, "safe_message_box", message)

    tab._import_xlsx()
    _wait_for(app, lambda: tab._xlsx_import_thread is None)

    tab.refresh_table.assert_called_once()
    assert "Импортировано: 2" in message.call_args.args[-1]
    assert "Пропущено строк: 1" in message.call_args.args[-1]
    existing = EmployeesRepo.get_by_id(existing_id)
    assert existing["position"] == "Мастер"
    assert existing["first_name"] == "Иван"
    assert existing["required_programs"] == "1"
    assert EmployeeProgramsRepo.get_by_employee(existing_id) == training
    new = EmployeesRepo.get_by_snils("012-345-678 90")
    assert new is not None
    assert (new["last_name"], new["first_name"], new["middle_name"], new["position"]) == (
        "Примерова", "Анна", "Львовна", "Инженер",
    )
    assert new["required_programs"] == ""
    assert EmployeeProgramsRepo.get_by_employee(new["id"]) == []


def test_import_existing_template_with_training(tab, app, tmp_path, monkeypatch):
    path = tmp_path / "training.xlsx"
    workbook = Workbook()
    workbook.active.append([
        "СНИЛС", "Фамилия", "Имя", "Должность", "Потребность в обучении по программам",
        "программа #2 Потребность", "программа #2 Дата обучения",
        "программа #2 Протокол", "программа #2 Рег.№",
    ])
    workbook.active.append(["112-233-445 95", "Тестов", "Иван", "Мастер", "1", 1, "2026-10-01", 101, 202])
    workbook.save(path)
    workbook.close()

    monkeypatch.setattr(summary.QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    message = Mock()
    monkeypatch.setattr(summary, "safe_message_box", message)
    tab._import_xlsx()
    _wait_for(app, lambda: tab._xlsx_import_thread is None)

    assert "Импортировано: 1" in message.call_args.args[-1]
    employee = EmployeesRepo.get_by_snils("112-233-445 95")
    assert employee["required_programs"] == "1;2"
    first, second = EmployeeProgramsRepo.get_by_employee(employee["id"])
    assert (first["program_id"], first["need_training"]) == (1, 1)
    assert (second["program_id"], second["need_training"]) == (2, 1)
    assert (second["exam_date"], second["protocol"], second["base_no"]) == ("01.10.2026", "101", "202")


def test_import_rolls_back_employee_and_programs_on_late_write_error(tab, app, tmp_path, monkeypatch):
    existing_id = EmployeesRepo.upsert({
        "snils": "112-233-445 95", "position": "Стажёр", "required_programs": "1",
    })
    path = tmp_path / "employees.xlsx"
    workbook = Workbook()
    workbook.active.append(["Должность", "ФИО", "СНИЛС", "программа #2 Потребность"])
    workbook.active.append(["Мастер", "Тестов Иван", "112-233-445 95", 1])
    workbook.active.append(["Мастер", "Примеров Пётр", "123-456-789 64", 1])
    workbook.save(path)
    workbook.close()

    original_upsert = EmployeeProgramsRepo.upsert
    attempted_employees = []

    def fail_on_second_employee(employee_id, program, **kwargs):
        attempted_employees.append(employee_id)
        if employee_id != existing_id:
            raise sqlite3.OperationalError("test write failure")
        return original_upsert(employee_id, program, **kwargs)

    monkeypatch.setattr(EmployeeProgramsRepo, "upsert", fail_on_second_employee)
    monkeypatch.setattr(summary.QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    message = Mock()
    monkeypatch.setattr(summary, "safe_message_box", message)

    tab._import_xlsx()
    _wait_for(app, lambda: tab._xlsx_import_thread is None)

    assert len(attempted_employees) == 2
    assert attempted_employees[0] == existing_id
    message.assert_called_once()
    assert message.call_args.args[1] == summary.QMessageBox.Icon.Warning
    tab.refresh_table.assert_not_called()
    existing = EmployeesRepo.get_by_id(existing_id)
    assert existing["position"] == "Стажёр"
    assert existing["required_programs"] == "1"
    assert EmployeeProgramsRepo.get_by_employee(existing_id) == []
    assert EmployeesRepo.get_by_snils("123-456-789 64") is None


@pytest.mark.parametrize("cancel_action", ["button", "window", "shutdown"])
def test_cancel_after_first_write_rolls_back(tab, app, tmp_path, monkeypatch, cancel_action):
    path = tmp_path / "employees.xlsx"
    workbook = Workbook()
    workbook.active.append(["СНИЛС", "ФИО"])
    workbook.active.append(["112-233-445 95", "Тестов Иван"])
    workbook.active.append(["123-456-789 64", "Примеров Пётр"])
    workbook.save(path)
    workbook.close()

    first_write = Event()
    resume_import = Event()
    original_upsert = EmployeesRepo.upsert

    def pause_after_write(employee, conn=None):
        employee_id = original_upsert(employee, conn=conn)
        first_write.set()
        thread = QThread.currentThread()
        deadline = monotonic() + 5
        while monotonic() < deadline:
            if resume_import.wait(0.01) or thread.isInterruptionRequested():
                return employee_id
        raise TimeoutError("test did not resume the import")

    monkeypatch.setattr(EmployeesRepo, "upsert", pause_after_write)
    choose_file = Mock(return_value=(str(path), ""))
    monkeypatch.setattr(summary.QFileDialog, "getOpenFileName", choose_file)
    message = Mock()
    monkeypatch.setattr(summary, "safe_message_box", message)
    existing_connections = set(DatabaseManager._thread_connections)

    try:
        tab._import_xlsx()
        dialog = tab._xlsx_import_dialog
        _wait_for(app, lambda: first_write.is_set() and "Excel 2" in dialog._status.text())
        tab._import_xlsx()
        choose_file.assert_called_once()
        if cancel_action == "button":
            dialog._cancel_button.click()
        elif cancel_action == "window":
            dialog.close()
        else:
            tab.cleanup_threads()
        if cancel_action != "shutdown":
            assert dialog.isVisible()
            assert dialog._status.text() == "Отменяем импорт…"
    finally:
        resume_import.set()

    _wait_for(app, lambda: tab._xlsx_import_thread is None)
    app.processEvents()
    assert tab._xlsx_import_dialog is None
    if cancel_action == "shutdown":
        message.assert_not_called()
    else:
        assert message.call_args.args[-1] == "Импорт отменён."
    tab.refresh_table.assert_not_called()
    assert EmployeesRepo.count() == 0
    assert set(DatabaseManager._thread_connections) == existing_connections


def test_import_rolls_back_when_sheet_exceeds_row_limit(db, tmp_path, monkeypatch):
    path = tmp_path / "employees.xlsx"
    workbook = Workbook()
    workbook.active.append(["СНИЛС", "ФИО"])
    workbook.active.append(["112-233-445 95", "Тестов Иван"])
    workbook.active.cell(row=4, column=1, value="123-456-789 64")
    workbook.save(path)
    workbook.close()
    monkeypatch.setattr(summary_xlsx_importer, "MAX_XLSX_ROWS", 3)

    with pytest.raises(summary_xlsx_importer.SummaryXlsxError, match="количество строк"):
        summary_xlsx_importer.import_summary_xlsx(str(path))

    assert EmployeesRepo.count() == 0
    path.unlink()


def test_import_rejects_large_file_before_opening_it(tmp_path, monkeypatch):
    path = tmp_path / "employees.xlsx"
    with path.open("wb") as file:
        file.truncate(1024 * 1024 + 1)
    monkeypatch.setattr(summary_xlsx_importer, "MAX_XLSX_FILE_SIZE_MB", 1)

    with pytest.raises(summary_xlsx_importer.SummaryXlsxError, match="лимит 1 МБ"):
        summary_xlsx_importer.import_summary_xlsx(str(path))
