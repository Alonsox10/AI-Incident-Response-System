"""
Routing del grafo.

Hasta la fase 3 esta función era un `return state["next_agent"]`: **todas** las
transiciones las decidía el LLM del orquestador, incluidas las que no tienen nada que
decidir. Una vez que el clasificador terminó, el siguiente nodo es `recommendation`
siempre; cuando `current_step` dice que el workflow cerró, el siguiente paso es `end`
siempre. Pagar una llamada al LLM por eso costaba dinero, latencia y —lo peor— metía
una fuente de no-determinismo en una transición que es una tabla de verdad.

Desde la fase 3 esas transiciones viven acá, en código. Al LLM le queda **solo** la
decisión del primer turno (FAQ vs. clasificador), que es donde sí aporta criterio.

La tabla es la única fuente de verdad y la consultan dos sitios:

- `orchestrator_agent`, que corta antes de llamar al LLM si la entrada existe;
- `router`, que es quien realmente gobierna la arista del grafo.

Está duplicado a propósito: el corte en el agente es lo que ahorra la llamada, y el
corte en el router es lo que garantiza que la transición sea correcta aunque alguien
agregue un camino que llegue al router sin pasar por el agente.
"""
from state.state import IncidentState


# `current_step` → nodo siguiente. Los valores son las claves del diccionario `routes`
# de `graphs/incidente_graph.py` (no `END` directamente), que es lo que espera
# `add_conditional_edges`.
TRANSICIONES_POR_ESTADO: dict[str, str] = {
    "classifier_done": "recommendation",
    # El clasificador determinó que el mensaje no trae un síntoma accionable y ya pidió
    # más detalle. No hay nada que diagnosticar: no pasa por recomendación ni por RAG.
    "needs_detail": "end",
    "recommendation_done": "end",
    "faq_done": "end",
}


def transicion_determinista(current_step: str | None) -> str | None:
    """
    El nodo siguiente si el estado del workflow lo determina sin ambigüedad, o `None`
    si hace falta criterio (primer turno) o si el estado no está en la tabla.

    Devolver `None` ante un `current_step` desconocido es deliberado: el routing cae
    entonces en la decisión del orquestador en vez de inventar una transición.
    """
    if not current_step:
        return None
    return TRANSICIONES_POR_ESTADO.get(current_step)


def router(state: IncidentState) -> str:
    """Decide la arista de salida del orquestador."""
    determinista = transicion_determinista(state.get("current_step"))
    if determinista is not None:
        return determinista
    return state["next_agent"]
