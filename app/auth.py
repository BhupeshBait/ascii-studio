import hmac
import logging
import re
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import config, rbac
from .db import get_db
from .models import AuthSession, User, utcnow
from .security import (DUMMY_HASH, RateLimiter, hash_password, needs_rehash, new_token,
                       token_hash, verify_password)

log = logging.getLogger("auth")
USERNAME_RE = re.compile(r"[a-z0-9_.-]{3,32}")
MIN_PASSWORD = 10
COMMON = {"password12", "password123", "1234567890", "qwertyuiop", "iloveyou123", "welcome123",
          "admin12345", "letmein1234", "qwerty12345", "password1234", "abc1234567"}

router = APIRouter(prefix="/api/auth", tags=["auth"])
login_by_account = RateLimiter(5, 15 * 60)
login_by_ip = RateLimiter(30, 15 * 60)
login_by_name = RateLimiter(20, 15 * 60)           # holds even if the IP address is faked
register_by_ip = RateLimiter(5, 60 * 60)


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    remember: bool = False


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


def check_password_strength(username: str, password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise HTTPException(400, f"Password needs at least {MIN_PASSWORD} characters")
    if username in password.lower() or len(set(password)) < 5 or password.lower() in COMMON:
        raise HTTPException(400, "Password is too easy to guess")


def check_new_account(username: str, password: str) -> None:
    if not USERNAME_RE.fullmatch(username):
        raise HTTPException(400, "Username: 3-32 characters, letters, digits, . _ -")
    check_password_strength(username, password)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def too_many(wait: int, message: str) -> HTTPException:
    return HTTPException(429, message, headers={"Retry-After": str(wait)})


def find_session(db: Session, token: str | None) -> tuple[AuthSession, User] | None:
    if not token:
        return None
    row = db.execute(                                   # one query, not two
        select(AuthSession, User).join(User, User.id == AuthSession.user_id)
        .where(AuthSession.token_hash == token_hash(token), AuthSession.expires_at > utcnow(),
               User.is_active.is_(True))).first()
    return (row[0], row[1]) if row else None


def current_session(request: Request, db: Session = Depends(get_db)) -> tuple[AuthSession, User]:
    found = find_session(db, request.cookies.get(config.SESSION_COOKIE))
    if not found:
        raise HTTPException(401, "Please sign in")
    sess, user = found
    if request.method not in ("GET", "HEAD", "OPTIONS"):        # CSRF protection
        sent = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(sent.encode(), sess.csrf_token.encode()):
            raise HTTPException(403, "Security token missing or expired. Reload the page.")
    request.state.user_id = user.id
    return sess, user


def current_user(found=Depends(current_session)) -> User:
    return found[1]


def require(permission: str):
    def dependency(user: User = Depends(current_user)) -> User:
        if not rbac.can(user.role, permission):
            log.warning("permission denied: %s", permission, extra={"user_id": user.id})
            raise HTTPException(403, "Your role does not allow this")
        return user
    return dependency


def public_user(u: User) -> dict:
    return {"id": u.id, "username": u.username, "role": u.role, "is_active": u.is_active,
            "permissions": sorted(rbac.ROLES.get(u.role, ()))}


def start_session(db: Session, request: Request, response: Response, user: User,
                  remember: bool = False) -> dict:
    db.execute(delete(AuthSession).where(AuthSession.expires_at < utcnow()))
    old = request.cookies.get(config.SESSION_COOKIE)       # rotate: never reuse a session
    if old:
        db.execute(delete(AuthSession).where(AuthSession.token_hash == token_hash(old)))
    token, csrf = new_token(), new_token()
    life = timedelta(days=config.REMEMBER_DAYS) if remember else timedelta(hours=config.SESSION_HOURS)
    db.add(AuthSession(token_hash=token_hash(token), user_id=user.id, csrf_token=csrf,
                       expires_at=utcnow() + life))
    db.commit()
    response.set_cookie(config.SESSION_COOKIE, token, path="/", httponly=True, samesite="strict",
                        secure=config.COOKIE_SECURE,
                        max_age=int(life.total_seconds()) if remember else None)
    return {"user": public_user(user), "csrf_token": csrf}


@router.get("/config")
def auth_config():
    return {"allow_registration": config.ALLOW_REGISTRATION, "min_password": MIN_PASSWORD,
            "remember_days": config.REMEMBER_DAYS}


@router.post("/register", status_code=201)
def register(body: Credentials, request: Request, response: Response, db: Session = Depends(get_db)):
    if not config.ALLOW_REGISTRATION:
        raise HTTPException(403, "Registration is turned off")
    name = body.username.strip().lower()
    check_new_account(name, body.password)
    if wait := register_by_ip.hit(client_ip(request)):
        raise too_many(wait, "Too many new accounts. Try again later.")
    user = User(username=name, password_hash=hash_password(body.password), role="user")
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "That username is taken")
    log.info("account created", extra={"user_id": user.id})
    return start_session(db, request, response, user, body.remember)


@router.post("/login")
def login(body: Credentials, request: Request, response: Response, db: Session = Depends(get_db)):
    name, ip = body.username.strip().lower(), client_ip(request)
    key = f"{ip}|{name}"
    if wait := (login_by_ip.hit(ip) or login_by_account.hit(key) or login_by_name.hit(name)):
        raise too_many(wait, f"Too many attempts. Try again in {wait // 60 + 1} minutes.")
    user = db.scalar(select(User).where(User.username == name))
    ok = verify_password(body.password, user.password_hash if user else DUMMY_HASH)
    if not (user and ok and user.is_active):
        log.warning("failed sign-in", extra={"ip": ip})
        raise HTTPException(401, "Wrong username or password")
    login_by_account.reset(key)
    login_by_name.reset(name)
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    log.info("signed in", extra={"user_id": user.id})
    return start_session(db, request, response, user, body.remember)


@router.get("/me")
def me(found=Depends(current_session)):
    sess, user = found
    return {"user": public_user(user), "csrf_token": sess.csrf_token}


@router.post("/logout", status_code=204)
def logout(response: Response, found=Depends(current_session), db: Session = Depends(get_db)):
    db.execute(delete(AuthSession).where(AuthSession.token_hash == found[0].token_hash))
    db.commit()
    response.delete_cookie(config.SESSION_COOKIE, path="/", secure=config.COOKIE_SECURE,
                           httponly=True, samesite="strict")


@router.post("/logout-all", status_code=204)
def logout_all(response: Response, user: User = Depends(current_user), db: Session = Depends(get_db)):
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    db.commit()
    response.delete_cookie(config.SESSION_COOKIE, path="/", secure=config.COOKIE_SECURE,
                           httponly=True, samesite="strict")


@router.post("/password")
def change_password(body: PasswordChange, request: Request, response: Response,
                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    if wait := login_by_account.hit(f"pw|{user.id}"):
        raise too_many(wait, "Too many attempts. Try again later.")
    user = db.get(User, user.id)
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(400, "Current password is wrong")
    check_password_strength(user.username, body.new_password)
    user.password_hash = hash_password(body.new_password)
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))   # sign out everywhere
    return start_session(db, request, response, user)
