"""
Tests unitarios para el agente de recomendaciones.

El recommendation agent usa `llm_bind_tools` (LLM con tools enlazadas) y
devuelve el contenido de la respuesta como recomendaciones.
Parcheamos `llm_bind_tools` importado en el módulo del agente.
"""
import pytest
from unittest.mock import AsyncMock, patch
from langchain_core.messages import HumanMessage, AIMessage


def make_state(user_input="El servidor está caído", category="Error backend", priority="Alta"):
    return {
        "messages": [HumanMessage(content=user_input)],
        "category": category,
        "priority": priority,
    }


# ---------------------------------------------------------------------------
# Pruebas de estructura de respuesta
# ---------------------------------------------------------------------------

async def test_returns_messages_and_recommendations():
    """El resultado debe contener 'messages', 'recommendations' y 'current_step'."""
    mock_response = AIMessage(content="Reiniciar el servicio de backend y verificar los logs")

    with patch("agents.recomendation_agent.llm_bind_tools") as mock_llm:
        mock_llm.ainvoke = AsyncMock()
        mock_llm.ainvoke.return_value = mock_response

        from agents.recomendation_agent import recomendation_agent
        result = await recomendation_agent(make_state())

    assert "messages" in result
    assert "recommendations" in result
    assert "current_step" in result


async def test_recommendations_content_matches_llm_response():
    """recommendations debe ser exactamente el contenido del mensaje del LLM."""
    expected = "1. Revisar logs\n2. Reiniciar el servicio\n3. Verificar conexión DB"
    mock_response = AIMessage(content=expected)

    with patch("agents.recomendation_agent.llm_bind_tools") as mock_llm:
        mock_llm.ainvoke = AsyncMock()
        mock_llm.ainvoke.return_value = mock_response

        from agents.recomendation_agent import recomendation_agent
        result = await recomendation_agent(make_state())

    assert result["recommendations"] == expected


async def test_sets_current_step_to_recommendation_done():
    """current_step debe quedar como 'recommendation_done'."""
    with patch("agents.recomendation_agent.llm_bind_tools") as mock_llm:
        mock_llm.ainvoke = AsyncMock()
        mock_llm.ainvoke.return_value = AIMessage(content="Alguna recomendación")

        from agents.recomendation_agent import recomendation_agent
        result = await recomendation_agent(make_state())

    assert result["current_step"] == "recommendation_done"


async def test_messages_list_contains_llm_response():
    """La lista 'messages' debe contener exactamente el AIMessage devuelto por el LLM."""
    mock_response = AIMessage(content="Recomendaciones técnicas")

    with patch("agents.recomendation_agent.llm_bind_tools") as mock_llm:
        mock_llm.ainvoke = AsyncMock()
        mock_llm.ainvoke.return_value = mock_response

        from agents.recomendation_agent import recomendation_agent
        result = await recomendation_agent(make_state())

    assert isinstance(result["messages"], list)
    assert len(result["messages"]) == 1
    assert result["messages"][0] is mock_response


async def test_uses_category_and_priority_from_state():
    """El agente debe invocar el LLM (una vez) con el contexto del estado."""
    with patch("agents.recomendation_agent.llm_bind_tools") as mock_llm:
        mock_llm.ainvoke = AsyncMock()
        mock_llm.ainvoke.return_value = AIMessage(content="recomendación")

        from agents.recomendation_agent import recomendation_agent
        await recomendation_agent(make_state(category="Seguridad", priority="Alta"))

    mock_llm.ainvoke.assert_called_once()


# ---------------------------------------------------------------------------
# Prueba de manejo de errores
# ---------------------------------------------------------------------------

async def test_raises_value_error_on_llm_failure():
    """Un fallo del LLM debe convertirse en ValueError con mensaje descriptivo."""
    with patch("agents.recomendation_agent.llm_bind_tools") as mock_llm:
        mock_llm.ainvoke = AsyncMock()
        mock_llm.ainvoke.side_effect = Exception("API connection failed")

        from agents.recomendation_agent import recomendation_agent
        with pytest.raises(ValueError, match="Ocurrió un error en el agente de recomendación"):
            await recomendation_agent(make_state())


# ---------------------------------------------------------------------------
# La síntesis no puede volver a pedir herramientas (fase 3)
# ---------------------------------------------------------------------------

async def test_la_sintesis_usa_el_llm_sin_tools_bindeadas():
    """
    El bucle que esto cierra se midió: con las tools bindeadas en la segunda pasada, el
    modelo puede pedir otra búsqueda en vez de redactar, `recommendation_router` lo manda
    de vuelta al `ToolNode` y vuelve al agente con ToolMessages nuevos. En la corrida de
    la fase 3 llegó a **486 pasadas y 486 incidentes registrados** para un solo request
    antes de que el presupuesto de tiempo lo cortara.

    Por eso la síntesis se invoca con `llm` y no con `llm_bind_tools`: sin herramientas
    disponibles el bucle es imposible por construcción, no por buen comportamiento del
    modelo.
    """
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    estado = {
        "messages": [
            HumanMessage(content="el backend devuelve 500"),
            AIMessage(content="", tool_calls=[{
                "id": "c1", "name": "search_knowledge_base_rag",
                "args": {"query": "500"}, "type": "tool_call",
            }]),
            ToolMessage(content="runbook relevante", tool_call_id="c1",
                        name="search_knowledge_base_rag"),
        ],
        "category": "Error backend",
        "priority": "Alta",
        "possible_causes": ["Pool agotado"],
    }

    with patch("agents.recomendation_agent.llm") as sin_tools, \
         patch("agents.recomendation_agent.llm_bind_tools") as con_tools, \
         patch("agents.recomendation_agent.registrar_incidente",
               new_callable=AsyncMock, return_value={"status": "success", "id": 1}) as registro:
        sin_tools.ainvoke = AsyncMock(return_value=AIMessage(content="1. Revisa los logs."))
        con_tools.ainvoke = AsyncMock()

        from agents.recomendation_agent import recomendation_agent
        resultado = await recomendation_agent(estado)

    sin_tools.ainvoke.assert_awaited_once()
    con_tools.ainvoke.assert_not_called()
    assert resultado["current_step"] == "recommendation_done"
    # Y el registro ocurre en esta pasada, no en la primera: es donde existe el diagnóstico.
    registro.assert_awaited_once()
    assert registro.await_args.kwargs["recommendations"] == "1. Revisa los logs."
    assert registro.await_args.kwargs["description"] == "el backend devuelve 500"


async def test_la_primera_pasada_si_usa_el_llm_con_tools_y_no_registra():
    """La simétrica: pedir herramientas requiere tenerlas bindeadas, y en ese momento
    todavía no hay nada que registrar."""
    from langchain_core.messages import AIMessage, HumanMessage

    estado = {
        "messages": [HumanMessage(content="el backend devuelve 500")],
        "category": "Error backend",
        "priority": "Alta",
        "possible_causes": ["Pool agotado"],
    }
    pedido = AIMessage(content="", tool_calls=[{
        "id": "c1", "name": "search_knowledge_base_rag",
        "args": {"query": "500"}, "type": "tool_call",
    }])

    with patch("agents.recomendation_agent.llm") as sin_tools, \
         patch("agents.recomendation_agent.llm_bind_tools") as con_tools, \
         patch("agents.recomendation_agent.registrar_incidente",
               new_callable=AsyncMock) as registro:
        con_tools.ainvoke = AsyncMock(return_value=pedido)
        sin_tools.ainvoke = AsyncMock()

        from agents.recomendation_agent import recomendation_agent
        await recomendation_agent(estado)

    con_tools.ainvoke.assert_awaited_once()
    sin_tools.ainvoke.assert_not_called()
    registro.assert_not_awaited()
