"""
Tests de la poda del historial (fase 3, hallazgo A3).

Lo que se protege acá es un equilibrio: podar de más deja al agente sintetizando sin
el contexto RAG del turno —el fallo silencioso que ya cuida `test_graph_real_wiring`—,
y podar de menos devuelve el crecimiento sin tope del checkpoint, que medido eran
6.852 → 18.166 tokens de entrada en tres turnos de la misma conversación.
"""
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from state.state import (
    MAX_MENSAJES_HISTORIAL,
    es_trafico_de_tools,
    indice_del_bloque_de_tools,
    podar_historial,
)

TOOL_CALL = {"id": "c1", "name": "search_knowledge_base_rag", "args": {}, "type": "tool_call"}


def turno(n: int) -> list:
    """Un incidente completo tal como queda en el estado durante la segunda pasada."""
    return [
        HumanMessage(content=f"sintoma {n}"),
        AIMessage(content="", tool_calls=[dict(TOOL_CALL, id=f"c{n}")]),
        ToolMessage(content=f"volcado rag {n}", tool_call_id=f"c{n}", name="search_knowledge_base_rag"),
        AIMessage(content=f"recomendacion {n}"),
    ]


# ---------------------------------------------------------------------------
# es_trafico_de_tools: el par indivisible
# ---------------------------------------------------------------------------

def test_un_tool_message_es_trafico_de_tools():
    assert es_trafico_de_tools(ToolMessage(content="x", tool_call_id="c1", name="t"))


def test_el_ai_message_que_pide_las_tools_tambien_lo_es():
    """Es la otra mitad del par: si se filtrara solo el ToolMessage quedaría un
    `tool_calls` sin respuesta, que el proveedor rechaza."""
    assert es_trafico_de_tools(AIMessage(content="", tool_calls=[TOOL_CALL]))


def test_la_conversacion_normal_no_es_trafico_de_tools():
    assert not es_trafico_de_tools(HumanMessage(content="el backend no responde"))
    assert not es_trafico_de_tools(AIMessage(content="reinicia el servicio"))
    assert not es_trafico_de_tools(SystemMessage(content="eres un agente"))


# ---------------------------------------------------------------------------
# podar_historial
# ---------------------------------------------------------------------------

def test_el_volcado_del_rag_no_viaja_en_el_historial():
    """Un turno ya sintetizado no necesita su contexto RAG: reenviarlo es pagar dos
    veces por lo mismo."""
    podado = podar_historial(turno(1) + turno(2))
    assert not any(isinstance(m, ToolMessage) for m in podado)
    assert not any(isinstance(m, AIMessage) and m.tool_calls for m in podado)
    assert [m.content for m in podado] == [
        "sintoma 1", "recomendacion 1", "sintoma 2", "recomendacion 2",
    ]


def test_la_ventana_descarta_los_turnos_viejos():
    historial = turno(1) + turno(2) + turno(3) + turno(4) + turno(5)
    podado = podar_historial(historial)

    assert len(podado) <= MAX_MENSAJES_HISTORIAL
    # Lo reciente sobrevive, lo viejo no.
    assert podado[-1].content == "recomendacion 5"
    assert "sintoma 1" not in [m.content for m in podado]


def test_la_ventana_nunca_empieza_por_una_respuesta_huerfana():
    """Abrir el contexto con un AIMessage deja al modelo con una respuesta sin
    pregunta; `start_on='human'` lo evita."""
    podado = podar_historial(turno(1) + turno(2) + turno(3), maximo=3)
    assert isinstance(podado[0], HumanMessage)


def test_un_tool_message_huerfano_de_un_checkpoint_viejo_se_descarta():
    """Las conversaciones creadas antes de la fase 3 tienen ToolMessages persistidos.
    Si uno llegara al proveedor sin el AIMessage que lo pidió, la llamada falla."""
    historial = [
        ToolMessage(content="volcado antiguo", tool_call_id="viejo", name="search_knowledge_base_rag"),
        HumanMessage(content="sigue pasando"),
    ]
    podado = podar_historial(historial)
    assert [type(m).__name__ for m in podado] == ["HumanMessage"]


def test_una_lista_vacia_no_revienta():
    assert podar_historial([]) == []


# ---------------------------------------------------------------------------
# indice_del_bloque_de_tools
# ---------------------------------------------------------------------------

def test_el_bloque_es_el_del_turno_actual_no_el_del_primero():
    """Con dos turnos en el historial el bloque vigente es el último; tomar el primero
    sintetizaría con el RAG del incidente anterior."""
    historial = turno(1) + turno(2)
    idx = indice_del_bloque_de_tools(historial)
    assert idx == 5
    assert historial[idx].tool_calls[0]["id"] == "c2"


def test_sin_tool_calls_no_hay_bloque():
    assert indice_del_bloque_de_tools([HumanMessage(content="hola")]) is None
    assert indice_del_bloque_de_tools([]) is None
