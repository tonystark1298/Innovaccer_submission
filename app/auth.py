"""Bearer-token auth that resolves a request to a tenant id.

Minimal by design (static token map in config). The important part for the
brief is that *every* authenticated request yields a tenant id that all
downstream queries are scoped by.
"""
from __future__ import annotations

from fastapi import Depends, Header, HTTPException, status

from .config import get_settings


def require_tenant(authorization: str | None = Header(default=None)) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1].strip()
    tenant = get_settings().tenant_tokens.get(token)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer token",
        )
    return tenant


TenantDep = Depends(require_tenant)
