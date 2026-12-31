"""User profile provisioning and self-service updates.

A profile is provisioned from the verified JWT subject only: this service
never accepts a caller-supplied identity. The ``profiles`` table stores no
authentication material - no passwords, JWTs or refresh tokens - and this
service never adds any.

Database transactions are short and never span external calls: JWT
verification happens in the API dependency before the profile service is
invoked, and the repository opens, commits (or rolls back) and closes its
own transaction for each call.
"""

from uuid import UUID

from app.auth.tokens import AuthenticatedPrincipal
from app.core.exceptions import AuthorizationError, ValidationError
from app.db.models.profile import Profile
from app.repositories.profile_repository import ProfileRepository

_MAX_DISPLAY_NAME_LENGTH = 100


def verified_subject(principal: AuthenticatedPrincipal) -> UUID:
    """Only the authentication dependency supplies the principal."""
    if (not isinstance(principal, AuthenticatedPrincipal)
            or not isinstance(principal.user_id, UUID) or not principal.user_id.int):
        raise ValidationError("Invalid identity.", error_code="profile.invalid_identity")
    return principal.user_id


def validate_display_name(value: str) -> str:
    """Validate and normalize a caller-supplied display name.

    The name must be non-empty after stripping, no longer than
    :data:`_MAX_DISPLAY_NAME_LENGTH` characters and free of control
    characters. The stripped value is returned.
    """
    if not isinstance(value, str):
        raise ValidationError("Display name must be a string.", error_code="profile.invalid_display_name")
    if len(value) > _MAX_DISPLAY_NAME_LENGTH:
        raise ValidationError(
            f"Display name must be at most {_MAX_DISPLAY_NAME_LENGTH} characters.",
            error_code="profile.invalid_display_name",
        )
    if not value.isprintable():
        raise ValidationError(
            "Display name must not contain control characters.",
            error_code="profile.invalid_display_name",
        )
    if not any(c.isalnum() for c in value):
        raise ValidationError(
            "Display name must include a letter or number.",
            error_code="profile.invalid_display_name",
        )
    return value.strip()


class ProfileService:
    def __init__(self, repository: ProfileRepository | None = None) -> None:
        self._repository = repository or ProfileRepository()

    def provision_profile(self, principal: AuthenticatedPrincipal) -> Profile:
        """Provision the profile for a verified subject, idempotently.

        Existing rows - including inactive ones - are never touched, so
        simultaneous first-login requests converge on one unchanged row.
        """
        profile = self._repository.create_if_absent(verified_subject(principal))
        if not profile.active:
            raise AuthorizationError("Profile inactive.", "profile.inactive")
        return profile

    def get_profile(self, principal: AuthenticatedPrincipal) -> Profile | None:
        profile = self._repository.get(verified_subject(principal))
        if profile is not None and not profile.active:
            raise AuthorizationError("Profile inactive.", "profile.inactive")
        return profile

    def update_profile(self, principal: AuthenticatedPrincipal, display_name: str) -> Profile | None:
        """Update the approved self-service field (``display_name`` only).

        Returns ``None`` when no profile exists for the subject. Protected
        fields are not modifiable through this path.
        """
        user_id = verified_subject(principal)
        name = validate_display_name(display_name)
        return self._repository.update_display_name(user_id, name)


_service = ProfileService()


def provision_profile(principal: AuthenticatedPrincipal) -> Profile:
    return _service.provision_profile(principal)


def get_profile(principal: AuthenticatedPrincipal) -> Profile | None:
    return _service.get_profile(principal)


def update_profile(principal: AuthenticatedPrincipal, display_name: str) -> Profile | None:
    return _service.update_profile(principal, display_name)
