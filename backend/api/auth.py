"""Authentication and session management endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from backend.security.auth import AuthManager
from .deps import client_ip, get_state, require_auth

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class SetupRequest(BaseModel):
    username: str = Field(default="rigel", min_length=1, max_length=64)
    password: str = Field(min_length=6, max_length=256)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=6, max_length=256)


def _cookie_secure_flag(request: Request, setting: str) -> bool:
    if setting == "true":
        return True
    if setting == "false":
        return False
    return request.url.scheme == "https"


@router.get("/status")
async def auth_status(request: Request):
    state = get_state(request)
    if not state.cfg.auth.enabled:
        return {
            "auth_enabled": False,
            "authenticated": True,
            "setup_required": False,
            "username": state.cfg.auth.username,
            "csrf_token": "",
        }
    setup_req = not state.auth.has_users()
    raw = request.cookies.get(AuthManager.COOKIE_NAME)
    if raw:
        ok, th = state.auth.verify_token_signature(raw)
        if ok:
            sess = state.db.get_session(th)
            if sess:
                return {
                    "auth_enabled": True,
                    "authenticated": True,
                    "setup_required": False,
                    "username": sess["username"],
                    "csrf_token": sess["csrf_token"],
                }
    return {
        "auth_enabled": True,
        "authenticated": False,
        "setup_required": setup_req,
        "username": None,
        "csrf_token": None,
    }


@router.post("/setup")
async def initial_setup(body: SetupRequest, request: Request, response: Response):
    state = get_state(request)
    if state.auth.has_users():
        raise HTTPException(status_code=409, detail="Authentication is already initialized")
    ip = client_ip(request)
    if ip not in ("127.0.0.1", "::1", "testclient"):
        raise HTTPException(
            status_code=403,
            detail="Initial password setup is only permitted from localhost or CLI manage_users.py",
        )
    state.auth.set_user_password(body.username, body.password)
    state.db.log_audit("auth_setup", actor=body.username, detail={"ip": ip})
    raw_token, token_hash, csrf_token, exp = state.auth.create_session_token()
    state.db.create_session(
        token_hash, body.username, csrf_token, exp, request.headers.get("user-agent", "")
    )
    response.set_cookie(
        key=AuthManager.COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure_flag(request, state.cfg.auth.cookie_secure),
        max_age=state.auth.session_ttl_seconds,
        path="/",
    )
    return {"ok": True, "username": body.username, "csrf_token": csrf_token}


@router.post("/login")
async def login(body: LoginRequest, request: Request, response: Response):
    state = get_state(request)
    ip = client_ip(request)
    allowed, retry_after = state.login_limiter.check(ip)
    if not allowed:
        state.db.log_audit("login_rate_limited", actor=body.username, detail={"ip": ip})
        raise HTTPException(
            status_code=429,
            detail=f"Too many login attempts. Retry in {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )

    if not state.auth.verify_user(body.username, body.password):
        state.db.log_audit("login_failed", actor=body.username, detail={"ip": ip})
        raise HTTPException(status_code=401, detail="Invalid username or password")

    state.login_limiter.reset(ip)
    raw_token, token_hash, csrf_token, exp = state.auth.create_session_token()
    state.db.create_session(
        token_hash, body.username, csrf_token, exp, request.headers.get("user-agent", "")
    )
    state.db.log_audit("login_success", actor=body.username, detail={"ip": ip})
    response.set_cookie(
        key=AuthManager.COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure_flag(request, state.cfg.auth.cookie_secure),
        max_age=state.auth.session_ttl_seconds,
        path="/",
    )
    return {"ok": True, "username": body.username, "csrf_token": csrf_token}


@router.post("/logout")
async def logout(request: Request, response: Response, session=Depends(require_auth)):
    state = get_state(request)
    raw = request.cookies.get(AuthManager.COOKIE_NAME)
    if raw:
        ok, th = state.auth.verify_token_signature(raw)
        if ok:
            state.db.delete_session(th)
    response.delete_cookie(AuthManager.COOKIE_NAME, path="/")
    state.db.log_audit("logout", actor=session.get("username", ""))
    return {"ok": True}


@router.post("/password")
async def change_password(body: PasswordChangeRequest, request: Request, session=Depends(require_auth)):
    state = get_state(request)
    username = session["username"]
    if not state.auth.verify_user(username, body.current_password):
        raise HTTPException(status_code=401, detail="Current password is incorrect")
    state.auth.set_user_password(username, body.new_password)
    state.db.clear_all_sessions()
    state.db.log_audit("password_changed", actor=username)
    return {"ok": True, "message": "Password updated; please sign in again."}
