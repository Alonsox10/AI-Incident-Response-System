from database.db import get_pool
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

        query = """
        INSERT INTO incidents
            (session_id, title, description, category, priority,
             possible_causes, recommendations, modelo, version_prompts)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """

        # El pool abre las conexiones con autocommit, así que no hace falta commit explícito.
        async with pool.connection() as conexion:
            cur = await conexion.execute(
                query,
                (
                    session_id,
                    title,
                    description,
                    category,
                    priority,
                    list(possible_causes or []),
                    recommendations,
                    NOMBRE_MODELO,
                    version_de_prompts(),
                ),
            )
            fila = await cur.fetchone()

        duracion = time.perf_counter() - inicio
        incidente_id = fila[0] if fila else None
        logger.info(
            f"[DB] Incidente registrado correctamente | id={incidente_id} "
            f"| version_prompts={version_de_prompts()} | tiempo={duracion:.2f}s"
        )
        return {"status": "success", "id": incidente_id, "message": "Incidente registrado correctamente"}

    except Exception as e:
        logger.error(f"Error al insertar incidente: {e}")
        return {"status": "error", "message": str(e)}
