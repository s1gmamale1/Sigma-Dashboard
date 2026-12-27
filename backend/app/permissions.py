"""Legacy dashboard permissions and W3 platform role-to-area authorization.

Legacy payloads retain their existing permission names. The W3 platform map is
shared by API enforcement and login/session navigation capabilities; denied
platform areas return generic 404s after the existing user/password gate.
"""

from collections.abc import Callable

from fastapi import Depends, HTTPException

from .models import USER_ROLES, User

# Every guardable surface in the app. `users` is the admin-only management area.
DATA_AREAS = ("attendance", "reports", "performance", "goals", "projects", "sheets")
AREAS = (*DATA_AREAS, "users")
ACTIONS = ("read", "write")

ROLE_PERMISSIONS: dict[str, dict[str, tuple[str, ...]]] = {
    "admin": {area: ("read", "write") for area in AREAS},
    "manager": {area: ("read", "write") for area in DATA_AREAS},
    "viewer": {area: ("read",) for area in DATA_AREAS},
}


def has_permission(role: str, area: str, action: str) -> bool:
    return action in ROLE_PERMISSIONS.get(role, {}).get(area, ())


def can_write(role: str) -> bool:
    """True if the role can write *anything* — i.e. it is not a read-only role."""
    return any("write" in actions for actions in ROLE_PERMISSIONS.get(role, {}).values())


def permissions_for(role: str) -> dict[str, list[str]]:
    """Serializable permission map for the `/auth/me` response."""
    return {area: list(actions) for area, actions in ROLE_PERMISSIONS.get(role, {}).items()}


# W3/W4 platform surfaces only. Legacy permissions above remain the legacy contract.
PLATFORM_AREAS = ("home", "team", "performance", "people", "projects", "administration")
_PLATFORM_ROLE_AREAS: dict[str, dict[str, tuple[str, ...]]] = {
    "admin": {
        "home": ("read",),
        "team": ("read", "write"),
        "performance": ("read", "write"),
        "people": ("read", "write"),
        "projects": ("read", "write"),
        "administration": ("read", "write"),
    },
    "manager": {
        "home": ("read",),
        "team": ("read", "write"),
        "performance": ("read", "write"),
        "people": ("read", "write"),
        # Project Managers may create projects and manage the ones assigned to
        # them; *which* projects is object-level authority (§4.2), never an area.
        "projects": ("read", "write"),
    },
    # A `viewer` gets read only on `projects`. The deliberate asymmetry (§4.1): an
    # assignee must still update and submit *their own* tasks, so those two routes
    # gate on read and authorize at the object level by assignment.
    "viewer": {
        area: ("read",) for area in ("home", "team", "performance", "people", "projects")
    },
}


def can_access_area(role: str, area: str, *, write: bool = False) -> bool:
    """Unknown roles and surfaces fail closed; write also requires read authority."""
    actions = _PLATFORM_ROLE_AREAS.get(role, {}).get(area, ())
    return "read" in actions and (not write or "write" in actions)


def areas_for_role(role: str) -> dict[str, dict[str, bool]]:
    """Fresh serializable capabilities from the same map used for enforcement."""
    return {
        area: {"read": can_access_area(role, area), "write": can_access_area(role, area, write=True)}
        for area in PLATFORM_AREAS
    }


def require_area(area: str, *, write: bool = False) -> Callable[..., User]:
    """Platform user auth + password gate, then generic not-found on denied areas."""
    # auth imports the legacy can_write helper, so defer this import until router setup.
    from .auth import require_view

    def authorized_user(user: User = Depends(require_view)) -> User:
        if not can_access_area(user.role, area, write=write):
            raise HTTPException(status_code=404, detail="Not found")
        return user

    return authorized_user


__all__ = [
    "ACTIONS",
    "AREAS",
    "DATA_AREAS",
    "PLATFORM_AREAS",
    "ROLE_PERMISSIONS",
    "USER_ROLES",
    "areas_for_role",
    "can_access_area",
    "can_write",
    "has_permission",
    "permissions_for",
    "require_area",
]
