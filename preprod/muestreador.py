"""
Muestrea el entorno de pre-producción durante la prueba de carga (Fase 4, tarea 4).

Locust mide lo que ve el cliente: latencia y errores. Eso no alcanza para la tarea 4, que
busca **degradación lenta** — y una fuga de conexiones o memoria que crece no se ven en la
latencia hasta que es tarde. Este muestreador toma una fila cada N segundos con lo que sí
lo delata:

- latencia de `/health` a través del proxy (la métrica que mide la app y no la cuota);
- `/ready` por réplica, que es lo que decidiría un orquestador si reiniciar el pod;
- conexiones abiertas contra Postgres, totales y por estado (la fuga de B3/B2);
- memoria residente de cada réplica (el historial no podado se vería acá);
- incidentes completados y su duración acumulada, **sumados sobre las tres réplicas**:
  cada proceso tiene su propio registro de Prometheus y `/metrics` por el proxy solo
  devuelve el de la réplica que atendió la petición.

Uso (en paralelo con locust):

    python preprod/muestreador.py --segundos 30 --salida loadtest/resultados/preprod_muestras.csv

Corta con Ctrl-C y deja el CSV escrito. No gasta LLM.
"""
import argparse
import csv
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

PROXY = "http://127.0.0.1:8080"
BASE = "preprod_postgres"
USUARIO_DB = "preprod"
NOMBRE_DB = "incident_ai_preprod"

CAMPOS = [
    "momento", "segundo", "health_ms", "health_ok", "replicas_ready",
    "conexiones_db", "conexiones_activas", "conexiones_idle",
    "mem_mb_total", "mem_mb_por_replica", "incidentes_completados",
    "duracion_media_s", "tokens_entrada", "tokens_salida",
]


def correr(*args: str) -> str:
    try:
        return subprocess.run(
            args, capture_output=True, text=True, timeout=30
        ).stdout.strip()
    except subprocess.TimeoutExpired:
        return ""


def replicas() -> list[str]:
    salida = correr(
        "docker", "compose", "-f", "docker-compose.preprod.yml",
        "--env-file", ".env.preprod", "ps", "-q", "app"
    )
    return [c for c in salida.splitlines() if c]


def medir_health() -> tuple[float, int]:
    inicio = time.perf_counter()
    try:
        with urllib.request.urlopen(f"{PROXY}/health", timeout=30) as r:
            ok = 1 if r.status == 200 else 0
    except (urllib.error.URLError, TimeoutError, OSError):
        ok = 0
    return (time.perf_counter() - inicio) * 1000, ok


def medir_ready(contenedores: list[str]) -> int:
    """
    Pregunta `/ready` dentro de cada réplica, no por el proxy.

    Por el proxy la respuesta viene de una réplica al azar, así que una sola réplica caída
    aparecería una vez de cada tres y se leería como un parpadeo.
    """
    listas = 0
    for c in contenedores:
        salida = correr(
            "docker", "exec", c, "python", "-c",
            "import urllib.request,sys;"
            "d=urllib.request.urlopen('http://127.0.0.1:8000/ready',timeout=5).read().decode();"
            "print('ready' if '\"ready\"' in d else 'no')",
        )
        if "ready" in salida:
            listas += 1
    return listas


def medir_db() -> tuple[int, int, int]:
    sql = (
        "select count(*), "
        "count(*) filter (where state='active'), "
        "count(*) filter (where state='idle') "
        f"from pg_stat_activity where datname='{NOMBRE_DB}'"
    )
    salida = correr(
        "docker", "exec", BASE, "psql", "-U", USUARIO_DB, "-d", NOMBRE_DB, "-tAc", sql
    )
    partes = salida.split("|") if salida else []
    if len(partes) == 3 and all(p.strip().isdigit() for p in partes):
        return tuple(int(p) for p in partes)  # type: ignore[return-value]
    return -1, -1, -1


def medir_memoria(contenedores: list[str]) -> tuple[float, str]:
    if not contenedores:
        return -1.0, ""
    salida = correr("docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", *contenedores)
    por_replica = []
    for linea in salida.splitlines():
        # Formato "123.4MiB / 7.654GiB"
        usado = linea.split("/")[0].strip()
        try:
            if usado.endswith("MiB"):
                por_replica.append(float(usado[:-3]))
            elif usado.endswith("GiB"):
                por_replica.append(float(usado[:-3]) * 1024)
            elif usado.endswith("KiB"):
                por_replica.append(float(usado[:-3]) / 1024)
        except ValueError:
            continue
    total = round(sum(por_replica), 1)
    return total, " ".join(f"{m:.0f}" for m in por_replica)


def medir_metricas(contenedores: list[str]) -> tuple[int, float, int, int]:
    """
    Suma las métricas de Prometheus de las tres réplicas.

    Cada worker tiene su propio registro en memoria: pedirlas por el proxy devuelve las de
    una réplica cualquiera, que es menos de un tercio de la verdad.
    """
    codigo = (
        "import urllib.request\n"
        "t=urllib.request.urlopen('http://127.0.0.1:8000/metrics',timeout=5).read().decode()\n"
        "def v(n):\n"
        "    for l in t.splitlines():\n"
        "        if l.startswith(n+' '):\n"
        "            return float(l.split()[1])\n"
        "    return 0.0\n"
        "print(v('incidente_duracion_segundos_count'), v('incidente_duracion_segundos_sum'),"
        " v('llm_tokens_total{tipo=\"entrada\"}'), v('llm_tokens_total{tipo=\"salida\"}'))\n"
    )
    cuenta = suma = entrada = salida_tok = 0.0
    for c in contenedores:
        res = correr("docker", "exec", c, "python", "-c", codigo)
        partes = res.split()
        if len(partes) == 4:
            try:
                cuenta += float(partes[0]); suma += float(partes[1])
                entrada += float(partes[2]); salida_tok += float(partes[3])
            except ValueError:
                pass
    media = round(suma / cuenta, 2) if cuenta else 0.0
    return int(cuenta), media, int(entrada), int(salida_tok)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--segundos", type=int, default=30, help="intervalo entre muestras")
    parser.add_argument("--salida", default="loadtest/resultados/preprod_muestras.csv")
    args = parser.parse_args()

    contenedores = replicas()
    if not contenedores:
        print("No hay réplicas corriendo: ¿está levantado el stack de pre-producción?")
        return 1
    print(f"Muestreando {len(contenedores)} réplicas cada {args.segundos}s -> {args.salida}")
    print("Ctrl-C para terminar.\n")

    inicio = time.time()
    with open(args.salida, "w", newline="", encoding="utf-8") as fh:
        escritor = csv.DictWriter(fh, fieldnames=CAMPOS)
        escritor.writeheader()
        try:
            while True:
                ms, ok = medir_health()
                listas = medir_ready(contenedores)
                total_db, activas, idle = medir_db()
                mem_total, mem_detalle = medir_memoria(contenedores)
                cuenta, media, entrada, salida_tok = medir_metricas(contenedores)

                fila = {
                    "momento": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "segundo": int(time.time() - inicio),
                    "health_ms": round(ms, 1),
                    "health_ok": ok,
                    "replicas_ready": listas,
                    "conexiones_db": total_db,
                    "conexiones_activas": activas,
                    "conexiones_idle": idle,
                    "mem_mb_total": mem_total,
                    "mem_mb_por_replica": mem_detalle,
                    "incidentes_completados": cuenta,
                    "duracion_media_s": media,
                    "tokens_entrada": entrada,
                    "tokens_salida": salida_tok,
                }
                escritor.writerow(fila)
                fh.flush()  # el CSV sirve aunque la corrida se interrumpa
                print(
                    f"  t={fila['segundo']:>5}s  health={ms:6.1f}ms  ready={listas}/{len(contenedores)}"
                    f"  conx={total_db:>3} (act {activas})  mem={mem_total:>7.1f}MB"
                    f"  incidentes={cuenta:>5}  media={media:>6.2f}s"
                )
                time.sleep(args.segundos)
        except KeyboardInterrupt:
            print(f"\nCortado. CSV en {args.salida}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
