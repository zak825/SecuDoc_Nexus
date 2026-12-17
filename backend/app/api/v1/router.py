from fastapi import APIRouter

from app.api.v1.endpoints import (
    api_tokens,
    approved,
    audit_logs,
    auth,
    documents,
    exports,
    system,
    users,
)

api_router = APIRouter()
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(users.router, prefix="/users", tags=["users"])
api_router.include_router(documents.router, prefix="/documents", tags=["documents"])
api_router.include_router(exports.router, prefix="/exports", tags=["exports"])
api_router.include_router(approved.router, prefix="/approved", tags=["approved"])
api_router.include_router(api_tokens.router, prefix="/api-tokens", tags=["api-tokens"])
api_router.include_router(audit_logs.router, prefix="/audit-logs", tags=["audit-logs"])
api_router.include_router(system.router, prefix="/system", tags=["system"])
