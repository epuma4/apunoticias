"""Búsqueda con OpenSearch. Si no está configurado o falla, la API usa PostgreSQL."""
import logging
import os

from opensearchpy import OpenSearch, helpers

log = logging.getLogger("apunoticias.search")

OPENSEARCH_URL = os.getenv("OPENSEARCH_URL", "")
INDEX = "apu-articulos"

client = OpenSearch(hosts=[OPENSEARCH_URL], timeout=3) if OPENSEARCH_URL else None

MAPPING = {
    "settings": {"index": {"number_of_shards": 1, "number_of_replicas": 0}},
    "mappings": {
        "properties": {
            "title": {"type": "text", "analyzer": "spanish"},
            "sum": {"type": "text", "analyzer": "spanish"},
            "body": {"type": "text", "analyzer": "spanish"},
            "cat": {"type": "keyword"},
            "author": {"type": "keyword"},
        }
    },
}


def enabled() -> bool:
    return client is not None


def _doc(a: dict) -> dict:
    return {k: a.get(k) for k in ("title", "sum", "body", "cat", "author")}


def ensure_index():
    if client and not client.indices.exists(index=INDEX):
        client.indices.create(index=INDEX, body=MAPPING)


def reindex(articles: list[dict]) -> bool:
    """Recrea el contenido del índice a partir de las notas publicadas en PostgreSQL."""
    if not client:
        return True
    try:
        ensure_index()
        actions = ({"_index": INDEX, "_id": a["id"], "_source": _doc(a)} for a in articles)
        helpers.bulk(client, actions)
        client.indices.refresh(index=INDEX)
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo reindexar: %s", e)
        return False
    return True


def index_article(a: dict):
    if not client:
        return
    try:
        ensure_index()
        client.index(index=INDEX, id=a["id"], body=_doc(a), refresh=True)
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo indexar la nota %s: %s", a.get("id"), e)


def remove_article(article_id: int):
    if not client:
        return
    try:
        client.delete(index=INDEX, id=article_id, refresh=True, ignore=[404])
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo quitar la nota %s: %s", article_id, e)


def search_ids(q: str, limit: int = 30) -> list[int] | None:
    """Devuelve los ids ordenados por relevancia, o None si OpenSearch no está disponible."""
    if not client:
        return None
    try:
        res = client.search(
            index=INDEX,
            body={
                "size": limit,
                "_source": False,
                "query": {
                    "multi_match": {
                        "query": q,
                        "fields": ["title^3", "sum^2", "body"],
                        "fuzziness": "AUTO",
                    }
                },
            },
        )
        return [int(h["_id"]) for h in res["hits"]["hits"]]
    except Exception as e:  # noqa: BLE001
        log.warning("Búsqueda en OpenSearch falló, se usa PostgreSQL: %s", e)
        return None
