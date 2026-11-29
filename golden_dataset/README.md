# Golden dataset

30 incidentes con ground truth de **categoría** y **prioridad**, 6 por cada categoría soportada. Es el set de regresión estable del clasificador: si un cambio de prompt, de modelo o de schema mueve estos números, hay una regresión.

```bash
python golden_dataset/run_golden.py                        # los 30 casos
python golden_dataset/run_golden.py --limit 5              # prueba rápida
python golden_dataset/run_golden.py --solo-categoria Redes # una categoría
```

En Windows sin el venv activado: `./venv/Scripts/python.exe golden_dataset/run_golden.py`.

**No necesita el servidor ni Postgres levantados** — el clasificador no toca la base. Solo requiere `OPENAI_API_KEY` en el `.env`. Por eso sirve para verificar en cualquier momento, incluso con el entorno a medio levantar. Sale con código 1 si hay algún fallo, así que se puede encadenar en CI.

## Cómo encaja con las otras evaluaciones

| | Qué mide | Necesita |
|---|---|---|
| `pytest` | Lógica de los agentes, con todo mockeado | Nada |
| `golden_dataset/run_golden.py` | **Clasificación real** contra ground truth | `OPENAI_API_KEY` |
| `evaluation/run_flow_eval.py` | Recorrido del grafo: routing, tools, RAG, ramas | Postgres + `seed.py` |
| `evaluation/run_eval.py` | Calidad redaccional de las recomendaciones (LLM-judge) | Servidor `uvicorn` |

**"Hacer test" en este proyecto son las dos primeras filas**: `pytest` + este golden dataset. Las de `evaluation/` se corren cuando el cambio toca prompts, umbrales o el modelo.

Existe porque la evaluación de flujo solo cubría **4 casos** de clasificación: un 100% sobre esa base era una anécdota, no una medición.

## Qué contiene

6 casos por categoría (Error backend, Error frontend, Infraestructura, Redes, Seguridad), repartidos entre las tres prioridades. Los casos no son aleatorios: incluyen a propósito los pares que el prompt marca como confundibles.

- **GD-16** (CPU al 95% en cierre de mes, sin cambios de código) vs **GD-01** (error 500 tras un deploy) — separa Infraestructura de Error backend por la señal que da el prompt: si correlaciona con volumen es capacidad; si correlaciona con un evento de código es bug.
- **GD-19** (una sucursal pierde todos los sistemas mientras el resto opera normal) — separa Redes de Infraestructura.
- **GD-28** (CVE crítico sin explotación) vs **GD-25** (ransomware cifrando ahora) — separa Media de Alta en seguridad.

## Línea base — 2026-11-29 (fase 3, tarea 3)

| Métrica | Resultado |
|---|---|
| Categoría correcta | **100%** (30/30) |
| Prioridad correcta | **100%** (30/30) |
| Ambas correctas | **100%** (30/30) |

Tres corridas consecutivas con el mismo resultado, sin un solo caso a revisar. El
objetivo de la fase era ≥95% en prioridad sin mover el 100% de categoría; quedó por
encima.

Medido además con el método que importa: **clasificando estos 30 casos con el prompt
anterior y con el nuevo, en la misma corrida**, para atribuir el cambio en vez de
suponerlo. El prompt viejo da 30/30 categoría y 25/30 prioridad; el nuevo, 30/30 y 30/30,
y los únicos seis casos que se mueven son los cinco fallos conocidos (GD-06, GD-18, GD-21,
GD-24, GD-30) más GD-04, que se rompió y se arregló durante la iteración (ver abajo).

**Esto no significa que el clasificador sea perfecto, significa que el golden set dejó
de discriminar.** Es la consecuencia natural de corregir el prompt contra él: la próxima
señal útil pide casos nuevos en la frontera Baja/Media, no otra corrida de estos 30.

> El ground truth **no se ajustó** para que coincidiera con el modelo. Un golden set que
> se reescribe cuando el sistema falla deja de ser una referencia. Lo que se corrigió fue
> el prompt, y los ejemplos few-shot que se le agregaron son **casos distintos** de los
> del dataset: enseñarle las respuestas del examen habría dejado el 100% sin valor.

### Lo que se corrigió (línea base anterior: 100% categoría, 86,7% prioridad)

Los 4 fallos estables eran el mismo patrón —`Baja` elevado a `Media` (GD-06, GD-18,
GD-24, GD-30)—, más GD-21 (`Media` → `Alta`), que se había atribuido a deriva del
proveedor. Resultó ser el mismo defecto del prompt visto del otro lado: tres cambios en
`prompt/classify_agent.md` los cerraron todos.

1. **Los criterios se solapaban literalmente.** Media decía *"afecta a un subconjunto de
   usuarios"* y Baja *"afecta a muy pocos usuarios"*: GD-24 cumplía los dos. Ahora Media
   exige impacto **colectivo** y Baja describe el caso **aislado**, con una regla de
   desempate de dos preguntas (a cuántos alcanza · si se perdió algo).
2. **El único ejemplo de `Baja` era cosmético** (estilos CSS), así que el modelo no tenía
   de dónde inferir que un fallo funcional acotado también es `Baja`. Se agregaron tres
   ejemplos de `Baja` funcional: un solo usuario con workaround, un proceso lento que
   termina bien, y un intento de seguridad que el control ya contuvo.
3. **`Alta` tenía una puerta trasera**: *"impacto actual en producción sin workaround"*
   atrapaba a GD-21 (VPN de un grupo de usuarios remotos), que cumple a la vez la
   definición de Media. Ahora `Alta` exige que la función afectada sea **crítica para el
   negocio**, y se dice explícitamente que un grupo sin workaround, mientras el resto
   opera, es `Media`.

**Cuatro efectos colaterales** aparecieron al medir y se corrigieron en la misma tarea.
Los dos primeros se vieron porque la categoría se mide junto con la prioridad; los dos
últimos solo aparecieron al correr `evaluation/run_eval.py`, que usa otro dataset —y eso
es el hallazgo de método más útil de la fase: **el golden set no alcanza para validar un
cambio de prompt**.

- Decir que en `Baja` *"lo que está mal es cómo se presenta"* movió **GD-06 a
  `Error frontend`**: el modelo leyó un criterio de prioridad como uno de categoría. Se
  reformuló a "el formato o la conversión con que se entrega" y se agregó al bloque de
  categorías confundibles un par **Error backend vs. Error frontend** que fija que la
  conversión de un dato es de quien lo produce.
- Decir que un caso de **"un equipo"** es `Baja` es ambiguo en español —máquina o grupo de
  personas—, y GD-24 nombra un área ("del área de diseño"). Se explicitó que lo que cuenta
  es a cuántos alcanza, no a qué área pertenecen.

- **Tres casos de `Alta` cayeron a `Media` en el otro dataset** (TC-09 reinicios
  recurrentes, TC-12 pods en `CrashLoopBackOff`, TC-18 equipo comprometido). El golden set
  no los vio: ninguno de sus 30 casos ejercita esa frontera. La culpa era de dos frases que
  agregué sobre el alcance —"`Alta` describe un incidente que detiene al negocio, no uno
  que detiene a un equipo"— que el modelo leyó como un requisito **adicional** para todas
  las condiciones de `Alta`, incluidas las de riesgo inminente. Se corrigió diciendo
  explícitamente que las cinco condiciones son **independientes** y que el matiz del
  alcance aplica solo a la de impacto en producción, y agregando una pregunta 0 al
  desempate: si se cumple alguna condición de `Alta`, el reparto entre `Media` y `Baja` no
  corre. También hizo falta aclarar que el alcance cuenta **personas, no piezas de
  infraestructura**: un servidor no es "un usuario", así que un problema en una sola
  máquina no es un caso aislado.
- **GD-04 cambió de categoría de forma consistente** (`Error backend` → `Infraestructura`).
  Acá conviene detenerse, porque es un error de razonamiento que vale documentar: la
  primera vez que apareció lo atribuí a la deriva del proveedor, ya que CLAUDE.md advierte
  justamente eso y el caso volvió solo en la corrida siguiente. **Era mi cambio.** La
  comparación de prompts lado a lado lo mostró sin ambigüedad: el viejo acierta GD-04 y el
  nuevo no, tres veces de tres. La causa era que mi bloque "Error backend vs. Error
  frontend" describía el backend casi solo en términos de datos mal entregados, así que un
  problema de **latencia** dejaba de parecer backend. Se corrigió diciendo que `Error
  backend` cubre dos cosas —el dato y el comportamiento del servicio (latencia, timeouts,
  excepciones)— y agregando el discriminador que el propio dataset razona en su nota: si el
  síntoma está acotado a **un servicio** y el resto de la plataforma responde normal, es
  backend aunque empeore con la carga; `Infraestructura` es cuando lo saturado es el host.

Y una advertencia para la próxima medición: la deriva del proveedor existe y está
documentada en CLAUDE.md, pero **es una explicación cómoda y fue la equivocada dos veces en
esta fase** (GD-04 y GD-21). Antes de atribuir un caso a la deriva, clasificar el dataset
con las dos versiones del prompt en la misma corrida: cuesta un minuto y zanja la duda.
Que un caso sea no determinista no prueba que el prompt esté bien.

## Mantenerlo

- Cambiar un caso existente es una decisión deliberada, no un ajuste para que dé verde. Al hacerlo, actualizar la `nota` explicando el criterio.
- Al agregar una categoría o un nivel de prioridad nuevo, sumar casos: si no, el golden set se queda ciego justo donde el sistema creció.
- La taxonomía válida vive en `schemas/models.py` (`IncidentCategory`, `IncidentPriority`) y está declarada también en el bloque `taxonomia` de `incidents.json`. Cambiarla exige tocar los tres sitios a la vez: schema, `prompt/classify_agent.md` y este dataset.
