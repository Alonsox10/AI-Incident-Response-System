"""
Tests de la replicación de incidentes en la base espejo (2026-12-06).

El dueño del repo pidió que cada incidente se guarde **también** en un Postgres en Docker,
sin dejar de escribirlo en el nativo que tiene el histórico. Lo que estos tests sostienen
es lo que hace que esa copia sea segura de tener:

1. **Sin `POSTGRES_URL_ESPEJO` no existe el espejo.** Ni un pool de más, ni una llamada de
   más. Es lo que mantiene la suite hermética y el resto de los entornos como estaban.
2. **La principal manda.** Si el espejo falla, el incidente queda registrado igual y el
   usuario recibe su diagnóstico; el fallo se reporta, no se esconde.
3. **El espejo se escribe después de la principal.** Al revés, una caída de la principal
   dejaría en el espejo filas que no existen en la base autoritativa.
4. **Las dos escrituras usan las mismas columnas y los mismos valores**, y el espejo
   guarda la fila con el **id de la principal**. Con ids independientes las dos bases
   dejan de ser comparables y `scripts/copiar_al_espejo.py` —que repone filas con
   `ON CONFLICT (id) DO NOTHING`— saltaría una fila creyendo que ya está cuando ese id lo
   ocupa otro incidente.
"""
from unittest.mock import AsyncMock, patch

from tools.incidente_tools import (
    COLUMNAS_INCIDENTE,
    INSERT_INCIDENTE,
    INSERT_INCIDENTE_ESPEJO,
    registrar_incidente,
)


class PoolFalso:
    """Doble de pool que registra lo ejecutado. `connection()` acepta `timeout`
    porque el camino del espejo se lo pasa explícitamente."""

    def __init__(self, id_devuelto=1, revienta=False, bitacora=None, nombre="pool"):
        self.ejecutadas = []
        self.id_devuelto = id_devuelto
        self.revienta = revienta
        self.bitacora = bitacora
        self.nombre = nombre

    def connection(self, timeout=None):
        self.timeout_pedido = timeout
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def execute(self, query, params=None):
        if self.revienta:
            raise RuntimeError("la base espejo no responde")
        self.ejecutadas.append((query, params))
        if self.bitacora is not None:
            self.bitacora.append(self.nombre)
        cur = AsyncMock()
        cur.fetchone = AsyncMock(return_value=(self.id_devuelto,))
        return cur


DATOS = dict(
    title="El backend devuelve 500",
    description="El backend devuelve 500 en todas las rutas desde hace veinte minutos.",
    category="Error backend",
    priority="Alta",
    possible_causes=["Pool agotado"],
    recommendations="1. Revisar logs.",
    session_id="conv-abc123",
)


async def test_sin_variable_de_entorno_no_se_toca_el_espejo():
    principal = PoolFalso(id_devuelto=100)
    espejo = AsyncMock()

    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=principal), \
         patch("tools.incidente_tools.espejo_configurado", return_value=False), \
         patch("tools.incidente_tools.get_pool_espejo", espejo):
        resultado = await registrar_incidente(**DATOS)

    assert resultado["status"] == "success"
    assert resultado["espejo"] == "desactivado"
    # Lo que importa: ni se pidió el pool. Sin esto, un entorno sin espejo pagaría el
    # intento de conexión (y su timeout) en cada incidente.
    espejo.assert_not_awaited()


async def test_con_espejo_se_escriben_los_mismos_valores_con_el_id_de_la_principal():
    principal = PoolFalso(id_devuelto=100)
    espejo = PoolFalso(id_devuelto=7)

    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=principal),          patch("tools.incidente_tools.espejo_configurado", return_value=True),          patch("tools.incidente_tools.get_pool_espejo", new_callable=AsyncMock, return_value=espejo):
        resultado = await registrar_incidente(**DATOS)

    assert resultado == {
        "status": "success",
        "id": 100,          # el id que se devuelve es el de la base autoritativa
        "espejo": "ok",
        "message": "Incidente registrado correctamente",
    }

    query_principal, params_principal = principal.ejecutadas[0]
    query_espejo, params_espejo = espejo.ejecutadas[0]
    assert query_principal == INSERT_INCIDENTE
    assert query_espejo == INSERT_INCIDENTE_ESPEJO

    # El espejo recibe exactamente lo mismo, precedido por el id de la principal.
    assert params_espejo == (100, *params_principal)

    # Las dos sentencias se construyen de la misma lista de columnas, asi que agregar una
    # columna a mano en una sola deja de ser posible sin que esto falle.
    for columna in COLUMNAS_INCIDENTE:
        assert columna in query_principal
        assert columna in query_espejo
    assert "ON CONFLICT (id) DO NOTHING" in query_espejo


async def test_sin_id_de_la_principal_no_se_replica():
    """
    Si el `RETURNING id` no devolviera nada, replicar con la secuencia del espejo crearia
    una fila con un id que no corresponde a ningun incidente de la base autoritativa.
    """
    principal = PoolFalso(id_devuelto=None)
    espejo = PoolFalso()

    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=principal),          patch("tools.incidente_tools.espejo_configurado", return_value=True),          patch("tools.incidente_tools.get_pool_espejo", new_callable=AsyncMock, return_value=espejo):
        resultado = await registrar_incidente(**DATOS)

    assert resultado["espejo"] == "error"
    assert espejo.ejecutadas == []


async def test_un_fallo_del_espejo_no_pierde_el_incidente():
    principal = PoolFalso(id_devuelto=100)
    espejo = PoolFalso(revienta=True)

    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=principal), \
         patch("tools.incidente_tools.espejo_configurado", return_value=True), \
         patch("tools.incidente_tools.get_pool_espejo", new_callable=AsyncMock, return_value=espejo):
        resultado = await registrar_incidente(**DATOS)

    # El diagnóstico ya estaba listo para el usuario: perder la copia es molesto, perder
    # el incidente no es aceptable.
    assert resultado["status"] == "success"
    assert resultado["id"] == 100
    assert resultado["espejo"] == "error"
    assert len(principal.ejecutadas) == 1


async def test_un_espejo_inalcanzable_tampoco_pierde_el_incidente():
    """Distinto del anterior: acá falla al **obtener** el pool, no al ejecutar."""
    principal = PoolFalso(id_devuelto=100)

    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=principal), \
         patch("tools.incidente_tools.espejo_configurado", return_value=True), \
         patch("tools.incidente_tools.get_pool_espejo", new_callable=AsyncMock,
               side_effect=TimeoutError("pool initialization incomplete after 2 sec")):
        resultado = await registrar_incidente(**DATOS)

    assert resultado["status"] == "success"
    assert resultado["espejo"] == "error"


async def test_el_espejo_se_escribe_despues_de_la_principal():
    orden: list[str] = []
    principal = PoolFalso(id_devuelto=100, bitacora=orden, nombre="principal")
    espejo = PoolFalso(id_devuelto=7, bitacora=orden, nombre="espejo")

    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=principal), \
         patch("tools.incidente_tools.espejo_configurado", return_value=True), \
         patch("tools.incidente_tools.get_pool_espejo", new_callable=AsyncMock, return_value=espejo):
        await registrar_incidente(**DATOS)

    assert orden == ["principal", "espejo"]


async def test_la_conexion_del_espejo_lleva_timeout_explicito():
    """
    Sin `timeout`, esperar una conexión del pool usa el default de psycopg_pool (30 s).
    Medido con el espejo caído: el registro pasaba de 0,1 s a 10 s por el timeout de
    conexión, al final de un workflow que el usuario ya estaba esperando.
    """
    principal = PoolFalso(id_devuelto=100)
    espejo = PoolFalso(id_devuelto=7)

    with patch("tools.incidente_tools.get_pool", new_callable=AsyncMock, return_value=principal), \
         patch("tools.incidente_tools.espejo_configurado", return_value=True), \
         patch("tools.incidente_tools.get_pool_espejo", new_callable=AsyncMock, return_value=espejo):
        await registrar_incidente(**DATOS)

    assert espejo.timeout_pedido is not None
    assert espejo.timeout_pedido <= 5
