from typing import Final

ALL_PERMISSIONS: Final[tuple[str, ...]] = (
    "org:read",
    "org:update",
    "org:delete",
    "org:transfer",
    "members:read",
    "members:invite",
    "members:update",
    "members:remove",
    "roles:read",
    "roles:manage",
    "apikeys:read",
    "apikeys:manage",
    "projects:read",
    "projects:write",
    "projects:delete",
    "tasks:read",
    "tasks:write",
    "tasks:delete",
    "usage:read",
    "billing:read",
    "billing:manage",
    "audit:read",
    "webhooks:read",
    "webhooks:manage",
)

PERMISSION_SET: Final[frozenset[str]] = frozenset(ALL_PERMISSIONS)

PERMISSION_DESCRIPTIONS: Final[dict[str, str]] = {
    "org:read": "Read organization details and settings",
    "org:update": "Update organization profile and settings",
    "org:delete": "Delete the organization",
    "org:transfer": "Transfer organization ownership",
    "members:read": "List and inspect organization members",
    "members:invite": "Invite new members and manage invitations",
    "members:update": "Update member roles",
    "members:remove": "Remove members from the organization",
    "roles:read": "List and inspect organization roles",
    "roles:manage": "Create, update, and delete custom roles",
    "apikeys:read": "List and inspect API keys",
    "apikeys:manage": "Create, update, rotate, and revoke API keys",
    "projects:read": "List and read projects",
    "projects:write": "Create, update, archive, and restore projects",
    "projects:delete": "Delete projects",
    "tasks:read": "List and read tasks",
    "tasks:write": "Create, update, and assign tasks",
    "tasks:delete": "Delete tasks",
    "usage:read": "Read organization usage metrics and plan limits",
    "billing:read": "Read subscription and billing state",
    "billing:manage": "Change plans, cancel, or resume subscriptions",
    "audit:read": "Read and export organization audit logs",
    "webhooks:read": "List and inspect webhook endpoints and deliveries",
    "webhooks:manage": "Create, update, test, rotate, and delete webhooks",
}

API_KEY_ALLOWED_PERMISSIONS: Final[frozenset[str]] = frozenset(
    {
        "projects:read",
        "projects:write",
        "projects:delete",
        "tasks:read",
        "tasks:write",
        "tasks:delete",
        "usage:read",
    }
)

OWNER_ONLY_PERMISSIONS: Final[frozenset[str]] = frozenset({"org:delete", "org:transfer"})

SYSTEM_ROLES: Final[dict[str, tuple[str, list[str]]]] = {
    "owner": (
        "Full control over the organization, billing, and ownership",
        list(ALL_PERMISSIONS),
    ),
    "admin": (
        "Manage members, roles, API keys, webhooks, billing, and projects",
        [perm for perm in ALL_PERMISSIONS if perm not in OWNER_ONLY_PERMISSIONS],
    ),
    "member": (
        "Create and manage projects and tasks",
        [
            "org:read",
            "members:read",
            "roles:read",
            "projects:read",
            "projects:write",
            "tasks:read",
            "tasks:write",
            "tasks:delete",
            "usage:read",
        ],
    ),
    "viewer": (
        "Read-only access to organization projects and tasks",
        [
            "org:read",
            "members:read",
            "roles:read",
            "projects:read",
            "tasks:read",
        ],
    ),
}
