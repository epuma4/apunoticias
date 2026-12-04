# Apu Noticias

Portal de noticias organizado por categorías, con diseño minimalista.

## Estructura

```
apunoticias/
├── frontend/
│   ├── index.html       Landing page pública
│   └── admin.html       Panel de redacción (crear, editar y eliminar notas)
├── backend/             API en Python (FastAPI)
│   └── app/
│       ├── main.py      Endpoints, caché y panel de redacción
│       └── search.py    Búsqueda con OpenSearch
├── db/schema.sql        Esquema y datos de ejemplo para PostgreSQL
└── docker-compose.yml
```

## Cómo ejecutarlo

### Opción 1: todo con Docker

```
docker compose up --build
```

OpenSearch tarda un poco en arrancar; la API espera a que esté listo.

- Sitio: http://localhost:8080
- Panel de redacción: http://localhost:8080/admin.html
- API: http://localhost:8010/docs (puerto 8010 en tu PC porque el 8000 está ocupado)
- Consola de imágenes (MinIO): http://localhost:9003 (usuario `apuminio`, clave `apuminio-clave-dev`)

### Opción 2: solo la página (sin backend)

Abre `frontend/index.html` en el navegador. Si no encuentra la API, muestra noticias de ejemplo.

### Opción 3: backend local

```
docker compose up -d db redis opensearch
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
set DATABASE_URL=postgresql+psycopg://apu:apu@localhost:54330/apunoticias
set REDIS_URL=redis://localhost:6380/0
set JWT_SECRET=un-secreto-largo-y-aleatorio
set ADMIN_EMAIL=admin@apunoticias.local
set ADMIN_PASSWORD=cambia-esta-clave-123
set OPENSEARCH_URL=http://localhost:9200
uvicorn app.main:app --reload --port 8010
```

Si no defines `OPENSEARCH_URL`, la API funciona igual y busca con PostgreSQL.

## Buscador

- Con `OPENSEARCH_URL` definido, la búsqueda usa OpenSearch: analizador en español, orden por relevancia (título > resumen > texto) y tolerancia a errores de tipeo.
- Al iniciar, la API sincroniza el índice con las notas publicadas.
- Al crear, editar o eliminar una nota desde el panel, el índice se actualiza solo. Una nota que pasa a borrador sale del índice.
- Si OpenSearch no responde, la API usa `ILIKE` en PostgreSQL. `GET /api/salud` indica qué buscador está activo.

## Usuarios, roles y sesiones

- **Registro público:** desde el panel existe una opción **Crear cuenta**. Las cuentas creadas desde el registro tienen el rol `editor`.
- **Primer administrador:** al iniciar, si no hay usuarios, la API crea uno con `ADMIN_EMAIL` y `ADMIN_PASSWORD` (mínimo 10 caracteres). Después puedes quitar esas variables.
- **Roles:**
  - *Editor*: crea y edita notas.
  - *Administrador*: además elimina notas y administra usuarios (crear, cambiar rol, desactivar, restablecer contraseña).
- **Sesiones:** al entrar, la API entrega un token (JWT) que vence a los `SESSION_MINUTES` (30 por defecto). El panel lo renueva mientras trabajas; si pasas inactivo hasta que venza, vuelve a pedir el acceso.
- **Cierre de sesiones:** si desactivas a un usuario o cambia su contraseña, sus sesiones abiertas dejan de valer.
- **Contraseñas:** se guardan con Argon2. Tras 5 intentos fallidos del mismo correo desde la misma IP, el acceso se bloquea 15 minutos (requiere Redis).
- **`JWT_SECRET`:** si no lo defines, se genera uno temporal y las sesiones se pierden al reiniciar la API.

## Panel de redacción

1. Abre `admin.html` e inicia sesión con tu correo y contraseña.
2. Crea, edita o elimina notas. Las notas en estado "borrador" no aparecen en el sitio público.
3. Al guardar, la API borra el caché de Redis y actualiza el buscador.
4. Si eres administrador, verás también la sección de usuarios.

La sesión se guarda solo en esta pestaña (`sessionStorage`).

## Imágenes

- En el panel, el campo **Imagen de portada** tiene el botón **Subir imagen**. También puedes pegar una URL.
- La API valida que el archivo sea realmente una imagen (JPG, PNG, WebP o GIF, hasta 8 MB), corrige la orientación, **elimina los metadatos** (EXIF y ubicación GPS), la reduce a un máximo de 1600 px y la guarda como WebP con un nombre aleatorio. Un GIF animado se guarda con su primer cuadro.
- Se almacena en un servicio compatible con S3. En desarrollo es MinIO (incluido en `docker-compose.yml`); la consola web está en http://localhost:9003 (usuario `apuminio`, clave `apuminio-clave-dev`).
- Las imágenes se sirven con caché de un año, listas para que Cloudflare las distribuya.
- Sin `S3_ENDPOINT`, la subida queda deshabilitada y el resto del sitio funciona igual.
- **Producción:** apunta `S3_ENDPOINT`, `S3_ACCESS_KEY` y `S3_SECRET_KEY` a Amazon S3 o Cloudflare R2, define `MEDIA_PUBLIC_URL` con el dominio público del bucket, y deja `MEDIA_MAKE_PUBLIC` en `false` (la lectura pública se configura en el propio servicio).

## Analítica y publicidad

Ambas se configuran en el bloque marcado al inicio del `<script>` de `frontend/index.html`:

```js
const GA_ID="", GAM_NETWORK="";
```

Si quedan vacíos, no se carga nada y no aparece el aviso de cookies.

- **Google Analytics 4:** escribe tu ID de medición (`G-XXXXXXXXXX`) en `GA_ID`. Como la página cambia de sección sin recargar, se envía un `page_view` en cada navegación y un evento `search` cuando alguien busca. La IP se anonimiza.
- **Google Ad Manager:** escribe el código de red en `GAM_NETWORK` y crea en Ad Manager estas unidades de anuncio (los nombres deben coincidir):

  | Unidad | Dónde aparece | Tamaños |
  |---|---|---|
  | `portada_superior` | Debajo de la nota principal | 970×90, 728×90, 320×50, 300×250 |
  | `portada_medio` | Entre secciones de la portada | igual |
  | `listado_inferior` | Al final de cada categoría | igual |

  Los anuncios se adaptan al ancho de pantalla, se redefinen cuando cambia la sección y no se muestran mientras se escribe en el buscador.
- **Consentimiento:** la primera vez aparece un aviso. Con **Aceptar** se activa la analítica y los anuncios personalizados. Con **Solo necesarias** no se carga Analytics y los anuncios salen sin personalizar. El enlace "Cookies" del pie permite cambiar la decisión.
- **Antes de salir a producción:** revisa con tu asesor legal el cumplimiento de la ley peruana de protección de datos (Ley 29733) y, si recibes visitas del Espacio Económico Europeo, evalúa una plataforma de consentimiento certificada por Google (CMP).

## Endpoints

Públicos:

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/api/articulos?categoria=&limit=&offset=` | Lista de notas publicadas |
| GET | `/api/articulos/{id}` | Detalle de una nota |
| GET | `/api/categorias` | Categorías |
| GET | `/api/buscar?q=` | Búsqueda |
| GET | `/api/salud` | Estado del servicio y buscador activo |

Sesión:

| Método | Ruta | Descripción |
|---|---|---|
| POST | `/api/auth/login` | Entrar con correo y contraseña; devuelve el token |
| POST | `/api/auth/refresh` | Renovar la sesión (requiere token vigente) |
| GET | `/api/auth/me` | Datos del usuario actual |
| POST | `/api/auth/password` | Cambiar la propia contraseña |

Redacción (requieren `Authorization: Bearer <token>`):

| Método | Ruta | Rol |
|---|---|---|
| GET | `/api/admin/articulos` (incluye borradores) | editor |
| POST | `/api/admin/articulos` | editor |
| PUT | `/api/admin/articulos/{id}` | editor |
| POST | `/api/admin/media` (subir imagen, `multipart/form-data`) | editor |
| DELETE | `/api/admin/articulos/{id}` | administrador |
| GET / POST | `/api/admin/usuarios` | administrador |
| PUT | `/api/admin/usuarios/{id}` | administrador |

## Pendiente por conectar

- **Sesiones más estrictas:** hoy el token vive en `sessionStorage`. Una mejora es entregarlo en una cookie `HttpOnly` con `Secure` y `SameSite`, y añadir verificación en dos pasos para administradores. Cloudflare también debe excluir `/api/auth/*` del caché.
- **Recuperación de contraseña:** hoy un administrador la restablece a mano. Falta un flujo por correo.
- **Google Analytics y Ad Manager:** el código ya está en la página; falta crear la propiedad GA4 y las unidades de anuncio, y escribir `GA_ID` y `GAM_NETWORK`.
- **Cloudflare:** configurar el dominio y el caché delante del frontend y la API. Excluir `/api/admin/*` del caché.
- **Videos:** hoy solo hay subida de imágenes. Los videos conviene subirlos directo al almacenamiento con URL firmada y servirlos desde un servicio de streaming (por ejemplo Cloudflare Stream).
- **Imágenes en varios tamaños:** hoy se guarda una sola versión de hasta 1600 px. Para portadas y listados más livianos, generar también una versión pequeña (o usar Cloudflare Images).
- **Producción:** activar la seguridad de OpenSearch, cambiar las contraseñas de `docker-compose.yml`, restringir `CORS_ORIGINS` y servir todo con HTTPS.
