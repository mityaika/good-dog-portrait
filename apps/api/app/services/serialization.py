"""Session advisory locks cover provider/broker calls across service commits.

The dedicated connection stays pinned until unlock, including on exceptions.
SQLite is supported for development; PostgreSQL provides cross-process locking.
"""

import hashlib
from contextlib import contextmanager
from functools import wraps
from threading import RLock

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

_local_lock = RLock()


@contextmanager
def serialized(db: Session, key: str):
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        with _local_lock:
            yield db
        return
    db.commit()  # Release the caller's pooled connection before acquiring another.
    lock_id = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
    if isinstance(bind, Connection):
        # Inline jobs may nest inside another serialized service on this pinned connection.
        db.execute(text("SELECT pg_advisory_lock(:key)"), {"key": lock_id})
        db.commit()
        try:
            yield db
        finally:
            db.rollback()
            db.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_id})
            db.commit()
        return
    with bind.connect() as connection:
        connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": lock_id})
        connection.commit()
        try:
            with Session(bind=connection, expire_on_commit=False) as locked:
                yield locked
        finally:
            connection.rollback()
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_id})
            connection.commit()
            db.expire_all()


def serialized_entity(namespace: str, model, *, slot: bool = False):
    def decorate(method):
        @wraps(method)
        def wrapped(self, db, entity, *args, **kwargs):
            entity_id = entity if isinstance(entity, str) else entity.id
            slot_key = args[0] if args else kwargs.get("slot_index")
            key = f"{namespace}:{entity_id}" + (f":{slot_key}" if slot else "")
            with serialized(db, key) as locked:
                current = locked.get(model, entity_id, populate_existing=True)
                return method(self, locked, entity_id if isinstance(entity, str) else current, *args, **kwargs)

        return wrapped

    return decorate
