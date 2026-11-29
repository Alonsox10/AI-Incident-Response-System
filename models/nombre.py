"""
El nombre del modelo, en un módulo propio y minúsculo a propósito.

`tools/incidente_tools.py` necesita guardarlo en cada incidente registrado, pero importar
`models/llm.py` desde ahí crearía un ciclo: `models/llm.py` importa las tools para
bindearlas. Un `str` no tiene dependencias, así que vive aparte y lo leen los dos.
"""
NOMBRE_MODELO = "gpt-4o-mini"
