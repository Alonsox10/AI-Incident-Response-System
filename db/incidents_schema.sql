-- Tabla relacional de incidentes registrados por el agente de recomendación.
--
-- Hasta la fase 3 esta tabla NO estaba bajo control de migraciones: la creaba `init.sql`,
-- que solo corre cuando docker-compose crea el volumen por primera vez. En esta máquina
-- el Postgres con los datos es el nativo de Windows, así que la tabla real se fue
-- modificando por fuera y había divergido del archivo: tenía `session_id` y `description`
-- que `init.sql` no declaraba. Esta migración la trae al mismo mecanismo que el resto del
-- esquema y deja una sola fuente de verdad.
--
-- Es idempotente por partida doble, como las demás: `IF NOT EXISTS` en todo, y el registro
-- en `schema_migrations`. Las dos mitades hacen falta porque se aplica sobre dos realidades
-- distintas: una base vacía (crea) y la base existente con 1.332 filas (agrega columnas).
--
-- No depende de pgvector: esta tabla no guarda embeddings. Los incidentes vectorizados
-- para el RAG viven en `incident_embeddings` (`vector_schema.sql`), que es otra cosa.

CREATE TABLE IF NOT EXISTS incidents (
    id          SERIAL PRIMARY KEY,
    session_id  VARCHAR(255),
    title       TEXT,
    description TEXT,
    category    VARCHAR(50),
    priority    VARCHAR(20),
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Lo que la fase 3 agrega. Antes un incidente registrado guardaba título, categoría y
-- prioridad: no se podía reconstruir qué había reportado el usuario ni qué se le
-- respondió, así que la tabla no servía ni para auditar ni para alimentar el RAG de
-- incidentes históricos, que es su razón de ser.
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS session_id      VARCHAR(255);
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS description     TEXT;
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS possible_causes TEXT[];
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS recommendations TEXT;

-- Con qué se produjo el diagnóstico. Sin esto, un cambio de modelo o de prompt deja los
-- registros viejos y nuevos mezclados y no hay forma de saber cuál produjo qué: es el dato
-- que permite comparar calidad entre versiones sobre datos reales.
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS modelo          VARCHAR(100);
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS version_prompts VARCHAR(32);

-- `category` se consulta por igualdad exacta (la taxonomía es cerrada a propósito) y
-- `created_at` ordena cualquier listado reciente.
CREATE INDEX IF NOT EXISTS idx_incidents_category   ON incidents (category);
CREATE INDEX IF NOT EXISTS idx_incidents_created_at ON incidents (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_incidents_session    ON incidents (session_id);
