# Anexo C — Bitácora Detallada de Desarrollo (Contraste Carta Gantt vs. Ejecución Real) y Resultados Cuantitativos

Este anexo consolida la **trazabilidad histórica verificable** del desarrollo —contrastando la Carta Gantt original (`docs/images/carta_gantt_original.png`) contra las fechas reales registradas en los archivos fuente, respaldos en caliente (`backups/`), clonación de Snowstorm y marcas temporales de `retroalimentacion.db`— junto con las tablas completas de resultados experimentales.

---

## C.1 Contraste Consolidado: Planificación Carta Gantt vs. Ejecución Real

![Contraste Carta Gantt vs Bitácora Real](images/fig4_gantt_vs_bitacora.png)

| Fase Gantt | Actividad Planificada | Periodo Planificado (Gantt) | Periodo Real Verificado | Estado | Contraste, Desviaciones y Valor Agregado |
|---|---|---|---|---|---|
| **1. Infraestructura y FHIR** | Despliegue servidor SNOMED | 15/08 – 30/09 | **01/09 – 27/10** | Cumplido (100%) | Clonación de `IHTSDO/snowstorm` el `01/09`; optimización de heap Docker (`Elastic 3,5 GB` / `Snowstorm 3 GB`) e ingesta RF2 Intl + ES automatizada (`importar_snomed.py`) el `27/10`. Desfase de 4 semanas por afinamiento de RAM en estación local. |
| **1. Infraestructura y FHIR** | Conectividad API HL7 FHIR | 15/09 – 15/10 | **08/10 – 11/12** | **Superado (100%+)** | Conectividad FHIR R4 (`$expand`/`$lookup` + respaldo `tx.fhir.org` y Ontoserver) operativa en octubre; **ampliada el `11/12`** con motor completo **HL7 FHIR R4 IPS (v2.0.1 / HL7 Chile Core)** en `fhir_ips.py` (53/53 Bundles válidos, 1.010 recursos). |
| **1. Infraestructura y FHIR** | Motor predictivo (Typeahead) | 15/08 – 30/10 *(barra 15/09–30/10)* | **08/10 – 26/11** | Cumplido (100%) | Implementado en `normalizador_snomed.py` (3.856 líneas) como cascada híbrida de 5 niveles con autocompletado en vivo y catálogo clínico verificado. |
| **2. Agente IA y Mapeo** | Definir agente IA y entrenamiento | 01/10 – 30/10 | **08/10 – 10/12** | **Superado (100%+)** | Evolucionó a **arquitectura dual** con Pydantic (`schemas.py`, `agente_clinico.py`): Agente Triage + Agente Médico (órdenes + receta), Ollama 3B/4B en 4 GB VRAM (`gestor_modelos.py`), failover Gemini y aprendizaje continuo *Dynamic Few-Shot* (`persistencia_aprendizaje.py`, `11/11`). |
| **2. Agente IA y Mapeo** | Mapeo semántico vectorial | 01/10 – 30/10 | **08/10 – 26/11** | **Pivoteado y Superado** | Pivote arquitectónico documentado: se reemplazó RoBERTa + SapBERT/FAISS (saturaba 4 GB VRAM) por SLMs cuantizados + extractor NLP clínico local + índice invertido Elasticsearch + **Doble Barrera terminológica al cierre** (`verificador_turno_snomed.py`). |
| **3. PoC y Transferencia** | Desarrollo App de prueba (PoC) | 08/10 – 08/11 | **08/10 – 27/11** *(refin. 11/12)* | **Superado (100%+)** | Trascendió una PoC básica: SPA de 20.777 líneas, servidor concurrente `:8000` (59 rutas), RBAC de 6 roles (`gestion_seguridad.py`, `13/11`), mapa de 8 boxes Drag & Drop (`gestion_boxes_urgencia.py`), semáforo inalterable, auditoría inmutable (`auditoria_turno.py`, `12/11`), backups calientes (`09/11`) y **túnel HTTPS Cloudflare** (`26/11`). |
| **3. PoC y Transferencia** | Módulo dictado por voz y extracción por cámara | 26/10 – 25/11 | **25/11 – 10/12** | Cumplido (100%) | **Cámara multimodal** (`digitalizador_fichas_camara.py`) cerrada el **`25/11`** (en fecha meta); túnel HTTPS habilitador de cámara/micrófono móvil el **`26/11`**; **dictado clínico por voz y normalizador ASR** (`normalizador_voz_clinica.py`) cerrado el **`10/12`** (+15 días respecto a meta inicial). |
| **4. Viabilidad y Evaluación** | Evaluación latencia y precisión | 01/11 – 08/12 | **04/11 – 11/12** | Cumplido (100% entorno operativo) | Telemetría real (`historial_fichas`, 99,21% mapeo, mediana 426 ms), 95/95 verificaciones doble barrera (99,96% similitud), 53/53 Bundles IPS (0,45 ms/bundle), benchmark voz (1,4–25,5 ms), auditorías HTML/CSS/JS/Python y 235 eventos auditados. |
| **4. Viabilidad y Evaluación** | Redacción final de tesis y Repositorio GitHub | 01/11 – 08/12 | **13/11 – 14/12** | Cumplido (100%) | Hito de avance en noviembre 2026; consolidación de Guía de Implementación GitHub, anexos técnicos, figuras verificadas e informe final mejorado (≤ 8 páginas) el `14/12/2026`. |

---

## C.2 Bitácora Cronológica Detallada de Hitos Técnicos

| Fecha | Hito / Cambio Periódico Realizado | Evidencia Técnica Verificable |
|---|---|---|
| **01/09/2026** | Despliegue base de repositorio SNOMED Snowstorm y documentación FHIR/Docker. | Directorio `snowstorm/` (archivos base fechados `2026-09-01`). |
| **08/10/2026** | Configuración de entorno (`.env`), creación de prueba de ciclo completo del Agente IA y siembra inicial de 50 pacientes longitudinales y 52 atenciones en `retroalimentacion.db`. | `test_agente.py`, `.env.example`, registros `pacientes_biblioteca` y `pacientes_atenciones` (`2026-10-08 19:30`). |
| **27/10/2026** | Optimización de memoria Docker para estación local (`Elasticsearch -Xms3g -Xmx3500m`, `Snowstorm -Xms2g -Xmx3g`, `restart: always`) y ejecución de ingesta automatizada RF2 Internacional + Español (`MAIN/SNOMEDCT-ES`). | `snowstorm/docker-compose.yml` (`diff` verificado) e `importar_snomed.py` (`2026-10-27 16:55`). |
| **03/11/2026** | Persistencia de configuración del sistema (`config_sistema.json`) para alternar motores IA y servidores SNOMED sin reiniciar código. | `config_sistema.json` (`2026-11-03 14:05`). |
| **04/11/2026** | Rediseño UI clínico de la SPA y primeras 3 fichas estructuradas completas con telemetría registrada (100% mapeo, 967–1.600 ms). | `historial_fichas` IDs 60, 61, 63 (`2026-11-04`). |
| **09/11/2026** | Implementación de copias de seguridad en caliente SQLite WAL (`sqlite3.backup()`) y batería integral de verificación de integridad y login. | `gestion_backups.py`, 7 copias iniciales en `backups/backup_hospital_20261109_*.db`. |
| **10/11/2026** | Auditoría estática exhaustiva del frontend (DOM, IDs únicos, listeners, CSS, JS) y optimización de caché SNOMED (caída de latencia a 261–282 ms). | `historial_fichas` IDs 81, 84, 87 (`2026-11-10`). |
| **11/11/2026** | Consolidación del módulo *Dynamic Few-Shot* (`persistencia_aprendizaje.py`), pruebas *zero-shot* y ejecución de las primeras **78 verificaciones doble barrera** al cierre de turno. | `persistencia_aprendizaje.py`, `verificaciones_cierre_turno` (`2026-11-11`, 78 registros). |
| **12/11/2026** | Implementación de **Auditoría Inmutable de Turno** (`auditoria_turno.py`, 46 eventos iniciales), cola de Triage (`urgencia_cola_triage`) y flujo operativo de 8 boxes. | `auditoria_turno.py`, `auditoria_eventos_turno` y `urgencia_flujo_pacientes` (`2026-11-12`). |
| **13/11/2026** | Cierre de seguridad **RBAC de 6 perfiles** (`gestion_seguridad.py`), registro de 94 eventos adicionales de auditoría, 5 términos validados por humano y emisión del **Informe de Avance de Noviembre 2026**. | `gestion_seguridad.py`, `terminos_validados`, `auditoria_eventos_turno` (`2026-11-13`). |
| **25/11/2026** | Implementación del módulo de **Digitalización de Fichas Clínicas por Cámara** con Pillow + Gemini Vision (`store=False`) / Ollama Vision + normalización SNOMED en paralelo. | `digitalizador_fichas_camara.py`, `requirements.txt` (`pillow>=10.0.0`), 18 eventos auditados (`2026-11-25`). |
| **26/11/2026** | Implementación del **Túnel HTTPS/TLS Verificado (Cloudflare)** para habilitar cámara/micrófono móvil seguro + endurecimiento de `normalizador_snomed.py` y `verificador_turno_snomed.py`. | `tunel_https_seguro.py`, `normalizador_snomed.py`, `verificador_turno_snomed.py`, 38 eventos auditados (`2026-11-26`). |
| **27/11/2026** | Refinamiento integral del mapa de 8 boxes, órdenes de enfermería y recetas imprimibles (`gestion_boxes_urgencia.py`). | `gestion_boxes_urgencia.py`, `historial_fichas` ID 139 (`2026-11-27`). |
| **01/12/2026** | Optimización de `gestor_modelos.py` (precalentamiento GPU `qwen3:4b`/`qwen2.5:3b` con `keep_alive="30m"`, `think=False`, IPv4 `127.0.0.1`) y lote adicional de doble barrera (total acumulado: **95/95**). | `gestor_modelos.py`, `verificaciones_cierre_turno` (`2026-12-01`). |
| **10/12/2026** | Implementación y validación del módulo de **Dictado Clínico por Voz y Normalización ASR** (`normalizador_voz_clinica.py`, 1.570 líneas) e integración con `agente_clinico.py`. | `normalizador_voz_clinica.py`, `agente_clinico.py`, `historial_fichas` ID 140 (`2026-12-10`). |
| **11/12/2026** | Implementación del motor **HL7 FHIR R4 International Patient Summary (IPS v2.0.1 / HL7 Chile Core)** (`fhir_ips.py`, 1.877 líneas); generación y validación de **53 Bundles IPS** (**1.010 recursos R4**, 0 errores) e integración total en `buscar_snomed.py`, `biblioteca_pacientes.py` e `interfaz_snomed.html`. | `fhir_ips.py`, `configuracion.py`, `schemas.py`, `pacientes_fhir_ips_documentos` (53) y `pacientes_fhir_recursos` (1.010) (`2026-12-11`). |
| **14/12/2026** | Sanitización de credenciales, empaquetado Docker reproducible, documentación completa GitHub (Guía de Implementación + Anexos A–C), generación de figuras verificadas e informe final mejorado (≤ 8 páginas). | `README.md`, `.gitignore`, `.env.example`, `deploy/docker-compose.snowstorm.yml`, `docs/`. |

---

## C.3 Resultados Cuantitativos Verificados (Base de Datos `retroalimentacion.db` y Benchmarks)

### Tabla C.1 — Resumen de Telemetría en `historial_fichas` (n = 15 fichas procesadas)
| Subconjunto / Motor | n | Entidades mapeadas | Tasa de mapeo | Latencia IA media | Latencia SNOMED media | Latencia total media | Mediana total |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Motor NLP Clínico Local + Elasticsearch** | 12 | 96 / 97 | **98,97%** | 122,0 ms *(1,5–33,2 ms post-12/11)* | 518,0 ms *(7,4 ms en caché)* | **641,9 ms** | **426,0 ms** |
| **Ollama Local (`qwen2.5:3b`, ejecución completa sin precalentamiento)** | 1 | 4 / 4 | **100,00%** | 12.650,4 ms | 2.869,3 ms | 15.521,2 ms | — |
| **Registros sin telemetría detallada (11/11)** | 2 | 26 / 26 | **100,00%** | — | — | — | — |
| **Total consolidado** | **15** | **126 / 127** | **99,21%** | — | — | — | — |

### Tabla C.2 — Verificación Terminológica de Doble Barrera (`verificaciones_cierre_turno`)
| Indicador | Resultado medido | Detalle técnico |
|---|---:|---|
| Términos evaluados en cierre de turno | **95** | 78 (11/11) + 12 (13/11) + 5 (01/12) |
| Aprobación Etapa 1 (Local Elasticsearch + Snowstorm) | **95 / 95 (100%)** | Todos clasificados como `CONCORDANTE_LOCAL`; 0 códigos prohibidos |
| Aprobación Etapa 2 (Web FHIR `$lookup` / Browser ES) | **95 / 95 (100%)** | 56 `VERIFICADO_WEB` + 39 `VERIFICADO_BROWSER_ES` |
| Estado global `DOBLE_VERIFICADO` | **95 / 95 (100%)** | Persistido en SQLite para recuperación instantánea (< 1 ms) |
| Similitud léxica media (mín. – máx.) | **99,96%** | Rango observado: `98,0% – 100,0%` |
| Impacto en latencia asistencial durante urgencia | **0,0 ms** | Desacoplamiento asíncrono al cierre de turno |

### Tabla C.3 — Desglose de Interoperabilidad HL7 FHIR R4 IPS (`v4.0.1` / IG `2.0.1`)
| Tipo de Recurso FHIR R4 | Cantidad | Sistemas de Codificación (1.010 recursos) |
|---|---:|---|
| `Observation` (Signos vitales, resultados, hábitos) | 387 | **LOINC (`http://loinc.org`)**: 440 recursos (43,6%) |
| `Condition` (Problemas activos y crónicos) | 115 | **SNOMED CT (`http://snomed.info/sct`)**: 227 recursos (22,5%) |
| `Procedure` (Procedimientos realizados) | 101 | **Estructurales/Administrativos** (`Patient`, `Organization`, `Practitioner`, `CarePlan`, etc.): 343 recursos (33,9%) |
| `MedicationRequest` (Recetas e indicaciones) | 70 | |
| `MedicationStatement` (Medicación habitual) | 56 | **Validación estructural/semántica (`validar_bundle_ips_r4`)**: |
| `Composition` / `Patient` / `Practitioner` / `Organization` / `CarePlan` | 53 c/u (265) | • **53 / 53 Bundles válidos (100%)** |
| `AllergyIntolerance` (Alergias e intolerancias) | 16 | • **0 errores · 0 advertencias** |
| **Total recursos FHIR R4 generados** | **1.010** | • **Latencia medida**: **23,75 ms** totales (**0,45 ms/bundle**) |

### Tabla C.4 — Benchmark en Memoria de Normalización de Dictado Clínico por Voz (`normalizador_voz_clinica.py`)
| Caso de prueba | Latencia | Muletillas / Ruido filtrados | Signos vitales y ESI extraídos automáticamente |
|---|---:|---|---|
| Dolor torácico + autocorrección hablada (*"145 con 80 no perdón 165 con 95"*) | 25,52 ms *(frío)* | 1 muletilla · 1 ruido | `PA 165/95`, `FC 92 lpm`, `T° 36.8 °C`, `SatO2 94%`, `EVA 8/10`, **`C2 - Alta Complejidad`** |
| Cuadro respiratorio + conversación de fondo (*"pásame el lápiz por favor"*) | 1,90 ms *(caliente)* | 2 muletillas · 1 ruido | `T° 38.5 °C`, `SatO2 98%` (frase ambiental eliminada íntegra) |
| Descompensación metabólica + HGT hablado (*"cuatrocientos veinte"*) | 1,39 ms *(caliente)* | 1 muletilla · 0 ruido | `PA 110/70`, `FR 22 rpm`, `T° 37.2 °C`, `HGT 420 mg/dL` |

### Tabla C.5 — Desglose de Auditoría Inmutable de Turno (`auditoria_eventos_turno`, n = 235)
- **Por severidad**: `info`: 204 (86,8%), `critica`: 20 (8,5%), `alerta`: 11 (4,7%).
- **Alertas anti-favoritismo activadas**: **22** eventos trazados (reinicios de tiempo de box: 16, movimientos de box: 3, saltos en fila de triage: 1, entre otros).
- **Por perfil RBAC**: `medico` (63), `triage` (62), `admin` (36), `registro` (31), `enfermeria` (20), `gestion` (17), `anonimo` (3 intentos fallidos), `sistema` (3).
