import re
from typing import Any

import psycopg
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import URL, ExceptionContext
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import get_settings


def _withhold_row_values(context: ExceptionContext) -> None:
    """Keep research data out of database error text, which is logged and saved on failed tasks (X.301.1).

    `hide_parameters` covers what SQLAlchemy adds. PostgreSQL's own message also quotes data: DETAIL and CONTEXT hold
    the refused row or key, and a data exception (class 22) quotes the value it could not convert. Only the primary
    message is kept; the rest stays readable on `error.diag` for code that needs it.
    """
    error = context.original_exception
    message = error.diag.message_primary if isinstance(error, psycopg.Error) else None
    if message is None:  # raised by the driver itself, which has no row to quote
        return
    if (error.sqlstate or "").startswith("22"):
        message = re.sub(r'".*"', '"[withheld]"', message, flags=re.DOTALL)
    error.args = (message,)
    if context.sqlalchemy_exception is not None:  # already formatted from the original text
        name = f"{type(error).__module__}.{type(error).__name__}"
        context.sqlalchemy_exception.args = (f"({name}) {message}",)


def build_engine(url: str | URL, **options: Any) -> Engine:
    """An engine whose errors and statement logs never show bound values or row contents."""
    built = create_engine(url, hide_parameters=True, **options)
    event.listen(built, "handle_error", _withhold_row_values)
    return built


engine = build_engine(get_settings().database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
