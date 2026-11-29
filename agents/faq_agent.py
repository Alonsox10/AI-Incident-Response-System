import os
import time
from loguru import logger
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage
from models.llm import llm
from state.state import IncidentState
from service.embedding_service import get_embedding
from database.vector_db import search_faqs
from service.errors import ErrorDeFAQ


# Por encima de este umbral la FAQ se devuelve tal cual, sin generar texto con el LLM.
# Ajustable con datos reales: si el agente devuelve respuestas exactas que no corresponden,
# subirlo; si casi nunca acierta directo, bajarlo.
FAQ_HIGH_CONFIDENCE_THRESHOLD = float(os.getenv("FAQ_HIGH_CONFIDENCE_THRESHOLD", "0.75"))

SIN_RESULTADOS = (
    "No encontré una pregunta frecuente que coincida con lo que necesitas. "
    "¿Puedes describir el problema con más detalle? Si es algo que te está ocurriendo "
    "ahora mismo, repórtalo como incidente y te doy un diagnóstico completo."
)


async def faq_agent(state: IncidentState):
    try:
        messages = state["messages"]
        user_input = messages[-1].content

        logger.info(f"[FAQ] Buscando en la base de FAQs | pregunta='{user_input[:80]}'")
        inicio = time.perf_counter()

        embedding = await get_embedding(user_input)
        results = await search_faqs(embedding, top_k=3)

        duracion = time.perf_counter() - inicio

        if not results:
            logger.info(f"[FAQ] Sin resultados sobre el umbral minimo | tiempo={duracion:.2f}s")
            return {
                "messages": [AIMessage(content=SIN_RESULTADOS)],
                "recommendations": SIN_RESULTADOS,
                "current_step": "faq_done",
            }

        mejor = results[0]
        logger.info(
            f"[FAQ] {len(results)} candidatos encontrados | "
            f"similitud_max={mejor['similarity']:.0%} | categoria={mejor['category']} | "
            f"tiempo={duracion:.2f}s"
        )

        # Alta confianza: se devuelve la respuesta almacenada sin pasar por el LLM
        if mejor["similarity"] >= FAQ_HIGH_CONFIDENCE_THRESHOLD:
            logger.info(f"[FAQ] Coincidencia directa | pregunta='{mejor['question'][:60]}' | sin llamada al LLM")
            return {
                "messages": [AIMessage(content=mejor["answer"])],
                "recommendations": mejor["answer"],
                "current_step": "faq_done",
            }

        # Baja confianza: una sola llamada al LLM para sintetizar con los candidatos como contexto
        with open("prompt/faq_agent.md", "r", encoding="utf-8") as f:
            prompt = f.read()

        # Las etiquetas del contexto evitan a propósito las palabras "FAQ" y
        # "recuperado". El modelo repite el vocabulario que recibe: con el encabezado
        # anterior ("FAQs recuperadas") las respuestas salían diciendo "la información
        # recuperada no aborda tu pregunta", que le cuenta al usuario cómo funciona el
        # sistema por dentro en vez de responderle. Medido: 5 de 6 preguntas lo
        # filtraban. El prompt ya lo prohíbe; esto quita el estímulo que lo provocaba.
        candidatos = "\n\n---\n\n".join(
            f"[Procedimiento {i} — coincidencia {r['similarity']:.0%} | área: {r['category']}]\n"
            f"Consulta documentada: {r['question']}\n"
            f"Procedimiento: {r['answer']}"
            for i, r in enumerate(results, 1)
        )

        context = f"""Pregunta del usuario:
{user_input}

Procedimientos documentados disponibles:

{candidatos}
"""

        message_state = [
            SystemMessage(content=prompt),
            HumanMessage(content=context),
        ]

        inicio_llm = time.perf_counter()
        response = await llm.ainvoke(message_state)
        duracion_llm = time.perf_counter() - inicio_llm

        logger.info(
            f"[FAQ] Respuesta sintetizada | candidatos={len(results)} | "
            f"largo={len(response.content)} chars | tiempo={duracion_llm:.2f}s"
        )

        return {
            "messages": [response],
            "recommendations": response.content,
            "current_step": "faq_done",
        }
    except Exception as e:
        logger.error(f"Error en el agente de FAQs: {e}")
        raise ErrorDeFAQ("Ocurrió un error en el agente de FAQs.") from e
