"""
Escenario de carga sostenida para el entorno de pre-producción (Fase 4, tarea 4).

**No reemplaza a `locustfile.py`**, que es la línea base de las Fases 0 y 1 y se deja
intacto para que los números sigan siendo comparables. Este archivo busca otra cosa:
`locustfile.py` mide el techo con una rampa corta; acá se corre media hora o más buscando
**degradación lenta** — fugas de conexiones, memoria que crece, latencia que sube con el
tamaño del checkpoint.

Dos diferencias que importan:

1. **Hay conversaciones multi-turno.** El escenario de la línea base abría una
   conversación nueva por petición, así que ningún checkpoint crecía nunca y la hipótesis
   "la latencia sube con el tamaño del checkpoint" no se podía ni plantear. Acá una parte
   del tráfico encadena tres turnos sobre la misma cookie y después rota la conversación.
   Las dos formas de tráfico se reportan por separado (`POST /incident [1 turno]` y
   `[multi-turno]`), porque mezclarlas en una sola media esconde justo lo que se busca.
2. **Hay un vigilante de `/health`.** Es la métrica que de verdad mide la aplicación y no
   la cuota del proveedor: con el event loop bloqueado, `/health` hace cola detrás de los
   workflows en vuelo. La línea base de la Fase 1 fue 18 ms de mediana y 139 ms el peor
   caso con 100 workflows concurrentes. Si acá sube, es la app; si suben los incidentes y
   `/health` no, es el proveedor.

Uso:

    locust -f loadtest/locustfile_preprod.py --headless -u 50 -r 5 -t 30m \
           --host http://127.0.0.1:8080 --csv loadtest/resultados/preprod_u50

OJO CON EL COSTO: cada incidente son ~5-6 llamadas al LLM y ~3 de embeddings. A 50
usuarios sostenidos esto son miles de incidentes. Calcular antes de lanzar.

Variables:
    LOADTEST_SOLO_SALUD=1   solo golpea /health, sin gastar tokens.
    API_KEY=...             solo si el servidor corre con AUTH_HABILITADA=true.
"""
import os
import random

from locust import HttpUser, between, constant, task

SOLO_SALUD = os.getenv("LOADTEST_SOLO_SALUD", "").lower() in ("1", "true", "yes")
API_KEY = os.getenv("API_KEY", "")
CABECERAS = {"X-API-Key": API_KEY} if API_KEY else {}

# Los mismos ocho incidentes que la línea base, para que las dos corridas ejerciten las
# mismas zonas del RAG y del clasificador.
INCIDENTES = [
    "El endpoint /api/v1/pagos devuelve error 500 en todas las peticiones tras el deploy.",
    "Se cayó el enlace de fibra de la sucursal norte y quedaron 40 personas sin servicio.",
    "Detectamos tráfico saliente anómalo hacia una IP desconocida desde facturación.",
    "El servidor de base de datos se quedó sin espacio en disco hace 10 minutos.",
    "Desde ayer no llega ningún correo externo, los mensajes quedan en cola.",
    "Las consultas a la base tardan más de 30 segundos y hay timeouts.",
    "La aplicación móvil crashea al abrir el módulo de reportes en Android 14.",
    "Los pods del servicio de órdenes están en CrashLoopBackOff desde hace 15 minutos.",
]

# Seguimientos que solo tienen sentido con el turno anterior en el historial: es lo que
# hace crecer el checkpoint y obliga a leerlo en cada turno.
SEGUIMIENTOS = [
    "Ya reiniciamos el servicio y sigue igual. ¿Qué más probamos?",
    "Confirmamos que no es la red. ¿Por dónde seguimos?",
    "El equipo de infra dice que no cambió nada de su lado.",
]


class UsuarioDeIncidentes(HttpUser):
    # Sin pausa artificial, igual que la línea base: lo que se sostiene son 50 usuarios
    # pidiendo todo el tiempo. Con `between` el resultado hablaría del wait y no del
    # sistema, y las dos corridas dejarían de ser comparables.
    wait_time = between(0, 0)

    # Tres de cada cuatro peticiones son de un turno, para que la mayor parte del tráfico
    # siga siendo comparable con la línea base.
    @task(3)
    def incidente_de_un_turno(self):
        if SOLO_SALUD:
            self.client.get("/health", name="GET /health")
            return

        # Cookie descartada después: cada petición es una conversación nueva.
        self.client.post(
            "/incident",
            json={"user_input": random.choice(INCIDENTES)},
            headers=CABECERAS,
            name="POST /incident [1 turno]",
            timeout=180,
        )
        self.client.cookies.clear()

    @task(1)
    def conversacion_de_tres_turnos(self):
        if SOLO_SALUD:
            self.client.get("/health", name="GET /health")
            return

        # La cookie se conserva entre las tres peticiones: mismo thread_id, checkpoint que
        # crece. El tercer turno es el que paga la lectura del historial más grande.
        self.client.post(
            "/incident",
            json={"user_input": random.choice(INCIDENTES)},
            headers=CABECERAS,
            name="POST /incident [multi-turno]",
            timeout=180,
        )
        for seguimiento in random.sample(SEGUIMIENTOS, 2):
            self.client.post(
                "/incident",
                json={"user_input": seguimiento},
                headers=CABECERAS,
                name="POST /incident [multi-turno]",
                timeout=180,
            )
        # Rota la conversación en vez de acumular turnos sin fin: tres turnos es el
        # tamaño que la ventana de poda (HISTORIAL_MAX_MENSAJES=6) deja justo en su tope.
        self.client.delete("/conversation", headers=CABECERAS, name="DELETE /conversation")
        self.client.cookies.clear()


class VigilanteDeSalud(HttpUser):
    """
    Golpea `/health` a ritmo fijo durante toda la corrida.

    Es el testigo que separa "la aplicación se degrada" de "el proveedor nos limita".
    `/health` no toca Postgres ni el LLM a propósito, así que su latencia solo puede subir
    si el event loop está ocupado. Un usuario, una petición por segundo: no mueve la aguja
    del costo ni de la carga.
    """
    wait_time = constant(1)
    fixed_count = 1

    @task
    def salud(self):
        self.client.get("/health", name="GET /health [vigilante]", timeout=30)
