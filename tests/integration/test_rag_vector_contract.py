"""
Integración entre `database/vector_db.py` y sus tres consumidores, con el módulo
vectorial REAL en el medio.

Por qué hace falta además de los tests que ya hay: toda la suite parchea
`search_knowledge_base`, `search_similar_incidents` y `search_faqs` devolviendo
diccionarios escritos a mano. Eso prueba que las tools y los agentes saben leer
*ese* diccionario, no que sea el que la capa de datos produce. Las dos mitades del
contrato están testeadas por separado y nadie comprueba que encajen: si el SELECT
de `vector_db` dejara de traer `source`, los tests de las tools seguirían verdes
porque su doble sí lo trae, y el fallo aparecería recién en producción.

Acá se sustituye solo el borde externo —el pool de Postgres y la llamada de
embeddings a OpenAI—, que es lo que la suite no puede tocar sin perder hermeticidad.
Queda real todo lo que se está probando: el SQL, el mapeo de fila a diccionario, el
formateo de las tools y las ramas del agente de FAQ.
"""
import pytest
from unittest.mock import AsyncMock, patch

import database.vector_db as vdb
from agents.faq_agent import FAQ_HIGH_CONFIDENCE_THRESHOLD, faq_agent
from langchain_core.messages import HumanMessage
from tools.rag_tools import search_knowledge_base_rag, search_similar_incidents_rag


class PoolFalso:
    """Doble del pool asíncrono: `pool.connection()` es un context manager async."""

    def __init__(self, filas=None):
        self.filas = filas if filas is not None else []
        self.ejecutadas = []

    def connection(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def execute(self, query, params=None):
        self.ejecutadas.append((query, params))
        cur = AsyncMock()
        cur.fetchall.return_value = self.filas
        cur.fetchone.return_value = self.filas[0] if self.filas else None
        return cur


@pytest.fixture
def embedding_falso():
    """Único borde externo doblado del lado del cliente: la llamada a OpenAI."""
    with patch("service.embedding_service.get_embedding", new_callable=AsyncMock,
               return_value=[0.1] * 8) as m:
        yield m


def _pool_con(filas):
    pool = PoolFalso(filas=filas)
    return pool, patch("database.vector_db.get_pool", new_callable=AsyncMock, return_value=pool)


# ─── knowledge_base → search_knowledge_base_rag ───────────────────────────────

async def test_la_tool_de_kb_formatea_lo_que_la_capa_de_datos_devuelve_de_verdad():
    """
    Recorrido completo: fila de Postgres → mapeo de `vector_db` → texto de la tool.
    Lo que verifica es que las claves que la tool lee (`content`, `source`,
    `similarity`) sean las que el SELECT produce en esas posiciones.
    """
    filas = [
        (1, "Reiniciar el servicio con systemctl", "runbook-backend.pdf", 0, {}, 0.93),
        (2, "Revisar el pool de conexiones", "runbook-backend.pdf", 1, {}, 0.81),
    ]
    pool, parche_pool = _pool_con(filas)

    with parche_pool, patch("tools.rag_tools.get_embedding", new_callable=AsyncMock,
                            return_value=[0.1] * 8):
        salida = await search_knowledge_base_rag.ainvoke({"query": "el backend no responde"})

    assert "Reiniciar el servicio con systemctl" in salida
    assert "Revisar el pool de conexiones" in salida
    # El porcentaje sale de `similarity`, que la capa de datos castea a float.
    assert "93%" in salida
    assert "[Fuente: runbook-backend.pdf]" in salida


async def test_la_tool_de_kb_pide_cuatro_documentos_a_la_capa_de_datos():
    """`top_k=4` lo fija la tool, no el default de `vector_db` (que es 5). Si la tool
    dejara de pasarlo, entrarían 5 chunks al prompt y subiría el costo por incidente."""
    pool, parche_pool = _pool_con([])

    with parche_pool, patch("tools.rag_tools.get_embedding", new_callable=AsyncMock,
                            return_value=[0.1] * 8):
        await search_knowledge_base_rag.ainvoke({"query": "lo que sea"})

    _, params = pool.ejecutadas[0]
    assert params[4] == 4


async def test_sin_documentos_la_tool_de_kb_lo_dice_en_vez_de_inventar():
    pool, parche_pool = _pool_con([])

    with parche_pool, patch("tools.rag_tools.get_embedding", new_callable=AsyncMock,
                            return_value=[0.1] * 8):
        salida = await search_knowledge_base_rag.ainvoke({"query": "algo inexistente"})

    assert "No se encontraron documentos relevantes" in salida


async def test_una_base_caida_no_tumba_el_workflow_de_recomendacion():
    """
    `vector_db` propaga la excepción y la tool la traduce a un mensaje. Es el contrato
    que permite que el agente siga con el resto del contexto en vez de abortar el
    diagnóstico completo por una tabla inaccesible.
    """
    with patch("database.vector_db.get_pool", new_callable=AsyncMock,
               side_effect=RuntimeError("the pool is already closed")), \
         patch("tools.rag_tools.get_embedding", new_callable=AsyncMock, return_value=[0.1] * 8):
        salida = await search_knowledge_base_rag.ainvoke({"query": "el backend no responde"})

    assert "Error al consultar la base de conocimiento" in salida


# ─── incident_embeddings → search_similar_incidents_rag ───────────────────────

async def test_la_tool_de_historial_formatea_la_fila_real_del_historico():
    filas = [
        (10, "El backend devolvía 500 tras un deploy", "Error backend", "Alta",
         "Rollback del release y corrección de la variable", 0.88),
    ]
    pool, parche_pool = _pool_con(filas)

    with parche_pool, patch("tools.rag_tools.get_embedding", new_callable=AsyncMock,
                            return_value=[0.1] * 8):
        salida = await search_similar_incidents_rag.ainvoke(
            {"incident_description": "el backend devuelve 500"}
        )

    assert "El backend devolvía 500 tras un deploy" in salida
    assert "Error backend" in salida
    assert "Alta" in salida
    assert "Rollback del release" in salida
    assert "88%" in salida


async def test_la_tool_de_historial_pide_tres_casos():
    pool, parche_pool = _pool_con([])

    with parche_pool, patch("tools.rag_tools.get_embedding", new_callable=AsyncMock,
                            return_value=[0.1] * 8):
        await search_similar_incidents_rag.ainvoke({"incident_description": "cualquiera"})

    _, params = pool.ejecutadas[0]
    assert params[4] == 3


# ─── faqs → faq_agent ─────────────────────────────────────────────────────────

async def test_la_faq_de_alta_confianza_devuelve_la_respuesta_almacenada_sin_llm():
    """
    El camino más sensible al mapeo de columnas: lo que se publica al usuario es la
    columna `answer` tal cual. Con los índices corridos se le devolvería la pregunta.
    El LLM no se dobla a propósito: si esta rama lo invocara, fallaría por credencial
    dummy, y ese fallo es justamente la señal que se quiere.
    """
    filas = [
        (4, "¿Cómo solicito acceso a la VPN?", "Abre un ticket en el portal de TI y elige 'Acceso VPN'.",
         "Accesos", {"origen": "faqs.md"}, 0.97),
    ]
    pool, parche_pool = _pool_con(filas)
    estado = {
        "messages": [HumanMessage(content="¿Cómo solicito acceso a la VPN?")],
        "category": None, "priority": None, "possible_causes": [],
        "recommendations": [], "next_agent": None, "current_step": None,
    }

    with parche_pool, patch("agents.faq_agent.get_embedding", new_callable=AsyncMock,
                            return_value=[0.1] * 8):
        resultado = await faq_agent(estado)

    assert resultado["recommendations"] == "Abre un ticket en el portal de TI y elige 'Acceso VPN'."
    assert resultado["current_step"] == "faq_done"


async def test_la_faq_sin_candidatos_sobre_el_umbral_pide_mas_detalle():
    """El umbral mínimo lo aplica el WHERE de `vector_db`: con la tabla devolviendo
    cero filas el agente no debe llamar al LLM ni registrar nada."""
    pool, parche_pool = _pool_con([])
    estado = {
        "messages": [HumanMessage(content="una pregunta que no está documentada")],
        "category": None, "priority": None, "possible_causes": [],
        "recommendations": [], "next_agent": None, "current_step": None,
    }

    with parche_pool, patch("agents.faq_agent.get_embedding", new_callable=AsyncMock,
                            return_value=[0.1] * 8):
        resultado = await faq_agent(estado)

    assert resultado["current_step"] == "faq_done"
    assert "más detalle" in resultado["recommendations"]


async def test_el_umbral_alto_se_compara_contra_la_similitud_que_produce_el_sql():
    """
    La similitud nace como `1 - (embedding <=> vector)` y Postgres la entrega como
    Decimal. El float que castea `vector_db` es lo que hace que la comparación con
    el umbral sea válida: un Decimal contra float compara, pero un string no.
    """
    from decimal import Decimal

    justo_debajo = Decimal(str(FAQ_HIGH_CONFIDENCE_THRESHOLD - 0.05))
    pool, parche_pool = _pool_con([
        (4, "¿Por qué mi equipo tarda en iniciar?", "Respuesta documentada", "Equipos", {}, justo_debajo),
    ])
    estado = {
        "messages": [HumanMessage(content="mi equipo tarda bastante en arrancar")],
        "category": None, "priority": None, "possible_causes": [],
        "recommendations": [], "next_agent": None, "current_step": None,
    }

    respuesta_llm = AsyncMock()
    respuesta_llm.content = "Según el procedimiento, revisa los programas de inicio."

    with parche_pool, \
         patch("agents.faq_agent.get_embedding", new_callable=AsyncMock, return_value=[0.1] * 8), \
         patch("agents.faq_agent.llm") as llm_falso:
        llm_falso.ainvoke = AsyncMock(return_value=respuesta_llm)
        resultado = await faq_agent(estado)

    # Por debajo del umbral alto: pasa por el LLM con los candidatos como contexto,
    # no devuelve la respuesta almacenada tal cual.
    llm_falso.ainvoke.assert_awaited_once()
    assert resultado["recommendations"] == "Según el procedimiento, revisa los programas de inicio."
    assert resultado["current_step"] == "faq_done"
