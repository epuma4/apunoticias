"""Usuarios, roles y sesiones con vencimiento (JWT) para el panel de redacción.

Roles:
  editor  crea y edita notas
  admin   además elimina notas y administra usuarios
"""
import logging
import os
import re
import secrets
import time

import jwt
import redis
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, text

log = logging.getLogger("apunoticias.auth")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://apu:apu@localhost:5432/apunoticias")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
SESSION_MINUTES = int(os.getenv("SESSION_MINUTES", "30"))
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip().lower()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
MAX_ATTEMPTS = 5
LOCK_SECONDS = 15 * 60

JWT_SECRET = os.getenv("JWT_SECRET", "")
if not JWT_SECRET:
    JWT_SECRET = secrets.token_urlsafe(48)
    log.warning("JWT_SECRET no definido: se generó uno temporal y las sesiones se pierden al reiniciar.")

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
cache = redis.Redis.from_url(REDIS_URL, decode_responses=True, socket_connect_timeout=1)
ph = PasswordHasher()
DUMMY_HASH = ph.hash("apunoticias-dummy")  # iguala el tiempo de respuesta cuando el correo no existe

ROLES = {"editor": 1, "admin": 2}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

DDL = """
CREATE TABLE IF NOT EXISTS usuarios (
    id                    SERIAL PRIMARY KEY,
    email                 TEXT UNIQUE NOT NULL,
    nombre                TEXT NOT NULL,
    password_hash         TEXT NOT NULL,
    rol                   TEXT NOT NULL DEFAULT 'editor' CHECK (rol IN ('editor','admin')),
    activo                BOOLEAN NOT NULL DEFAULT true,
    creado_en             TIMESTAMPTZ NOT NULL DEFAULT now(),
    password_cambiada_en  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

router = APIRouter()


def init_auth():
    """Crea la tabla y, si no hay usuarios, el primer administrador desde ADMIN_EMAIL / ADMIN_PASSWORD."""
    with engine.begin() as conn:
        conn.execute(text(DDL))
        total = conn.execute(text("SELECT count(*) FROM usuarios")).scalar()
        if total == 0:
            if ADMIN_EMAIL and len(ADMIN_PASSWORD) >= 10:
                conn.execute(
                    text("INSERT INTO usuarios (email, nombre, password_hash, rol) VALUES (:e, 'Administrador', :h, 'admin')"),
                    {"e": ADMIN_EMAIL, "h": ph.hash(ADMIN_PASSWORD)},
                )
                log.info("Administrador inicial creado: %s", ADMIN_EMAIL)
            else:
                log.warning("No hay usuarios. Define ADMIN_EMAIL y ADMIN_PASSWORD (mín. 10 caracteres) para crear el primero.")


# ------------------------------------------------------------ Sesiones
def _session(user: dict) -> dict:
    now = int(time.time())
    exp = now + SESSION_MINUTES * 60
    token = jwt.encode({"sub": str(user["id"]), "iat": now, "exp": exp}, JWT_SECRET, algorithm="HS256")
    return {
        "token": token,
        "expira_en": exp,
        "usuario": {"id": user["id"], "email": user["email"], "nombre": user["nombre"], "rol": user["rol"]},
    }


def current_user(authorization: str = Header(default="")) -> dict:
    token = authorization.removeprefix("Bearer ").strip()
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"], options={"require": ["exp", "iat", "sub"]})
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, ValueError):
        raise HTTPException(401, "Sesión expirada o inválida") from None
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT id, email, nombre, rol, activo, EXTRACT(EPOCH FROM password_cambiada_en)::bigint AS pwd "
                "FROM usuarios WHERE id = :i"
            ),
            {"i": user_id},
        ).mappings().first()
    # Si el usuario se desactivó o cambió su contraseña, los tokens anteriores dejan de valer.
    if not row or not row["activo"] or payload["iat"] < row["pwd"]:
        raise HTTPException(401, "Sesión expirada o inválida")
    return dict(row)


def require_role(minimo: str):
    def dep(user: dict = Depends(current_user)) -> dict:
        if ROLES[user["rol"]] < ROLES[minimo]:
            raise HTTPException(403, "No tienes permiso para esta acción")
        return user

    return dep


# ------------------------------------------------------------ Límite de intentos
def _locked(key: str) -> bool:
    try:
        return int(cache.get(key) or 0) >= MAX_ATTEMPTS
    except redis.RedisError:
        return False


def _fail(key: str):
    try:
        pipe = cache.pipeline()
        pipe.incr(key)
        pipe.expire(key, LOCK_SECONDS)
        pipe.execute()
    except redis.RedisError:
        pass


def _clear(key: str):
    try:
        cache.delete(key)
    except redis.RedisError:
        pass


# ------------------------------------------------------------ Endpoints de sesión
class LoginIn(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class RegisterIn(BaseModel):
    nombre: str = Field(min_length=2, max_length=80)
    email: str = Field(max_length=200)
    password: str = Field(min_length=10, max_length=200)


@router.post("/api/auth/register", status_code=201)
def register(data: RegisterIn):
    email = data.email.strip().lower()
    nombre = data.nombre.strip()
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Correo no válido")
    with engine.begin() as conn:
        if conn.execute(text("SELECT 1 FROM usuarios WHERE email = :e"), {"e": email}).scalar():
            raise HTTPException(409, "Ya existe una cuenta con ese correo")
        new_id = conn.execute(
            text(
                "INSERT INTO usuarios (email, nombre, password_hash, rol, activo) "
                "VALUES (:e, :n, :h, 'editor', true) RETURNING id"
            ),
            {"e": email, "n": nombre, "h": ph.hash(data.password)},
        ).scalar()
    log.info("Cuenta registrada: %s", email)
    return {"id": new_id, "email": email, "nombre": nombre, "rol": "editor"}


@router.post("/api/auth/login")
def login(data: LoginIn, request: Request):
    email = data.email.strip().lower()
    key = f"login:{email}:{request.client.host if request.client else '-'}"
    if _locked(key):
        raise HTTPException(429, "Demasiados intentos. Prueba de nuevo en unos minutos.")
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT id, email, nombre, password_hash, rol, activo FROM usuarios WHERE email = :e"),
            {"e": email},
        ).mappings().first()
    ok = False
    try:
        ph.verify(row["password_hash"] if row else DUMMY_HASH, data.password)
        ok = bool(row and row["activo"])
    except (VerifyMismatchError, InvalidHashError):
        ok = False
    if not ok:
        _fail(key)
        raise HTTPException(401, "Correo o contraseña incorrectos")
    _clear(key)
    return _session(dict(row))


@router.post("/api/auth/refresh")
def refresh(user: dict = Depends(current_user)):
    """Renueva la sesión mientras la persona siga activa. Si el token ya venció, hay que volver a entrar."""
    return _session(user)


@router.get("/api/auth/me")
def me(user: dict = Depends(current_user)):
    return {k: user[k] for k in ("id", "email", "nombre", "rol")}


class PasswordIn(BaseModel):
    actual: str = Field(max_length=200)
    nueva: str = Field(min_length=10, max_length=200)


@router.post("/api/auth/password")
def cambiar_password(data: PasswordIn, user: dict = Depends(current_user)):
    with engine.begin() as conn:
        h = conn.execute(text("SELECT password_hash FROM usuarios WHERE id = :i"), {"i": user["id"]}).scalar()
        try:
            ph.verify(h, data.actual)
        except (VerifyMismatchError, InvalidHashError):
            raise HTTPException(400, "La contraseña actual no es correcta") from None
        conn.execute(
            text("UPDATE usuarios SET password_hash = :h, password_cambiada_en = now() WHERE id = :i"),
            {"h": ph.hash(data.nueva), "i": user["id"]},
        )
    # Las demás sesiones se cierran; se entrega una nueva para esta.
    return _session(user)


# ------------------------------------------------------------ Administración de usuarios
class UsuarioIn(BaseModel):
    email: str = Field(max_length=200)
    nombre: str = Field(min_length=2, max_length=80)
    password: str = Field(min_length=10, max_length=200)
    rol: str = "editor"


class UsuarioUpdate(BaseModel):
    nombre: str | None = Field(default=None, min_length=2, max_length=80)
    rol: str | None = None
    activo: bool | None = None
    password: str | None = Field(default=None, min_length=10, max_length=200)


@router.get("/api/admin/usuarios")
def listar_usuarios(_: dict = Depends(require_role("admin"))):
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT id, email, nombre, rol, activo FROM usuarios ORDER BY id")).mappings().all()
    return [dict(r) for r in rows]


@router.post("/api/admin/usuarios", status_code=201)
def crear_usuario(data: UsuarioIn, _: dict = Depends(require_role("admin"))):
    email = data.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Correo no válido")
    if data.rol not in ROLES:
        raise HTTPException(422, "Rol no válido")
    with engine.begin() as conn:
        if conn.execute(text("SELECT 1 FROM usuarios WHERE email = :e"), {"e": email}).scalar():
            raise HTTPException(409, "Ya existe un usuario con ese correo")
        new_id = conn.execute(
            text("INSERT INTO usuarios (email, nombre, password_hash, rol) VALUES (:e, :n, :h, :r) RETURNING id"),
            {"e": email, "n": data.nombre.strip(), "h": ph.hash(data.password), "r": data.rol},
        ).scalar()
    return {"id": new_id}


@router.put("/api/admin/usuarios/{user_id}")
def editar_usuario(user_id: int, data: UsuarioUpdate, admin: dict = Depends(require_role("admin"))):
    if data.rol is not None and data.rol not in ROLES:
        raise HTTPException(422, "Rol no válido")
    if user_id == admin["id"] and (data.activo is False or (data.rol is not None and data.rol != "admin")):
        raise HTTPException(400, "No puedes desactivarte ni quitarte el rol de administrador a ti mismo")
    sets, params = [], {"id": user_id}
    if data.nombre is not None:
        sets.append("nombre = :nombre"); params["nombre"] = data.nombre.strip()
    if data.rol is not None:
        sets.append("rol = :rol"); params["rol"] = data.rol
    if data.activo is not None:
        sets.append("activo = :activo"); params["activo"] = data.activo
    if data.password is not None:
        sets.append("password_hash = :h, password_cambiada_en = now()"); params["h"] = ph.hash(data.password)
    if not sets:
        raise HTTPException(422, "No hay cambios que aplicar")
    with engine.begin() as conn:
        res = conn.execute(text(f"UPDATE usuarios SET {', '.join(sets)} WHERE id = :id"), params)
        if res.rowcount == 0:
            raise HTTPException(404, "Usuario no encontrado")
    return {"id": user_id}
