import base64
import json
import uuid
from datetime import datetime

from fastapi import Request

from app.core.errors import ValidationError


def encode_cursor(sort_value: datetime | str | int, row_id: uuid.UUID) -> str:
    """Encode a keyset pagination cursor as URL-safe base64 JSON."""
    serialized = sort_value.isoformat() if isinstance(sort_value, datetime) else sort_value
    payload = json.dumps({"v": serialized, "id": str(row_id)}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def decode_cursor(cursor: str) -> tuple[str | int, uuid.UUID]:
    """Decode a keyset pagination cursor or raise 400 ValidationError."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict) or "v" not in data or "id" not in data:
            raise ValueError("Missing cursor fields")
        row_id = uuid.UUID(str(data["id"]))
        val = data["v"]
        if not isinstance(val, (str, int)):
            raise ValueError("Invalid cursor sort value")
        return val, row_id
    except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValidationError(
            "Invalid pagination cursor.",
            details={"field": "cursor"},
        ) from exc


def decode_datetime_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Decode a cursor whose sort key is an ISO-8601 datetime."""
    val, row_id = decode_cursor(cursor)
    if not isinstance(val, str):
        raise ValidationError("Invalid pagination cursor.", details={"field": "cursor"})
    try:
        dt = datetime.fromisoformat(val)
    except ValueError as exc:
        raise ValidationError("Invalid pagination cursor.", details={"field": "cursor"}) from exc
    return dt, row_id


def reject_unknown_query_params(request: Request, allowed: frozenset[str]) -> None:
    """Reject unknown query parameters with 400 so typos are caught early."""
    unknown = sorted(set(request.query_params.keys()) - allowed)
    if unknown:
        raise ValidationError(
            f"Unknown query parameter(s): {', '.join(unknown)}.",
            details={"unknown_params": unknown},
        )
