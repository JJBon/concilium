"""PostgreSQL errors the gateway sends, with their SQLSTATE codes."""

from __future__ import annotations

# the SQLSTATE codes the gateway uses (PostgreSQL's appendix A)
SYNTAX_ERROR = "42601"
UNDEFINED_TABLE = "42P01"
UNDEFINED_COLUMN = "42703"
UNDEFINED_FUNCTION = "42883"
INSUFFICIENT_PRIVILEGE = "42501"  # a rule of the model refused it (MetricRefused)
FEATURE_NOT_SUPPORTED = "0A000"
READ_ONLY = "25006"  # read_only_sql_transaction
IN_FAILED_TRANSACTION = "25P02"
INVALID_DATETIME = "22007"
INVALID_PARAMETER = "22023"
DATA_EXCEPTION = "22000"
NOT_IN_PREREQUISITE_STATE = "55000"
QUERY_CANCELED = "57014"
INVALID_PASSWORD = "28P01"
INVALID_AUTHORIZATION = "28000"
TOO_MANY_CONNECTIONS = "53300"
PROTOCOL_VIOLATION = "08P01"
INVALID_SQL_STATEMENT_NAME = "26000"
INVALID_CURSOR_NAME = "34000"
DUPLICATE_PREPARED = "42P05"
INTERNAL = "XX000"


class PgError(Exception):
    """An error for the client: message, SQLSTATE, an optional hint; FATAL ends the session."""

    def __init__(
        self, message: str, code: str = INTERNAL, hint: str | None = None, severity: str = "ERROR"
    ):
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint or None
        self.severity = severity

    def __repr__(self) -> str:
        return f"PgError({self.code}, {self.message!r})"


def refused(message: str, hint: str | None = None) -> PgError:
    """A query the gateway cannot say as a metric query: feature not supported."""
    return PgError(message, FEATURE_NOT_SUPPORTED, hint)
