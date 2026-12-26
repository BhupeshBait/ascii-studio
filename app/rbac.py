"""Roles map to permissions. Routes ask for a permission, never for a role name."""
ROLES: dict[str, frozenset[str]] = {
    "viewer": frozenset({"jobs:read", "jobs:delete"}),                  # read-only studio
    "user":   frozenset({"jobs:read", "jobs:delete", "jobs:create"}),
    "admin":  frozenset({"jobs:read", "jobs:delete", "jobs:create",
                         "jobs:read_any", "jobs:delete_any", "users:manage"}),
}


def can(role: str, permission: str) -> bool:
    return permission in ROLES.get(role, frozenset())
