# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Qué es este proyecto

Sistema multiagente de respuesta a incidentes de TI con RAG, construido con LangGraph + FastAPI + PostgreSQL/pgvector. Un grafo de agentes clasifica un incidente reportado por el usuario, recupera contexto relevante (documentación técnica + incidentes históricos resueltos) vía búsqueda vectorial, y genera recomendaciones.

## Antes de empezar: verifica que los archivos existan

**El repo vive dentro de OneDrive y se han observado archivos desapareciendo solos**, repetidamente y sin que nadie los borre: `evaluation/` se perdió entera dos veces y `golden_dataset/README.md` dos veces más, incluso minutos después de haber verificado que estaban en disco. No hay hooks configurados y escribir por shell en esas carpetas funciona, así que el sospechoso es la sincronización.

Consecuencias prácticas:

- **Este documento puede describir archivos que hoy no están.** Si una ruta mencionada acá no existe, probablemente desapareció, no es que nunca se escribió. Compruébalo con `git log --diff-filter=D --name-only -3` y `git status` antes de concluir nada.
- **Tras escribir un archivo nuevo, verifica que siga ahí** (`test -f`). Una escritura puede reportar éxito y el archivo no quedar.
- **Commitear es la única protección real.** Lo que no está en git se pierde de verdad: `evaluation/run_flow_eval.py` y `flow_dataset.json` hubo que reconstruirlos desde cero porque nunca llegaron a un commit.

**La mitigación funcionó**: desde que todo se versionó (2026-10-17) no ha vuelto a desaparecer nada — verificado tres semanas después. Si creas un archivo que vale algo, commitéalo en el momento, no al final de la tarea.

## El trabajo se rige por un plan de producción externo

El repositorio se está llevando a producción siguiendo **`C:\Users\leonr\OneDrive\Desktop\Certificaciones\PLAN_PRODUCCION.md`** — fuera del repo, un nivel arriba. No se encuentra explorando el proyecto, así que **léelo antes de proponer cambios de arquitectura**: contiene una auditoría con 17 hallazgos clasificados por severidad y un plan en 5 fases.

Su regla de operación es estricta y manda sobre cualquier iniciativa propia:

- **Ninguna fase empieza sin el OK explícito del usuario, y ninguna se cierra sin otro OK.** No encadenar fases.
- Antes de empezar, presentar qué archivos se tocan, qué cambia y qué riesgo tiene.
- Un commit por fase como mínimo. Si algo obliga a salirse del alcance descrito, parar y consultar.
- El documento tiene una sección **"Lo que NO se toca"**: estructura del grafo, taxonomía `Literal`, pre-chequeo de FAQ con sus dos umbrales, hermeticidad de los tests y el ground truth del golden dataset.

**Estado (2026-12-06): las cinco fases cerradas.**

| Fase | Alcance | Estado |
|---|---|---|
| 0 | Instrumentar y medir | ✅ cerrada |
| 1 | Concurrencia y conexiones | ✅ cerrada |
| 2 | Resiliencia y seguridad | ✅ cerrada |
| 3 | Costo y calidad | ✅ cerrada |
| 4 | Pre-producción | ✅ cerrada |

Las notas de cierre de cada fase viven en el propio plan: qué criterios quedaron parciales y por qué, las decisiones tomadas y los hallazgos. **Leerlas antes de tocar nada de lo que cubrieron.** De la Fase 1 sigue vigente una: **el techo de carga es la cuota del proveedor y no el código**, confirmado en la Fase 4 con el error del proveedor en la mano (`Limit 2000000, Used 1999083`). La otra —la recuperación ante caída de Postgres verificada solo con dobles— **la cerró la Fase 4 contra una base real**: recuperación automática en 10,5 s con carga encima. De la Fase 2 quedaban tres cosas abiertas, detalladas en [`docs/seguridad-fase2.md`](docs/seguridad-fase2.md); la Fase 4 cerró dos (**se construyó la imagen Docker** y **se reprodujo el 429 real del proveedor**, de sobra), así que solo queda **el tope de gasto diario con alerta, que sigue sin implementarse**. Y una cuarta cosa de esa fase no es un pendiente sino una decisión: **la autenticación está apagada por defecto a pedido del dueño del repo**, así que B6 quedó cerrado solo a medias y a conciencia.

De la Fase 3 quedan dos cosas abiertas, detalladas en sus notas de cierre (la tercera, `seed.py` sin verificar dentro del contenedor, la cerró la Fase 4):

- **El umbral vectorial de 0.40 no garantiza la rama "sin resultados"** del agente de FAQ: una consulta ajena al dominio mide 0.410. El caso UM-22 de `evaluation/umbrales_faq.json` **se dejó fallando a propósito**; subir el umbral afecta a las tres tablas vectoriales, así que es una decisión a tomar con datos y no un arreglo pendiente.
- **La cobertura de causas de `run_eval.py` (41%) no mide calidad**: compara contra palabras clave literales, así que un diagnóstico correcto con otras palabras puntúa bajo — el LLM-judge da 4,92/5 sobre las mismas respuestas. Si se va a usar como señal, hay que reescribirla como comparación semántica.

La Fase 4 dejó tres hallazgos abiertos, todos en `main.py` y todos documentados con
propuesta en [`docs/preprod-fase4.md`](docs/preprod-fase4.md) en vez de arreglados (eran
código de producción, fuera del alcance de la fase):

- **El rate limiting colapsa a un solo bucket detrás de un reverse proxy.**
  `_clave_de_limite` cae a la IP cuando no hay `X-API-Key`, y detrás de un proxy esa IP es
  la del proxy: **todas** las sesiones comparten el bucket de `RATE_LIMIT_INCIDENTES`
  (30/minute por defecto). Medido con 50 usuarios: 20.860 de 21.356 peticiones con 429 en
  30 segundos, ninguna del proveedor. Con la autenticación apagada por defecto, esto afecta
  a cualquier despliegue multi-réplica. Arreglo: honrar `X-Forwarded-For` en la clave.
- **Bajo saturación el sistema compite consigo mismo por la cuota:** el 31% de los tokens
  consumidos se fue en peticiones que terminaron en 429 habiendo hecho ya ~1.100 tokens de
  llamadas. Falta un control de admisión en el borde.
- **`/ready` tarda 30 s en responder cuando Postgres no está.** Usa `pool.connection()` sin
  timeout, así que hereda el de psycopg_pool; `POSTGRES_CONNECT_TIMEOUT` solo gobierna
  `pool.open()`. Un readiness probe de 30 s es inútil para un orquestador. Arreglo de una
  línea: `pool.connection(timeout=2)`.

Y una advertencia de método que la Fase 3 pagó caro: **un cambio de prompt validado contra un solo dataset no está validado.** El golden set marcaba 100% mientras `run_eval.py` detectaba una regresión del 80% en prioridad, porque ninguno de los 30 casos del golden ejercita la frontera de `Alta`. Ante cualquier caso que se mueva, clasificar el dataset con las dos versiones del prompt en la misma corrida: cuesta un minuto y distingue el cambio propio de la deriva del proveedor, que fue la explicación equivocada dos veces en esa fase.

## Comandos

> **Todos los comandos de abajo asumen el venv activado.** Si no lo está, `python`
> resuelve al Python del sistema, que no tiene las dependencias, y el error es
> `ModuleNotFoundError: No module named 'prometheus_client'` (o `psycopg_pool`, o lo que
> toque primero). No significa que falte instalar nada: significa que se está usando el
> intérprete equivocado.
>
> ```bash
> venv\Scripts\activate                          # y después, los comandos tal cual
> ./venv/Scripts/python.exe -m uvicorn main:app  # o el intérprete directo, sin activar
> ```

### Entorno

```bash
docker compose up -d          # levanta Postgres con pgvector (ejecuta init.sql al crear el volumen)
python -m venv venv && venv\Scripts\activate   # Windows; source venv/bin/activate en Mac/Linux
pip install -r requirements.txt
python scripts/migrate.py      # aplica el esquema (idempotente, registra lo aplicado)
python seed.py                 # carga datos: PDFs de docs/knowledge/, incidentes históricos y faqs.md
```

> **La API es abierta por defecto, y es una decisión, no un olvido.** El dueño del repo
> pidió explícitamente (2026-11-15) que cualquiera que clone el proyecto pueda probar el
> agente sin configurar nada, así que `AUTH_HABILITADA=false` es el default y toda
> petición corre como un tenant anónimo con rol de admin. **No "arreglar" esto poniéndolo
> en `true`.**
>
> Con `AUTH_HABILITADA=true` cada petición exige `X-API-Key` y los endpoints de ingesta
> exigen rol de admin; las claves se emiten con
> `python scripts/gestionar_tenants.py crear <nombre>` y la clave en claro se imprime
> **una sola vez** (la base guarda solo su SHA-256, así que se rota, no se recupera).
> `loadtest/locustfile.py` y `evaluation/run_eval.py` mandan la cabecera solo si existe
> la variable `API_KEY`, así que sirven en los dos modos.
>
> Con `APP_ENTORNO=produccion` el default se invierte a `true` y pedir `false` ahí es un
> `RuntimeError` al arrancar: lo que escribe `/documents/ingest/pdf` alimenta el RAG de
> todos los usuarios, y eso no debería quedar abierto por olvidar una variable.

> **Hay dos PostgreSQL en esta máquina y el `docker compose` es una pista falsa.** El puerto 5432 lo sirve un **PostgreSQL 17 nativo de Windows** (servicio `postgresql-x64-17`), no el contenedor `pgvector/pgvector:pg16` del compose — y es el nativo el que tiene todos los datos. El contenedor puede estar `Up (healthy)` sin que nadie le hable: comprobado el 2026-11-07, con el contenedor arriba y `SHOW server_version` devolviendo `17.10`.
>
> Consecuencias: detener el contenedor **no** deja al agente sin base (una prueba de fallo controlado contra él da un falso verde), y quien siga estas instrucciones desde cero levantaría una base vacía distinta de la que tiene los datos. Verificar siempre con `SHOW server_version` a quién se está hablando antes de concluir nada sobre la base.

Variables de entorno en `.env` (plantilla completa y comentada en `.env.example`):
- Requeridas: `OPENAI_API_KEY`, `POSTGRES_URL`, `SESSION_SECRET`.
- `SESSION_SECRET` firma la cookie de conversación. Si falta, en desarrollo se genera uno efímero y el arranque avisa; con `APP_ENTORNO=produccion` el arranque **falla**, porque sin un valor fijo y compartido cada reinicio invalida las cookies y cada réplica firma distinto. `APP_ENTORNO=produccion` activa además el flag `Secure` de la cookie.
- Resiliencia (opcionales): `LLM_TIMEOUT`/`LLM_MAX_RETRIES`, `EMBEDDINGS_TIMEOUT`/`EMBEDDINGS_MAX_RETRIES` (30 s y 3 por defecto) y `GRAFO_PRESUPUESTO_SEGUNDOS` (120), que es el tope del workflow completo.
- Costo (opcional): `HISTORIAL_MAX_MENSAJES` (6), los mensajes de conversación que se arrastran como contexto entre turnos. Subirlo mejora la memoria del agente y sube el costo de cada turno en proporción directa; el tráfico de herramientas no cuenta, se descarta del estado en cuanto la respuesta está sintetizada.
- Límites y CORS (opcionales): `RATE_LIMIT_INCIDENTES` (30/minute), `RATE_LIMIT_INGESTA` (5/minute), `RATE_LIMIT_GENERAL` (120/minute) y `CORS_ORIGENES` (vacío por defecto; nunca `*`, que con credenciales no es válido).
- Seguridad (opcionales): `AUTH_HABILITADA` (**`false` por defecto** fuera de producción — ver el aviso de arriba antes de cambiarla), `APP_ENTORNO` (`desarrollo`) y `MAX_PDF_MB` (20).
- Observabilidad (opcionales): `LOG_JSON` (default `true`), `LOG_LEVEL`, `LLM_COSTO_ENTRADA_POR_1M` y `LLM_COSTO_SALIDA_POR_1M` (ambas 0 por defecto).
- **LangSmith está desactivado** desde la Fase 0: las claves siguen en el `.env` comentadas. La trazabilidad la cubren ahora los logs JSON con `request_id` y las métricas de `/metrics`.
- Umbrales del camino de FAQ (opcionales): `FAQ_HIGH_CONFIDENCE_THRESHOLD` (default 0.75) y `FAQ_ROUTING_THRESHOLD` (default 0.85). Ver la sección de arquitectura: están separados a propósito.

**Gotcha al editar `docs/knowledge/faqs.md`:** `seed.py` es idempotente *a nivel de tabla* (`_faqs_ya_cargadas()` solo mira si `faqs` tiene filas), así que re-correrlo tras editar el archivo **no recarga nada**. Para aplicar cambios hay que vaciar la tabla primero: `TRUNCATE faqs;` y después `python seed.py`. Lo mismo aplica a los incidentes históricos.

### Base espejo de incidentes (opcional)

Desde el 2026-12-06 `registrar_incidente` puede escribir cada incidente en **dos** bases:
la principal y una espejo. Lo pidió el dueño del repo para ver los incidentes también en
un Postgres en Docker, sin dejar de escribirlos en el nativo que tiene el histórico.

```bash
docker compose -f docker-compose.espejo.yml up -d                  # Postgres espejo en el 5434
python scripts/migrate.py --url "$POSTGRES_URL_ESPEJO"             # esquema en el espejo
docker compose -f docker-compose.espejo.yml down                   # sin -v: conserva los datos
```

**Sin `POSTGRES_URL_ESPEJO` definida no existe el espejo**: ni un pool de más, ni un
intento de conexión de más. Por eso la suite sigue siendo hermética y pre-producción quedó
idéntica a como se midió.

Lo que hay que saber antes de tocarlo:

- **La principal es la única autoritativa.** El espejo se escribe **después** de que la
  principal confirmó —al revés, una caída de la principal dejaría en el espejo filas que no
  existen— y un fallo al replicar **se loguea como advertencia y no se propaga**:
  `registrar_incidente` devuelve `status: "success"` con `espejo: "error"`. Perder la copia
  es molesto; perder un diagnóstico que el usuario ya tiene en pantalla, no es aceptable.
- **El INSERT es una sola constante** (`INSERT_INCIDENTE`) usada por las dos escrituras. Si
  se duplicara, agregar una columna y actualizar solo una copia dejaría el espejo
  desalineado sin que nada fallara.
- **Los timeouts del espejo son cortos a propósito** (`POSTGRES_CONNECT_TIMEOUT_ESPEJO`, 2 s,
  contra los 10 s de la principal) y la conexión del pool también los lleva explícitos.
  Medido: con el espejo caído y los defaults, el registro pasaba de 0,12 s a **10 s**, y con
  el default de `pool.connection()` habrían sido 30. Una copia de mejor esfuerzo no puede
  costarle eso al usuario.
- **El puerto es el 5434, y no es arbitrario.** El 5432 lo sirve el PostgreSQL nativo de
  Windows (y el contenedor de desarrollo intenta el mismo puerto), el 5433 es el de
  pre-producción. Con dos servidores en un puerto, a quién responde `localhost` no es
  determinista: una base espejo que a veces es la principal no espeja nada.
- **Volumen y credenciales propios.** No reutiliza `postgres_data`, que se inicializó con
  una contraseña que hoy solo está en el historial de git.
- **El espejo guarda cada fila con el `id` de la base principal**, no con su propia
  secuencia. Es lo que permite comparar las dos bases y reponer una fila perdida por un
  fallo de replicación. Con secuencias independientes, un incidente nuevo quedaba 1898 en
  la principal y 1895 en el espejo (medido), y entonces el `ON CONFLICT (id) DO NOTHING`
  del script de copia saltaría una fila creyendo que ya está cuando ese id lo ocupa **otro**
  incidente: el espejo divergiría y la herramienta de reparación taparía la divergencia.
- **El espejo arranca vacío**, y el histórico se copia con:

  ```bash
  python scripts/copiar_al_espejo.py --simular   # dice qué haría
  python scripts/copiar_al_espejo.py
  ```

  Conserva los `id` y los `created_at`, es idempotente (`ON CONFLICT (id) DO NOTHING`, así
  que también sirve para reponer filas perdidas), adelanta la secuencia del espejo al
  terminar, y **verifica por contenido**: compara un `md5` de las dos tablas, no solo el
  conteo. Las 1.407 filas históricas se copiaron el 2026-12-06 y las dos huellas coinciden
  (`811b2587a3194e...`).
- **Está en su propio archivo de compose** porque compose interpola todo el archivo antes
  de elegir qué servicio levantar: dentro de `docker-compose.yml`, arrancar solo el espejo
  exigía definir las credenciales del Postgres de desarrollo (que usan `:?` desde la Fase 2).

`scripts/migrate.py` acepta `--url` para esto. Hace falta porque `database/db.py` llama a
`load_dotenv(override=True)` al importarse, así que una variable de entorno pasada por
línea de comandos **la pisa el `.env`** y las migraciones irían a la base equivocada sin
avisar. El script ahora imprime contra qué base está trabajando antes de aplicar nada.

### Correr la app

```bash
python scripts/migrate.py                 # aplica el esquema; paso previo, no corre al arrancar

# Linux / Docker
./venv/bin/python -m uvicorn main:app --reload

# Windows: hay que pasarle el loop
./venv/Scripts/python.exe -m uvicorn main:app --reload --loop asyncio:SelectorEventLoop
```

> Se invoca el intérprete del venv a propósito. Con el venv sin activar, `uvicorn` a secas
> resuelve al del Python del sistema, que en esta máquina tiene `uvicorn`, `fastapi` y
> `psycopg_pool` pero **no** `prometheus_client`: la app importa medio proyecto y falla al
> final con un `ModuleNotFoundError` que parece una dependencia ausente y es el intérprete
> equivocado. Se reconoce porque las rutas del traceback no pasan por `venv`.

> **En Windows el flag `--loop` no es opcional.** Desde la Fase 1 el acceso a Postgres es
> asíncrono y psycopg no puede trabajar sobre el `ProactorEventLoop`, que es el que uvicorn
> impone en win32 pasándolo como `loop_factory` — lo que ignora cualquier
> `set_event_loop_policy`. El síntoma es traicionero: **el servicio arranca sin error
> aparente y `/ready` devuelve 503 para siempre** con `postgres: false`.
>
> `--loop` acepta cualquier import string además de sus valores conocidos
> (`uvicorn/config.py::get_loop_factory`), así que se le pasa la clase del loop
> directamente. Funciona también con `--reload`. En Linux no hace falta: ahí uvicorn ya
> elige un `SelectorEventLoop`.

### Entorno de pre-producción (Fase 4)

Tres réplicas detrás de nginx, con **su propia base**, aislado del entorno de desarrollo:

```bash
cp .env.preprod.example .env.preprod     # completar; la contraseña de la base es nueva, no la de dev
docker compose -f docker-compose.preprod.yml --env-file .env.preprod up -d --build
docker compose -f docker-compose.preprod.yml --env-file .env.preprod down -v   # borra solo esta base
```

La app queda en **http://127.0.0.1:8080** (nginx) y la base en el **5433**. Verificaciones:

```bash
docker compose -f docker-compose.preprod.yml --env-file .env.preprod run --rm --no-deps app   python scripts/verificar_seed.py --version-esperada 16   # tres tablas + camino de FAQ en vivo
python preprod/probar_afinidad.py        # misma conversacion en replicas distintas
python preprod/probar_caida_db.py        # Postgres 30s abajo, recuperacion automatica
python preprod/muestreador.py --segundos 30 --salida loadtest/resultados/muestras.csv
```

> **El 5433 y la base propia son la solución a la ambigüedad de los dos Postgres, no una
> comodidad.** `scripts/verificar_seed.py --version-esperada 16` y `probar_caida_db.py`
> **abortan** si el servidor responde 17.x, porque entonces estarían mirando (o tirando) el
> Postgres nativo de Windows y el resultado sería un falso verde.

> **El `.dockerignore` excluye `.env.*` pero re-incluye `.env.example`.** La imagen
> verificada de la Fase 4 contiene ese archivo con placeholders y ningún otro `.env`.

> **Si cambias el número de réplicas, reinicia el proxy.** `preprod/nginx.conf` resuelve
> `app` con el resolver de Docker en cada petición (`set $replicas app;` +
> `proxy_pass http://$replicas:8000$request_uri;`) y **no** con un bloque `upstream`: con
> `upstream` nginx resuelve una sola vez al arrancar y manda todo el tráfico a **una**
> réplica, lo que hace pasar la prueba de afinidad de sesión sin probar nada.
>
> Tampoco le pongas `ip_hash`: la ausencia de afinidad es lo que se está verificando.

**Capacidad medida (2026-12-06):** 8.490 tokens por incidente → **3,93 req/s** con la cuota
de 2.000.000 TPM, o sea **~30 usuarios concurrentes**. A 50 la cuota se agota en 115 s. El
criterio de salida vigente es p95 < 12 s, error < 1% (429 incluidos), 30 usuarios
sostenidos; medido: p95 **10,0 s** y **0,000%** de error en régimen. Ojo con el arranque en
frio: 30 usuarios de golpe producen una ráfaga de 429 que tarda ~150 s en acompasarse.

### Prueba de carga

```bash
./venv/Scripts/python.exe -m locust -f loadtest/locustfile.py --headless \
  -u 10 -r 2 -t 90s --host http://127.0.0.1:8000 --csv loadtest/resultados/u10
```

**Gasta API real**: cada request dispara ~5-6 llamadas al LLM. Empezar corto. La línea base medida y el punto de saturación están en `docs/baseline-carga.md`; es la cifra contra la que se compara la Fase 1.

**El techo no es del código, es la cuota del proveedor.** Con ~8.900 tokens por incidente
y un límite de 2.000.000 TPM, el máximo matemático son ~3,7 req/s — medido, coincide. Bajo
estrés (100 usuarios) el 52% de peticiones falla, y **todos los errores son 429 de OpenAI:
cero de base de datos, cero de agotamiento del pool**.

| | Antes de Fase 1 | Después | Estrés (100 us.) |
|---|---:|---:|---:|
| Fallos a 50 usuarios | 29,4% | **1,5%** | 52,5% |
| Throughput útil | 2,78 req/s | 2,95 req/s | 4,09 req/s |

Dos trampas al interpretar estos números:

- **El throughput bruto engaña.** Un 429 termina en ~3 s y un request completo en ~12 s, así
  que una corrida con muchos fallos exhibe *más* req/s. Comparar siempre throughput útil.
- **Hacer código async no sube el techo.** Para pasarlo hay que bajar tokens por incidente
  (el 92% son de entrada: historial + contexto RAG en cada llamada) o pedir más cuota. Eso
  convierte la Fase 3 en una mejora de *capacidad*, no solo de costo.

La métrica que **sí** mide la aplicación y no la cuota es la latencia de `/health` bajo carga:
con 100 workflows de ~15 s en vuelo se mantuvo en **18 ms de mediana y 139 ms el peor caso**,
sin un solo fallo. Eso prueba que el event loop no está bloqueado — en la versión síncrona
`/health` haría cola detrás de los 40 hilos ocupados, y en Kubernetes eso reinicia un pod
sano. Si vuelves a medir una fase, mide esto.

### Tests

```bash
pytest                                    # corre todo (testpaths=tests, pythonpath=. vía pytest.ini)
pytest tests/unit/test_classifier.py      # un solo archivo
pytest tests/unit/test_classifier.py::test_nombre_del_test   # un solo test
pytest tests/integration                  # solo integración
```

**161 tests tras la Fase 3** (fueron 102 al cerrar la Fase 2), en ~2,5 s. Si tarda
mucho más que eso, algo está saliendo a la red — ver la hermeticidad más abajo.

**La suite es hermética y debe seguir siéndolo.** `tests/conftest.py` hace dos cosas, en este orden exacto, antes de cualquier import de LangChain/OpenAI:

1. Neutraliza `dotenv.load_dotenv` (`dotenv.load_dotenv = lambda *a, **k: False`).
2. Fija `OPENAI_API_KEY`/`POSTGRES_URL` dummy con `os.environ.setdefault`.

El paso 1 no es opcional: `database/db.py`, `models/llm.py` y `service/embedding_service.py` llaman `load_dotenv(override=True)` a nivel de import, lo que **pisaba los dummies con las credenciales reales del `.env`** y hacía que la suite gastara API de OpenAI y consultara el Postgres real sin que se notara. Que los tests pasen con credenciales bogus es la prueba de que nadie sale a la red — si alguna vez la suite empieza a tardar varios segundos de más, sospecha de esto.

Los tests que ejercitan credenciales usan un fixture `auth_encendida` que parchea
`service.auth.AUTH_HABILITADA`. Es obligatorio: con el default apagado, `tenant_actual`
devuelve el tenant anónimo antes de mirar la cabecera, así que un test de 401 escrito sin
el fixture **pasa en verde sin comprobar nada**.

Los tests de la API (`tests/integration/test_api_security.py`) construyen el `TestClient`
**sin** `with`: el context manager dispararía el `lifespan`, que abre el pool y compila el
grafo contra el Postgres real. Usan `raise_server_exceptions=False` porque Starlette
reenvía la excepción después de que el handler de `Exception` ya respondió, y sin eso un
500 legítimo haría fallar el test en vez de dejar inspeccionar la respuesta.

Al escribir un test que toque `agents/`, `models/` o `graphs/`: colócalo dentro de `tests/` (para que aplique el conftest) y mockea toda llamada externa. Ojo con `agents.orchestrator_agent._coincide_con_faq_documentada`, que pega a embeddings + Postgres en cada invocación del orquestador con `current_step is None`; `tests/unit/test_orchestrator.py` lo neutraliza con un fixture `autouse`, y los tests de integración lo parchean caso por caso.

### Golden dataset — correr siempre junto con pytest

**"Hacer test" en este proyecto = `pytest` + el golden dataset.** `pytest` corre con todo mockeado, así que puede estar en verde mientras la clasificación real se degrada; el golden set es el único que ejerce al clasificador contra un LLM real con ground truth.

```bash
python golden_dataset/run_golden.py              # 30 incidentes, categoría + prioridad
python golden_dataset/run_golden.py --limit 5    # prueba rápida
```

No necesita Postgres ni el servidor, solo `OPENAI_API_KEY` (~30 llamadas, ~35 s). Sale con código 1 si falla algún caso. Detalles y línea base en `golden_dataset/README.md`.

> El ground truth no se ajusta para que dé verde. Si un caso falla, se decide si estaba mal la expectativa (se corrige el caso y se anota por qué) o el sistema (se corrige el prompt). En la Fase 3 se corrigió el prompt: no se tocó un solo caso.

### Evaluación del agente (no es parte de la suite de pytest)

Dos evaluaciones más pesadas, que se corren cuando el cambio las toca — ver `evaluation/README.md`, que además guarda la línea base vigente:

```bash
python evaluation/run_flow_eval.py               # FLUJO: en proceso, solo requiere Postgres + seed
python evaluation/run_faq_thresholds.py          # UMBRALES: margen a 0.85 y 0.75; embeddings + tabla faqs
python evaluation/run_eval.py                    # CONTENIDO: requiere el servidor corriendo (uvicorn)
python evaluation/run_eval.py --skip-judge       # solo métricas duras, sin costo de LLM-judge
```

- `run_eval.py` mide **contenido**: precisión de category/priority contra `eval_dataset.json` y calidad de las recomendaciones vía LLM-judge (`gpt-4o`, distinto al del agente para evitar autoevaluación sesgada).
- `run_flow_eval.py` mide **flujo**: envuelve el pre-chequeo del orquestador, la búsqueda de FAQs y las funciones de RAG para observar qué agente atendió, qué tools se invocaron y qué rama tomó FAQ. Una respuesta puede ser correcta y aun así haber recorrido mal el grafo (costando 3× y registrando un incidente falso); por eso hacen falta las dos.

- `run_faq_thresholds.py` (Fase 3) mide **margen**, no resultado: a qué distancia de 0.85 y 0.75 cae cada tipo de consulta. Un síntoma activo a 0.849 pasa todos los checks de flujo y está a un milésimo de que el pre-chequeo lo secuestre. Correrlo **antes y después de editar `docs/knowledge/faqs.md`**, que es el cambio capaz de desalinear los umbrales sin que nada falle. Línea base y hallazgos abiertos en `evaluation/README.md`: el margen de seguridad medido es **+0.043**, más chico de lo que sugiere la banda 0.47–0.75 citada más arriba.

Correr las tres antes/después de cambiar un prompt, un umbral o el modelo. Al agregar una capacidad nueva, agregarle casos al dataset correspondiente: si no, la línea base queda ciega justo donde el sistema creció.

## Arquitectura

### Flujo de un incidente

`POST /incident` (`main.py`) resuelve la identidad (el tenant de la `X-API-Key`, o `TENANT_ANONIMO` con la autenticación apagada), deriva el `thread_id` de esa identidad más la cookie de conversación, arma el `IncidentState` (nuevo o incremental) y hace `await get_app().ainvoke(...)` —dentro de un `asyncio.wait_for` con el presupuesto total— sobre el grafo de LangGraph, que se compila en el `lifespan` con `AsyncPostgresSaver`.

El grafo **no tiene un flujo lineal fijo**: el nodo `orchestrator` es el entry point y se re-visita después de cada agente para decidir el siguiente paso:

```
orchestrator ──router()──> classifier ──> orchestrator ──> recommendation ──> [tools?] ──> recommendation ──> END
                │                            └── (reporte sin síntoma) ──> orchestrator ──> END
                ├────────> faq ──────────────────────────────────────────────────────────────────────────> END
                └────────> END (si ya terminó)
```

Hay tres formas de terminar, y conviene distinguirlas porque solo una registra el incidente: `recommendation_done` (diagnóstico completo, que al cerrar llama a `registrar_incidente`), `faq_done` (respuesta de FAQ, sin registro) y `needs_detail` (el clasificador pidió más información, sin registro ni RAG).

- **`orchestrator_agent`** (`agents/orchestrator_agent.py`): decide `next_agent` ∈ `{classifier, recommendation, faq, end}`. No resuelve nada del incidente. Antes de consultar al LLM hace un **pre-chequeo determinístico** (`_coincide_con_faq_documentada`): busca el mensaje en la tabla `faqs` y, si supera `FAQ_ROUTING_THRESHOLD`, enruta a `faq` sin gastar una llamada al LLM. Solo corre con `current_step is None`, para no secuestrar un workflow de incidente en curso. Si no hay match, decide el LLM con `structured_output(OrquestatorOutput)`.
- **`classifier_agent`**: determina `category`, `priority`, `possible_causes` (structured output), marca `current_step="classifier_done"`, y por edge fijo vuelve a `orchestrator`. El schema incluye `informacion_suficiente`: cuando el mensaje no trae un síntoma concreto ("algo no funciona"), el agente **descarta** la clasificación —sería una etiqueta inventada—, responde pidiendo detalle y marca `current_step="needs_detail"`, que el orquestador enruta a `end`. Así el reporte vacío no consulta el RAG ni registra un incidente.
- **`recomendation_agent`**: es el único nodo con tools bindeadas (`models/llm.py: llm_bind_tools`). Se ejecuta en dos pasadas dentro del mismo `invoke`: la primera pide en paralelo `search_knowledge_base_rag` y `search_similar_incidents_rag`; `recommendation_router` detecta `tool_calls` pendientes y desvía al nodo `tools` (`ToolNode`); tras ejecutarlas, vuelve a `recomendation_agent`, que en la segunda pasada (detecta `ToolMessage`s en el historial) sintetiza la respuesta final, registra el incidente y marca `current_step="recommendation_done"`.

  > **La segunda pasada se invoca con `llm`, no con `llm_bind_tools`, y eso no es cosmético.** Con las tools disponibles el modelo puede pedir otra búsqueda en vez de redactar, y entonces `recommendation_router` lo devuelve al `ToolNode`, que lo devuelve al agente con `ToolMessage`s nuevos. Medido al implementar la Fase 3: **486 pasadas y 486 incidentes registrados para un solo request** antes de que el presupuesto de tiempo lo cortara. Sin herramientas bindeadas el bucle es imposible por construcción. Si alguien "unifica" las dos pasadas en un solo `llm_bind_tools`, vuelve.
- **`faq_agent`**: camino paralelo, desacoplado del flujo de incidentes — no clasifica ni registra nada. **No usa tool-calling**: la búsqueda vectorial contra `faqs` la ejecuta el propio código como paso obligatorio, antes de decidir qué hacer. Resuelve por una de tres ramas según la similitud del mejor candidato: sin resultados → invita a dar más detalle; por encima de `FAQ_HIGH_CONFIDENCE_THRESHOLD` (env var, default 0.75) → devuelve el `answer` almacenado tal cual, sin llamar al LLM; en el medio → una única llamada al LLM con los candidatos como contexto. Siempre termina en una pasada (`add_edge("faq", END)`).
- **`graphs/router.py`**: ya no es trivial. Desde la Fase 3 tiene la tabla `TRANSICIONES_POR_ESTADO`, que resuelve en código las transiciones que `current_step` determina sin ambigüedad (`classifier_done` → `recommendation`; `needs_detail`/`recommendation_done`/`faq_done` → `end`) y solo cae en `state["next_agent"]` cuando hace falta criterio, o sea en el primer turno. `orchestrator_agent` consulta la misma función (`transicion_determinista`) al entrar y **vuelve sin llamar al LLM** si la tabla decide: ahí está el ahorro de una llamada por incidente. Está en los dos sitios a propósito — el corte en el agente ahorra la llamada, el corte en el router garantiza la transición aunque mañana un camino nuevo llegue al router sin pasar por el agente. Y el estado le gana al LLM: si el modelo alucinara una transición con el workflow cerrado, manda la tabla.

La distinción FAQ vs. clasificador es el punto de mayor ambigüedad del sistema, y se resuelve en dos capas:

1. **Pre-chequeo determinístico** (≥ `FAQ_ROUTING_THRESHOLD`, default 0.85): si la pregunta está literalmente documentada en `faqs`, va a `faq`. Existe porque el criterio por redacción fallaba con FAQs escritas en primera persona ("¿Por qué mi equipo tarda tanto en iniciar?"), que el LLM leía como síntoma activo y mandaba a `classifier`.
2. **Criterio del LLM** (si no hubo match): no es si el mensaje tiene forma de pregunta, sino si el usuario reporta un problema activo (→ `classifier`) o pide información general de procedimiento (→ `faq`). Los ejemplos que fijan el criterio están en `prompt/orquestator.md`; ante la duda indica preferir `classifier`.

Los dos umbrales están separados a propósito. Medido contra la base real: las preguntas verbatim del `faqs.md` dan ~100% de similitud, mientras que los parafraseos de un síntoma activo caen en 0.47–0.75. El 0.85 se ubica en la banda vacía entre ambos grupos, así que el pre-chequeo atrapa lo documentado sin robarle casos ambiguos al criterio del LLM. Si cambias el contenido de `faqs.md`, vale volver a medir esa separación.

Al agregar un agente nuevo al grafo: no lo conectes directamente a otro agente de negocio — todo pasa por el orquestador. Actualiza las reglas de routing en `prompt/orquestator.md` (la decisión del primer turno es dirigida por prompt), la tabla `TRANSICIONES_POR_ESTADO` de `graphs/router.py` si el agente introduce un `current_step` nuevo, y el `Literal` en `schemas/models.py::OrquestatorOutput`.

### Taxonomía cerrada

`schemas/models.py` define `IncidentCategory` (Error backend, Error frontend, Infraestructura, Redes, Seguridad) e `IncidentPriority` (Alta, Media, Baja) como `Literal`. **No son etiquetas libres, y el cierre es deliberado**: `tools/incidente_tools.py::search_incident_by_category` filtra con `WHERE category = %s` —igualdad exacta—, así que cualquier variante que el modelo inventara fragmentaría el histórico sin que nada fallara visiblemente. El `Literal` convierte ese error silencioso en uno imposible: la API de salidas estructuradas restringe la generación al enum.

Para cambiar la taxonomía hay que tocar tres sitios a la vez, o el sistema queda incoherente: el `Literal` en `schemas/models.py`, las categorías y criterios de prioridad en `prompt/classify_agent.md`, y los casos de `golden_dataset/incidents.json` (que declara la taxonomía vigente en su bloque `taxonomia`).

**Estado conocido (2026-11-29, tras la Fase 3):** categoría **30/30** y prioridad **30/30**, estable en tres corridas consecutivas. Antes la prioridad oscilaba entre 26/30 y 25/30 con un patrón fijo —casos `Baja` elevados a `Media`— y se cerró reescribiendo los criterios de `prompt/classify_agent.md`: `Media` ahora exige impacto **colectivo**, `Baja` describe el caso **aislado**, hay una regla de desempate de dos preguntas, tres ejemplos few-shot de `Baja` **funcional** (antes el único era cosmético) y `Alta` exige que la función afectada sea crítica para el negocio.

> **Un 100% no significa que el clasificador sea perfecto: significa que este golden set dejó de discriminar.** Es la consecuencia natural de corregir el prompt contra él. La próxima señal útil pide casos nuevos en la frontera Baja/Media, no otra corrida de estos 30. Los ejemplos del prompt son casos **distintos** de los del dataset a propósito: enseñarle las respuestas del examen habría dejado el número sin valor.

> **La línea base no es perfectamente determinista, aunque la temperatura sea 0.** El 2026-09-28 fallaban GD-06, GD-18, GD-24 y GD-30 (26/30). El 2026-10-17 se sumó **GD-21** (VPN de usuarios remotos), que pasó de `Media` a `Alta`. Se verificó que **no lo causó ningún cambio del repo**: reproducido 3/3 con un `ChatOpenAI` limpio, sin la instrumentación añadida. Es deriva del proveedor en un caso genuinamente fronterizo.
>
> Implicación al evaluar un cambio: una diferencia de **un solo caso** no prueba una regresión. Antes de atribuirla al código, reproducirla contra el estado anterior. Esto se confirmó dos veces más en la Fase 3: **GD-04 cambió de categoría en una corrida y volvió solo en la siguiente**, sin mediar ningún cambio. Y al revés, GD-21 estaba catalogado acá como deriva del proveedor —reproducido 3/3 con un `ChatOpenAI` limpio— y resultó ser el mismo defecto del prompt visto del otro lado: la condición de `Alta` *"impacto actual en producción sin workaround"* también describía un caso de `Media`. Se arregló al quitar el solapamiento. **Que un caso sea no determinista no prueba que el prompt esté bien.**

### Persistencia de conversación

El estado (`state/state.py::IncidentState`, extiende `MessagesState` de LangGraph) se persiste por sesión vía `AsyncPostgresSaver`, sobre el mismo pool que usa el resto de la aplicación.

**Desde la Fase 3 no se persiste completo, y es deliberado.** El tráfico de herramientas —el `AIMessage` con los `tool_calls` y los `ToolMessage` con los volcados del RAG, que son los mensajes más voluminosos del flujo— se descarta del estado en cuanto la respuesta está sintetizada, devolviendo `RemoveMessage` con sus ids. Lo que sobrevive de un turno es la pregunta del usuario y la respuesta final. Y lo que se le manda al LLM pasa además por `podar_historial()`, una ventana de `HISTORIAL_MAX_MENSAJES` mensajes de conversación (6 por defecto, tres turnos).

Medido en tres incidentes de una misma conversación: **38.654 → 20.416 tokens de entrada (−47%)** y el estado de 18 mensajes/29.705 caracteres a 6/7.002 (−76%). Lo importante no es el porcentaje sino que **el costo por turno dejó de crecer**: el tercer turno consume menos que el segundo porque la ventana ya descarta el más viejo.

Dos consecuencias al tocar esto:

- **El estado dejó de ser evidencia de que las tools corrieron.** Un test o un arnés que lo verifique leyendo los `ToolMessage` del estado final da un falso negativo — le pasó a `run_flow_eval.py`, que ahora los observa al vuelo en el stream.
- **Las conversaciones creadas antes de la Fase 3 tienen `ToolMessage` persistidos.** `podar_historial()` los filtra: uno huérfano, sin el `AIMessage` que lo pidió, hace fallar la llamada al proveedor. En una conversación nueva se manda el estado completo; en una continuación solo se manda el nuevo `HumanMessage` (el reducer `add_messages` lo concatena) y se resetea `current_step=None` para forzar una nueva pasada de clasificación.

### Concurrencia y conexiones

Desde la Fase 1 **todo el camino de un request es asíncrono**, y es todo o nada: un solo
nodo síncrono haría que LangGraph lo delegara al threadpool de AnyIO y reintroduciría el
techo de ~40 concurrentes. Para que eso no se cuele en silencio, `medir_nodo` **lanza
`TypeError` si se le pasa un nodo que no sea `async def`**.

Lo mismo vale para las tools: las ejecuta el `ToolNode`, así que las tres son `async`.

- **Pool único** (`database/db.py`), creado de forma perezosa y abierto por el `lifespan`.
  Nada conecta al importar: por eso el grafo ya se puede importar y testear sin
  infraestructura, y el proceso arranca aunque Postgres no esté.
- `graphs/incidente_graph.py` define el grafo al importar pero lo **compila en
  `iniciar_grafo()`**, con `AsyncPostgresSaver` sobre ese mismo pool. Se obtiene con
  `get_app()`, que falla con un mensaje claro si nadie lo inicializó.
- **El esquema no se aplica en runtime**: lo hace `scripts/migrate.py`, que registra cada
  `.sql` en `schema_migrations`. Corren en **orden alfabético**, así que cada migración
  debe bastarse sola — por eso `faq_schema.sql` repite su `CREATE EXTENSION vector`. Hoy
  son cuatro: `auth_schema.sql` (la tabla `tenants`, primera por orden alfabético),
  `faq_schema.sql`, `incidents_schema.sql` y `vector_schema.sql`. `queris.sql` es un archivo de apuntes y el
  script lo excluye explícitamente.

> Si `get_pool()` falla, el pool **no** queda registrado. psycopg cierra el pool cuando
> `open()` agota el timeout, y conservar esa referencia dejaba el proceso muerto para
> siempre con "the pool is already closed". Descartarlo es lo que permite que el servicio
> se recupere solo cuando la base vuelve.

### RAG y tools

Tres tablas vectoriales en pgvector (`database/vector_db.py`; esquemas en `db/vector_schema.sql` y `db/faq_schema.sql`, aplicados por `scripts/migrate.py`).
- `knowledge_base` — chunks de PDFs ingeridos vía `/documents/ingest/pdf` o `seed.py` (docs en `docs/knowledge/`). Es la única fragmentada; una fila = un chunk.
- `incident_embeddings` — incidentes históricos resueltos, agregables vía `/incidents/historical`. Una fila = un caso completo.
- `faqs` — preguntas frecuentes. Una fila = un caso completo. Se pueblan parseando `docs/knowledge/faqs.md` con `service/faq_loader.py` (parseo estructural exacto sobre una convención Markdown documentada en el propio archivo — sin heurísticas ni LLM).

Las tres usan similarity search por coseno con un umbral (`similarity_threshold=0.40` por defecto). `tools/rag_tools.py` expone las búsquedas sobre `knowledge_base` e `incident_embeddings` como `@tool` de LangChain para que el LLM las invoque; la de `faqs` **no** se expone como tool (la llama directo `faq_agent`, y también el pre-chequeo del orquestador). `tools/incidente_tools.py` expone operaciones SQL directas sobre la tabla relacional `incidents`. Desde la Fase 1 **todo comparte el mismo pool** de `database/db.py` —las búsquedas vectoriales, la tabla relacional y el checkpointer—, así que el tope de conexiones por réplica es uno solo (`POSTGRES_POOL_MAX`, 20 por defecto).

### Prompts

Cada agente lee su system prompt desde un `.md` en `prompt/` en cada invocación (no se cachean en memoria) — para cambiar el comportamiento de un agente, edita el `.md` correspondiente, no hace falta tocar el código Python del agente.

> **Consecuencia para el contenedor: `prompt/*.md` tiene que estar dentro de la imagen.** El `.dockerignore` excluía `*.md` y `docs/`, así que la imagen se construía sin un solo prompt y el grafo habría fallado al primer request con un `FileNotFoundError`. No se notaba porque en esta máquina la app corre siempre desde el venv, nunca desde el contenedor. Hoy solo se excluye `docs/*.md` — ojo al tocar ese archivo, porque el fallo no aparece hasta que alguien levanta la imagen.

### Código muerto: limpiado en la Fase 3

- **`service/conversation_service.py` está borrado.** No lo importaba nadie y hacía creer que existía una capa de servicio para el historial; el historial lo maneja el checkpointer de LangGraph.
- **`search_incident_by_category` ya no está bindeada** ni en `models/llm.py` ni en el `ToolNode`. La función se conserva —es el filtro por igualdad exacta que justifica el `Literal` cerrado, y sirve de tool de prueba del cableado— pero nadie se la ofrece al modelo. Las tools bindeadas son **dos**, las de RAG, y `tests/unit/test_graph_routing.py` verifica que el bind y el `ToolNode` no se desincronicen.
- **`insert_incident` dejó de existir como tool**: el registro lo hace `registrar_incidente()` desde el código, al cerrar el flujo.
- **Dependencias**: `asyncpg`, `SQLAlchemy` y `psycopg2-binary` salieron de `requirements.txt` —no las importa una sola línea, todo psycopg 3— y las de desarrollo (pytest, locust, coverage) se mudaron a `requirements-dev.txt`. `win32_setctime` lleva marcador de entorno, así que el `grep -v win32` del Dockerfile ya no hace falta.

### Borde de seguridad

Desde la Fase 2 la lógica de los agentes sigue sin saber nada de autenticación: todo
está en el borde (`main.py` + `service/auth.py` + `service/errors.py`).

- **`service/auth.py`** — API key por tenant contra la tabla `tenants` (solo el SHA-256
  de la clave). Dos dependencias de FastAPI: `tenant_actual` y `tenant_admin`, que con
  `AUTH_HABILITADA=false` (el default) devuelven `TENANT_ANONIMO` **sin tocar la base**,
  para que una instalación abierta funcione aunque la tabla `tenants` no exista. `/health`,
  `/ready` y `/metrics` quedan abiertos y **exentos del rate limiting**: los consulta el
  orquestador, y un 429 ahí se leería como "el pod no responde" y reiniciaría instancias
  sanas en el pico.
- **El `thread_id` ya no es la cookie.** Se deriva con
  `sha256(f"{tenant_id}:{conversacion_id}")` — también con la autenticación apagada,
  usando el id fijo del tenant anónimo, así que dos navegadores distintos siguen sin
  verse el historial. Esto es lo que cierra el IDOR, y la
  distinción importa al tocarlo: la firma HMAC de la cookie impide inventarse
  conversaciones *dentro* del mismo tenant, pero el aislamiento **entre** tenants no
  depende de ella — la misma cookie en otras manos resuelve a otro hilo. Si alguna vez
  el `thread_id` vuelve a depender de un valor que manda el cliente, el agujero vuelve.
- **`service/errors.py`** — jerarquía con `http_status`, `codigo` y `mensaje_publico`.
  Los agentes levantan con `raise ... from e` y `clasificar()` recorre **toda la cadena
  de causas**, porque lo que llega al handler es un envoltorio y el dato que decide el
  status (un 429, un timeout, un pool agotado) está más abajo en `__cause__`. Los tipos
  del proveedor se reconocen **por nombre de clase**, no importando el SDK de OpenAI.
  Las excepciones de agente heredan de `ValueError` a propósito, para no romper los
  tests que afirmaban ese tipo.
- **Nunca `str(e)` al cliente.** La respuesta de error es siempre
  `{"error": {"codigo", "mensaje", "error_id"}}`; el `error_id` es el puente con el log,
  donde el sink JSON guarda `cadena` y `traceback` completos.

Detalle de lo verificado y lo que quedó abierto: [`docs/seguridad-fase2.md`](docs/seguridad-fase2.md).

### Observabilidad

`service/observability.py` concentra las tres piezas, y se engancha **desde el borde** para no tocar la lógica de los agentes:

- **Correlación**: un middleware en `main.py` asigna `request_id` por petición (respeta `X-Request-ID` si viene del cliente) y lo guarda en `contextvars`. El sink JSON de loguru lo inyecta en cada línea, junto con `session_id`. Un incidente produce ~25 líneas correlacionables de punta a punta.
- **Métricas por nodo**: `medir_nodo` envuelve cada nodo al registrarlo en `graphs/incidente_graph.py`. Un solo punto de instrumentación que cubre también los nodos futuros — por eso no hay código de métricas dentro de los agentes.
- **Tokens**: el callback `ContadorDeTokens` en `models/llm.py` los suma de todas las llamadas. El costo en USD solo se calcula si se configuran `LLM_COSTO_ENTRADA_POR_1M` y `LLM_COSTO_SALIDA_POR_1M`; por defecto valen 0 a propósito, porque una tarifa inventada produce un número que parece medido y no lo es.

`LOG_JSON=false` devuelve la salida legible de siempre. Los tests y los scripts de evaluación no llaman a `configurar_logging()`, así que conservan el formato de texto.

Todos los agentes/tools usan `loguru` con prefijos identificando el componente: `[ORQUESTADOR]`, `[CLASIFICADOR]`, `[RECOMENDACION]`, `[FAQ]`, `[FAQ-LOADER]`, `[NODO]`, `[DB]`, `[RAG-KB]`, `[RAG-HIST]`, y desde el borde `[REQUEST]`, `[AUTH]`, `[INGESTA]`, `[LIMITE]`, `[ERROR]`, `[ARRANQUE]`, `[READY]`. Se loguea duración de las llamadas al LLM/DB con `time.perf_counter()`.

> **El campo de log se llama `session_id` pero desde la Fase 2 lleva el `conversacion_id`.** El `contextvar` conservó el nombre viejo; lo que cambió es qué se le mete. No lleva el `thread_id`, que es un hash y no serviría para correlacionar a ojo, ni el tenant. Si buscas en los logs por el identificador que devuelve la API en `conversacion_id`, el campo que coincide es `session_id`.

Los logs son la forma más rápida de ver qué camino tomó una consulta: `[ORQUESTADOR] Decision: faq | match documentado=93%` indica que resolvió el pre-chequeo sin LLM, y `[FAQ] Coincidencia directa` que devolvió la respuesta almacenada sin generar texto.

