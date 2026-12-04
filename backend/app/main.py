"""Apu Noticias · API (FastAPI + PostgreSQL + Redis + OpenSearch)."""
import json
import logging
import os
import re
import time
import unicodedata
from xml.sax.saxutils import escape
from contextlib import asynccontextmanager
from typing import Literal

import redis
from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import create_engine, text

from . import search as osearch
from .auth import init_auth, require_role
from .auth import router as auth_router
from .media import init_media
from .media import router as media_router

log = logging.getLogger("apunoticias")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://apu:apu@localhost:5432/apunoticias")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CORS_ORIGINS = os.getenv("CORS_ORIGINS", "*").split(",")
CACHE_TTL = int(os.getenv("CACHE_TTL", "60"))

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
cache = redis.Redis.from_url(REDIS_URL, decode_responses=True, socket_connect_timeout=1)

BASE_SQL = """
SELECT a.id, a.slug, c.slug AS cat, a.titulo AS title, a.resumen AS sum, a.cuerpo AS body,
       a.imagen_url AS image, au.nombre AS author, a.estado,
       a.publicado_en AS published_at,
       GREATEST(0, (EXTRACT(EPOCH FROM (now() - a.publicado_en)) / 60)::int) AS min
FROM articulos a
JOIN categorias c ON c.id = a.categoria_id
JOIN autores au ON au.id = a.autor_id
"""
PUBLIC = " WHERE a.estado = 'publicado'"


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Tabla de usuarios y primer administrador (ADMIN_EMAIL / ADMIN_PASSWORD).
    try:
        init_auth()
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo preparar la autenticación al iniciar: %s", e)
    try:
        init_article_metadata()
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo preparar los metadatos de noticias: %s", e)
    # Bucket de imágenes.
    try:
        init_media()
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo preparar el almacenamiento de imágenes: %s", e)
    # Sincroniza el índice de búsqueda con las notas publicadas.
    if osearch.enabled():
        for attempt in range(3):
            try:
                if osearch.reindex(_query(BASE_SQL + PUBLIC, {})):
                    break
            except Exception as e:  # noqa: BLE001
                log.warning("No se pudo sincronizar el buscador al iniciar: %s", e)
            if attempt < 2:
                time.sleep(2)
    yield


app = FastAPI(title="Apu Noticias API", version="0.5.0", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(media_router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
)


def _cached(key: str, loader):
    """Lee de Redis; si no hay Redis o no existe la clave, consulta la base y guarda."""
    try:
        hit = cache.get(key)
        if hit:
            return json.loads(hit)
    except redis.RedisError:
        pass
    data = loader()
    try:
        cache.setex(key, CACHE_TTL, json.dumps(data, default=str))
    except redis.RedisError:
        pass
    return data


def _invalidate():
    """Borra el caché de listas y notas después de publicar o editar."""
    try:
        for pattern in ("articulos:*", "articulo:*"):
            for key in cache.scan_iter(pattern):
                cache.delete(key)
    except redis.RedisError:
        pass


def _slug(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii").lower()
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return value[:160] or "noticia"


def init_article_metadata():
    """Añade slugs permanentes a la tabla existente y completa los registros antiguos."""
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE articulos ADD COLUMN IF NOT EXISTS slug TEXT"))
        rows = conn.execute(
            text("SELECT id, titulo FROM articulos WHERE slug IS NULL OR btrim(slug) = '' ORDER BY id")
        ).mappings().all()
        for row in rows:
            base = _slug(row["titulo"])
            candidate = base
            suffix = 2
            while conn.execute(text("SELECT 1 FROM articulos WHERE slug = :slug"), {"slug": candidate}).scalar():
                candidate = f"{base}-{suffix}"
                suffix += 1
            conn.execute(text("UPDATE articulos SET slug=:slug WHERE id=:id"), {"slug": candidate, "id": row["id"]})
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS idx_articulos_slug ON articulos(slug)"))


def _query(sql: str, params: dict):
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(text(sql), params)]


def _sync_search(article_id: int):
    """Mantiene el índice igual a la base: publicadas entran, borradores y eliminadas salen."""
    rows = _query(BASE_SQL + " WHERE a.id = :id", {"id": article_id})
    if rows and rows[0]["estado"] == "publicado":
        osearch.index_article(rows[0])
    else:
        osearch.remove_article(article_id)


# ---------------------------------------------------------------- Público
@app.get("/api/salud")
def salud():
    return {"estado": "ok", "buscador": "opensearch" if osearch.enabled() else "postgresql"}


@app.get("/sitemap.xml", response_class=Response)
def sitemap():
    rows = _query(BASE_SQL + PUBLIC + " ORDER BY a.publicado_en DESC", {})
    urls = ['<url><loc>http://localhost:8080/#nota-{}</loc><lastmod>{}</lastmod></url>'.format(
        escape(str(r["slug"] or r["id"])),
        escape(str(r["published_at"]).replace(" ", "T")),
    ) for r in rows]
    xml = '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(urls) + "</urlset>"
    return Response(content=xml, media_type="application/xml")


@app.get("/rss.xml", response_class=Response)
def rss():
    rows = _query(BASE_SQL + PUBLIC + " ORDER BY a.publicado_en DESC LIMIT 30", {})
    items = []
    for r in rows:
        slug = r["slug"] or r["id"]
        items.append(
            "<item>"
            "<title>{}</title><link>http://localhost:8080/#nota-{}</link>"
            "<description>{}</description><guid>http://localhost:8080/#nota-{}</guid>"
            "</item>".format(
                escape(r["title"]), escape(str(slug)), escape(r["sum"]), escape(str(slug))
            )
        )
    xml = '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Apu Noticias</title><link>http://localhost:8080</link><description>Noticias del Perú</description>{}</channel></rss>'.format("".join(items))
    return Response(content=xml, media_type="application/rss+xml")


@app.get("/api/categorias")
def categorias():
    return _cached("categorias", lambda: _query("SELECT slug, nombre FROM categorias ORDER BY orden", {}))


@app.get("/api/articulos")
def articulos(
    categoria: str | None = None,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    def load():
        sql = BASE_SQL + PUBLIC + (" AND c.slug = :cat" if categoria else "")
        sql += " ORDER BY a.publicado_en DESC LIMIT :limit OFFSET :offset"
        return _query(sql, {"cat": categoria, "limit": limit, "offset": offset})

    return _cached(f"articulos:{categoria}:{limit}:{offset}", load)


@app.get("/api/articulos/{articulo_id}")
def articulo(articulo_id: int):
    rows = _cached(
        f"articulo:{articulo_id}",
        lambda: _query(BASE_SQL + PUBLIC + " AND a.id = :id", {"id": articulo_id}),
    )
    if not rows:
        raise HTTPException(404, "Artículo no encontrado")
    return rows[0]


@app.get("/api/noticias/{slug}")
def noticia_por_slug(slug: str):
    rows = _cached(
        f"articulo-slug:{slug}",
        lambda: _query(BASE_SQL + PUBLIC + " AND a.slug = :slug", {"slug": slug}),
    )
    if not rows:
        raise HTTPException(404, "Artículo no encontrado")
    return rows[0]


@app.get("/api/buscar")
def buscar(q: str = Query(..., min_length=2, max_length=80), limit: int = Query(30, ge=1, le=100)):
    # 1) OpenSearch (relevancia, español, tolera errores de tipeo). 2) Si no está, PostgreSQL.
    ids = osearch.search_ids(q, limit)
    if ids is not None:
        if not ids:
            return []
        rows = _query(BASE_SQL + PUBLIC + " AND a.id = ANY(:ids)", {"ids": ids})
        order = {i: n for n, i in enumerate(ids)}
        return sorted(rows, key=lambda r: order[r["id"]])
    sql = BASE_SQL + PUBLIC + " AND (a.titulo ILIKE :q OR a.resumen ILIKE :q) ORDER BY a.publicado_en DESC LIMIT :limit"
    return _query(sql, {"q": f"%{q}%", "limit": limit})


# ---------------------------------------------------------------- Redacción
# editor: crea y edita notas · admin: además elimina notas (usuarios en auth.py)
EDITOR = [Depends(require_role("editor"))]
ADMIN = [Depends(require_role("admin"))]


class ArticuloIn(BaseModel):
    categoria: str
    titulo: str = Field(min_length=5, max_length=200)
    resumen: str = Field(min_length=10, max_length=400)
    cuerpo: str | None = None
    imagen_url: str | None = Field(default=None, max_length=500)
    autor: str = Field(min_length=2, max_length=80)
    estado: Literal["borrador", "publicado"] = "publicado"

    @field_validator("imagen_url")
    @classmethod
    def _solo_http(cls, v: str | None):
        # Evita esquemas peligrosos (javascript:, data:) en la imagen de portada.
        if v and not v.lower().startswith(("http://", "https://")):
            raise ValueError("La imagen debe ser una URL http o https")
        return v or None


def _ids(conn, data: ArticuloIn):
    cat = conn.execute(text("SELECT id FROM categorias WHERE slug = :s"), {"s": data.categoria}).scalar()
    if cat is None:
        raise HTTPException(422, "Categoría no válida")
    autor = conn.execute(
        text("INSERT INTO autores (nombre) VALUES (:n) ON CONFLICT (nombre) DO UPDATE SET nombre = EXCLUDED.nombre RETURNING id"),
        {"n": data.autor},
    ).scalar()
    return cat, autor


@app.get("/api/admin/articulos", dependencies=EDITOR)
def admin_listar(limit: int = Query(50, ge=1, le=200)):
    return _query(BASE_SQL + " ORDER BY a.publicado_en DESC LIMIT :limit", {"limit": limit})


@app.post("/api/admin/articulos", status_code=201, dependencies=EDITOR)
def admin_crear(data: ArticuloIn):
    with engine.begin() as conn:
        cat, autor = _ids(conn, data)
        base = _slug(data.titulo)
        slug = base
        suffix = 2
        while conn.execute(text("SELECT 1 FROM articulos WHERE slug=:slug"), {"slug": slug}).scalar():
            slug = f"{base}-{suffix}"
            suffix += 1
        new_id = conn.execute(
            text(
                "INSERT INTO articulos (categoria_id, autor_id, titulo, resumen, cuerpo, imagen_url, estado, slug) "
                "VALUES (:c, :a, :t, :r, :b, :i, :e, :s) RETURNING id"
            ),
            {"c": cat, "a": autor, "t": data.titulo, "r": data.resumen, "b": data.cuerpo, "i": data.imagen_url, "e": data.estado, "s": slug},
        ).scalar()
    _invalidate()
    _sync_search(new_id)
    return {"id": new_id}


@app.put("/api/admin/articulos/{articulo_id}", dependencies=EDITOR)
def admin_editar(articulo_id: int, data: ArticuloIn):
    with engine.begin() as conn:
        cat, autor = _ids(conn, data)
        res = conn.execute(
            text(
                "UPDATE articulos SET categoria_id=:c, autor_id=:a, titulo=:t, resumen=:r, cuerpo=:b, imagen_url=:i, estado=:e "
                "WHERE id=:id"
            ),
            {"c": cat, "a": autor, "t": data.titulo, "r": data.resumen, "b": data.cuerpo, "i": data.imagen_url, "e": data.estado, "id": articulo_id},
        )
        if res.rowcount == 0:
            raise HTTPException(404, "Artículo no encontrado")
    _invalidate()
    _sync_search(articulo_id)
    return {"id": articulo_id}


@app.delete("/api/admin/articulos/{articulo_id}", dependencies=ADMIN)
def admin_eliminar(articulo_id: int):
    with engine.begin() as conn:
        res = conn.execute(text("DELETE FROM articulos WHERE id = :id"), {"id": articulo_id})
        if res.rowcount == 0:
            raise HTTPException(404, "Artículo no encontrado")
    _invalidate()
    osearch.remove_article(articulo_id)
    return {"eliminado": articulo_id}
