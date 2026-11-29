"""
Identidad de la versión que produjo un diagnóstico.

Cada incidente registrado guarda el modelo y un hash de los prompts vigentes. Sin eso,
cambiar un prompt deja los registros viejos y nuevos mezclados en la misma tabla y no hay
forma de saber cuál produjo qué: justo el dato que haría falta para comparar calidad entre
versiones sobre datos reales en vez de sobre un dataset de 30 casos.

El hash es de los **archivos**, no de la versión de git: los prompts se leen de disco en
cada invocación, así que un prompt editado sin commitear produce un diagnóstico distinto
y el hash lo refleja. Un `git rev-parse` no lo haría.
"""
import hashlib
from pathlib import Path

DIR_PROMPTS = Path(__file__).parent.parent / "prompt"

_cache: str | None = None


def version_de_prompts() -> str:
    """
    12 hex del SHA-256 del contenido de todos los `prompt/*.md`, en orden alfabético.

    Se calcula una sola vez por proceso: los prompts se releen en cada invocación, pero
    hashear cinco archivos por request sería pagar I/O para obtener casi siempre lo mismo.
    El precio de cachearlo es que editar un prompt con el servidor levantado deja el hash
    viejo hasta reiniciar — aceptable, porque en producción la imagen es inmutable.
    """
    global _cache
    if _cache is not None:
        return _cache

    h = hashlib.sha256()
    for archivo in sorted(DIR_PROMPTS.glob("*.md")):
        h.update(archivo.name.encode("utf-8"))
        h.update(archivo.read_bytes())
    _cache = h.hexdigest()[:12]
    return _cache
