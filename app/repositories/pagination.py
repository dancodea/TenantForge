import base64
import json
import uuid
from datetime import datetime
from typing import Any

from fastapi import Request
from sqlalchemy import Select, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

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


async def paginate_keyset[ModelT](
    session: AsyncSession,
    stmt: Select[ModelT],
    *,
    sort_col: InstrumentedAttribute[Any],
    id_col: InstrumentedAttribute[uuid.UUID],
    limit: int,
    cursor: str | None = None,
    descending: bool = True,
    is_datetime: bool = True,
) -> tuple[list[ModelT], str | None, bool]:
    """Execute a keyset-paginated query and return (items, next_cursor, has_more)."""
    if cursor is not None:
        cursor_val: datetime | str
        if is_datetime:
            cursor_val, cursor_id = decode_datetime_cursor(cursor)
        else:
            raw_val, cursor_id = decode_cursor(cursor)
            cursor_val = str(raw_val)

        if descending:
            stmt = stmt.where(
                or_(
                    sort_col < cursor_val,
                    and_(sort_col == cursor_val, id_col < cursor_id),
                )
            )
        else:
            stmt = stmt.where(
                or_(
                    sort_col > cursor_val,
                    and_(sort_col == cursor_val, id_col > cursor_id),
                )
            )

    order_expr = (sort_col.desc(), id_col.desc()) if descending else (sort_col.asc(), id_col.asc())
    result = await session.execute(stmt.order_by(*order_expr).limit(limit + 1))
    rows = list(result.scalars().all())

    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = (
        encode_cursor(getattr(items[-1], sort_col.key), getattr(items[-1], id_col.key))
        if has_more
        else None
    )
    return items, next_cursor, has_more
