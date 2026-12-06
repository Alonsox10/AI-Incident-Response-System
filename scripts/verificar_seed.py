"""
Verifica que la base sembrada sea usable: las tres tablas vectoriales con filas y el
camino de FAQ respondiendo por el pre-chequeo del orquestador.

Existe por el hallazgo M4 del plan de producción: **si el seed no corre, nada falla.**
La aplicación arranca, responde y suena razonable, porque el LLM contesta con su
conocimiento propio; lo único que pasa es que el RAG devuelve cero resultados y nadie se
entera. Un `docker compose up` con el job de seed roto se ve idéntico a uno correcto.

Se corre después de levantar un entorno, desde el host o desde dentro del contenedor:

    python scripts/verificar_seed.py                       # usa POSTGRES_URL del entorno
    python scripts/verificar_seed.py --version-esperada 16

Sale con código 1 si algo no está. Gasta una llamada de embeddings (unos pocos tokens).
"""
import argparse
import asyncio
import sys
from pathlib import Path

# Igual que en `scripts/migrate.py`: al invocar el script por ruta, Python pone
# `scripts/` en sys.path y no la raiz del proyecto, asi que `import database` falla.
sys.path.insert(0, str(Path(__file__).parent.parent))

# Este import tiene que estar a nivel de módulo y antes que cualquier otra cosa que
# cree un event loop: `database/db.py` fija la política de loop de Windows al importarse,
# y si llegara tarde psycopg fallaría con InterfaceError. Le pasó a run_flow_eval.py.
import database.db  # noqa: F401
from database.db import get_pool
from database.vector_db import search_faqs
from service.embedding_service import get_embedding

# Las tres tablas que puebla seed.py. La de FAQs no se expone como tool: la consulta
# directamente el agente de FAQ y el pre-chequeo del orquestador.
TABLAS_VECTORIALES = ("knowledge_base", "incident_embeddings", "faqs")

# El mismo umbral con que el orquestador decide enrutar a FAQ sin gastar una llamada al
# LLM. Se importa en vez de copiarse para que una futura recalibración no deje este
# script midiendo contra un número viejo.
from agents.orchestrator_agent import (  # noqa: E402
    FAQ_ROUTING_THRESHOLD,
    _coincide_con_faq_documentada,
)


async def identificar_base(version_esperada: str | None) -> list[str]:
    """
    Dice a qué base se está hablando antes de concluir nada sobre su contenido.

    No es ceremonia: en la máquina de desarrollo el puerto 5432 lo escuchan a la vez el
    PostgreSQL 17 nativo de Windows y el proxy de Docker, y quién atiende cada conexión
    no es determinista. Contar filas sin saber dónde es contar filas de cualquier parte.
    """
    fallos: list[str] = []
    pool = await get_pool()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT version(), current_database(), current_user")
            version, base, usuario = await cur.fetchone()

    version_corta = version.split()[1] if len(version.split()) > 1 else version
    print(f"  base      : {base} (usuario {usuario})")
    print(f"  servidor  : PostgreSQL {version_corta}")

    if version_esperada and not version_corta.startswith(version_esperada):
        fallos.append(
            f"servidor PostgreSQL {version_corta}, se esperaba {version_esperada}.x: "
            "se está hablando con una base distinta de la que se quiere verificar"
        )
    return fallos


async def verificar_tablas() -> list[str]:
    fallos: list[str] = []
    pool = await get_pool()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            for tabla in TABLAS_VECTORIALES:
                await cur.execute(
                    "SELECT to_regclass(%s) IS NOT NULL", (f"public.{tabla}",)
                )
                (existe,) = await cur.fetchone()
                if not existe:
                    print(f"  {tabla:<22} NO EXISTE")
                    fallos.append(f"la tabla {tabla} no existe: las migraciones no corrieron")
                    continue

                # Nombre de tabla interpolado a propósito: viene de una constante del
                # módulo, no de entrada externa, y un identificador no puede ir como
                # parámetro.
                await cur.execute(f"SELECT count(*) FROM {tabla}")  # noqa: S608
                (filas,) = await cur.fetchone()
                print(f"  {tabla:<22} {filas} filas")
                if filas == 0:
                    fallos.append(
                        f"la tabla {tabla} está vacía: el seed no corrió y el RAG "
                        "devolverá cero resultados sin un solo error (M4)"
                    )
    return fallos


async def verificar_camino_faq() -> list[str]:
    """
    Ejerce el pre-chequeo del orquestador con una pregunta tomada de la propia tabla.

    Verbatim y no parafraseada a propósito: lo que se comprueba acá es que el seed dejó
    los embeddings bien, no la calidad del umbral. Una pregunta copiada de la tabla debe
    medir ~100%; si mide bajo, los vectores almacenados no corresponden a su texto.
    """
    fallos: list[str] = []
    pool = await get_pool()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT question FROM faqs ORDER BY id LIMIT 1")
            fila = await cur.fetchone()

    if not fila:
        return ["no hay ninguna FAQ en la base: el camino de FAQ no se puede verificar"]

    pregunta = fila[0]
    print(f'  consulta  : "{pregunta}"')

    similitud = await _coincide_con_faq_documentada(pregunta)
    if similitud is None:
        # Sin el valor crudo no se sabe si faltó poco o si los embeddings están mal.
        resultados = await search_faqs(await get_embedding(pregunta), top_k=1)
        medido = f"{resultados[0]['similarity']:.3f}" if resultados else "sin resultados"
        print(f"  similitud : {medido} (por debajo de {FAQ_ROUTING_THRESHOLD})")
        fallos.append(
            f"una pregunta verbatim de la tabla faqs mide {medido} contra "
            f"el umbral {FAQ_ROUTING_THRESHOLD}: el pre-chequeo del orquestador no la "
            "enruta a FAQ, así que los embeddings almacenados no corresponden a su texto"
        )
    else:
        print(f"  similitud : {similitud:.3f} >= {FAQ_ROUTING_THRESHOLD} -> enruta a faq")

    return fallos


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--version-esperada",
        default=None,
        help="versión mayor de PostgreSQL que se espera (p. ej. 16 para pre-producción). "
             "Si no coincide, falla: es la guarda contra verificar la base equivocada.",
    )
    args = parser.parse_args()

    print("\n== IDENTIDAD DE LA BASE ==")
    fallos = await identificar_base(args.version_esperada)

    print("\n== TABLAS VECTORIALES ==")
    fallos += await verificar_tablas()

    print("\n== CAMINO DE FAQ (pre-chequeo del orquestador) ==")
    if any("faqs" in f for f in fallos):
        print("  omitido: la tabla faqs no está en condiciones")
    else:
        fallos += await verificar_camino_faq()

    print()
    if fallos:
        print(f"FALLA ({len(fallos)}):")
        for f in fallos:
            print(f"  - {f}")
        return 1

    print("OK: base identificada, las tres tablas pobladas y el camino de FAQ responde.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
