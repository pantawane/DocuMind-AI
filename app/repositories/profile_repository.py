"""Persistence for documind.profiles.

Every profile transaction binds the caller's verified identity as a
transaction-local setting, with explicit profile-only scope. Profile
creation uses PostgreSQL conflict handling (`ON CONFLICT DO NOTHING`):
simultaneous first-login requests insert at most one row and never modify
an existing row - active or inactive.
"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.exceptions import AuthorizationError
from app.db.models.profile import Profile
from app.db.postgres import DatabaseError, session_scope


class ProfileRepository:
    """Repository over ``documind.profiles`` using short SQLAlchemy transactions."""

    def __init__(
        self, session_scope: Callable[[], AbstractContextManager[Session]] = session_scope
    ) -> None:
        self._session_scope = session_scope

    @contextmanager
    def _transaction(self, user_id: UUID) -> Iterator[Session]:
        """Bind the subject before any profile query, without selecting a tenant."""
        with self._session_scope() as session:
            session.execute(
                text("SELECT set_config('app.current_profile_id', :uid, true), "
                     "set_config('app.current_organization_id', '', true), "
                     "set_config('app.profile_only', '1', true)"),
                {"uid": str(user_id)},
            )
            yield session

    def create_if_absent(self, user_id: UUID) -> Profile:
        with self._transaction(user_id) as session:
            session.execute(
                text("INSERT INTO documind.profiles (id) VALUES (:id) ON CONFLICT (id) DO NOTHING"),
                {"id": user_id},
            )
            # A competing insert can win after our INSERT snapshot. A separate
            # READ COMMITTED statement sees the winner without a dummy UPDATE.
            profile = session.get(Profile, user_id)
            if profile is None:
                raise DatabaseError()
            return profile

    def update_display_name(self, user_id: UUID, display_name: str) -> Profile | None:
        with self._transaction(user_id) as session:
            result = session.execute(
                text("UPDATE documind.profiles SET display_name = :name WHERE id = :id AND active"),
                {"name": display_name, "id": user_id},
            )
            profile = session.get(Profile, user_id)
            if profile is not None and not profile.active:
                raise AuthorizationError("Profile inactive.", "profile.inactive")
            return profile if result.rowcount == 1 else None

    def get(self, user_id: UUID) -> Profile | None:
        with self._transaction(user_id) as session:
            return session.get(Profile, user_id)
