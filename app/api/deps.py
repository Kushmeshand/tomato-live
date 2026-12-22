from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AuthenticationError, ForbiddenError
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.repositories.user_repository import UserRepository

bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Validate Bearer JWT token and load the authenticated User from PostgreSQL/SQLite."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError(
            code="MISSING_TOKEN",
            message="Authorization header with Bearer token is required.",
        )

    payload = decode_access_token(credentials.credentials)
    raw_sub = payload.get("sub")
    if not isinstance(raw_sub, str):
        raise AuthenticationError(code="INVALID_TOKEN", message="Token subject is invalid.")

    try:
        user_id = UUID(raw_sub)
    except ValueError as exc:
        raise AuthenticationError(code="INVALID_TOKEN", message="Token subject is invalid.") from exc

    user = await UserRepository(db).get_by_id(user_id)
    if user is None:
        raise AuthenticationError(code="USER_NOT_FOUND", message="Authenticated user not found.")
    if not user.is_active:
        raise ForbiddenError(code="USER_INACTIVE", message="This user account is deactivated.")

    return user


def require_roles(*allowed_roles: UserRole) -> Callable[..., User]:
    """Dependency factory enforcing Role-Based Access Control (RBAC)."""
    allowed = frozenset(allowed_roles)

    async def _role_checker(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in allowed:
            raise ForbiddenError(
                code="FORBIDDEN",
                message=(
                    f"Role '{current_user.role.value}' is not authorized to access this resource."
                ),
            )
        return current_user

    return _role_checker
