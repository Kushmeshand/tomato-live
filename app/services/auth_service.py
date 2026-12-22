from __future__ import annotations

from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AuthenticationError, ConflictError, ForbiddenError
from app.core.security import create_access_token, hash_password, verify_password
from app.models.enums import UserRole
from app.models.user import User
from app.repositories.customer_repository import CustomerRepository
from app.repositories.rider_repository import RiderRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse, UserResponse


def to_user_response(user: User) -> UserResponse:
    customer_id = user.customer_profile.id if user.customer_profile is not None else None
    rider_id = user.rider_profile.id if user.rider_profile is not None else None
    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
        customer_id=customer_id,
        rider_id=rider_id,
    )


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)
        self.customer_repo = CustomerRepository(session)
        self.rider_repo = RiderRepository(session)

    async def register(self, payload: RegisterRequest) -> TokenResponse:
        if payload.role == UserRole.ADMIN:
            raise ForbiddenError(
                code="ADMIN_REGISTRATION_FORBIDDEN",
                message="Admin accounts cannot be created via public registration.",
            )

        existing = await self.user_repo.get_by_email(payload.email)
        if existing is not None:
            raise ConflictError(
                code="EMAIL_ALREADY_EXISTS",
                message="A user with this email address already exists.",
            )

        password_hash = hash_password(payload.password)
        try:
            user = await self.user_repo.create(
                email=payload.email,
                full_name=payload.full_name,
                password_hash=password_hash,
                role=payload.role,
            )

            if payload.role == UserRole.CUSTOMER:
                await self.customer_repo.create(
                    user_id=user.id,
                    phone=payload.phone,
                    default_address=payload.default_address,
                    default_latitude=payload.default_latitude,
                    default_longitude=payload.default_longitude,
                )
            elif payload.role == UserRole.RIDER:
                await self.rider_repo.create(
                    user_id=user.id,
                    capacity=payload.capacity,
                    vehicle_number=payload.vehicle_number,
                )

            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictError(
                code="EMAIL_ALREADY_EXISTS",
                message="A user with this email address already exists.",
            ) from exc

        created = await self.user_repo.get_by_id(user.id)
        assert created is not None

        token, expires_in = create_access_token(
            subject=created.id,
            role=created.role.value,
        )
        return TokenResponse(
            access_token=token,
            token_type="bearer",
            expires_in=expires_in,
            user=to_user_response(created),
        )

    async def login(self, payload: LoginRequest) -> TokenResponse:
        user = await self.user_repo.get_by_email(payload.email)
        if user is None or not verify_password(payload.password, user.password_hash):
            raise AuthenticationError(
                code="INVALID_CREDENTIALS",
                message="Invalid email or password.",
            )
        if not user.is_active:
            raise ForbiddenError(
                code="USER_INACTIVE",
                message="This user account is deactivated.",
            )

        token, expires_in = create_access_token(
            subject=user.id,
            role=user.role.value,
        )
        return TokenResponse(
            access_token=token,
            token_type="bearer",
            expires_in=expires_in,
            user=to_user_response(user),
        )

    async def get_profile(self, user_id: UUID) -> UserResponse:
        user = await self.user_repo.get_by_id(user_id)
        if user is None:
            raise AuthenticationError(code="USER_NOT_FOUND", message="User not found.")
        return to_user_response(user)
