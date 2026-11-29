import time
from loguru import logger
from langchain_core.messages import (
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from models.llm import llm_bind_tools
from state.state import IncidentState, indice_del_bloque_de_tools, podar_historial
from service.errors import ErrorDeRecomendacion


async def recomendation_agent(state: IncidentState):
    try:
        with open("prompt/recomendation_agent.md", "r", encoding="utf-8") as f:
            prompt = f.read()

        messages = state["messages"]
        has_tool_results = any(isinstance(m, ToolMessage) for m in messages)

        bloque_de_tools = []

        if has_tool_results:
            tool_names = [m.name for m in messages if isinstance(m, ToolMessage)]
            # El bloque de herramientas del turno actual va entero y sin tocar: es el
            # contexto RAG que justifica la respuesta. Lo anterior pasa por la ventana
            # de poda, que descarta los turnos viejos y todo tráfico de tools previo
            # —ya sintetizado, así que reenviarlo es pagar dos veces por lo mismo.
            inicio_bloque = indice_del_bloque_de_tools(messages)
            if inicio_bloque is None:
                # No debería ocurrir: hay ToolMessage pero no el AIMessage que los pidió.
                historial, bloque_de_tools = list(podar_historial(messages)), []
            else:
                historial = list(podar_historial(messages[:inicio_bloque]))
                bloque_de_tools = list(messages[inicio_bloque:])
            logger.info(
                f"[RECOMENDACION] Segunda llamada — sintetizando respuesta | "
                f"herramientas ejecutadas={tool_names} | "
                f"historial={len(historial)} de {inicio_bloque or 0} mensajes"
            )
            message_state = [SystemMessage(content=prompt)] + historial + bloque_de_tools
        else:
            input_user = messages[-1].content
            category = state["category"]
            priority = state["priority"]
            logger.info(
                f"[RECOMENDACION] Primera llamada — solicitando herramientas RAG | "
                f"categoria={category} | prioridad={priority}"
            )
            context = f"""Incidente reportado por el usuario:
{input_user}

Clasificación:
- Categoría: {category}
- Prioridad: {priority}

Instrucciones:
1. Llama a `search_knowledge_base_rag` con la descripción del incidente para recuperar documentación técnica relevante.
2. Llama a `search_similar_incidents_rag` con la descripción del incidente para encontrar resoluciones históricas similares.
3. Llama a `insert_incident` para registrar este nuevo incidente en la base de datos.
Puedes hacer las tres llamadas en paralelo.
"""
            message_state = [
                SystemMessage(content=prompt),
                HumanMessage(content=context),
            ]

        inicio = time.perf_counter()
        response = await llm_bind_tools.ainvoke(message_state)
        duracion = time.perf_counter() - inicio

        if has_tool_results:
            logger.info(f"[RECOMENDACION] Respuesta generada | largo={len(response.content)} chars | tiempo={duracion:.2f}s")
        else:
            tool_calls = [tc["name"] for tc in response.tool_calls] if response.tool_calls else []
            logger.info(f"[RECOMENDACION] Herramientas solicitadas={tool_calls} | tiempo={duracion:.2f}s")

        # El tráfico de herramientas se descarta del estado una vez sintetizado: el
        # reducer `add_messages` borra por id lo que venga como `RemoveMessage`. Lo que
        # queda persistido es la pregunta del usuario y la respuesta final, que es lo
        # único que un turno siguiente necesita leer. Sin esto el checkpoint arrastra
        # los tres volcados del RAG de cada incidente para siempre (hallazgo A3).
        descartes = [RemoveMessage(id=m.id) for m in bloque_de_tools if m.id]
        if descartes:
            logger.info(f"[RECOMENDACION] Trafico de tools descartado del estado | mensajes={len(descartes)}")

        return {
            "messages": descartes + [response],
            "recommendations": response.content,
            "current_step": "recommendation_done",
        }
    except Exception as e:
        logger.error(f"Error en el agente de recomendación: {e}")
        raise ErrorDeRecomendacion("Ocurrió un error en el agente de recomendación.") from e
