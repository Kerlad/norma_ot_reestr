from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import Workbook

from db.database import DatabaseManager
from db.employee_programs_repo import EmployeeProgramsRepo
from db.employees_repo import EmployeesRepo
from db.schema import create_schema
from tabs import employee_summary_tab as summary


@pytest.fixture
def db(tmp_path):
    db = DatabaseManager.get_instance(str(tmp_path / "summary.db"))
    db.initialize()
    create_schema()
    yield db
    db.close_all()


@pytest.mark.parametrize("program_headers, program_values", [
    ([], []),
    (["программа #1 Потребность"], [None]),
    (["Потребность в обучении по программам"], [None]),
])
def test_import_employee_list_preserves_training(
    db, tmp_path, monkeypatch, program_headers, program_values,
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
    warning = Mock()
    monkeypatch.setattr(summary.QMessageBox, "warning", warning)
    message = Mock()
    monkeypatch.setattr(summary, "safe_message_box", message)
    tab = SimpleNamespace(refresh_table=Mock())

    summary.EmployeeSummaryTab._import_xlsx(tab)

    warning.assert_not_called()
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


def test_import_existing_template_with_training(db, tmp_path, monkeypatch):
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
    summary.EmployeeSummaryTab._import_xlsx(SimpleNamespace(refresh_table=Mock()))

    assert "Импортировано: 1" in message.call_args.args[-1]
    employee = EmployeesRepo.get_by_snils("112-233-445 95")
    assert employee["required_programs"] == "1;2"
    first, second = EmployeeProgramsRepo.get_by_employee(employee["id"])
    assert (first["program_id"], first["need_training"]) == (1, 1)
    assert (second["program_id"], second["need_training"]) == (2, 1)
    assert (second["exam_date"], second["protocol"], second["base_no"]) == ("01.10.2026", "101", "202")
