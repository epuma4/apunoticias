"""Subida de imágenes a almacenamiento compatible con S3 (MinIO en desarrollo; S3 o Cloudflare R2 en producción).

Cada imagen se valida, se corrige su orientación, se le quitan los metadatos (EXIF, ubicación GPS),
se reduce a un máximo de 1600 px y se guarda como WebP con un nombre aleatorio.
"""
import io
import json
import logging
import os
import uuid
from datetime import datetime, timezone

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError

from .auth import require_role

log = logging.getLogger("apunoticias.media")

S3_ENDPOINT = os.getenv("S3_ENDPOINT", "")
S3_BUCKET = os.getenv("S3_BUCKET", "apu-media")
S3_ACCESS_KEY = os.getenv("S3_ACCESS_KEY", "")
S3_SECRET_KEY = os.getenv("S3_SECRET_KEY", "")
S3_REGION = os.getenv("S3_REGION", "us-east-1")
MEDIA_PUBLIC_URL = os.getenv("MEDIA_PUBLIC_URL", "http://localhost:9000/apu-media").rstrip("/")
MEDIA_MAKE_PUBLIC = os.getenv("MEDIA_MAKE_PUBLIC", "false").lower() == "true"  # solo desarrollo (MinIO)
MAX_MB = int(os.getenv("MEDIA_MAX_MB", "8"))
MAX_BYTES = MAX_MB * 1024 * 1024
MAX_SIDE = 1600
ALLOWED = {"JPEG", "PNG", "WEBP", "GIF"}

Image.MAX_IMAGE_PIXELS = 40_000_000  # protege contra imágenes diseñadas para agotar la memoria

s3 = (
    boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
        region_name=S3_REGION,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, connect_timeout=3, read_timeout=15, retries={"max_attempts": 2}),
    )
    if S3_ENDPOINT
    else None
)

router = APIRouter()


def init_media():
    """Crea el bucket si no existe. En desarrollo puede dejarlo con lectura pública."""
    if not s3:
        log.warning("S3_ENDPOINT no definido: la subida de imágenes está deshabilitada.")
        return
    try:
        s3.head_bucket(Bucket=S3_BUCKET)
    except ClientError:
        s3.create_bucket(Bucket=S3_BUCKET)
    if MEDIA_MAKE_PUBLIC:
        policy = {
            "Version": "2012-10-17",
            "Statement": [{"Effect": "Allow", "Principal": {"AWS": ["*"]}, "Action": ["s3:GetObject"], "Resource": [f"arn:aws:s3:::{S3_BUCKET}/*"]}],
        }
        s3.put_bucket_policy(Bucket=S3_BUCKET, Policy=json.dumps(policy))


def _process(data: bytes) -> tuple[bytes, int, int]:
    try:
        probe = Image.open(io.BytesIO(data))
        if probe.format not in ALLOWED:
            raise HTTPException(415, "Formato no permitido. Usa JPG, PNG, WebP o GIF.")
        probe.verify()  # comprueba que el archivo no esté corrupto
        img = Image.open(io.BytesIO(data))  # verify() invalida el objeto: se abre de nuevo
        img = ImageOps.exif_transpose(img)
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "transparency" in img.info or img.mode in ("LA", "PA") else "RGB")
        out = io.BytesIO()
        img.save(out, "WEBP", quality=82, method=4)  # sin EXIF: no se copian los metadatos
        return out.getvalue(), img.width, img.height
    except HTTPException:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        raise HTTPException(422, "El archivo no es una imagen válida o es demasiado grande.") from None


@router.post("/api/admin/media", status_code=201, dependencies=[Depends(require_role("editor"))])
def subir_imagen(file: UploadFile):
    if not s3:
        raise HTTPException(503, "El almacenamiento de imágenes no está configurado.")
    data = file.file.read(MAX_BYTES + 1)
    if not data:
        raise HTTPException(422, "El archivo está vacío.")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, f"La imagen supera el máximo de {MAX_MB} MB.")
    webp, w, h = _process(data)
    now = datetime.now(timezone.utc)
    key = f"img/{now:%Y/%m}/{uuid.uuid4().hex}.webp"
    try:
        s3.put_object(
            Bucket=S3_BUCKET,
            Key=key,
            Body=webp,
            ContentType="image/webp",
            CacheControl="public, max-age=31536000, immutable",
        )
    except (BotoCoreError, ClientError) as e:
        log.error("Falló la subida a S3: %s", e)
        raise HTTPException(502, "No se pudo guardar la imagen. Intenta de nuevo.") from None
    return {"url": f"{MEDIA_PUBLIC_URL}/{key}", "ancho": w, "alto": h}
