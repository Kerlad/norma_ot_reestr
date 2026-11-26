import logging
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from db import DatabaseManager, EmployeeProgramsRepo, EmployeesRepo
from utils.constants import MAX_XLSX_FILE_SIZE_MB, MAX_XLSX_ROWS, VALID_PROGRAMS
from utils.exceptions import ImportCancelledError
from utils.record_rules import cell_text, format_snils, id_cell_text, normalize_date


logger = logging.getLogger(__name__)


class SummaryXlsxError(ValueError):
    """Import validation error with a message safe to display."""


def import_summary_xlsx(
    file_path: str,
    *,
    progress_callback: Callable[[int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[int, int, bool]:
    """Import a staff list or a summary template and return counts and the template type."""
    def check_cancelled():
        if cancel_check is not None and cancel_check():
            raise ImportCancelledError()

    check_cancelled()
    if Path(file_path).stat().st_size > MAX_XLSX_FILE_SIZE_MB * 1024 * 1024:
        raise SummaryXlsxError(f"Файл превышает лимит {MAX_XLSX_FILE_SIZE_MB} МБ.")

    from openpyxl import load_workbook

    with closing(load_workbook(file_path, data_only=True, read_only=True)) as workbook:
        sheet = workbook.active
        # Some spreadsheet editors write inaccurate dimensions in the worksheet metadata.
        sheet.reset_dimensions()
        with closing(sheet.iter_rows(values_only=True)) as rows:
            check_cancelled()
            return _import_rows(rows, progress_callback, check_cancelled)


def _import_rows(rows, progress_callback, check_cancelled) -> tuple[int, int, bool]:
    headers = [str(value or '').strip() for value in next(rows, ())]
    col_map = {h: i for i, h in enumerate(headers)}

    if 'СНИЛС' not in col_map:
        raise SummaryXlsxError("Не найден столбец «СНИЛС».")

    snils_col = col_map['СНИЛС']
    last_name_col = col_map.get('Фамилия')
    first_name_col = col_map.get('Имя')
    middle_name_col = col_map.get('Отчество')
    position_col = col_map.get('Должность')
    fio_col = col_map.get('ФИО')

    program_cols = {}
    for p in VALID_PROGRAMS:
        need_key = f"программа #{p} Потребность"
        date_key = f"программа #{p} Дата обучения"
        proto_key = f"программа #{p} Протокол"
        reg_key = f"программа #{p} Рег.№"
        if need_key in col_map:
            program_cols[p] = {
                'need': col_map[need_key],
                'date': col_map.get(date_key),
                'protocol': col_map.get(proto_key),
                'reg': col_map.get(reg_key),
            }

    hidden_col = col_map.get('Потребность в обучении по программам')

    employee_list = not program_cols and hidden_col is None
    if employee_list and fio_col is None and (last_name_col is None or first_name_col is None):
        raise SummaryXlsxError("Добавьте столбец «ФИО» или два столбца «Фамилия» и «Имя».")

    imported = 0
    skipped = 0
    check_cancelled()
    with DatabaseManager.get_instance().transaction() as conn:
        for row_num, row in enumerate(rows, start=2):
            check_cancelled()
            if row_num > MAX_XLSX_ROWS:
                raise SummaryXlsxError(f"Превышено максимальное количество строк: {MAX_XLSX_ROWS}.")
            if progress_callback is not None and (row_num == 2 or row_num % 100 == 0):
                progress_callback(row_num)
            if all(value is None for value in row):
                continue
            row += (None,) * (len(headers) - len(row))
            snils_fmt = format_snils(id_cell_text(row[snils_col], 'snils'))
            if not snils_fmt:
                logger.info("Import: row %d skipped — invalid SNILS", row_num)
                skipped += 1
                continue

            last_name = cell_text(row[last_name_col]) if last_name_col is not None else ''
            first_name = cell_text(row[first_name_col]) if first_name_col is not None else ''
            middle_name = cell_text(row[middle_name_col]) if middle_name_col is not None else ''
            position = cell_text(row[position_col]) if position_col is not None else ''
            if (not last_name or not first_name) and fio_col is not None:
                parts = cell_text(row[fio_col]).split()
                if parts:
                    last_name = parts[0]
                if len(parts) >= 2:
                    first_name = parts[1]
                if len(parts) >= 3:
                    middle_name = ' '.join(parts[2:])
            if employee_list and (not last_name or not first_name):
                skipped += 1
                continue

            required_programs = set()
            has_training_values = False
            if hidden_col is not None:
                hidden_val = cell_text(row[hidden_col])
                if hidden_val:
                    has_training_values = True
                    for program in hidden_val.replace(';', ',').split(','):
                        program = program.strip()
                        if program in VALID_PROGRAMS:
                            required_programs.add(program)

            for p, cols in program_cols.items():
                val = cell_text(row[cols['need']]).lower()
                if val:
                    has_training_values = True
                if val in ('1', 'да', 'true', 'yes'):
                    required_programs.add(p)

            emp_data = {
                'snils': snils_fmt,
                'last_name': last_name, 'first_name': first_name, 'middle_name': middle_name,
            }
            if position or not employee_list:
                emp_data['position'] = position
            if has_training_values:
                emp_data['required_programs'] = ';'.join(sorted(required_programs))
            emp_id = EmployeesRepo.upsert(emp_data, conn=conn)
            for p in required_programs:
                prog_data = {'program_id': int(p), 'need_training': 1}
                if p in program_cols:
                    cols = program_cols[p]
                    if cols['date'] is not None:
                        date_val = row[cols['date']]
                        if date_val is not None:
                            prog_data['exam_date'] = normalize_date(date_val) or cell_text(date_val)
                    if cols['protocol'] is not None:
                        pval = row[cols['protocol']]
                        if pval is not None:
                            prog_data['protocol'] = cell_text(pval)
                    if cols['reg'] is not None:
                        rval = row[cols['reg']]
                        if rval is not None:
                            prog_data['base_no'] = cell_text(rval)
                EmployeeProgramsRepo.upsert(emp_id, prog_data, conn=conn)
            imported += 1
        check_cancelled()
    return imported, skipped, employee_list
