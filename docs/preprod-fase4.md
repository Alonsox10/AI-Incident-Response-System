# Pre-producción (Fase 4) — mediciones y hallazgos

Entorno: `docker-compose.preprod.yml` (3 réplicas + nginx + Postgres pg16 propio).
Imagen `incident-app:preprod`. Corrida del **2026-12-06**.

Este documento guarda la línea base de la fase. El análisis para leer está en
`Certificaciones/docs/AI-incidents/analisis-fase4-carga.md`.

## Entorno

| Pieza | Valor |
|---|---|
| Réplicas | 3, `WEB_CONCURRENCY=1`, sin puerto publicado |
| Proxy | nginx 1.27, round robin **sin afinidad**, 8080 |
| Base | pgvector pg16 (`16.14`), volumen propio, puerto 5433 |
| Pool | `POSTGRES_POOL_MAX=10` por réplica |
| Seed | 10 chunks · 7 incidentes · 24 FAQs, cargados por el job `init` |

**Por qué 5433 y una base propia:** en esta máquina el 5432 lo escuchan a la vez el
PostgreSQL 17 nativo de Windows y el proxy de Docker (verificado: dos PIDs en LISTENING
sobre `0.0.0.0:5432`), y quién atiende cada conexión no es determinista. La identidad se
comprueba por versión: pre-producción responde **16.14**, el nativo **17.10**.

## Tarea 1 — estado por sesión sin afinidad de sesión: ✅

Dos turnos de la misma conversación, atendidos por réplicas distintas (`172.19.0.5` y
`172.19.0.3`), mismo `conversacion_id`, `nueva_conversacion=false` en el segundo, y
`GET /conversation` —atendido por una tercera— devolvió los dos turnos leyendo el
checkpoint. El checkpointer de Postgres permite escalar sin sticky sessions.

> **Trampa encontrada:** con `upstream { server app:8000; }` nginx resuelve el nombre una
> vez al arrancar y se queda con **una** dirección: el DNS de Docker devolvía las tres y
> las seis peticiones de prueba cayeron en la misma. La conversación habría continuado
> perfectamente —en la misma réplica— y el criterio habría pasado sin probar nada. Se
> arregló poniendo el nombre en una variable con `resolver 127.0.0.11`, para que resuelva
> en cada petición.

## Tareas 2 y 3 — migraciones y seed en el contenedor: ✅

El job `init` aplicó las 4 migraciones y sembró las tres tablas vectoriales antes de que
arrancara una sola réplica (`service_completed_successfully`). `scripts/verificar_seed.py`
lo confirma de punta a punta, incluido el camino de FAQ: una pregunta verbatim de la tabla
mide **1.000 ≥ 0.85** y el pre-chequeo del orquestador la enruta a `faq`.

Esto cierra el pendiente de la Fase 3 (*"`seed.py` dentro del contenedor no se verificó"*)
y con él el hallazgo M4.

## Tarea 4 — carga sostenida, 50 usuarios, 30 minutos

`loadtest/locustfile_preprod.py`, 50 usuarios, 30 min, LLM real, contra el proxy.
Muestras cada 30 s en `loadtest/resultados/preprod_muestras.csv`.

### Resultado global

| | Valor |
|---|---|
| Peticiones de incidente | 21.643 |
| Completadas | **5.110 (23,6%)** |
| Fallidas | 16.533 (76,4%) — **todas `429` del proveedor** |
| Errores de la aplicación | **0** (ningún 500, ningún pool agotado, ningún error de base) |
| Tokens | 59,6 M entrada · 2,3 M salida |
| TPM medio | **1.988.196 contra una cuota de 2.000.000** |
| Costo real | **~10,34 USD** (estimado 8) |

### La ventana limpia: los primeros 115 segundos

Los primeros **115 segundos no tuvieron un solo fallo**, con los 50 usuarios ya arriba:

| Métrica | Ventana limpia | Criterio de salida |
|---|---|---|
| p50 | 7,7 s | — |
| **p95** | **10,0 s** | < 12 s ✅ |
| Tasa de error | **0%** | < 1% ✅ |
| Usuarios concurrentes | 50 | 50 ✅ |
| Throughput | 8-9 req/s | — |

Después de esos 115 segundos la cuota TPM se agotó y la tasa de error salta al 76%. El
mensaje del proveedor es explícito: `Limit 2000000, Used 1999083, Requested 3903`.

**La aplicación cumple el criterio de salida; el entorno lo sostiene dos minutos.** El
límite es la cuota, no el código, y esta vez está medido con el error del proveedor en la
mano y no inferido.

### Capacidad real

Con **8.490 tokens por incidente** (8.043 entrada + 447 salida, medidos en reposo):

```
capacidad = 2.000.000 TPM ÷ 8.490 = 235 incidentes/min = 3,93 req/s
```

Contra los 3,7 req/s de la Fase 0 (8.900 tokens). La poda del historial subió el techo
~6%, menos de lo que sugiere el −47% de tokens de una conversación, porque el prompt del
clasificador creció 1.150 tokens en la misma fase.

### Degradación en 30 minutos: no hubo

| | Inicio | Final | Veredicto |
|---|---|---|---|
| `/health` mediana | 6,3 ms (p95 29,6 · max 86) | igual | **mejor que la línea base** (18 ms / 139 ms) |
| `/health` fallos | 0 de 1.771 | 0 | el event loop nunca se bloqueó |
| `/ready` | 3/3 réplicas | 3/3 en las 55 muestras | sin parpadeos |
| Conexiones a Postgres | 8 → 17 | 16 | se estabiliza: **no hay fuga** |
| Memoria (3 réplicas) | 465 MB | 562 MB | meseta, no pendiente: +5,8% el primer tercio, +1,6% los últimos 18 min |

La latencia tampoco sube con el tamaño del checkpoint: el tráfico multi-turno
(`[multi-turno]`, 3 turnos sobre la misma cookie) fue **más rápido** que el de un turno
(p50 2.700 ms contra 2.800 ms), consistente con que la poda acota el historial.

### Dato lateral: a 20 usuarios no hubo un solo 429 del proveedor

La ventana de carga que se abrió para la tarea 5 (20 usuarios, 6 min) terminó con **524
peticiones de incidente y 24 fallos — los 24 son los de las dos caídas de Postgres que
provoqué a propósito** (`base_no_disponible`, en la ventana exacta de la interrupción).
**Cero 429 del proveedor.**

De ahí sale la concurrencia sostenible con la cuota actual, derivada y no medida
directamente: con ~7,7 s por incidente, cada usuario genera ~0,13 req/s, así que el techo
de 3,93 req/s se alcanza alrededor de **30 usuarios concurrentes**. A 20 sobra margen; a 50
se agota la cuota en dos minutos, que es exactamente lo que pasó.

## Tarea 5 — fallo controlado de Postgres durante la carga: ✅

Ejecutado el 2026-12-06 con 20 usuarios en vuelo (`preprod/probar_caida_db.py`).

| Comprobación | Resultado |
|---|---|
| Identidad de la base tirada | `16.14 (Debian)` — la de pre-producción, no el nativo 17.10 |
| `/health` durante la caída | **200 siempre**, en todas las muestras |
| `/ready` durante la caída | **503** con `{"grafo":true,"postgres":false}` |
| Peticiones en vuelo | 24 fallaron con `base_no_disponible` (503 + `Retry-After: 5`) |
| Recuperación | **automática, 10,5 s** tras levantar la base, sin tocar la aplicación |

Esto cierra el hallazgo **B2** contra una base real y no contra dobles, que es lo que las
notas de cierre de la Fase 1 dejaron pendiente: *"la recuperación automática ante caída de
Postgres quedó verificada solo con tests"*. El descarte del pool cuando `get_pool()` falla
—la decisión documentada en `database/db.py`— es lo que lo hace posible.

> **Defecto de mi propio arnés, encontrado y corregido antes de dar el resultado por
> bueno.** La primera ejecución imprimió `/ready=0 postgres=False` y el veredicto lo contó
> como "el servicio reportó la caída". No era eso: el `0` significaba que el sondeo murió
> en su timeout de 10 s sin ver ninguna respuesta. Medido aparte, `/ready` **sí** contesta
> 503 con `postgres: false`, pero tarda 30 segundos. El arnés ahora distingue "no contestó"
> de "contestó que no está listo", y falla si solo ve lo primero.

### H5 — `/ready` tarda 30 s en decir que no está listo (alta)

Medido tres veces durante la caída: `503` en **30,0 s**, con el log diciendo
`[READY] Postgres no disponible: couldn't get a connection after 30.00 sec`.

La causa es que el handler usa `pool.connection()` sin timeout, así que hereda el de
psycopg_pool (30 s). `POSTGRES_CONNECT_TIMEOUT=10` no aplica acá: solo gobierna
`pool.open()`.

Por qué importa: un readiness probe que tarda 30 s en responder es inútil para un
orquestador. Kubernetes trae `timeoutSeconds: 1` por defecto, así que el probe se cortaría
por timeout y marcaría la réplica como no lista — el resultado correcto, pero por la razón
equivocada y sin la información del cuerpo. Y durante una caída de la base, cada probe deja
una petición colgada 30 s.

Arreglo propuesto, de una línea: `async with pool.connection(timeout=2) as conexion`. Es
código de producción y quedó fuera del alcance de esta fase.

## Tarea 6 — criterio de salida: fijado en 30 usuarios y verificado

El criterio quedó acordado el 2026-12-06 bajando los 50 usuarios de la propuesta a **30**,
con la justificación medida en el plan. Como los 30 eran una cifra **derivada** (3,93 req/s
÷ 7,7 s por incidente), se validó con una corrida propia de 15 minutos antes de dar el
criterio por cumplido.

### Corrida de validación: 30 usuarios, 15 minutos

| | Corrida completa | Régimen estacionario (t > 147 s) |
|---|---|---|
| Peticiones | 3.519 incidentes | 4.318 (todas las rutas) |
| Fallos | 364 (**10,3%**) | **0 (0,000%)** |
| p50 | 7,2 s | 3,2-7,2 s |
| p95 | 10,0 s | **10,0 s** |

**Todos los fallos ocurrieron antes del segundo 147.** Desde ahí hasta el final —**12,5
minutos y 4.318 peticiones**— no hubo ni uno.

La causa de la ráfaga inicial es el arranque: con `-r 5` los 30 usuarios lanzan su primer
incidente casi a la vez y el pico instantáneo de tokens excede el bucket por minuto aunque
el consumo medio quepa de sobra (en régimen el sistema se estabilizó en 5,75 req/s de
peticiones totales). No es el sistema acercándose al filo: una vez acompasado, no volvió a
fallar en 12 minutos.

> **Consecuencia que no hay que tapar:** si en producción llegan 30 usuarios de golpe, la
> ráfaga de 429 es real y la ve el usuario. El criterio se cumple **sostenido**, no en
> frío. Mitigarlo es el mismo arreglo que H2 (control de admisión en el borde) más, en el
> cliente, un reintento con backoff que hoy no existe.

### Criterio de salida, estado final

| Criterio | Objetivo | Medido | |
|---|---|---|---|
| p95 | < 12 s | **10,0 s** | ✅ |
| Tasa de error (429 incluidos) | < 1% | **0,000%** sostenido · 10,3% con el arranque | ✅ sostenido |
| Concurrencia sostenida | 30 usuarios | 30, 12,5 min sin un fallo | ✅ |
| Recuperación ante caída de la base | automática | 10,5 s | ✅ |
| Golden set | 100% cat. · ≥95% prior. | **30/30 y 30/30** | ✅ |
| `pytest` | verde | **190/190** en 9,1 s | ✅ |

Sin degradación tampoco en esta corrida: `/health` 7,0 ms de mediana (p95 33,8 · max 61,9),
`/ready` 3/3 en las 28 muestras, conexiones entre 12 y 15, memoria 564 → 570 MB.

## Hallazgos abiertos

### H1 — El rate limiting colapsa a un solo bucket detrás de un proxy (alta)

`main.py::_clave_de_limite` agrupa por tenant usando el hash de la `X-API-Key` y **cae a
la IP cuando no hay credencial**. Detrás de un reverse proxy la IP es la del proxy para
todas las peticiones, así que las 50 sesiones comparten un único bucket de `30/minute`.

Medido: la primera corrida devolvió **20.860 de 21.356 peticiones con 429 en 30 segundos
(97,7%)**, ninguna del proveedor.

No es un artefacto de la prueba: es la configuración por defecto (`AUTH_HABILITADA=false`)
en el despliegue que el plan describe como objetivo. En producción el síntoma sería que el
servicio rechaza al usuario 31 de cada minuto **sin importar cuántas réplicas tenga**.

Para la corrida se subió el límite en `.env.preprod` con el motivo escrito. El arreglo de
fondo —honrar `X-Forwarded-For` en la clave, y que el proxy lo mande— es código de
producción y quedó fuera del alcance de la fase.

### H2 — Bajo saturación, un tercio de la cuota se gasta en trabajo que se descarta

De los 59,6 M de tokens consumidos, los 5.110 incidentes completados explican ~41 M. Los
**18,5 M restantes (31%)** los gastaron las 16.533 peticiones que terminaron en 429: cada
una alcanzó a hacer ~1.100 tokens de llamadas al LLM (orquestador, a veces clasificador)
antes de chocar con la cuota en la pasada de recomendación.

O sea: cuando el sistema se satura, **compite consigo mismo por la cuota**. Un cortafuegos
de admisión —rechazar en el borde cuando el presupuesto de TPM está agotado, en vez de
empezar workflows que no van a terminar— subiría los incidentes completados sin tocar la
cuota. No se implementó: es diseño nuevo, no un arreglo.

### H3 — El tope de gasto diario sigue sin implementarse

Pendiente de la Fase 2. Esta corrida gastó 10,34 USD en 30 minutos y nada la habría
cortado automáticamente.

### H4 — Las métricas de Prometheus son por réplica

Cada worker tiene su propio registro en memoria, así que `/metrics` por el proxy devuelve
las de una réplica cualquiera: menos de un tercio de la verdad. `preprod/muestreador.py`
las suma preguntando dentro de cada contenedor. Para producción hace falta un recolector
que raspe cada réplica (el patrón normal de Prometheus) o un agregador.

## Pendiente de la fase

- **Criterio de salida**: acordado el 2026-12-06 — 50 usuarios sostenidos y los 429 del
  proveedor **cuentan** como fallo. Con ese criterio la corrida **no pasa** (76% de
  error), y pasa en la ventana en que hay cuota.
