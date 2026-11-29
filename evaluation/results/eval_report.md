# Reporte de Evaluación — AI Incident Response System

Generado: 2026-11-29 12:08:08
Casos evaluados: 20 (válidos: 20, con error de API: 0)
Judge: activo (gpt-4o)

## Métricas duras — Classifier Agent

- Acierto de categoría: **19/20 (95.0%)**
- Acierto de prioridad: **19/20 (95.0%)**
- Cobertura promedio de causas clave esperadas: **41.2%**
- Casos con cobertura de causas >= 50%: **10/20**

### Desglose por categoría

| Categoría | Casos | Acierto categoría | Acierto prioridad |
|---|---|---|---|
| Error backend | 4 | 4/4 | 3/4 |
| Error frontend | 4 | 4/4 | 4/4 |
| Infraestructura | 4 | 3/4 | 4/4 |
| Redes | 4 | 4/4 | 4/4 |
| Seguridad | 4 | 4/4 | 4/4 |

## Métricas de calidad — Recommendation Agent (LLM-judge, escala 1-5)

- Relevancia: **5.00/5**
- Accionabilidad: **5.00/5**
- Fundamentacion: **4.70/5**
- Completitud: **5.00/5**
- **Promedio general: 4.92/5**

## Casos con fallas (revisar manualmente)

- **TC-03**: esperado categoría=Error backend/prioridad=Media → obtenido categoría=Error backend/prioridad=Media, cobertura_causas=0.0
- **TC-04**: esperado categoría=Error backend/prioridad=Baja → obtenido categoría=Error backend/prioridad=Media, cobertura_causas=0.25
- **TC-06**: esperado categoría=Error frontend/prioridad=Media → obtenido categoría=Error frontend/prioridad=Media, cobertura_causas=0.25
- **TC-07**: esperado categoría=Error frontend/prioridad=Media → obtenido categoría=Error frontend/prioridad=Media, cobertura_causas=0.25
- **TC-09**: esperado categoría=Infraestructura/prioridad=Alta → obtenido categoría=Infraestructura/prioridad=Alta, cobertura_causas=0.25
- **TC-11**: esperado categoría=Infraestructura/prioridad=Media → obtenido categoría=Error backend/prioridad=Media, cobertura_causas=0.75
- **TC-13**: esperado categoría=Redes/prioridad=Alta → obtenido categoría=Redes/prioridad=Alta, cobertura_causas=0.25
- **TC-14**: esperado categoría=Redes/prioridad=Media → obtenido categoría=Redes/prioridad=Media, cobertura_causas=0.25
- **TC-15**: esperado categoría=Redes/prioridad=Media → obtenido categoría=Redes/prioridad=Media, cobertura_causas=0.0
- **TC-17**: esperado categoría=Seguridad/prioridad=Alta → obtenido categoría=Seguridad/prioridad=Alta, cobertura_causas=0.0
- **TC-18**: esperado categoría=Seguridad/prioridad=Alta → obtenido categoría=Seguridad/prioridad=Alta, cobertura_causas=0.25

---
Ver detalle completo por caso en `eval_results.csv` (mismo directorio).