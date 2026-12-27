"""Controlled failure messages for the attendance import.

Exception text from drivers and HTTP clients can embed credentials in forms no
pattern reliably catches, so only these fixed messages are ever persisted or logged.
"""
from __future__ import annotations

import re
from zoneinfo import ZoneInfoNotFoundError

from googleapiclient.errors import HttpError
from sqlalchemy.exc import SQLAlchemyError

from .google_sheets import GoogleSheetError

UNCONFIGURED = "SIGMA_GOOGLE_CREDENTIALS_PATH is not configured"
QUOTA_EXCEEDED = "Google Sheets read quota was exceeded. Wait about a minute and try again."
SHEET_NOT_FOUND = "Could not find the configured Google spreadsheet shared with the service account"
SHEET_AMBIGUOUS = "Found multiple matching Google spreadsheets; set SIGMA_GOOGLE_SHEET_ID explicitly"
GOOGLE_FAILED = "Google Sheets request failed"
DATABASE_FAILED = "Attendance import failed while writing to the database"
INVALID_TIMEZONE = "SIGMA_TIMEZONE is not a known time zone"
IMPORT_FAILED = "Attendance import failed"
UNEXPECTED = "Attendance import raised unexpectedly"

_ALLOWED = frozenset({
    UNCONFIGURED, QUOTA_EXCEEDED, SHEET_NOT_FOUND, SHEET_AMBIGUOUS,
    GOOGLE_FAILED, DATABASE_FAILED, INVALID_TIMEZONE, IMPORT_FAILED, UNEXPECTED,
})
_GOOGLE_STATUS = re.compile(r"Google API error [1-5][0-9]{2}")


def controlled_failure(message: str | None) -> str:
    """Return ``message`` only when it is one of the fixed failure messages."""
    if isinstance(message, str) and (message in _ALLOWED or _GOOGLE_STATUS.fullmatch(message)):
        return message
    return IMPORT_FAILED


def _google_status(exc: BaseException | None) -> str | None:
    if not isinstance(exc, HttpError):
        return None
    status = getattr(exc.resp, "status", None)
    if type(status) is int and 100 <= status <= 599:
        return QUOTA_EXCEEDED if status == 429 else f"Google API error {status}"
    return GOOGLE_FAILED


def failure_message(exc: BaseException) -> str:
    """Map an import exception onto a fixed message without copying its text."""
    status = _google_status(exc) or _google_status(exc.__cause__)
    if status is not None:
        return status
    if isinstance(exc, GoogleSheetError):
        text = str(exc)
        if text == UNCONFIGURED:
            return UNCONFIGURED
        if text == QUOTA_EXCEEDED:
            return QUOTA_EXCEEDED
        if text.startswith("Could not find a Google spreadsheet named "):
            return SHEET_NOT_FOUND
        if text.startswith("Found multiple spreadsheets named "):
            return SHEET_AMBIGUOUS
        return GOOGLE_FAILED
    if isinstance(exc, SQLAlchemyError):
        return DATABASE_FAILED
    if isinstance(exc, ZoneInfoNotFoundError):
        # Its text embeds the configured key; only the fixed message is reported.
        return INVALID_TIMEZONE
    return IMPORT_FAILED
