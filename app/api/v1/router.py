from fastapi import APIRouter

from app.api.v1 import (
    api_keys,
    audit_logs,
    auth,
    billing,
    health,
    invitations,
    members,
    organizations,
    projects,
    roles,
    tasks,
    usage,
    users,
    webhooks,
)

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health.router)
api_v1_router.include_router(auth.router)
api_v1_router.include_router(users.router)
api_v1_router.include_router(organizations.router)
api_v1_router.include_router(members.router)
api_v1_router.include_router(invitations.router)
api_v1_router.include_router(roles.router)
api_v1_router.include_router(api_keys.router)
api_v1_router.include_router(projects.router)
api_v1_router.include_router(tasks.router)
api_v1_router.include_router(usage.router)
api_v1_router.include_router(billing.router)
api_v1_router.include_router(audit_logs.router)
api_v1_router.include_router(webhooks.router)
