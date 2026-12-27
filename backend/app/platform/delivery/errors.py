"""The dedicated delivery exception and its handler payload.

The generic `HTTPException` handler hard-codes `code="HTTP_ERROR"` for every
`HTTPException` (`backend/app/main.py`), which is exactly right for 401/403/404 —
an unauthorized response must not reveal anything through its code either — and
exactly wrong for a business conflict the actor can already see. Delivery code
therefore raises `DeliveryError` for every *coded* refusal and a plain
`HTTPException(404, "Not found")` for every existence-style one.
"""

from ...schemas import DeliveryErrorCode


class DeliveryError(Exception):
    """A coded delivery refusal: stable `error.code`, structured `error.details`.

    `headers` exists for the two coded responses that carry one — `Retry-After: 1`
    on the 503 (§3.6) — and is passed through by the handler, which the envelope
    `HTTPException` handler would not do on its own.
    """

    def __init__(
        self,
        status_code: int,
        code: DeliveryErrorCode,
        message: str,
        details: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}
        self.headers = headers


__all__ = ["DeliveryError"]
