# Evaluación del agente

Dos evaluaciones complementarias, que miden cosas distintas:

| Script | Qué mide | Cómo corre |
|---|---|---|
| `run_eval.py` | **Contenido**: precisión del clasificador y calidad de las recomendaciones | Contra la API HTTP (requiere `uvicorn` levantado) |
| `run_flow_eval.py` | **Flujo**: qué agente atendió, qué tools se invocaron, si el RAG trajo contexto, qué rama tomó FAQ | En proceso, importando el grafo |
| `run_faq_thresholds.py` | **Margen**: a qué distancia de los umbrales 0.85 y 0.75 cae cada tipo de consulta | En proceso, solo embeddings + tabla `faqs` |

Una respuesta puede ser excelente y aun así haber recorrido el grafo mal (por ejemplo, clasificar como incidente una pregunta de procedimiento: la respuesta sale bien, pero cuesta 3× y registra un incidente falso). Por eso hacen falta las dos.

Y el flujo puede estar en 100% con el sistema a un milésimo de romperse: por eso se agregó la tercera, que no mira el resultado sino **cuánto margen queda**.

> Para la regresión del **clasificador** hay además un golden dataset aparte, en `golden_dataset/` — 30 incidentes con ground truth, sin necesidad de Postgres ni servidor. Junto con `pytest`, es lo que compone "hacer test" en este proyecto; estas dos de acá se corren cuando el cambio toca prompts, umbrales o el modelo.

---

## Evaluación de flujo (`run_flow_eval.py`)

```bash
python evaluation/run_flow_eval.py             # los 20 casos de flow_dataset.json
python evaluation/run_flow_eval.py --limit 3   # prueba rápida
```

No necesita el servidor levantado, pero sí Postgres corriendo y las tablas pobladas (`python seed.py`).

Envuelve el pre-chequeo del orquestador, la búsqueda de FAQs y las dos funciones de RAG para **observar** el recorrido en vez de inferirlo desde la respuesta final. Checks por caso: `routing`, `paso_final`, `tools`, `sin_tools`, `rag`, `rag_diversidad`, `faq_branch`, `clasificacion` — cada uno se evalúa solo si el caso lo declara.

> `rag_diversidad` compara el **hash del contenido** de los documentos recuperados, no sus ids. Existe porque la base llegó a tener 20 filas con solo 10 contenidos distintos (el mismo PDF ingestado dos veces): cada búsqueda devolvía documentos repetidos y todas las demás métricas seguían en verde.

#### `sin_filtraciones`: que la respuesta no cuente cómo funciona el sistema

Check nuevo (2026-11-29), evaluado en **todos** los casos y no solo en los que lo declaran.
Nació de un reporte real: el agente de FAQ contestaba *"no hay información específica en
las FAQs recuperadas sobre este tema"*. La respuesta era correcta y útil, así que **ninguna
otra métrica lo habría detectado** —routing bien, rama bien, sin errores—, y aun así le
traslada al usuario un detalle interno que no entiende y que se lee como excusa.

Al agregar el check apareció que el defecto no era solo del agente de FAQ: **8 de los 20
casos lo tenían**, todos del camino de incidentes, en la sección "Referencias" del agente
de recomendación (*"la documentación técnica recuperada"*, *"no se encontraron documentos
relevantes en la base de conocimiento"*). Se corrigió el vocabulario en los dos prompts
**sin quitar la atribución de fuentes**, que es deliberada y útil: ahora dice "según
nuestra documentación técnica" y "en casos anteriores similares".

La regla que quedó escrita en los dos prompts: *si la frase describe qué pasó dentro del
sistema en vez de qué debe hacer el usuario o de dónde sale el consejo, está mal.*

### Línea base — 2026-11-29 (tras la fase 3)

| Agente | Efectividad | n |
|---|---|---|
| Orquestador (routing) | 100% | 20 |
| Clasificador (categoría) | 100% | 4 |
| Clasificador (reporte vago) | 100% | 1 |
| Clasificador (no registra) | 100% | 1 |
| Recomendación (tools) | 100% | 10 |
| RAG (contexto esperado) | 100% | 10 |
| RAG (sin duplicados) | 100% | 8 |
| Agente de FAQ (rama) | 100% | 9 |
| Sin filtraciones al usuario | 100% | 20 |
| **Casos sin ningún fallo** | **100%** | 20/20 |

Latencia media: **3.4 s** por el camino de FAQ contra **11.7 s** por el de incidente. Dentro
de FAQ la diferencia la hace el pre-chequeo: los tres casos que resuelve sin tocar el LLM
promedian **1.1 s**, y los seis que pasan por el LLM, **4.6 s**.

Al re-correrla tras la fase 3 aparecieron **dos defectos del propio arnés**, no del sistema,
y vale conocerlos porque los dos fallaban en silencio o de forma engañosa:

1. **El script no arrancaba**: `PoolTimeout: pool initialization incomplete` tras diez
   segundos de `InterfaceError` por conexión. Importaba el grafo **dentro** de `main()`, con
   el event loop ya creado, así que la política de loop que fija `database/db.py` al
   importarse llegaba tarde y psycopg quedaba sobre el `ProactorEventLoop`, que no soporta.
   Se resolvió subiendo `import database.db` al tope del módulo. Falla solo en Windows, que
   es por qué podía estar roto sin que se notara en el contenedor.
2. **El check `tools` daba 0/10** y parecía una regresión gravísima. No lo era: deducía qué
   herramientas se habían ejecutado leyendo los `ToolMessage` del **estado final**, y la poda
   de la fase 3 los descarta del checkpoint en cuanto la respuesta está sintetizada. Ahora se
   observan al vuelo en el stream del grafo, igual que ya se hacía con el RAG.

> La lección se repite en los dos: un arnés que **infiere** desde el estado final mide el
> estado, no el recorrido. Lo que se observa mientras corre sobrevive a los cambios de
> persistencia; lo que se reconstruye después, no.

Correr este script antes y después de cada cambio de prompt, de umbral o de modelo. Un 100% no significa que el sistema sea perfecto: significa que no hay regresiones respecto de lo que este dataset sabe mirar. Al agregar una capacidad nueva, agregarle casos — si no, la línea base se queda ciega justo donde el sistema creció.

---

## Calibración de umbrales de FAQ (`run_faq_thresholds.py`)

```bash
python evaluation/run_faq_thresholds.py
python evaluation/run_faq_thresholds.py --json evaluation/results/umbrales_faq.json
```

Requiere Postgres con `faqs` poblada y `OPENAI_API_KEY` (un embedding por caso, 23 llamadas baratas). No necesita el servidor.

**Qué mide y por qué hace falta aparte.** `run_flow_eval.py` verifica que cada consulta
termine en el agente correcto; esto mide **a qué distancia estuvo de no terminar ahí**. Son
cosas distintas: un síntoma activo a 0.849 de similitud pasa todos los checks de flujo y
está a un milésimo de que el pre-chequeo lo secuestre. Editar `docs/knowledge/faqs.md`
mueve esas similitudes —es el cambio que puede desalinear 0.85 y 0.75 sin que ningún test
falle—, así que este script se corre **antes y después** de tocar ese archivo.

Los 23 casos de `umbrales_faq.json` están agrupados por lo que son, y cada grupo tiene su
regla:

| Grupo | Regla | Qué protege |
|---|---|---|
| `verbatim` | sim ≥ 0.85 | Que el pre-chequeo siga ahorrando la llamada al LLM del orquestador |
| `parafraseo_faq` | 0.40 ≤ sim < 0.85 | Que la decida el criterio del LLM, pero que el agente de FAQ la encuentre |
| `sintoma_activo` | sim < 0.85 | **Lo importante**: que un incidente real no se responda con un procedimiento genérico y quede sin registrar |
| `fuera_de_dominio` | sim < 0.40 | Que el agente diga "no lo cubro" en vez de devolver la FAQ menos mala |

Los dos márgenes que reporta no valen lo mismo, y por eso se imprimen separados: si un
`sintoma_activo` supera el routing, un incidente activo se pierde (fallo de **seguridad**
del flujo); si lo supera un `parafraseo_faq`, va al agente correcto igual y solo se pierde
el juicio del LLM (fallo de **criterio**, molesto y no grave).

### Línea base — 2026-11-29

| Grupo | n | mín | media | máx |
|---|---:|---:|---:|---:|
| `verbatim` | 7 | 1.000 | 1.000 | 1.000 |
| `parafraseo_faq` | 6 | 0.534 | 0.634 | 0.842 |
| `sintoma_activo` | 7 | 0.495 | 0.616 | 0.806 |
| `fuera_de_dominio` | 3 | 0.252 | 0.323 | 0.410 |

- **Margen de seguridad: +0.043.** El síntoma activo más alto es UM-15 (`169.254.3.12`, la
  IP de autoconfiguración) a **0.806** contra la FAQ 2, que está redactada casi igual. Es
  el par más expuesto del sistema y lo primero que hay que mirar al editar `faqs.md`.
- **Margen de criterio: +0.008.** UM-12 (*"como se libera lugar en un servidor con el disco
  lleno"*) llega a **0.842**. Es un parafraseo, así que pasar 0.85 solo le ahorraría la
  decisión del LLM, pero conviene saber que ese grupo prácticamente toca el umbral.
- Los `verbatim` dan **1.000 exacto**, no ~0.99: el texto es idéntico al de la tabla.
- La separación real es más chica que la que afirma CLAUDE.md (*"los parafraseos caen en
  0.47–0.75"*): el techo medido con estos casos es **0.842**. La banda bajo el piso de lo
  documentado sigue siendo amplia (+0.158) y 0.85 está dentro, pero la afirmación de que lo
  no documentado se queda por debajo de 0.75 **no se sostiene** con este dataset.

**Un hallazgo abierto: UM-22 falla a propósito y no se ajustó para que diera verde.**
*"¿Quién autoriza las horas extra del equipo de soporte?"* —que no tiene nada que ver con
soporte técnico— mide **0.410** contra la FAQ 20 (*"¿Por qué mi equipo tarda tanto en
iniciar?"*), por encima del umbral vectorial de 0.40. El match es la palabra "equipo", que
en español es a la vez máquina y grupo de personas. La consecuencia es acotada —la
similitud queda lejos de 0.75, así que el agente sintetiza con el LLM en vez de devolver
esa respuesta tal cual—, pero el umbral de 0.40 **no garantiza** la rama "sin resultados".
Subirlo afecta a las tres tablas vectoriales, no solo a `faqs`, así que la decisión no
corresponde a esta tarea: queda documentada acá para tomarla con datos.

---

## Evaluación de contenido (`run_eval.py`)

### Archivos

- `eval_dataset.json` — 20 casos sintéticos (4 por categoría: Error backend, Error frontend, Infraestructura, Redes, Seguridad), cada uno con el ground truth esperado (`expected_category`, `expected_priority`, `expected_causes_keywords`).
- `run_eval.py` — corre cada caso contra `POST /incident` y calcula métricas.
- `results/` — se genera al correr el script (no versionar en git si el repo es público, puede contener texto de incidentes reales si se reemplaza el dataset).

### Qué mide

**Métricas duras (objetivas)** — comparación exacta contra el ground truth del dataset:
- Acierto de `category`
- Acierto de `priority`
- % de cobertura de las palabras clave esperadas dentro de `possible_causes`

**Métricas de calidad (LLM-judge)** — un modelo distinto al del agente (`gpt-4o` por defecto, configurable con `EVAL_JUDGE_MODEL`) puntúa las `recommendations` generadas en 4 dimensiones (escala 1-5): relevancia, accionabilidad, fundamentación y completitud. Usar un modelo distinto al del agente (`gpt-4o-mini`) reduce el sesgo de que el modelo se autoevalúe favorablemente.

### Cómo correrlo

1. Levanta el servidor: `uvicorn main:app --reload`
2. Asegúrate de tener `OPENAI_API_KEY` en tu `.env` (se usa tanto para el agente como para el judge).
3. Desde la raíz del proyecto:

```bash
python evaluation/run_eval.py
```

Opciones útiles:

```bash
# Prueba rápida con solo 3 casos
python evaluation/run_eval.py --limit 3

# Sin LLM-judge (solo métricas duras, más rápido y sin costo de API extra)
python evaluation/run_eval.py --skip-judge

# Contra otra URL (ej. Docker)
python evaluation/run_eval.py --base-url http://localhost:8000
```

### Salida

- `results/eval_results.csv` — una fila por caso con todos los valores esperados/obtenidos y scores.
- `results/eval_report.md` — resumen agregado: % de acierto global, desglose por categoría, promedios del judge y lista de casos que fallaron para revisión manual.

### Línea base — 2026-11-29 (tras la fase 3)

No había línea base guardada de esta evaluación, y eso tuvo consecuencias: la fase 3 pudo
introducir una regresión que solo apareció al correrla por primera vez en semanas. Queda
anotada acá para que no vuelva a pasar.

| Métrica | Resultado |
|---|---|
| Acierto de categoría | **95%** (19/20) |
| Acierto de prioridad | **95%** (19/20) |
| Cobertura media de causas esperadas | 41,2% |
| Casos con cobertura de causas ≥ 50% | 10/20 |
| LLM-judge (`gpt-4o`), promedio | **4,92/5** (relevancia 5,00 · accionabilidad 5,00 · fundamentación 4,70 · completitud 5,00) |

Los dos casos que fallan son **anteriores a la fase 3**, verificado clasificando el dataset
con los dos prompts en la misma corrida:

- **TC-04** (`Baja` → `Media`): es el sesgo histórico de prioridad, que la fase 3 cerró en
  el golden set y **no** en este dataset. Vale subrayarlo: el prompt mejoró el criterio, no
  lo resolvió para todo caso posible.
- **TC-11** (`Infraestructura` → `Error backend`): latencia del backend triplicada. El
  prompt viejo también lo erraba.

> **La cobertura de causas (41%) no es una medida de calidad del agente.** Compara las
> `possible_causes` generadas contra palabras clave literales del dataset, así que un
> diagnóstico correcto redactado con otras palabras puntúa bajo. Contrasta con el 4,92/5
> del judge sobre las mismas respuestas. Si se va a usar como señal, hay que reescribirla
> como comparación semántica.

#### La regresión que esta evaluación detectó, y que el golden set no vio

Al correrla por primera vez tras la fase 3, la prioridad había caído a **80% (16/20)**:
tres casos de `Alta` degradados a `Media` (TC-09 reinicios recurrentes, TC-12
`CrashLoopBackOff`, TC-18 equipo comprometido). El golden set marcaba 100% en esa misma
corrida, porque **ninguno de sus 30 casos ejercita esa frontera**.

Causa y corrección están en `golden_dataset/README.md`. La conclusión de método es la que
importa: **un cambio de prompt validado contra un solo dataset no está validado.** Esta
evaluación y el golden set miran cosas distintas, y la prioridad final (95%) es mejor que
la del prompt anterior (90% medido en proceso sobre este mismo dataset), pero ese número
solo existe porque se corrieron las dos.

### Notas

- Cada caso arranca una conversación nueva y aislada: el script no reutiliza cookies entre llamadas, así que cada request crea su propia sesión en el grafo (no hay contaminación entre casos).
- El umbral de "cobertura de causas aceptable" es 50% (configurable en `CAUSES_COVERAGE_THRESHOLD` dentro de `run_eval.py`).
- Este dataset es sintético. Si el equipo empieza a acumular incidentes reales (y sus clasificaciones correctas confirmadas por un humano), lo ideal es ir reemplazando o ampliando `eval_dataset.json` con esos casos reales — dan una medida de precisión mucho más representativa que los sintéticos.
- Si el % de acierto de categoría/prioridad baja notablemente después de un cambio de prompt o de modelo, correr este script antes/después del cambio permite detectar regresiones antes de desplegar.
