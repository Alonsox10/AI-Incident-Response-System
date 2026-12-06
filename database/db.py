"""
Pool asíncrono de PostgreSQL, compartido por todo el proceso.

Antes cada operación abría su propia conexión (`psycopg.connect` por llamada): un
incidente completo abría cuatro, pagando el handshake cada vez y consumiendo el
`max_connections` de la base bajo carga. Ahora hay un único pool.

El pool **no se crea al importar el módulo**, a propósito. Si se creara, el proceso
no arrancaría con la base caída y no habría forma de importar el grafo sin
infraestructura. Se abre de forma perezosa en el primer uso, y el `lifespan` de
FastAPI lo abre explícitamente al arrancar para fallar rápido y lo cierra al salir.
"""
import asyncio
import os
import sys

from dotenv import load_dotenv
from loguru import logger
from psycopg_pool import AsyncConnectionPool

# psycopg no puede trabajar en modo asíncrono sobre el ProactorEventLoop, que es el
# que asyncio usa por defecto en Windows: falla con InterfaceError al conectar. Se
# cambia la política acá porque este módulo es el primero que importa cualquier cosa
# que toque la base, así que queda fijada antes de que se cree ningún loop.
#
# Solo aplica al desarrollo local en Windows. En Docker/Linux —que es donde corre en
# producción— no se ejecuta y el comportamiento es el normal.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

load_dotenv(override=True)

DATABASE_URL = os.getenv("POSTGRES_URL")
if not DATABASE_URL:
    raise ValueError("La URL de la base de datos no está configurada en las variables de entorno.")

# Tope de conexiones por réplica. Con 20 caben varias réplicas dentro del
# max_connections=100 que Postgres trae por defecto.
# ─── Base espejo (opcional) ───────────────────────────────────────────────────
#
# Segunda base donde se replica cada incidente registrado, a pedido del dueño del repo
# (2026-12-06): quería ver los incidentes también en el Postgres del contenedor, sin dejar
# de escribirlos en el nativo que tiene el histórico.
#
# **Si la variable no está, no existe el espejo y nada cambia**: ni un pool de más, ni una
# conexión de más, ni un milisegundo de más. Eso es lo que mantiene la suite hermética y
# el despliegue de pre-producción idéntico a como se midió.
#
# La base principal sigue siendo la única autoritativa. Un fallo al replicar se loguea y
# no se propaga: perder la copia es molesto, perder el diagnóstico que el usuario ya tiene
# en pantalla es inaceptable.
DATABASE_URL_ESPEJO = os.getenv("POSTGRES_URL_ESPEJO")

POOL_MAX = int(os.getenv("POSTGRES_POOL_MAX", "20"))
POOL_MIN = int(os.getenv("POSTGRES_POOL_MIN", "2"))
# Sin esto, conectar a una base inalcanzable se queda esperando minutos.
CONNECT_TIMEOUT = int(os.getenv("POSTGRES_CONNECT_TIMEOUT", "10"))

# El espejo recibe una escritura por incidente, no el tráfico del checkpointer ni del RAG,
# así que su pool es chico a propósito: no tiene sentido reservarle 20 conexiones.
POOL_MAX_ESPEJO = int(os.getenv("POSTGRES_POOL_MAX_ESPEJO", "4"))

# Mucho más corto que el de la base principal (10 s), y medido: con el espejo caído, un
# timeout de 10 s le agregaba **10 segundos a cada registro de incidente**, al final de un
# workflow que el usuario ya estaba esperando. Una copia de mejor esfuerzo no puede costar
# eso. Con 2 s, una base espejo ausente es casi imperceptible.
CONNECT_TIMEOUT_ESPEJO = int(os.getenv("POSTGRES_CONNECT_TIMEOUT_ESPEJO", "2"))

_pool: AsyncConnectionPool | None = None
_pool_espejo: AsyncConnectionPool | None = None


async def get_pool() -> AsyncConnectionPool:
    """
    Devuelve el pool, creándolo en el primer uso.

    Si un intento anterior falló, se descarta el pool muerto y se crea uno nuevo.
    Eso es justo lo que permite que el servicio se recupere solo cuando Postgres
    vuelve, en vez de quedar inutilizado hasta que alguien reinicie el contenedor.
    """
    global _pool

    # psycopg cierra el pool cuando `open()` agota el timeout. Conservar la
    # referencia a uno cerrado deja el proceso muerto para siempre: todas las
    # llamadas siguientes fallan con "the pool is already closed".
    if _pool is not None and _pool.closed:
        logger.warning("[DB] El pool estaba cerrado; se descarta y se reintenta")
        _pool = None

    if _pool is None:
        pool = AsyncConnectionPool(
            conninfo=DATABASE_URL,
            min_size=POOL_MIN,
            max_size=POOL_MAX,
            open=False,
            kwargs={"autocommit": True, "connect_timeout": CONNECT_TIMEOUT},
        )
        try:
            await pool.open(wait=True, timeout=CONNECT_TIMEOUT)
        except Exception:
            await pool.close()
            raise
        _pool = pool
        logger.info(f"[DB] Pool de conexiones abierto | min={POOL_MIN} max={POOL_MAX}")

    return _pool


def espejo_configurado() -> bool:
    """¿Hay base espejo? Se consulta sin forzar la creación de nada."""
    return bool(DATABASE_URL_ESPEJO)


async def get_pool_espejo() -> AsyncConnectionPool | None:
    """
    Pool de la base espejo, creado en el primer uso. `None` si no está configurada.

    Replica la lógica de descarte de `get_pool()` —un pool cerrado se tira y se reintenta—
    porque el espejo se cae con la misma facilidad que la principal y no queremos que una
    caída suya deje el camino de replicación muerto hasta el próximo reinicio.

    **Puede lanzar**: si la base espejo no está accesible, `pool.open()` falla. Quien llame
    tiene que capturarlo, porque un espejo inalcanzable no es motivo para perder un
    incidente.
    """
    global _pool_espejo

    if DATABASE_URL_ESPEJO is None:
        return None

    if _pool_espejo is not None and _pool_espejo.closed:
        logger.warning("[DB-ESPEJO] El pool estaba cerrado; se descarta y se reintenta")
        _pool_espejo = None

    if _pool_espejo is None:
        pool = AsyncConnectionPool(
            conninfo=DATABASE_URL_ESPEJO,
            min_size=1,
            max_size=POOL_MAX_ESPEJO,
            open=False,
            kwargs={"autocommit": True, "connect_timeout": CONNECT_TIMEOUT_ESPEJO},
        )
        try:
            await pool.open(wait=True, timeout=CONNECT_TIMEOUT_ESPEJO)
        except Exception:
            await pool.close()
            raise
        _pool_espejo = pool
        logger.info(f"[DB-ESPEJO] Pool abierto | max={POOL_MAX_ESPEJO}")

    return _pool_espejo


async def cerrar_pool() -> None:
    """Cierra los pools. Lo llama el lifespan al apagar el servicio."""
    global _pool, _pool_espejo
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("[DB] Pool de conexiones cerrado")
    if _pool_espejo is not None:
        await _pool_espejo.close()
        _pool_espejo = None
        logger.info("[DB-ESPEJO] Pool cerrado")


def pool_abierto() -> bool:
    """Para el chequeo de readiness, sin forzar la creación del pool."""
    return _pool is not None
