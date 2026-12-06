"""
Tarea 1 de la Fase 4: ¿funciona el estado por sesión SIN afinidad de sesión?

El plan lo pide explícitamente — *"el checkpointer en Postgres debería permitirlo:
comprobarlo, no asumirlo"*. Esto es la comprobación.

Manda dos turnos de la **misma** conversación contra el reverse proxy, que reparte en
round robin, y verifica tres cosas:

1. Los dos turnos los atendieron **réplicas distintas** (cabecera `X-Replica`, que
   `preprod/nginx.conf` rellena con `$upstream_addr`). Si cayeron en la misma, la prueba
   no comprobó nada y hay que repetirla: no es un fallo, es un no-resultado.
2. El `conversacion_id` es el mismo y el segundo turno llega con
   `nueva_conversacion: false`. O sea: la segunda réplica reconoció la cookie firmada por
   la primera.
3. `GET /conversation` devuelve **los dos turnos del usuario**, leyendo el historial del
   checkpointer. Esto es lo que prueba que el estado vive en Postgres y no en la memoria
   del proceso que atendió el primer turno.

Uso (el stack de pre-producción levantado):

    python preprod/probar_afinidad.py
    python preprod/probar_afinidad.py --host http://127.0.0.1:8080

Gasta LLM real: dos incidentes completos, ~5-6 llamadas cada uno.
No necesita acceso a la base, solo HTTP, así que corre desde el host sin el riesgo de
que `load_dotenv(override=True)` lo apunte a la base equivocada.
"""
import argparse
import http.cookiejar
import json
import sys
import urllib.request

TURNO_1 = (
    "El endpoint /api/v1/facturas devuelve error 500 a todos los usuarios "
    "desde el deploy de esta mañana y no se puede emitir ninguna factura."
)
# Deliberadamente incompleto por sí solo: solo tiene sentido si el agente recuerda el
# turno anterior. Es la pregunta que delata un estado perdido.
TURNO_2 = "Ya reiniciamos el servicio y sigue igual. ¿Qué más probamos?"


def pedir(host: str, ruta: str, cookies, payload: dict | None = None):
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))
    datos = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"{host}{ruta}",
        data=datos,
        headers={"Content-Type": "application/json"} if datos else {},
        method="POST" if datos else "GET",
    )
    with opener.open(req, timeout=180) as resp:
        return json.loads(resp.read()), resp.headers.get("X-Replica", "(sin cabecera)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="http://127.0.0.1:8080")
    args = parser.parse_args()

    cookies = http.cookiejar.CookieJar()
    fallos: list[str] = []

    print(f"\n== TURNO 1 -> {args.host} ==")
    r1, replica1 = pedir(args.host, "/incident", cookies, {"user_input": TURNO_1})
    print(f"  replica        : {replica1}")
    print(f"  conversacion   : {r1.get('conversacion_id', '')[:12]}...")
    print(f"  nueva          : {r1.get('nueva_conversacion')}")
    print(f"  clasificacion  : {r1.get('category')} / {r1.get('priority')}")

    print("\n== TURNO 2 (misma cookie) ==")
    r2, replica2 = pedir(args.host, "/incident", cookies, {"user_input": TURNO_2})
    print(f"  replica        : {replica2}")
    print(f"  conversacion   : {r2.get('conversacion_id', '')[:12]}...")
    print(f"  nueva          : {r2.get('nueva_conversacion')}")
    print(f"  clasificacion  : {r2.get('category')} / {r2.get('priority')}")

    print("\n== HISTORIAL (GET /conversation) ==")
    hist, _ = pedir(args.host, "/conversation", cookies)
    mensajes = hist.get("messages", [])
    # `/conversation` traduce los roles a "usuario"/"agente" (main.py); no son los
    # nombres de LangChain. Filtrar por "human"/"user" da 0 y hace fallar la prueba
    # teniendo el historial correcto delante.
    humanos = [m for m in mensajes if m.get("role") == "usuario"]
    print(f"  mensajes       : {len(mensajes)} ({len(humanos)} del usuario)")
    for m in humanos:
        print(f"    - {str(m.get('content'))[:70]}")

    print("\n== VEREDICTO ==")
    if replica1 == replica2:
        print(f"  NO CONCLUYENTE: los dos turnos cayeron en {replica1}. Repetir.")
        return 2

    print(f"  replicas distintas: {replica1} -> {replica2}  OK")

    if r1.get("conversacion_id") != r2.get("conversacion_id"):
        fallos.append(
            "el segundo turno abrio una conversacion nueva: la cookie firmada por una "
            "replica no fue aceptada por la otra (revisar que SESSION_SECRET sea el mismo)"
        )
    if r2.get("nueva_conversacion") is not False:
        fallos.append("el segundo turno se reporto como nueva_conversacion=true")
    if len(humanos) < 2:
        fallos.append(
            f"el historial tiene {len(humanos)} mensajes del usuario y deberia tener 2: "
            "la segunda replica no leyo el estado que escribio la primera"
        )

    if fallos:
        print(f"\nFALLA ({len(fallos)}):")
        for f in fallos:
            print(f"  - {f}")
        return 1

    print("  conversacion continuada entre replicas distintas: OK")
    print("\nOK: el estado por sesion no necesita afinidad de sesion.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
