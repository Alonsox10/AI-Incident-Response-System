"""
Calibración de los umbrales del camino de FAQ.

Las otras dos evaluaciones miran el resultado: `run_eval.py` la calidad del contenido y
`run_flow_eval.py` el recorrido del grafo. Ninguna mira el **margen**: una corrida de
flujo puede dar 100% con un síntoma activo a 0.849 de similitud —a un milésimo de que el
pre-chequeo lo secuestre— y nada lo delata.

Este script mide esa distancia. Agrupa consultas por lo que son (pregunta documentada
textual, parafraseo, síntoma activo del mismo tema, consulta fuera de dominio), calcula
la similitud real de cada una contra la tabla `faqs` y verifica dos cosas:

1. Que cada caso caiga del lado que le corresponde de su umbral.
2. Que entre el grupo que debe superar el routing y el que no quede una **banda vacía**,
   y que 0.85 esté dentro de ella. Esa banda es la medida de cuánto margen hay.

Correrlo antes y después de editar `docs/knowledge/faqs.md`: ese archivo mueve las
similitudes de todo el sistema y es el cambio que puede desalinear los umbrales sin que
ningún test falle.

Requiere Postgres con la tabla `faqs` poblada (`python seed.py`) y `OPENAI_API_KEY`
(un embedding por caso, ~23 llamadas baratas). No necesita el servidor levantado.

Uso:
    python evaluation/run_faq_thresholds.py
    python evaluation/run_faq_thresholds.py --json evaluation/results/umbrales.json
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv

load_dotenv(override=True)

from database.db import cerrar_pool
from database.vector_db import search_faqs
from service.embedding_service import get_embedding

BASE_DIR = Path(__file__).parent
DATASET = BASE_DIR / "umbrales_faq.json"

# Se consulta con umbral 0 para ver la similitud **cruda**: con el umbral de producción
# (0.40) los casos fuera de dominio no devolverían fila y no se podría medir a qué
# distancia quedaron de entrar.
SIN_UMBRAL = 0.0


def regla_de(grupo: str, sim: float, umbrales: dict) -> tuple[bool, str]:
    """Si la similitud medida respeta la regla del grupo, y contra qué umbral."""
    routing = umbrales["FAQ_ROUTING_THRESHOLD"]
    vectorial = umbrales["similarity_threshold_vectorial"]

    if grupo == "verbatim":
        return sim >= routing, f">= {routing} (routing)"
    if grupo == "parafraseo_faq":
        return vectorial <= sim < routing, f"[{vectorial}, {routing})"
    if grupo == "sintoma_activo":
        return sim < routing, f"< {routing} (routing)"
    if grupo == "fuera_de_dominio":
        return sim < vectorial, f"< {vectorial} (vectorial)"
    raise ValueError(f"Grupo desconocido en el dataset: {grupo}")


async def medir(casos: list[dict], umbrales: dict) -> list[dict]:
    filas = []
    for i, caso in enumerate(casos, 1):
        embedding = await get_embedding(caso["user_input"])
        resultados = await search_faqs(embedding, top_k=1, similarity_threshold=SIN_UMBRAL)
        sim = resultados[0]["similarity"] if resultados else 0.0
        faq_id = resultados[0]["id"] if resultados else None
        cumple, regla = regla_de(caso["grupo"], sim, umbrales)

        # Para los grupos que apuntan a una FAQ concreta, que sea **esa** y no otra:
        # una similitud alta contra la FAQ equivocada responde con el procedimiento de
        # otro problema, que es peor que no responder.
        faq_ok = True
        if caso.get("faq_esperada") is not None:
            faq_ok = faq_id == caso["faq_esperada"]

        filas.append({
            "id": caso["id"],
            "grupo": caso["grupo"],
            "user_input": caso["user_input"],
            "similitud": round(sim, 4),
            "faq_id": faq_id,
            "faq_esperada": caso.get("faq_esperada"),
            "faq_correcta": faq_ok,
            "regla": regla,
            "cumple": cumple and faq_ok,
        })
        estado = "OK  " if filas[-1]["cumple"] else "FALLA"
        print(f"[{i:2}/{len(casos)}] {estado} {caso['id']} {caso['grupo']:17} sim={sim:.3f} {regla}")
    return filas


def resumen(filas: list[dict], umbrales: dict) -> dict:
    routing = umbrales["FAQ_ROUTING_THRESHOLD"]
    alta_conf = umbrales["FAQ_HIGH_CONFIDENCE_THRESHOLD"]

    por_grupo = {}
    for fila in filas:
        por_grupo.setdefault(fila["grupo"], []).append(fila["similitud"])

    print("\n" + "=" * 70)
    print("  Distribución por grupo")
    print("-" * 70)
    print(f"  {'grupo':18} {'n':>3} {'mín':>7} {'media':>7} {'máx':>7}")
    for grupo, sims in por_grupo.items():
        print(f"  {grupo:18} {len(sims):>3} {min(sims):>7.3f} "
              f"{sum(sims)/len(sims):>7.3f} {max(sims):>7.3f}")

    # Dos márgenes, y no valen lo mismo:
    #
    # - El de `sintoma_activo` es el margen de **seguridad**. Si uno de esos supera el
    #   routing, un incidente real se responde con un procedimiento genérico y no se
    #   registra. Es el fallo que el pre-chequeo podría causar y hay que vigilar.
    # - El de `parafraseo_faq` es el margen de **criterio**. Si un parafraseo lo supera,
    #   va a FAQ sin pasar por el LLM: termina en el agente correcto igual, solo se
    #   pierde el juicio del orquestador. Molesta, no rompe.
    techo_sintomas = max(por_grupo.get("sintoma_activo", [0.0]))
    techo_parafraseos = max(por_grupo.get("parafraseo_faq", [0.0]))
    techo_no_documentado = max(techo_sintomas, techo_parafraseos)
    piso_documentado = min(por_grupo.get("verbatim", [1.0]))
    banda = piso_documentado - techo_no_documentado

    print("-" * 70)
    print(f"  Piso de lo documentado textual:        {piso_documentado:.3f}")
    print(f"  Techo de los sintomas activos:         {techo_sintomas:.3f}  "
          f"margen de SEGURIDAD al routing: {routing - techo_sintomas:+.3f}")
    print(f"  Techo de los parafraseos:              {techo_parafraseos:.3f}  "
          f"margen de criterio al routing:  {routing - techo_parafraseos:+.3f}")
    print(f"  Banda vacía bajo el piso documentado:  {banda:+.3f}")
    print(f"  FAQ_ROUTING_THRESHOLD = {routing} "
          f"{'dentro de la banda' if techo_no_documentado < routing <= piso_documentado else 'FUERA DE LA BANDA'}")

    # El segundo umbral decide si el agente de FAQ contesta la respuesta guardada tal
    # cual o la sintetiza con el LLM. No es un chequeo duro: es la foto de cómo se
    # reparten los parafraseos, que es lo que ese umbral regula.
    parafraseos = por_grupo.get("parafraseo_faq", [])
    directos = [s for s in parafraseos if s >= alta_conf]
    print("-" * 70)
    print(f"  FAQ_HIGH_CONFIDENCE_THRESHOLD = {alta_conf}: de {len(parafraseos)} parafraseos, "
          f"{len(directos)} se responderían con la respuesta guardada y "
          f"{len(parafraseos) - len(directos)} pasando por el LLM")

    fallos = [f for f in filas if not f["cumple"]]
    print("=" * 70)
    if fallos:
        print(f"  {len(fallos)} caso(s) fuera de su banda:")
        for f in fallos:
            motivo = (f"FAQ {f['faq_id']} en vez de {f['faq_esperada']}"
                      if not f["faq_correcta"] else f"sim={f['similitud']:.3f} no cumple {f['regla']}")
            print(f"    {f['id']} [{f['grupo']}] {motivo}")
            print(f"       {f['user_input'][:80]}")
    else:
        print(f"  {len(filas)}/{len(filas)} casos en su banda. Umbrales alineados.")
    print("=" * 70)

    return {
        "por_grupo": {g: {"n": len(s), "min": min(s), "media": sum(s)/len(s), "max": max(s)}
                      for g, s in por_grupo.items()},
        "techo_sintomas": techo_sintomas,
        "techo_parafraseos": techo_parafraseos,
        "techo_no_documentado": techo_no_documentado,
        "margen_seguridad": routing - techo_sintomas,
        "piso_documentado": piso_documentado,
        "banda": banda,
        "routing_en_banda": techo_no_documentado < routing <= piso_documentado,
        "fallos": [f["id"] for f in fallos],
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", default=str(DATASET))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--json", default=None, help="Guarda el detalle medido en este archivo")
    args = parser.parse_args()

    datos = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    umbrales = datos["umbrales_vigentes"]
    casos = datos["cases"][: args.limit] if args.limit else datos["cases"]

    print(f"Midiendo {len(casos)} casos contra la tabla faqs\n")
    try:
        filas = await medir(casos, umbrales)
    finally:
        await cerrar_pool()

    agregado = resumen(filas, umbrales)

    if args.json:
        destino = Path(args.json)
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(
            json.dumps({"umbrales": umbrales, "resumen": agregado, "casos": filas},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\nDetalle -> {destino}")

    return 0 if not agregado["fallos"] and agregado["routing_en_banda"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
