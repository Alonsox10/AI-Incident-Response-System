"""
Estado del workflow y poda del historial.

`IncidentState` extiende `MessagesState` de LangGraph, así que el campo `messages`
lleva el reducer `add_messages`: cada nodo devuelve los mensajes nuevos y el reducer
los concatena —o los **borra**, si lo que devuelve es un `RemoveMessage` con el id de
uno existente.

Ese detalle es lo que hace posible la poda de la fase 3. Sin ella el historial crecía
sin tope dentro del checkpoint (hallazgo A3): el tráfico de herramientas —las tres
respuestas del RAG, que son las más voluminosas del flujo— quedaba persistido para
siempre y se reenviaba al LLM en cada turno posterior, donde ya no aporta nada porque
la síntesis que produjeron también está guardada. Medido antes de la poda, tres
incidentes en una misma conversación pasaban de 6.852 a 18.166 tokens de entrada.
"""
import os
from typing import List

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage, trim_messages
from langgraph.graph import MessagesState


class IncidentState(MessagesState):
    category: str
    priority: str
    possible_causes: List[str]
    recommendations: List[str]
    next_agent: str
    current_step: str # Campo para llevar un seguimiento del paso actual en el workflow


# Mensajes de conversación (Human/AI, sin tráfico de tools) que se arrastran como
# contexto. 6 son tres turnos completos: suficiente para que el usuario pueda decir
# "sigue pasando" y que el agente sepa de qué habla.
MAX_MENSAJES_HISTORIAL = int(os.getenv("HISTORIAL_MAX_MENSAJES", "6"))


def es_trafico_de_tools(mensaje: BaseMessage) -> bool:
    """
    Si el mensaje es parte de una ida y vuelta con el `ToolNode`.

    Son las dos mitades de un par indivisible: el `AIMessage` que pide las tools y los
    `ToolMessage` con sus resultados. Mandar uno sin el otro al proveedor es un error de
    API (`tool_calls` sin respuesta, o una respuesta sin su llamada), así que se tratan
    siempre en bloque.
    """
    if isinstance(mensaje, ToolMessage):
        return True
    return isinstance(mensaje, AIMessage) and bool(getattr(mensaje, "tool_calls", None))


def podar_historial(
    messages: list[BaseMessage], maximo: int | None = None
) -> list[BaseMessage]:
    """
    La ventana de conversación que se le manda al LLM: los últimos `maximo` mensajes
    Human/AI, sin tráfico de herramientas.

    El filtro de tráfico de tools es además la red de seguridad para las conversaciones
    creadas antes de esta fase, cuyos checkpoints ya tienen `ToolMessage` persistidos:
    sin él, un `ToolMessage` huérfano —sin el `AIMessage` que lo pidió— haría fallar la
    llamada al proveedor.
    """
    maximo = MAX_MENSAJES_HISTORIAL if maximo is None else maximo
    limpios = [m for m in messages if not es_trafico_de_tools(m)]
    return trim_messages(
        limpios,
        strategy="last",
        token_counter=len,  # `len` cuenta mensajes, no tokens: la ventana es por turnos
        max_tokens=maximo,
        start_on="human",  # nunca abrir la ventana con una respuesta sin su pregunta
        include_system=False,
        allow_partial=False,
    )


def indice_del_bloque_de_tools(messages: list[BaseMessage]) -> int | None:
    """
    Dónde empieza el bloque de herramientas del turno actual (el último `AIMessage` con
    `tool_calls`), o `None` si no hay ninguno.

    Desde ese índice hasta el final está todo lo que el turno consumió del `ToolNode`;
    es lo que la segunda pasada necesita entero y lo que se descarta después.
    """
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if isinstance(m, AIMessage) and getattr(m, "tool_calls", None):
            return i
    return None
