from database.db import CONNECT_TIMEOUT_ESPEJO, espejo_configurado, get_pool, get_pool_espejo
from langchain_core.tools import tool
from loguru import logger
from models.nombre import NOMBRE_MODELO
from service.version import version_de_prompts
import time


@tool
async def search_incident_by_category(category: str):
    """Busca incidentes en la base de datos por categoría y devuelve hasta 5 resultados.

    **No está bindeada a ningún agente desde la fase 3**: lo estaba sin que el prompt de
    recomendación la pidiera nunca, así que se le ofrecía al modelo en cada llamada por
    inercia. Se conserva porque es el filtro por igualdad exacta que justifica que la
    taxonomía sea un `Literal` cerrado, y porque sirve como tool de prueba del cableado
    del grafo. Si se decide que no vuelve a usarse, se borra junto con el `Literal`.
    """
    try:
        logger.info(f"[DB] Buscando incidentes por categoria | categoria={category}")
        pool = await get_pool()

        query = """
        SELECT title, priority
        FROM incidents
        WHERE category = %s
        LIMIT 5
        """

        async with pool.connection() as conexion:
            cur = await conexion.execute(query, (category,))
            result = await cur.fetchall()

        logger.info(f"[DB] Incidentes encontrados por categoria | total={len(result)}")
        return [{"title": row[0], "priority": row[1]} for row in result]

    except Exception as e:
        logger.error(f"Error al buscar incidentes por categoría: {e}")
        raise ValueError("Ocurrió un error al buscar incidentes por categoría.")


# Una sola lista de columnas para las dos escrituras. Estaba escrita dentro de
# `registrar_incidente`, y al aparecer la replicación habría quedado duplicada: agregar una
# columna y actualizar solo una de las dos copias dejaría el espejo desalineado sin que
# nada fallara.
COLUMNAS_INCIDENTE = (
    "session_id", "title", "description", "category", "priority",
    "possible_causes", "recommendations", "modelo", "version_prompts",
)

_HUECOS = ", ".join(["%s"] * len(COLUMNAS_INCIDENTE))

INSERT_INCIDENTE = f"""
INSERT INTO incidents ({", ".join(COLUMNAS_INCIDENTE)})
VALUES ({_HUECOS})
RETURNING id
"""

# El espejo inserta con el **id de la base principal**, no con su propia secuencia.
#
# Medido el 2026-12-06: dejando que cada base numerara sola, un incidente nuevo quedó como
# 1898 en la principal y 1895 en el espejo, porque la secuencia de la principal ya iba
# adelantada. Con los espacios de id mezclados, `scripts/copiar_al_espejo.py` —que inserta
# con el id de origen y `ON CONFLICT (id) DO NOTHING`— saltaría una fila creyendo que ya
# está cuando ese id lo ocupa **otro** incidente: el espejo divergiría y la herramienta de
# reparación taparía la divergencia.
#
# Con el id compartido, comparar las dos bases es trivial y reponer una fila perdida por un
# fallo de replicación vuelve a ser seguro. `ON CONFLICT` hace que reintentar no explote.
INSERT_INCIDENTE_ESPEJO = f"""
INSERT INTO incidents (id, {", ".join(COLUMNAS_INCIDENTE)})
VALUES (%s, {_HUECOS})
ON CONFLICT (id) DO NOTHING
"""


async def _replicar_en_espejo(incidente_id: int | None, valores: tuple) -> str:
    """
    Escribe el mismo incidente en la base espejo, si está configurada.

    **Nunca lanza.** La base principal ya confirmó la escritura cuando esto corre, así que
    cualquier problema acá es una copia perdida, no un incidente perdido: se loguea con
    nivel de advertencia y se devuelve el estado para que el llamador lo informe.

    Es una escritura síncrona dentro del mismo `await`, no un `create_task`. El registro
    ocurre al cierre de un workflow de ~8 s y el INSERT local tarda milisegundos, así que
    la latencia que agrega es ruido; a cambio, el resultado es determinista y observable
    —si se disparara en segundo plano, un fallo aparecería como una tarea huérfana y el
    incidente se reportaría como replicado sin que nadie lo haya comprobado.
    """
    if not espejo_configurado():
        return "desactivado"

    if incidente_id is None:
        # Sin el id de la principal no se puede mantener la correspondencia, y una copia
        # con id propio es peor que no tenerla: ensucia el espacio de ids del espejo.
        logger.warning("[DB-ESPEJO] Sin id de la base principal: no se replica")
        return "error"

    try:
        inicio = time.perf_counter()
        pool = await get_pool_espejo()
        # También acá: sin `timeout` explícito, esperar una conexión libre del pool usa el
        # default de psycopg_pool (30 s). El espejo no justifica tener a nadie esperando.
        async with pool.connection(timeout=CONNECT_TIMEOUT_ESPEJO) as conexion:
            await conexion.execute(INSERT_INCIDENTE_ESPEJO, (incidente_id, *valores))
        logger.info(
            f"[DB-ESPEJO] Incidente replicado | id={incidente_id} "
            f"| tiempo={time.perf_counter() - inicio:.3f}s"
        )
        return "ok"
    except Exception as e:
        # El id de la base principal va en el log para poder reponer la copia a mano.
        logger.warning(f"[DB-ESPEJO] No se pudo replicar el incidente: {e}")
        return "error"


async def registrar_incidente(
    *,
    title: str,
    description: str,
    category: str,
    priority: str,
    possible_causes: list[str] | None = None,
    recommendations: str | None = None,
    session_id: str | None = None,
) -> dict:
    """
    Registra el incidente ya diagnosticado. **No es una tool del LLM, y es deliberado.**

    Hasta la fase 3 el registro era `insert_incident`, bindeada al agente de recomendación
    y pedida en su **primera** pasada: es decir, el incidente se grababa antes de que
    existiera el diagnóstico. Guardaba título, categoría y prioridad y nada más, así que la
    tabla no permitía reconstruir qué había reportado el usuario ni qué se le respondió —y
    `incident_embeddings`, que alimenta el RAG de casos históricos, se nutre justamente de
    casos resueltos.

    Moverlo acá cambia tres cosas a la vez:

    - **Momento**: corre al cierre, con la síntesis ya generada, así que puede guardarla.
    - **Determinismo**: lo llama el código, no el LLM. Antes, que el incidente quedara
      registrado dependía de que el modelo se acordara de pedir la tool.
    - **Costo**: una tool menos en la primera pasada son menos tokens de definiciones y un
      tool_call menos que generar.

    Los errores se devuelven en vez de relanzarse, como hacía la tool: un fallo al grabar
    no debe tumbar un diagnóstico que ya está listo para el usuario.
    """
    try:
        logger.info(
            f"[DB] Registrando incidente | titulo='{title[:60]}' | categoria={category} "
            f"| prioridad={priority} | causas={len(possible_causes or [])}"
        )
        inicio = time.perf_counter()
        pool = await get_pool()

        # "-" es el valor por defecto del contextvar cuando no hay request en curso (los
        # scripts de evaluación llaman al grafo en proceso, sin el middleware). Guardarlo
        # tal cual metería un identificador falso en la columna; `NULL` dice la verdad.
        session_id = None if session_id in (None, "", "-") else session_id

        valores = (
            session_id,
            title,
            description,
            category,
            priority,
            list(possible_causes or []),
            recommendations,
            NOMBRE_MODELO,
            version_de_prompts(),
        )

        # El pool abre las conexiones con autocommit, así que no hace falta commit explícito.
        async with pool.connection() as conexion:
            cur = await conexion.execute(INSERT_INCIDENTE, valores)
            fila = await cur.fetchone()

        duracion = time.perf_counter() - inicio
        incidente_id = fila[0] if fila else None
        logger.info(
            f"[DB] Incidente registrado correctamente | id={incidente_id} "
            f"| version_prompts={version_de_prompts()} | tiempo={duracion:.2f}s"
        )

        # Después de que la principal confirmó, nunca antes: el espejo es una copia, y si
        # se escribiera primero una caída de la principal dejaría filas que no existen en
        # la base autoritativa.
        estado_espejo = await _replicar_en_espejo(incidente_id, valores)

        return {
            "status": "success",
            "id": incidente_id,
            "espejo": estado_espejo,
            "message": "Incidente registrado correctamente",
        }

    except Exception as e:
        logger.error(f"Error al insertar incidente: {e}")
        return {"status": "error", "message": str(e)}
