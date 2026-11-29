"""
Tests de `database/vector_db.py`, el único módulo de acceso a datos que no tenía
ninguna prueba (≈14% de cobertura) pese a sostener las tres tablas del RAG.

Qué se protege acá, que no puede ver ningún otro test de la suite: **el mapeo de
fila a diccionario**. Los tests de agentes y de tools parchean estas funciones y
devuelven diccionarios ya armados, así que dan por bueno el contrato en vez de
verificarlo. Si alguien agrega una columna al SELECT sin tocar el `for row in rows`,
los índices se corren y cada clave queda con el valor de la columna vecina: el
`similarity` pasa a ser un `metadata`, nada levanta excepción, y la degradación
aparece como "el RAG responde cualquier cosa".

También se fija el orden de los parámetros de las búsquedas. Las consultas repiten
el vector tres veces y el umbral va en medio; invertir dos de esos placeholders
filtraría por el valor equivocado sin fallar.

Se testea con un doble del pool y no contra Postgres porque lo que importa —qué SQL
se manda y cómo se traduce la respuesta— es determinista, y la suite tiene que
seguir siendo hermética.
"""
import json
import pytest
from unittest.mock import AsyncMock, patch

import database.vector_db as vdb


class PoolFalso:
    """Doble del pool asíncrono: `pool.connection()` es un context manager async."""

    def __init__(self, filas=None, revienta=False):
        self.filas = filas if filas is not None else []
        self.revienta = revienta
        self.ejecutadas = []

    def connection(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def execute(self, query, params=None):
        if self.revienta:
            raise RuntimeError("no hay conexión con la base")
        self.ejecutadas.append((query, params))
        cur = AsyncMock()
        cur.fetchall.return_value = self.filas
        cur.fetchone.return_value = self.filas[0] if self.filas else None
        return cur


def _parchear_pool(pool):
    return patch("database.vector_db.get_pool", new_callable=AsyncMock, return_value=pool)


EMBEDDING = [0.1, -0.25, 0.5]


# ─── Formato del vector ───────────────────────────────────────────────────────

def test_el_vector_se_serializa_en_el_formato_que_espera_pgvector():
    """pgvector parsea '[x1,x2,...]'. Con espacios o paréntesis el cast a ::vector falla."""
    assert vdb._vec([0.1, -0.25, 0.5]) == "[0.1,-0.25,0.5]"


def test_el_vector_vacio_no_produce_una_cadena_malformada():
    assert vdb._vec([]) == "[]"


# ─── Base de conocimiento ─────────────────────────────────────────────────────

async def test_la_busqueda_en_kb_mapea_cada_columna_a_su_clave():
    """
    El orden del SELECT es id, content, source, chunk_index, metadata, similarity.
    Este test es el que detecta que una columna nueva corra los índices.
    """
    fila = (7, "contenido del chunk", "runbook.pdf", 3, {"pagina": 2}, 0.91)
    pool = PoolFalso(filas=[fila])

    with _parchear_pool(pool):
        resultados = await vdb.search_knowledge_base(EMBEDDING)

    assert resultados == [{
        "id": 7,
        "content": "contenido del chunk",
        "source": "runbook.pdf",
        "chunk_index": 3,
        "metadata": {"pagina": 2},
        "similarity": 0.91,
    }]


async def test_la_similitud_de_kb_llega_como_float():
    """Postgres devuelve Decimal para la expresión de similitud; sin el cast,
    el formateo `:.0%` de las tools y las comparaciones con el umbral fallan."""
    from decimal import Decimal

    pool = PoolFalso(filas=[(1, "c", None, 0, {}, Decimal("0.8"))])
    with _parchear_pool(pool):
        resultados = await vdb.search_knowledge_base(EMBEDDING)

    assert isinstance(resultados[0]["similarity"], float)
    assert resultados[0]["similarity"] == 0.8


async def test_la_busqueda_en_kb_manda_el_umbral_y_el_limite_en_su_posicion():
    pool = PoolFalso()
    with _parchear_pool(pool):
        await vdb.search_knowledge_base(EMBEDDING, top_k=4, similarity_threshold=0.62)

    _, params = pool.ejecutadas[0]
    vec = vdb._vec(EMBEDDING)
    # Tres veces el vector (SELECT, WHERE, ORDER BY), con el umbral y el límite en medio y al final.
    assert params == (vec, vec, 0.62, vec, 4)


async def test_los_valores_por_defecto_de_la_busqueda_en_kb():
    pool = PoolFalso()
    with _parchear_pool(pool):
        await vdb.search_knowledge_base(EMBEDDING)

    _, params = pool.ejecutadas[0]
    assert params[2] == 0.40
    assert params[4] == 5


async def test_sin_filas_la_busqueda_en_kb_devuelve_lista_vacia():
    """Las tools distinguen "sin resultados" de un error: no debe levantar."""
    pool = PoolFalso(filas=[])
    with _parchear_pool(pool):
        assert await vdb.search_knowledge_base(EMBEDDING) == []


async def test_un_fallo_de_base_en_la_busqueda_de_kb_se_propaga():
    """Devolver [] en vez de propagar convertiría una base caída en "no hay documentos",
    y el agente respondería sin contexto sin que nadie se enterara."""
    pool = PoolFalso(revienta=True)
    with _parchear_pool(pool), pytest.raises(RuntimeError):
        await vdb.search_knowledge_base(EMBEDDING)


async def test_guardar_un_chunk_devuelve_el_id_de_la_fila():
    pool = PoolFalso(filas=[(123,)])
    with _parchear_pool(pool):
        nuevo_id = await vdb.store_document_chunk(
            "texto", EMBEDDING, source="manual.pdf", chunk_index=2, metadata={"k": "v"}
        )

    assert nuevo_id == 123
    _, params = pool.ejecutadas[0]
    assert params[0] == "texto"
    assert params[1] == "manual.pdf"
    assert params[2] == 2
    assert params[3] == vdb._vec(EMBEDDING)
    assert json.loads(params[4]) == {"k": "v"}


async def test_un_chunk_sin_metadata_guarda_un_json_vacio_y_no_null():
    """La columna es jsonb con cast explícito: un None rompería el `::jsonb`."""
    pool = PoolFalso(filas=[(1,)])
    with _parchear_pool(pool):
        await vdb.store_document_chunk("texto", EMBEDDING)

    _, params = pool.ejecutadas[0]
    assert params[4] == "{}"


# ─── Incidentes históricos ────────────────────────────────────────────────────

async def test_la_busqueda_de_incidentes_mapea_cada_columna_a_su_clave():
    fila = (9, "El backend devuelve 500", "Error backend", "Alta", "Se reinició el pool", 0.77)
    pool = PoolFalso(filas=[fila])

    with _parchear_pool(pool):
        resultados = await vdb.search_similar_incidents(EMBEDDING)

    assert resultados == [{
        "id": 9,
        "description": "El backend devuelve 500",
        "category": "Error backend",
        "priority": "Alta",
        "resolution": "Se reinició el pool",
        "similarity": 0.77,
    }]


async def test_la_busqueda_de_incidentes_respeta_su_limite_por_defecto():
    """top_k=3 y no 5: el historial entra completo en el prompt de recomendación."""
    pool = PoolFalso()
    with _parchear_pool(pool):
        await vdb.search_similar_incidents(EMBEDDING)

    _, params = pool.ejecutadas[0]
    assert params[2] == 0.40
    assert params[4] == 3


async def test_guardar_un_incidente_devuelve_el_id_y_manda_la_ficha_completa():
    pool = PoolFalso(filas=[(55,)])
    with _parchear_pool(pool):
        nuevo_id = await vdb.store_incident_embedding(
            "Caída de red en la sede norte", "Redes", "Media", "Se reemplazó el switch", EMBEDDING
        )

    assert nuevo_id == 55
    _, params = pool.ejecutadas[0]
    assert params == (
        "Caída de red en la sede norte", "Redes", "Media",
        "Se reemplazó el switch", vdb._vec(EMBEDDING),
    )


async def test_un_fallo_al_guardar_un_incidente_se_propaga():
    pool = PoolFalso(revienta=True)
    with _parchear_pool(pool), pytest.raises(RuntimeError):
        await vdb.store_incident_embedding("d", "Redes", "Baja", "r", EMBEDDING)


# ─── FAQs ─────────────────────────────────────────────────────────────────────

async def test_la_busqueda_de_faqs_mapea_cada_columna_a_su_clave():
    """
    Acá el mapeo es crítico de forma particular: `faq_agent` devuelve `answer` tal cual
    al usuario cuando `similarity` supera el umbral alto. Un corrimiento de índices
    publicaría la pregunta como si fuera la respuesta.
    """
    fila = (4, "¿Cómo pido una VPN?", "Abre un ticket en el portal", "Accesos", {"origen": "faqs.md"}, 0.98)
    pool = PoolFalso(filas=[fila])

    with _parchear_pool(pool):
        resultados = await vdb.search_faqs(EMBEDDING)

    assert resultados == [{
        "id": 4,
        "question": "¿Cómo pido una VPN?",
        "answer": "Abre un ticket en el portal",
        "category": "Accesos",
        "metadata": {"origen": "faqs.md"},
        "similarity": 0.98,
    }]


async def test_la_busqueda_de_faqs_conserva_el_orden_que_da_la_base():
    """El agente lee `results[0]` como el mejor candidato: el ORDER BY manda y
    el mapeo no debe reordenar nada."""
    filas = [
        (1, "p1", "r1", "c", {}, 0.95),
        (2, "p2", "r2", "c", {}, 0.80),
        (3, "p3", "r3", "c", {}, 0.55),
    ]
    pool = PoolFalso(filas=filas)
    with _parchear_pool(pool):
        resultados = await vdb.search_faqs(EMBEDDING)

    assert [r["similarity"] for r in resultados] == [0.95, 0.80, 0.55]
    assert resultados[0]["answer"] == "r1"


async def test_guardar_una_faq_devuelve_el_id_y_serializa_su_metadata():
    pool = PoolFalso(filas=[(31,)])
    with _parchear_pool(pool):
        nuevo_id = await vdb.store_faq(
            "¿Cómo pido una VPN?", "Abre un ticket", "Accesos", EMBEDDING, metadata={"seccion": "Accesos"}
        )

    assert nuevo_id == 31
    _, params = pool.ejecutadas[0]
    assert params[0] == "¿Cómo pido una VPN?"
    assert params[1] == "Abre un ticket"
    assert params[2] == "Accesos"
    assert params[3] == vdb._vec(EMBEDDING)
    assert json.loads(params[4]) == {"seccion": "Accesos"}


async def test_una_faq_sin_metadata_guarda_un_json_vacio():
    pool = PoolFalso(filas=[(1,)])
    with _parchear_pool(pool):
        await vdb.store_faq("p", "r", "c", EMBEDDING)

    _, params = pool.ejecutadas[0]
    assert params[4] == "{}"


# ─── Inicialización del esquema ───────────────────────────────────────────────

async def test_la_inicializacion_ejecuta_los_dos_esquemas_sin_sentencias_vacias():
    """
    Lee los `.sql` reales del repo. Si `faq_schema.sql` dejara de traer su propio
    `CREATE EXTENSION vector`, este camino quedaría dependiendo del orden de los
    archivos, que es justo lo que `scripts/migrate.py` no garantiza entre fuentes.
    """
    pool = PoolFalso()
    with _parchear_pool(pool):
        await vdb.initialize_vector_tables()

    sentencias = [q.strip() for q, _ in pool.ejecutadas]
    assert sentencias, "no se ejecutó ninguna sentencia"
    assert all(sentencias), "se mandó una sentencia vacía al dividir por ';'"

    todo = " ".join(sentencias).lower()
    for tabla in ("knowledge_base", "incident_embeddings", "faqs"):
        assert tabla in todo
    assert "create extension" in todo


async def test_un_fallo_al_inicializar_el_esquema_se_propaga():
    """El lifespan tiene que poder fallar el arranque: un error tragado acá dejaría
    la app arriba con tablas que no existen."""
    pool = PoolFalso(revienta=True)
    with _parchear_pool(pool), pytest.raises(RuntimeError):
        await vdb.initialize_vector_tables()
