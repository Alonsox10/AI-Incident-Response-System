"""
Tarea 5 de la Fase 4: tirar Postgres 30 segundos y verificar que el servicio se recupera
solo, sin intervención.

Se ejecuta **durante la prueba de carga**, que es lo que la hace significativa: una
recuperación con el sistema en reposo no prueba lo mismo que una con 50 workflows en
vuelo y el pool lleno.

Qué verifica, en orden:

1. **A quién se le está tirando el cable.** Antes de parar nada, pregunta la versión del
   servidor por dentro del contenedor. En esta máquina el 5432 lo escuchan a la vez el
   PostgreSQL 17 nativo de Windows y el proxy de Docker, así que parar el contenedor y ver
   que el servicio sigue respondiendo **no prueba nada** si la app le estaba hablando al
   nativo. La base de pre-producción es 16.x; si es 17.x, aborta.
2. `/ready` pasa a 503 con `postgres: false` mientras la base está caída. Si nunca baja, la
   prueba no probó nada: el servicio no estaba usando esa base.
3. `/health` sigue en 200 **todo el tiempo**. Es deliberado que no consulte Postgres: si
   `/health` cayera, Docker y Kubernetes reiniciarían réplicas sanas durante una caída de
   la base, convirtiendo un incidente de datos en uno de cómputo.
4. Tras levantar la base, `/ready` vuelve a 200 **sin tocar nada**. Es el hallazgo B2 del
   plan: antes de la Fase 1 el pool quedaba cerrado para siempre con "the pool is already
   closed" y hacía falta reiniciar el proceso.

Uso:

    python preprod/probar_caida_db.py --segundos 30

No gasta LLM: solo golpea /health y /ready.
"""
import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

PROXY = "http://127.0.0.1:8080"
CONTENEDOR_DB = "preprod_postgres"
COMPOSE = ("docker", "compose", "-f", "docker-compose.preprod.yml", "--env-file", ".env.preprod")


def correr(*args: str) -> str:
    return subprocess.run(args, capture_output=True, text=True, timeout=120).stdout.strip()


def sondear(ruta: str, timeout: int = 10) -> tuple[int, dict]:
    """
    Devuelve (codigo, cuerpo). El codigo 0 significa que la peticion no llego a
    responder: es un fallo del sondeo, no una respuesta del servicio, y el veredicto lo
    trata aparte. Medido el 2026-12-06: con la base caida `/ready` tarda 30 s en
    contestar (`pool.connection()` usa el timeout por defecto de psycopg_pool), asi que
    un sondeo de 10 s lo lee como caido sin haber visto su respuesta.
    """
    try:
        with urllib.request.urlopen(f"{PROXY}{ruta}", timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": type(e).__name__}


def version_de_la_base() -> str:
    return correr(
        "docker", "exec", CONTENEDOR_DB, "psql", "-U", "preprod",
        "-d", "incident_ai_preprod", "-tAc", "SHOW server_version",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--segundos", type=int, default=30, help="cuánto dejar la base caída")
    parser.add_argument("--version-esperada", default="16")
    args = parser.parse_args()

    fallos: list[str] = []
    bitacora: list[tuple[float, str, int, bool]] = []
    t0 = time.time()

    def muestra(etiqueta: str) -> tuple[int, bool, bool]:
        cod_h, _ = sondear("/health")
        t_ready = time.perf_counter()
        cod_r, cuerpo = sondear("/ready", timeout=60)
        ms_ready = (time.perf_counter() - t_ready) * 1000
        pg = bool(cuerpo.get("checks", {}).get("postgres"))
        # Solo cuenta como "lo reporto" si el servicio efectivamente contesto.
        reportado = cod_r != 0
        bitacora.append((round(time.time() - t0, 1), etiqueta, cod_h, pg))
        print(
            f"  t={time.time()-t0:6.1f}s  {etiqueta:<22} /health={cod_h}  "
            f"/ready={cod_r} ({ms_ready:.0f}ms)  postgres={pg}"
        )
        return cod_h, pg, reportado

    print("\n== IDENTIDAD DE LA BASE QUE SE VA A TIRAR ==")
    version = version_de_la_base()
    print(f"  server_version: {version or '(sin respuesta)'}")
    if not version.startswith(args.version_esperada):
        print(
            f"\nABORTA: se esperaba PostgreSQL {args.version_esperada}.x y responde "
            f"'{version}'. Tirar este contenedor no probaría nada sobre la base que la "
            "aplicación está usando."
        )
        return 1

    print("\n== ANTES ==")
    cod_h, pg, _ = muestra("reposo")
    if not pg:
        print("\nABORTA: /ready ya dice postgres=false antes de empezar.")
        return 1

    print(f"\n== BASE CAIDA ({args.segundos}s) ==")
    correr(*COMPOSE, "stop", "postgres")
    caida_inicio = time.time()
    vio_503 = False
    while time.time() - caida_inicio < args.segundos:
        cod_h, pg, reportado = muestra("caida")
        if cod_h != 200:
            fallos.append(
                f"/health devolvio {cod_h} con la base caida: deberia seguir en 200, "
                "porque un orquestador lo leeria como replica enferma y reiniciaria "
                "procesos sanos durante una caida de datos"
            )
        if reportado and not pg:
            vio_503 = True
        time.sleep(5)

    if not vio_503:
        fallos.append(
            "/ready nunca CONTESTO postgres=false con el contenedor parado: o la "
            "aplicacion no estaba usando esa base (falso verde), o el endpoint no llego "
            "a responder dentro del sondeo"
        )

    print("\n== BASE DE VUELTA (sin intervencion en la app) ==")
    correr(*COMPOSE, "start", "postgres")
    recuperado_en = None
    espera_inicio = time.time()
    while time.time() - espera_inicio < 120:
        cod_h, pg, _ = muestra("recuperando")
        if pg:
            recuperado_en = round(time.time() - espera_inicio, 1)
            break
        time.sleep(5)

    print("\n== VEREDICTO ==")
    if recuperado_en is None:
        fallos.append(
            "el servicio no recupero la base en 120s sin intervencion: es el hallazgo B2 "
            "(pool cerrado para siempre tras una caida)"
        )
    else:
        print(f"  recuperacion automatica en {recuperado_en}s tras levantar la base")

    sin_health = [b for b in bitacora if b[2] != 200]
    print(f"  muestras: {len(bitacora)} | /health fuera de 200: {len(sin_health)}")

    if fallos:
        print(f"\nFALLA ({len(fallos)}):")
        for f in fallos:
            print(f"  - {f}")
        return 1

    print("\nOK: la base cayo, /ready lo reporto, /health nunca minti\u00f3 y el servicio "
          "se recupero solo.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
