-- Apu Noticias · esquema PostgreSQL
CREATE TABLE IF NOT EXISTS categorias (
    id      SERIAL PRIMARY KEY,
    slug    TEXT UNIQUE NOT NULL,
    nombre  TEXT NOT NULL,
    orden   INT  NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS autores (
    id      SERIAL PRIMARY KEY,
    nombre  TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS articulos (
    id            SERIAL PRIMARY KEY,
    slug          TEXT UNIQUE,
    categoria_id  INT  NOT NULL REFERENCES categorias(id),
    autor_id      INT  NOT NULL REFERENCES autores(id),
    titulo        TEXT NOT NULL,
    resumen       TEXT NOT NULL,
    cuerpo        TEXT,
    imagen_url    TEXT,
    estado        TEXT NOT NULL DEFAULT 'publicado' CHECK (estado IN ('borrador','publicado')),
    publicado_en  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_articulos_cat_fecha ON articulos (categoria_id, publicado_en DESC);
CREATE INDEX IF NOT EXISTS idx_articulos_fecha ON articulos (publicado_en DESC);

INSERT INTO categorias (slug, nombre, orden) VALUES
 ('politica','Política',1),('economia','Economía',2),('sociedad','Sociedad',3),
 ('deportes','Deportes',4),('tecnologia','Tecnología',5),('cultura','Cultura',6),('mundo','Mundo',7)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO autores (nombre) VALUES
 ('Redacción Apu'),('Marcela Quispe'),('Diego Salas'),('Lucía Mendoza'),('Renzo Ccama'),('Jorge Huamán'),('Agencias')
ON CONFLICT (nombre) DO NOTHING;

-- Datos de ejemplo (contenido ficticio). Minutos = antigüedad de la nota.
WITH seed(cat, titulo, resumen, minutos, autor) AS (VALUES
 ('politica','El Congreso debate una reforma al sistema de contrataciones públicas','Los bloques discuten nuevas reglas de transparencia para las licitaciones del Estado.',12,'Redacción Apu'),
 ('economia','El tipo de cambio cierra estable en una jornada de poca actividad','Analistas esperan que el mercado se mantenga atento a los datos de inflación del mes.',25,'Marcela Quispe'),
 ('tecnologia','Una startup local lanza una plataforma para digitalizar pequeños negocios','La herramienta permite gestionar ventas, inventario y pagos desde el teléfono móvil.',40,'Diego Salas'),
 ('deportes','La selección define su lista para la próxima fecha de eliminatorias','El cuerpo técnico confirmó los convocados tras una semana de entrenamientos.',55,'Redacción Apu'),
 ('sociedad','Inicia la campaña de vacunación escolar en las regiones de la sierra','Más de cien centros de salud atenderán a niños y adolescentes durante las próximas semanas.',70,'Lucía Mendoza'),
 ('cultura','El festival de cine andino anuncia su programación completa','Se proyectarán treinta películas de ocho países, con funciones gratuitas en plazas públicas.',90,'Renzo Ccama'),
 ('mundo','Cumbre regional reúne a líderes para discutir cooperación energética','Los gobiernos buscan acuerdos para integrar redes eléctricas y reducir costos.',110,'Agencias'),
 ('economia','Las exportaciones agrícolas crecen por tercer trimestre consecutivo','Los envíos de frutas y hortalizas lideran el aumento, según cifras preliminares del sector.',130,'Marcela Quispe'),
 ('politica','Gobiernos regionales presentan su plan de inversión para el próximo año','El documento prioriza obras de agua potable, caminos rurales y establecimientos de salud.',150,'Redacción Apu'),
 ('tecnologia','Expertos advierten sobre el aumento de fraudes en pagos digitales','Recomiendan activar la verificación en dos pasos y desconfiar de enlaces no solicitados.',180,'Diego Salas'),
 ('sociedad','Vecinos reciclan más de cien toneladas de residuos en un mes','La iniciativa municipal incorpora puntos de acopio en mercados y colegios.',210,'Lucía Mendoza'),
 ('deportes','El torneo local de vóley define a sus finalistas tras un partido reñido','El encuentro se resolvió en el quinto set frente a un coliseo lleno.',240,'Jorge Huamán'),
 ('cultura','Una nueva exposición recorre la historia textil de los Andes','Reúne piezas de más de cinco siglos y talleres con maestras tejedoras de distintas comunidades.',300,'Renzo Ccama'),
 ('mundo','Los mercados internacionales abren con ligeras alzas','Los inversionistas siguen de cerca las decisiones de los bancos centrales.',330,'Agencias'),
 ('sociedad','Nuevas rutas de transporte buscan reducir los tiempos de viaje en la ciudad','El plan contempla corredores exclusivos y mejoras en paraderos durante el primer semestre.',400,'Lucía Mendoza'),
 ('tecnologia','Escuelas rurales reciben conectividad satelital para clases virtuales','El programa beneficiará a más de cuatro mil estudiantes en zonas de difícil acceso.',480,'Diego Salas'),
 ('deportes','Joven atleta bate el récord nacional en los mil quinientos metros','La corredora superó la marca anterior por casi dos segundos en el campeonato juvenil.',560,'Jorge Huamán'),
 ('economia','Pequeñas empresas acceden a nuevas líneas de crédito con tasas reducidas','Los fondos estarán disponibles a través de entidades financieras locales desde el próximo mes.',640,'Marcela Quispe')
)
INSERT INTO articulos (categoria_id, autor_id, titulo, resumen, publicado_en)
SELECT c.id, a.id, s.titulo, s.resumen, now() - make_interval(mins => s.minutos)
FROM seed s
JOIN categorias c ON c.slug = s.cat
JOIN autores a ON a.nombre = s.autor
WHERE NOT EXISTS (SELECT 1 FROM articulos);
