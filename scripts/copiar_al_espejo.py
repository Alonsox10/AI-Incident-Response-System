"""
Copia los incidentes históricos de la base principal a la base espejo.

La replicación de `registrar_incidente` solo alcanza a los incidentes nuevos: el espejo
arranca vacío y no sabe nada de lo que se registró antes de encenderlo. Este script cubre
esa diferencia, una vez.

    python scripts/copiar_al_espejo.py --simular    # dice qué haría, sin escribir
    python scripts/copiar_al_espejo.py

Es **idempotente**: inserta con el `id` original y `ON CONFLICT (id) DO NOTHING`, así que
volver a correrlo no duplica nada y sirve para reponer filas que se hayan perdido por un
fallo de replicación (los que `registrar_incidente` loguea como `[DB-ESPEJO]`).

**Conserva los `id` y los `created_at` a propósito.** Renumerar haría imposible responder
"qué fila falta en el espejo" comparando las dos bases, y un `created_at` nuevo convertiría
el histórico en un montón de incidentes ocurridos hoy. Al terminar, la secuencia del espejo
se adelanta a `max(id)` para que las filas que lleguen después no choquen con las copiadas.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import database.db  # noqa: F401  — fija la política de event loop de Windows al importarse
from database.db import cerrar_pool, espejo_configurado, get_pool, get_pool_espejo

COLUMNAS = (
    "id", "session_id", "title", "description", "category", "priority",
    "created_at", "possible_causes", "recommendations", "modelo", "version_prompts",
)

LOTE = 200

INSERT = f"""
INSERT INTO incidents ({", ".join(COLUMNAS)})
VALUES ({", ".join(["%s"] * len(COLUMNAS))})
ON CONFLICT (id) DO NOTHING
"""


async def _resumen(conexion) -> tuple[int, int | None]:
    cur = await conexion.execute("SELECT count(*), max(id) FROM incidents")
    return await cur.fetchone()


async def main() -> int:
    """Envoltorio: los pools se cierran dentro de este mismo event loop.

    Cerrarlos desde un `finally` a nivel de módulo con otro `asyncio.run()` falla con
    "The future belongs to a different loop": los pools quedaron ligados al loop que ya
    terminó.
    """
    try:
        return await _copiar()
    finally:
        await cerrar_pool()


async def _copiar() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simular", action="store_true", help="No escribe nada.")
    args = parser.parse_args()

    if not espejo_configurado():
        print("No hay POSTGRES_URL_ESPEJO configurada: no hay espejo a donde copiar.")
        return 1

    principal = await get_pool()
    espejo = await get_pool_espejo()

    async with principal.connection() as c_pri, espejo.connection() as c_esp:
        # Identidad de las dos bases antes de mover un solo dato: con dos Postgres en esta
        # máquina, copiar "de localhost a localhost" sin mirar es cómo se duplica una tabla
        # sobre sí misma.
        for etiqueta, conexion in (("principal", c_pri), ("espejo", c_esp)):
            cur = await conexion.execute(
                "SELECT current_database(), current_setting('server_version')"
            )
            base, version = await cur.fetchone()
            filas, maximo = await _resumen(conexion)
            print(f"  {etiqueta:<10} {base} (PostgreSQL {version.split()[0]}) "
                  f"| {filas} filas | max(id)={maximo}")

        cur = await c_pri.execute(
            f"SELECT {', '.join(COLUMNAS)} FROM incidents ORDER BY id"
        )
        origen = await cur.fetchall()
        print(f"\n  a copiar: {len(origen)} filas")

        if args.simular:
            print("  (--simular: no se escribió nada)")
            return 0

        copiadas = 0
        for i in range(0, len(origen), LOTE):
            lote = origen[i:i + LOTE]
            await c_esp.cursor().executemany(INSERT, lote)
            copiadas += len(lote)
            print(f"    {copiadas}/{len(origen)}")

        # Sin esto, el primer incidente que llegue al espejo intentaría el id 1 y chocaría
        # con una fila copiada.
        await c_esp.execute(
            "SELECT setval(pg_get_serial_sequence('incidents','id'), "
            "GREATEST((SELECT max(id) FROM incidents), 1))"
        )

        print("\n  verificación:")
        f_pri, m_pri = await _resumen(c_pri)
        f_esp, m_esp = await _resumen(c_esp)
        print(f"    principal {f_pri} filas, max(id)={m_pri}")
        print(f"    espejo    {f_esp} filas, max(id)={m_esp}")

        # Comparación por contenido, no solo por conteo: dos tablas con la misma cantidad
        # de filas pueden no tener las mismas filas.
        huella = ("SELECT md5(string_agg(id || '|' || coalesce(title,'') || '|' || "
                  "coalesce(category,'') || '|' || coalesce(created_at::text,''), ',' "
                  "ORDER BY id)) FROM incidents")
        cur = await c_pri.execute(huella)
        h_pri = (await cur.fetchone())[0]
        cur = await c_esp.execute(huella)
        h_esp = (await cur.fetchone())[0]
        print(f"    huella principal {h_pri}")
        print(f"    huella espejo    {h_esp}")

        if (f_pri, h_pri) != (f_esp, h_esp):
            print("\n  LAS DOS BASES NO COINCIDEN")
            return 1

    print("\n  OK: el espejo es una copia exacta del histórico.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
