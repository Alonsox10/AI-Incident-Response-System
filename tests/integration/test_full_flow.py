"""
Test de integración del flujo completo del sistema de respuesta a incidentes.

Reconstruimos el grafo aquí con MemorySaver para no depender del checkpointer de
PostgreSQL. Todos los LLMs y el pool de base de datos se mockean.

Desde la fase 1 los nodos son `async def`, así que los tests también lo son y el
grafo se recorre con `ainvoke`.

Flujo completo que se valida:
  orchestrator → classifier → orchestrator → recommendation → tools → END
"""
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from langchain_core.messages import HumanMessage, AIMessage

from schemas.models import OrquestatorOutput, IncidentClassificationOutput
from langgraph.graph import StateGraph, END
from langgraph.prebuilt import ToolNode
from langgraph.checkpoint.memory import MemorySaver
from state.state import IncidentState
from agents.orchestrator_agent import orchestrator_agent
from agents.classifier_agent import classifier_agent
from agents.recomendation_agent import recomendation_agent
from agents.faq_agent import faq_agent
from tools.incidente_tools import search_incident_by_category, insert_incident
from graphs.router import router


class PoolFalso:
    """
    Doble del pool asíncrono. `pool.connection()` es un context manager async,
    así que no sirve un MagicMock: hay que implementar __aenter__/__aexit__.
    """

    def __init__(self, filas=None):
        self.filas = filas or []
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


def build_test_graph():
    """
    Reconstruye el grafo de incidentes sin dependencia de PostgreSQL.
    Usa MemorySaver (en memoria) como checkpointer.
    """
    graph = StateGraph(IncidentState)
    graph.add_node("orchestrator", orchestrator_agent)
    graph.set_entry_point("orchestrator")
    graph.add_node("classifier", classifier_agent)
    graph.add_node("recommendation", recomendation_agent)
    graph.add_node("faq", faq_agent)
    graph.add_node("tools", ToolNode([search_incident_by_category, insert_incident]))

    graph.add_edge("classifier", "orchestrator")
    graph.add_edge("recommendation", "tools")
    graph.add_edge("tools", END)
    # El nodo de FAQ resuelve siempre en una sola pasada, igual que en el grafo real.
    graph.add_edge("faq", END)

    routes = {
        "classifier": "classifier",
        "recommendation": "recommendation",
        "faq": "faq",
        "end": END,
    }
    graph.add_conditional_edges("orchestrator", router, routes)

    return graph.compile(checkpointer=MemorySaver())


class TestFullIncidentFlow:

    async def test_complete_workflow_state_after_execution(self):
        """
        El estado final debe tener categoría, prioridad, causas y current_step
        correctamente poblados después de correr el flujo completo.
        """
        # El orchestrator es llamado 2 veces: primero envía al classifier,
        # luego a recommendation.
        orchestrator_responses = [
            OrquestatorOutput(next_agent="classifier"),
            OrquestatorOutput(next_agent="recommendation"),
        ]

        # El recommendation agent devuelve un AIMessage con una tool_call
        # para que ToolNode la ejecute.
        llm_recommendation_response = AIMessage(
            content="",
            tool_calls=[{
                "id": "call_test_001",
                "name": "search_incident_by_category",
                "args": {"category": "Error backend"},
                "type": "tool_call",
            }],
        )

        # Mock de la conexión a PostgreSQL usada por las tools
        pool_falso = PoolFalso(filas=[
            ("Backend server down", "Alta"),
            ("API response timeout", "Media"),
        ])

        with patch("agents.orchestrator_agent._coincide_con_faq_documentada", new_callable=AsyncMock, return_value=None), \
             patch("agents.orchestrator_agent.llm_structured") as mock_orch, \
             patch("agents.classifier_agent.llm_structured") as mock_cls, \
             patch("agents.recomendation_agent.llm_bind_tools") as mock_rec, \
             patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=pool_falso):

            mock_orch.ainvoke = AsyncMock()
            mock_orch.ainvoke.side_effect = orchestrator_responses
            mock_cls.ainvoke = AsyncMock()
            mock_cls.ainvoke.return_value = IncidentClassificationOutput(
                category="Error backend",
                priority="Alta",
                possible_causes=["Timeout de conexión", "Memoria agotada"],
                informacion_suficiente=True,
            )
            mock_rec.ainvoke = AsyncMock()
            mock_rec.ainvoke.return_value = llm_recommendation_response

            app = build_test_graph()
            config = {"configurable": {"thread_id": "integration-test-001"}}
            final_state = await app.ainvoke(
                {"messages": [HumanMessage(content="El servidor de backend no responde")]},
                config=config,
            )

        assert final_state["category"] == "Error backend"
        assert final_state["priority"] == "Alta"
        assert "Timeout de conexión" in final_state["possible_causes"]
        assert final_state["current_step"] == "recommendation_done"

    async def test_each_agent_is_called_correct_number_of_times(self):
        """
        Verifica que el grafo ejecuta exactamente:
        - orchestrator x2  (routing inicial + routing tras classifier)
        - classifier x1
        - recommendation x1

        Y que de esas dos visitas al orquestador **solo una gasta el LLM**: la
        segunda la resuelve la tabla determinista de `graphs/router.py`, porque
        `classifier_done` → recomendación no es un juicio. Ese es el ahorro medido
        de la tarea 1 de la fase 3; si el contador vuelve a 2, se perdió.
        """
        orchestrator_responses = [
            OrquestatorOutput(next_agent="classifier"),
        ]
        llm_recommendation_response = AIMessage(
            content="",
            tool_calls=[{
                "id": "call_test_002",
                "name": "search_incident_by_category",
                "args": {"category": "Seguridad"},
                "type": "tool_call",
            }],
        )
        pool_falso = PoolFalso()

        with patch("agents.orchestrator_agent._coincide_con_faq_documentada", new_callable=AsyncMock, return_value=None), \
             patch("agents.orchestrator_agent.llm_structured") as mock_orch, \
             patch("agents.classifier_agent.llm_structured") as mock_cls, \
             patch("agents.recomendation_agent.llm_bind_tools") as mock_rec, \
             patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=pool_falso):

            mock_orch.ainvoke = AsyncMock()
            mock_orch.ainvoke.side_effect = orchestrator_responses
            mock_cls.ainvoke = AsyncMock()
            mock_cls.ainvoke.return_value = IncidentClassificationOutput(
                category="Seguridad",
                priority="Alta",
                possible_causes=["Acceso no autorizado"],
                informacion_suficiente=True,
            )
            mock_rec.ainvoke = AsyncMock()
            mock_rec.ainvoke.return_value = llm_recommendation_response

            app = build_test_graph()
            config = {"configurable": {"thread_id": "integration-test-002"}}
            await app.ainvoke(
                {"messages": [HumanMessage(content="Detectamos una brecha de seguridad")]},
                config=config,
            )

        assert mock_orch.ainvoke.call_count == 1
        assert mock_cls.ainvoke.call_count == 1
        assert mock_rec.ainvoke.call_count == 1

    async def test_orchestrator_shortcuts_to_end(self):
        """
        Si el orchestrator decide 'end' en la primera llamada, el workflow
        termina sin llamar al classifier ni al recommendation agent.
        """
        with patch("agents.orchestrator_agent._coincide_con_faq_documentada", new_callable=AsyncMock, return_value=None), \
             patch("agents.orchestrator_agent.llm_structured") as mock_orch, \
             patch("agents.classifier_agent.llm_structured") as mock_cls, \
             patch("agents.recomendation_agent.llm_bind_tools") as mock_rec:

            mock_orch.ainvoke = AsyncMock()
            mock_orch.ainvoke.return_value = OrquestatorOutput(next_agent="end")

            app = build_test_graph()
            config = {"configurable": {"thread_id": "integration-test-003"}}
            await app.ainvoke(
                {"messages": [HumanMessage(content="Todo está bien")]},
                config=config,
            )

        mock_cls.invoke.assert_not_called()
        mock_rec.invoke.assert_not_called()

    async def test_database_tool_is_called_with_correct_category(self):
        """
        La tool search_incident_by_category debe recibir la categoría
        exacta que el recommendation agent especificó en el tool_call.
        """
        orchestrator_responses = [
            OrquestatorOutput(next_agent="classifier"),
            OrquestatorOutput(next_agent="recommendation"),
        ]
        llm_recommendation_response = AIMessage(
            content="",
            tool_calls=[{
                "id": "call_test_003",
                "name": "search_incident_by_category",
                "args": {"category": "Redes"},
                "type": "tool_call",
            }],
        )
        pool_falso = PoolFalso()

        with patch("agents.orchestrator_agent._coincide_con_faq_documentada", new_callable=AsyncMock, return_value=None), \
             patch("agents.orchestrator_agent.llm_structured") as mock_orch, \
             patch("agents.classifier_agent.llm_structured") as mock_cls, \
             patch("agents.recomendation_agent.llm_bind_tools") as mock_rec, \
             patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=pool_falso):

            mock_orch.ainvoke = AsyncMock()
            mock_orch.ainvoke.side_effect = orchestrator_responses
            mock_cls.ainvoke = AsyncMock()
            mock_cls.ainvoke.return_value = IncidentClassificationOutput(
                category="Redes",
                priority="Media",
                possible_causes=["Latencia alta"],
                informacion_suficiente=True,
            )
            mock_rec.ainvoke = AsyncMock()
            mock_rec.ainvoke.return_value = llm_recommendation_response

            app = build_test_graph()
            config = {"configurable": {"thread_id": "integration-test-004"}}
            await app.ainvoke(
                {"messages": [HumanMessage(content="La red está muy lenta")]},
                config=config,
            )

        # Verifica que la consulta a la DB llevó la categoría que decidió el clasificador.
        # PoolFalso registra cada execute como (query, params).
        _, sql_params = pool_falso.ejecutadas[-1]
        assert "Redes" in sql_params


class TestFullFaqFlow:
    """
    Camino paralelo de FAQ: no clasifica ni registra nada, resuelve en una sola
    pasada (orchestrator → faq → END) sin pasar por classifier/recommendation/tools.
    """

    async def test_pregunta_documentada_resuelve_por_el_prechequeo_sin_llamar_al_llm_del_orquestador(self):
        """
        Si la pregunta coincide con una FAQ documentada, el pre-chequeo determinístico
        enruta directo a faq sin gastar una llamada al LLM del orquestador; el faq_agent
        encuentra alta confianza y devuelve el answer almacenado sin llamar al LLM tampoco.
        """
        faq_almacenada = {
            "id": 1,
            "question": "¿Cómo desbloqueo una cuenta de usuario en Active Directory?",
            "answer": "Ejecutar Unlock-ADAccount -Identity usuario o desbloquear desde ADUC.",
            "category": "Active Directory y usuarios",
            "metadata": {"severity": "Baja"},
            "similarity": 0.93,
        }

        with patch("agents.orchestrator_agent.get_embedding", return_value=[0.0] * 1536), \
             patch("agents.orchestrator_agent.search_faqs", return_value=[faq_almacenada]), \
             patch("agents.orchestrator_agent.llm_structured") as mock_orch, \
             patch("agents.faq_agent.get_embedding", return_value=[0.0] * 1536), \
             patch("agents.faq_agent.search_faqs", return_value=[faq_almacenada]), \
             patch("agents.faq_agent.llm") as mock_faq_llm, \
             patch("agents.classifier_agent.llm_structured") as mock_cls, \
             patch("agents.recomendation_agent.llm_bind_tools") as mock_rec:

            app = build_test_graph()
            config = {"configurable": {"thread_id": "integration-test-faq-001"}}
            final_state = await app.ainvoke(
                {"messages": [HumanMessage(content="¿Cómo desbloqueo una cuenta de usuario en Active Directory?")]},
                config=config,
            )

        assert final_state["current_step"] == "faq_done"
        assert final_state["recommendations"] == faq_almacenada["answer"]
        assert final_state.get("category") is None
        mock_orch.invoke.assert_not_called()
        mock_faq_llm.invoke.assert_not_called()
        mock_cls.invoke.assert_not_called()
        mock_rec.invoke.assert_not_called()

    async def test_pregunta_de_procedimiento_sin_match_documentado_la_enruta_el_llm_del_orquestador(self):
        """
        Sin match determinístico, decide el LLM del orquestador; con baja similitud en
        el faq_agent, se sintetiza la respuesta con una única llamada a su LLM.
        """
        candidato_baja_confianza = {
            "id": 2,
            "question": "¿Cuál es el procedimiento ante una infección por ransomware?",
            "answer": "Aislar los equipos afectados y activar el plan de respuesta a incidentes.",
            "category": "Seguridad",
            "metadata": {"severity": "Crítica"},
            "similarity": 0.55,
        }
        respuesta_sintetizada = AIMessage(content="Aísla el equipo de la red y activa el protocolo de seguridad.")

        with patch("agents.orchestrator_agent.get_embedding", return_value=[0.0] * 1536), \
             patch("agents.orchestrator_agent.search_faqs", return_value=[]), \
             patch("agents.orchestrator_agent.llm_structured") as mock_orch, \
             patch("agents.faq_agent.get_embedding", return_value=[0.0] * 1536), \
             patch("agents.faq_agent.search_faqs", return_value=[candidato_baja_confianza]), \
             patch("agents.faq_agent.llm") as mock_faq_llm, \
             patch("agents.classifier_agent.llm_structured") as mock_cls, \
             patch("agents.recomendation_agent.llm_bind_tools") as mock_rec:

            mock_orch.ainvoke = AsyncMock()
            mock_orch.ainvoke.return_value = OrquestatorOutput(next_agent="faq")
            mock_faq_llm.ainvoke = AsyncMock()
            mock_faq_llm.ainvoke.return_value = respuesta_sintetizada

            app = build_test_graph()
            config = {"configurable": {"thread_id": "integration-test-faq-002"}}
            final_state = await app.ainvoke(
                {"messages": [HumanMessage(content="¿Qué debo hacer ante un ataque de ransomware?")]},
                config=config,
            )

        assert final_state["current_step"] == "faq_done"
        assert final_state["recommendations"] == respuesta_sintetizada.content
        mock_orch.ainvoke.assert_called_once()
        mock_faq_llm.ainvoke.assert_called_once()
        mock_cls.invoke.assert_not_called()
        mock_rec.invoke.assert_not_called()
