"""
CSV downloads (reports, subscribers). Port of the frontend's `lib/csv.ts`.

CSV/formula injection: a cell starting with = + - @ (or tab/CR) is executed as a formula when
the file is opened in Excel or Google Sheets (e.g. a customer named `=HYPERLINK(...)`). Such
text cells get a leading apostrophe so spreadsheets show them as plain text.
"""

import csv
import io

from django.http import HttpResponse

_DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def _cell(value):
    if isinstance(value, int | float):
        return value
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(_DANGEROUS) else text


def csv_response(filename: str, rows: list[list]) -> HttpResponse:
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    for row in rows:
        writer.writerow([_cell(v) for v in row])
    # UTF-8 BOM so Excel shows ৳ and Bangla names correctly.
    response = HttpResponse("\ufeff" + buffer.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
