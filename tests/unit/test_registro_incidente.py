"""
Tests del registro del incidente (fase 3, hallazgo M3).

Lo que cambió y hay que sostener: el registro dejó de ser una tool que el LLM pedía en la
**primera** pasada —antes de que el diagnóstico existiera— y pasó a ser una llamada del
código al **cierre**, con la ficha completa. Dos cosas se protegen acá:

1. Que la fila guarde lo que permite reconstruir el caso: reporte original, causas,
   recomendaciones, y con qué modelo y prompts se produjo.
2. Que un fallo al grabar no tumbe un diagnóstico que ya está listo para el usuario.
"""
import pytest
from unittest.mock import AsyncMock, patch

from agents.recomendation_agent import _titulo
from tools.incidente_tools import registrar_incidente


class PoolFalso:
    def __init__(self, revienta=False):
        self.ejecutadas = []
        self.revienta = revienta

    def connection(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def execute(self, query, params=None):
        if self.revienta:
            raise RuntimeError("no hay conexión con la base")
        self.ejecutadas.append((query, params))
        cur = AsyncMock()
        cur.fetchone = AsyncMock(return_value=(4242,))
        return cur


DATOS = dict(
    title="El backend devuelve 500",
    description="El backend devuelve 500 en todas las rutas desde hace veinte minutos.",
    category="Error backend",
    priority="Alta",
    possible_causes=["Pool agotado", "Deploy con variable incorrecta"],
    recommendations="1. Revisar logs. 2. Rollback del último release.",
    session_id="conv-abc123",
)


async def test_la_ficha_guarda_el_caso_completo():
    pool = PoolFalso()
    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=pool):
        resultado = await registrar_incidente(**DATOS)

    assert resultado["status"] == "success"
    assert resultado["id"] == 4242

    query, params = pool.ejecutadas[0]
    # Las nueve columnas de la ficha, no las tres de antes.
    for columna in ("session_id", "title", "description", "category", "priority",
                    "possible_causes", "recommendations", "modelo", "version_prompts"):
        assert columna in query

    assert DATOS["description"] in params
    assert DATOS["recommendations"] in params
    assert DATOS["possible_causes"] in params
    assert "conv-abc123" in params


async def test_guarda_con_que_version_se_produjo():
    """Sin modelo ni hash de prompts, los registros de antes y después de un cambio
    quedan mezclados en la misma tabla y no hay forma de comparar calidad."""
    from models.nombre import NOMBRE_MODELO
    from service.version import version_de_prompts

    pool = PoolFalso()
    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=pool):
        await registrar_incidente(**DATOS)

    _, params = pool.ejecutadas[0]
    assert NOMBRE_MODELO in params
    assert version_de_prompts() in params


async def test_sin_causas_no_revienta_y_guarda_una_lista_vacia():
    """`possible_causes` llega `None` si el camino no clasificó; la columna es un array
    de Postgres y `None` ahí es un tipo distinto, no un valor ausente."""
    pool = PoolFalso()
    datos = dict(DATOS, possible_causes=None)
    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=pool):
        resultado = await registrar_incidente(**datos)

    assert resultado["status"] == "success"
    _, params = pool.ejecutadas[0]
    assert [] in params


async def test_un_fallo_al_grabar_no_tumba_el_diagnostico():
    """El resultado vuelve como error en vez de propagarse: el usuario ya tiene su
    respuesta y perderla por un problema de la base sería peor que no registrar."""
    pool = PoolFalso(revienta=True)
    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=pool):
        resultado = await registrar_incidente(**DATOS)

    assert resultado["status"] == "error"
    assert "no hay conexión" in resultado["message"]


async def test_ya_no_existe_la_tool_de_registro():
    """Si `insert_incident` volviera al bind, el LLM podría registrar incidentes a medio
    diagnosticar en paralelo con el registro del cierre: dos filas por incidente."""
    import tools.incidente_tools as mod
    from models.llm import llm_bind_tools

    assert not hasattr(mod, "insert_incident")
    bindeadas = {t["function"]["name"] for t in llm_bind_tools.kwargs["tools"]}
    # Y solo las dos de RAG siguen bindeadas: cada tool ofrecida se paga en tokens de
    # definición en cada llamada, haya hecho falta o no.
    assert bindeadas == {"search_knowledge_base_rag", "search_similar_incidents_rag"}


# ---------------------------------------------------------------------------
# El título que se guarda
# ---------------------------------------------------------------------------

def test_el_titulo_es_la_primera_oracion():
    assert _titulo("El backend devuelve 500. Empezó tras el deploy.") == "El backend devuelve 500"


def test_un_reporte_de_una_sola_oracion_se_usa_entero():
    assert _titulo("No me llega el correo") == "No me llega el correo"


def test_un_reporte_largo_sin_puntos_se_corta():
    largo = "palabra " * 40
    assert len(_titulo(largo)) <= 120


def test_un_reporte_vacio_no_revienta():
    assert _titulo("") == ""
    assert _titulo(None) == ""
