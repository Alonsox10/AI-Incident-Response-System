# Reporte de Agentes — AI Incident Response System

> Actualizado el: 2026-12-24, contra el commit `335e90c`
> Resultado general: **197/197 pruebas aprobadas** (161 unitarias + 36 de integración)
>
> La suite usa dobles para el LLM y para Postgres: valida la lógica y el cableado, no la
> calidad de las respuestas. Esa se mide aparte, en [evaluation/README.md](../evaluation/README.md).

---

## 1. Vista general

El sistema es un grafo de LangGraph definido en [graphs/incidente_graph.py](../graphs/incidente_graph.py),
con cuatro agentes y un nodo de herramientas. El modelo es `gpt-4o-mini`
([models/nombre.py](../models/nombre.py)), con temperatura 0.

| Nodo | Función | ¿Llama al LLM? | ¿Tiene tools? |
|---|---|---|---|
| `orchestrator` | Decide el siguiente nodo | Solo si ni el estado ni las FAQs lo resuelven | No |
| `classifier` | Asigna categoría, prioridad y posibles causas | Sí, 1 vez | No |
| `recommendation` | Redacta el diagnóstico y registra el incidente | Sí, 2 veces | Sí, 2 |
| `faq` | Responde preguntas de procedimiento | Solo con similitud intermedia | No |
| `tools` | Ejecuta las tools que pidió `recommendation` | No | — |

```
orchestrator ──> classifier ──> orchestrator ──> recommendation ──> tools ──> recommendation ──> END
     │                               └── (reporte sin síntoma) ──> END
     ├────────> faq ──> END
     └────────> END
```

### Formas de terminar

| `current_step` final | Significado | ¿Consulta el RAG de incidentes? | ¿Registra el incidente? |
|---|---|---|---|
| `recommendation_done` | Diagnóstico entregado | Sí | Sí (ver la limitación 1) |
| `faq_done` | Respondido como FAQ | No | No |
| `needs_detail` | Falta un síntoma concreto; se pidió más detalle | No | No |

---

## 2. Tools

Una tool es una función marcada con `@tool` que el LLM puede pedir. Para estar activa tiene
que figurar en dos listas: el `bind_tools` de [models/llm.py](../models/llm.py), que se la
ofrece al modelo, y el `ToolNode` del grafo, que la ejecuta.
`test_el_toolnode_despacha_exactamente_lo_que_esta_bindeado` verifica que ambas coincidan.

| Tool | Archivo | Qué hace | Resultados | Estado |
|---|---|---|---|---|
| `search_knowledge_base_rag` | [tools/rag_tools.py](../tools/rag_tools.py) | Búsqueda vectorial en `knowledge_base` (documentación técnica) | 4 | **Activa** |
| `search_similar_incidents_rag` | [tools/rag_tools.py](../tools/rag_tools.py) | Búsqueda vectorial en `incident_embeddings` (casos resueltos) | 3 | **Activa** |
| `search_incident_by_category` | [tools/incidente_tools.py](../tools/incidente_tools.py) | Filtro SQL por categoría exacta en `incidents` | 5 | Definida, sin enlazar; solo se usa en tests |

### Operaciones que no son tools

- **`registrar_incidente`** ([tools/incidente_tools.py](../tools/incidente_tools.py)): la llama el
  código al cerrar el diagnóstico. Reemplazó en la Fase 3 a la tool `insert_incident`, que
  dependía de que el modelo la pidiera y grababa antes de que existiera el diagnóstico. Si hay
  una base espejo configurada, también replica allí el incidente.
- **`search_faqs`** ([database/vector_db.py](../database/vector_db.py)): la llaman directamente
  `faq_agent` y el pre-chequeo del orquestador, porque en ambos casos la búsqueda es obligatoria.

---

## 3. Orchestrator Agent

**Definición:** `orchestrator_agent` en [agents/orchestrator_agent.py](../agents/orchestrator_agent.py)
· **Prompt:** `prompt/orquestator.md`

Es el punto de entrada del grafo. Devuelve `next_agent` ∈ `{classifier, recommendation, faq, end}`
y lo decide en este orden:

1. **Por estado, sin LLM.** La tabla `TRANSICIONES_POR_ESTADO` de
   [graphs/router.py](../graphs/router.py) resuelve lo que `current_step` ya determina:

   | `current_step` | Siguiente nodo |
   |---|---|
   | `classifier_done` | `recommendation` |
   | `needs_detail`, `recommendation_done`, `faq_done` | `end` |

2. **Por coincidencia con una FAQ, sin LLM.** Solo en el primer paso: si la similitud alcanza
   `FAQ_ROUTING_THRESHOLD` (0.85 por defecto), va a `faq`.
3. **Con el LLM.** Si nada de lo anterior aplica, elige con salida estructurada
   (`OrquestatorOutput`) y hasta tres mensajes previos del usuario como contexto.

En un incidente normal se ejecuta dos veces, pero llama al LLM como máximo una. `router` consulta
la misma tabla, así que el estado prevalece aunque el modelo decida otra cosa.

**Error que lanza:** `ErrorDelOrquestador`.

---

## 4. Classifier Agent

**Definición:** `classifier_agent` en [agents/classifier_agent.py](../agents/classifier_agent.py)
· **Prompt:** `prompt/classify_agent.md`

Clasifica el último mensaje con salida estructurada (`IncidentClassificationOutput`). La taxonomía
es cerrada: el modelo no puede devolver valores fuera de estas listas.

| Campo | Valores |
|---|---|
| `category` | `Error backend`, `Error frontend`, `Infraestructura`, `Redes`, `Seguridad` |
| `priority` | `Alta`, `Media`, `Baja` |
| `possible_causes` | Lista de textos |
| `informacion_suficiente` | `true` / `false` |

- **Con información suficiente:** guarda la clasificación y marca `classifier_done`.
- **Sin un síntoma concreto:** descarta la clasificación, pide más detalle y marca `needs_detail`.

En ambos casos vuelve al orquestador.

**Error que lanza:** `ErrorDelClasificador`.

---

## 5. Recommendation Agent

**Definición:** `recomendation_agent` en [agents/recomendation_agent.py](../agents/recomendation_agent.py)
· **Prompt:** `prompt/recomendation_agent.md`

Es el único agente con tools. Trabaja en dos pasadas dentro del mismo request:

| | Primera pasada | Segunda pasada |
|---|---|---|
| **Modelo** | `llm_bind_tools` (con tools) | `llm` (sin tools) |
| **Entrada** | Reporte, categoría y prioridad | Historial podado + resultados de las tools |
| **Salida** | Pedido de las dos búsquedas RAG | Diagnóstico final |
| **Después** | `ToolNode` ejecuta las búsquedas | Registra el incidente y termina |

La segunda pasada va sin tools a propósito. Con ellas el modelo podía pedir otra búsqueda en vez de
redactar; en la Fase 3 se midieron 486 pasadas en un solo request.

Al terminar, los mensajes de las tools se eliminan del estado (`RemoveMessage`). Por eso no se puede
comprobar si las tools corrieron mirando el estado final.

| Campo retornado | Contenido |
|---|---|
| `messages` | Respuesta del modelo y borrado de los mensajes de tools |
| `recommendations` | Texto del diagnóstico |
| `current_step` | `recommendation_done` |

**Error que lanza:** `ErrorDeRecomendacion`. Un fallo al registrar el incidente no lanza error: se
escribe en el log y el usuario recibe igual su diagnóstico.

---

## 6. FAQ Agent

**Definición:** `faq_agent` en [agents/faq_agent.py](../agents/faq_agent.py)
· **Prompt:** `prompt/faq_agent.md`

Responde preguntas de procedimiento. No clasifica, no registra incidentes y termina en una pasada.
Busca hasta 3 FAQs y actúa según la mejor similitud:

| Mejor similitud | Respuesta | ¿LLM? |
|---|---|---|
| Sin resultados sobre el mínimo de búsqueda | Pide más detalle o reportarlo como incidente | No |
| Menor que `FAQ_HIGH_CONFIDENCE_THRESHOLD` (0.75 por defecto) | Sintetiza con los candidatos | Sí, 1 vez |
| Igual o mayor que ese umbral | Devuelve la respuesta almacenada tal cual | No |

**Error que lanza:** `ErrorDeFAQ`.

---

## 7. Manejo de errores

Los cuatro errores de agente heredan de `ErrorDeAgente` ([service/errors.py](../service/errors.py)),
que a su vez hereda de `ValueError`, y conservan la causa original.

| Situación | Comportamiento |
|---|---|
| Falla el LLM, falta un prompt o el estado es inválido | El agente registra el error y lanza el suyo |
| Falla una búsqueda RAG dentro de una tool | La tool devuelve un texto de error y el flujo continúa |
| Falla el registro del incidente | Se escribe en el log; el diagnóstico se entrega igual |
| Falla la réplica en la base espejo | Advertencia en el log; el incidente queda en la base principal |

---

## 8. Limitaciones conocidas

1. **Un incidente puede quedar sin registrar.** `registrar_incidente` solo se llama si hubo
   resultados de tools. El prompt pide usarlas, pero nada obliga al modelo: si responde directo en la
   primera pasada, el flujo termina en `recommendation_done` sin registro. *Pendiente.*
2. **Un fallo del RAG no se avisa al usuario.** El modelo recibe el texto de error de la tool como si
   fuera un resultado y puede diagnosticar sin contexto. Que el flujo no se caiga es deliberado; que
   no se avise, no está resuelto. *Pendiente.*

---

## 9. Pruebas

Ejecutadas el 2026-12-24 con Python 3.13: **197 aprobadas, 0 fallidas, 0 omitidas**.

```bash
pip install -r requirements-dev.txt
pytest
```

| Archivo | Pruebas | Qué cubre |
|---|---|---|
| `tests/unit/test_orchestrator.py` | 16 | Decisión por estado, por FAQ y por LLM |
| `tests/unit/test_classifier.py` | 10 | Clasificación y reportes sin síntoma |
| `tests/unit/test_recommendation.py` | 8 | Las dos pasadas y el uso de tools |
| `tests/unit/test_faq.py` | 5 | Las tres ramas por similitud |
| `tests/unit/test_graph_routing.py` | 20 | Transiciones y coincidencia entre `bind_tools` y `ToolNode` |
| `tests/unit/test_registro_incidente.py` | 9 | Registro del incidente completo |
| `tests/unit/test_replica_espejo.py` | 7 | Réplica en la base espejo |
| `tests/unit/test_poda_historial.py` | 10 | Ventana de historial |
| `tests/unit/test_vector_db.py` | 20 | Búsquedas vectoriales |
| `tests/unit/test_faq_loader.py` | 11 | Carga de `faqs.md` |
| `tests/unit/test_auth.py` | 19 | Autenticación por tenant |
| `tests/unit/test_errors.py` | 11 | Traducción de errores |
| `tests/unit/test_observability.py` | 9 | Métricas |
| `tests/unit/test_db_pool.py` | 6 | Pool de conexiones |
| **Subtotal unitarias** | **161** | |
| `tests/integration/test_full_flow.py` | 6 | Flujo completo con agentes simulados |
| `tests/integration/test_graph_real_wiring.py` | 5 | Cableado real del grafo |
| `tests/integration/test_rag_vector_contract.py` | 9 | Contrato entre las tools y la capa de datos |
| `tests/integration/test_api_security.py` | 16 | Seguridad de la API |
| **Subtotal integración** | **36** | |
| **Total** | **197** | |

**Advertencia no bloqueante:** `LangChainPendingDeprecationWarning` en
`langgraph/cache/base/__init__.py`, por un cambio futuro en el valor por defecto de `allowed_objects`.
