# Anexo A — Referencia de Arquitectura de Datos, RBAC, Esquemas Pydantic y API REST (59 Endpoints)

Este anexo documenta las interfaces programáticas, el modelo relacional transaccional en SQLite WAL (`retroalimentacion.db`) y la matriz de control de acceso basado en roles (RBAC) que permiten auditar, mantener y extender el **Sistema Clínico de Urgencias y Servidor Terminológico SNOMED CT**.

---

## A.1 Matriz de Control de Acceso Basado en Roles (RBAC)

Definida en [`gestion_seguridad.py`](../gestion_seguridad.py) mediante credenciales protegidas con **SHA-256 + salt aleatorio de 16 bytes** (`secrets.token_hex(16)`) y sesiones autenticadas por **Bearer Token** (vigencia configurable de 7 días).

| # | Rol (`rol`) | Usuario demo | Módulos habilitados (`ROLES_MODULOS_PERMITIDOS`) | Módulo inicial | Permisos críticos y restricciones |
|---|---|---|---|---|---|
| 1 | `registro` | `registro` | `admission`, `library` | `admission` | Alta de pacientes con RUN chileno canónico, antecedentes/alergias y ticket de llegada. Sin permisos diagnósticos ni SNOMED. |
| 2 | `triage` | `triage` | `agent` | `agent` | Cola de Triage ordenada por llegada, dictado por voz, signos vitales, Agente IA #1 (Triage), asignación automática de box y marca *No se presentó*. |
| 3 | `medico` | `medico` | `boxes-medico` | `boxes-medico` | Mapa visual de 8 boxes con Drag & Drop, ficha de Triage, Agente IA #2 (diagnósticos SNOMED, órdenes Enfermería/TENS, receta ambulatoria imprimible) y alta médica. |
| 4 | `enfermeria` | `enfermeria` | `boxes-enfermeria` | `boxes-enfermeria` | Mapa de 8 boxes en tiempo real, semáforo inalterable (`<30m` verde, `≥30m` amarillo, `≥60m` rojo) y checklist interactivo de ejecución de órdenes. Edición manual de reloj bloqueada. |
| 5 | `gestion` | `gestion` | `shift-audit`, `library` | `shift-audit` | Biblioteca Longitudinal, exportación/validación HL7 FHIR R4 IPS y Cierre de Turno con Verificación Terminológica de Doble Barrera. No interfiere en urgencias. |
| 6 | `admin` | `admin` | Todos (`admin-audit`, `shift-audit`, `admission`, `agent`, `boxes-medico`, `boxes-enfermeria`, `library`, `search`, `settings`) | `shift-audit` | Oculto en tarjetas públicas de login. Control de Auditoría Inmutable (CSV), configuración IA/SNOMED, backups en caliente y cambio rápido de rol bajo sesión administrativa. |

---

## A.2 Catálogo Completo de Endpoints REST (59 Rutas en `buscar_snomed.py`)

El servidor concurrente [`buscar_snomed.py`](../buscar_snomed.py) (`ThreadingHTTPServer`, puerto `8000` por defecto en `0.0.0.0`) expone la aplicación SPA (`GET /`) y **59 endpoints JSON REST**:

### 1. Autenticación, Red y Configuración del Sistema (11 rutas)
| Endpoint | Propósito técnico |
|---|---|
| `/api/auth/login` | Valida usuario/contraseña (SHA-256 + salt), emite Bearer Token y registra evento `LOGIN`/`LOGIN_FALLIDO` en auditoría. |
| `/api/auth/logout` | Invalida sesión activa y registra `LOGOUT`. |
| `/api/auth/me` | Retorna perfil activo, rol y módulos permitidos según el token Bearer. |
| `/api/auth/usuarios` | Lista los 6 perfiles institucionales activos para el portal de acceso. |
| `/api/server/network-info` | Expone IP LAN, puerto local y estado/URL del túnel HTTPS Cloudflare (`tunel_https_seguro.py`). |
| `/api/config` | Lee o actualiza la configuración persistente en `config_sistema.json` (motor IA, modelo, servidor SNOMED, edición, custodio IPS). |
| `/api/config/test-snomed` | Prueba conectividad y latencia hacia Snowstorm/Elasticsearch local o servidores FHIR públicos. |
| `/api/config/test-ia` | Prueba disponibilidad de Ollama local (GPU) y/o Google GenAI SDK. |
| `/api/config/clean-cache` | Limpia cachés en memoria de resolución terminológica. |
| `/api/config/purgar-demos` | Ejecuta respaldo previo en caliente y purga registros demostrativos (exclusivo `admin`). |
| `/api/admin/auditoria-turno` | Consulta y exporta (JSON/CSV) la bitácora inmutable `auditoria_eventos_turno` con filtros de severidad y alertas anti-favoritismo. |

### 2. Búsqueda Terminológica SNOMED CT y Gestión de Memoria Aprendida (9 rutas)
| Endpoint | Propósito técnico |
|---|---|
| `/api/search` | Búsqueda predictiva (*typeahead*) SNOMED CT sobre Elasticsearch/Snowstorm local o FHIR R4 `$expand`. |
| `/api/concept` | Obtiene detalle ontológico de un `ConceptID` (FSN, término preferido, estado activo, enlace a SNOMED Browser). |
| `/api/agente/estado` | Reporta disponibilidad del orquestador IA (Ollama local, modelos instalados, Gemini Cloud, modo activo). |
| `/api/agente/procesar` | Ejecuta el **Agente IA #1 (Triage)**: extracción estructurada Pydantic + normalización SNOMED CT 5 niveles + telemetría. |
| `/api/agente/procesar-medico` | Ejecuta el **Agente IA #2 (Médico)**: diagnósticos SNOMED CT, tareas de Enfermería/TENS y receta ambulatoria. |
| `/api/agente/feedback` | Registra corrección humana (*Human-in-the-Loop*) en SQLite para aprendizaje *Dynamic Few-Shot*. |
| `/api/agente/terminos` | Lista términos validados en memoria `terminos_validados`. |
| `/api/terminos/auditoria` | Audita consistencia ontológica de los términos almacenados en memoria local. |
| `/api/terminos/actualizar` · `/api/terminos/eliminar` · `/api/terminos/limpiar-todo` · `/api/terminos/restaurar-base` | Mantenimiento administrativo del diccionario validado en SQLite con backup automático previo. |

### 3. Admisión, Triage y Gestión Visual de 8 Boxes de Urgencia (11 rutas)
| Endpoint | Propósito técnico |
|---|---|
| `/api/admision/asignar-llegada` | Asigna número correlativo de llegada a la cola de Triage (`urgencia_cola_triage`). |
| `/api/admision/cola` | Obtiene la cola ordenada por orden de llegada y estado actual. |
| `/api/triage/no-presentado` | Registra inasistencia del paciente sin pérdida de trazabilidad histórica. |
| `/api/pacientes/ingreso` | Registra ingreso clínico consolidado de paciente en flujo de urgencias. |
| `/api/patients` | Consulta rápida de pacientes activos para módulos asistenciales. |
| `/api/boxes/estado` | Retorna estado en tiempo real de los 8 boxes (Ala Izquierda 1–4, Ala Derecha 5–8), cronómetros y semáforos. |
| `/api/boxes/ingresar-triage` | Transfiere paciente desde Triage a box disponible y audita eventuales saltos en cola. |
| `/api/boxes/mover` | Reubica paciente entre boxes mediante Drag & Drop con justificación obligatoria en auditoría. |
| `/api/boxes/evaluacion-medica` | Persiste diagnósticos SNOMED, indicaciones de enfermería, receta médica y alta de box. |
| `/api/boxes/ejecutar-orden` | Marca ejecución en checklist interactivo de Enfermería/TENS con sello de usuario y hora. |
| `/api/boxes/simular-tiempo` | Herramienta administrativa para pruebas controladas del semáforo (`30m`/`60m`), registrada en auditoría. |

### 4. Captura Multimodal: Dictado Clínico por Voz y Digitalización por Cámara (5 rutas)
| Endpoint | Propósito técnico |
|---|---|
| `/api/voz/transcribir-audio` | Transcripción de audio clínico en servidor mediante Gemini Audio cuando Web Speech API no está disponible. |
| `/api/voz/normalizar-texto` | Limpieza de muletillas/saludos, reparación fonética ASR, autocorrecciones habladas, filtro de ruido de fondo, conversión de números en español y rescate de signos vitales/ESI (`normalizador_voz_clinica.py`). |
| `/api/camara/capacidades` | Reporta disponibilidad de Pillow, modelos Gemini Vision (`store=False`) y Ollama Vision locales (`qwen2.5vl`, `llama3.2-vision`, `llava`). |
| `/api/camara/digitalizar-ficha` | Preprocesa fotografía (EXIF, contraste, nitidez, máx. 1600 px), extrae JSON clínico validado y normaliza conceptos SNOMED CT en paralelo. |
| `/api/camara/guardar-ficha` | Persiste la ficha digitalizada y revisada en Biblioteca de Pacientes, Admisión o Triage. |

### 5. Biblioteca Longitudinal, Interoperabilidad HL7 FHIR R4 IPS, Cierre de Turno y Backups (20 rutas)
| Grupo | Endpoints |
|---|---|
| **Biblioteca Longitudinal (5)** | `/api/biblioteca/pacientes`, `/api/biblioteca/paciente`, `/api/biblioteca/paciente/antecedentes`, `/api/biblioteca/atencion`, `/api/biblioteca/paciente/eliminar` |
| **HL7 FHIR R4 IPS (8)** | `/api/biblioteca/paciente/ips`, `/api/biblioteca/paciente/ips/descargar`, `/api/biblioteca/paciente/ips/regenerar`, `/api/biblioteca/paciente/ips/secciones`, `/api/fhir/Patient/{id}/$summary` (`/api/fhir/Patient/`), `/api/fhir/ips/validar`, `/api/fhir/ips/importar`, `/api/fhir/recursos` |
| **Cierre de Turno — Doble Barrera (3)** | `/api/turno/fichas`, `/api/turno/verificar`, `/api/turno/corregir` |
| **Copias de Seguridad en Caliente (4)** | `/api/backup/crear`, `/api/backup/listar`, `/api/backup/descargar`, `/api/backup/restaurar` |

---

## A.3 Esquema de Base de Datos SQLite WAL (`retroalimentacion.db` — 13 Tablas)

Configurada en modo `PRAGMA journal_mode=WAL` y `PRAGMA synchronous=NORMAL` para permitir lecturas concurrentes sin bloqueo durante escrituras asistenciales y respaldos consistentes en caliente vía `sqlite3.backup()`.

| Tabla | Rol funcional | Registros verificados (Dic 2026) |
|---|---|---:|
| `pacientes_biblioteca` | Hoja de vida longitudinal (RUN canónico único, demografía, alergias, antecedentes mórbidos/quirúrgicos, fármacos habituales, secciones IPS extra). | 53 |
| `pacientes_atenciones` | Historial de atenciones clínicas (signos vitales, diagnósticos SNOMED, procedimientos, medicamentos, receta médica JSON). | 69 |
| `historial_fichas` | Fichas estructuradas por el Agente IA con telemetría completa de latencia y tasa de mapeo. | 15 |
| `terminos_validados` | Memoria *Human-in-the-Loop* para inyección *Dynamic Few-Shot* y resolución Nivel 1 (<1 ms). | 5 |
| `verificaciones_cierre_turno` | Registro persistente de auditoría SNOMED Doble Barrera (Etapa 1 local + Etapa 2 web + similitud léxica). | 95 |
| `urgencia_boxes_config` | Configuración estructural de los 8 boxes divididos en Ala Izquierda (1–4) y Ala Derecha (5–8). | 8 |
| `urgencia_flujo_pacientes` | Estado operativo en tiempo real de pacientes asignados a boxes, ESI, órdenes de enfermería y cronómetros. | 5 |
| `urgencia_cola_triage` | Cola correlativa de llegada desde Admisión hacia Triage con marcas temporales inmutables. | 6 |
| `usuarios_sistema` | Cuentas RBAC de los 6 estamentos con `password_hash` (SHA-256) y `password_salt`. | 6 |
| `auditoria_eventos_turno` | Bitácora *append-only* inmutable con severidad, trazabilidad antes/después, justificación e indicador `alerta_favoritismo`. | 235 |
| `pacientes_fhir_ips_documentos` | Versiones persistidas de Bundles HL7 FHIR R4 IPS (`4.0.1` / IG `2.0.1`), resultado de validación JSON y documento completo. | 53 |
| `pacientes_fhir_recursos` | Índice relacional desglosado de cada recurso FHIR R4 generado (`Observation`, `Condition`, `Procedure`, `MedicationRequest`, etc.) con su `code_system` (LOINC/SNOMED CT). | 1.010 |
| `sqlite_sequence` | Secuencias internas autoincrementales de SQLite. | 3 |

---

## A.4 Modelos de Salida Estructurada Pydantic (`schemas.py` y `digitalizador_fichas_camara.py`)

- **Agente Triage (`FichaClinicaEstructurada` → `FichaClinicaNormalizada`)**: garantiza los campos `motivo_consulta`, `anamnesis_resumen`, `condiciones_diagnosticos: List[EntidadNormalizadaSNOMED]`, `procedimientos_solicitados: List[EntidadNormalizadaSNOMED]`, `medicamentos: List[MedicamentoPrescrito]` y `telemetria: TelemetriaEjecucion`.
- **Agente Médico (`EvaluacionMedicaIA`)**: separa determinísticamente `diagnosticos`, `tareas_enfermeria: List[TareaEnfermeriaIA]` (categorías: `examen`, `toma_muestra`, `farmaco`, `suero`, `procedimiento`) y `receta_medica: List[MedicamentoRecetaIA]` (`farmaco`, `dosis`, `via`, `frecuencia`, `duracion`, `indicaciones`).
- **Digitalizador por Cámara (`FichaDigitalizadaFoto`)**: encapsula demografía, RUN, antecedentes, `SignosVitalesFoto` (`PA`, `FC`, `FR`, `T`, `SatO2`, `EVA`, `HGT`), `MedicamentoFoto` y diagnósticos/procedimientos normalizados contra SNOMED CT.
- **Secciones IPS Extendidas (`SeccionesIPSExtraPayload`)**: soporta inmunizaciones, resultados de laboratorio/imágenes, dispositivos médicos, alertas (`Flag`), problemas pasados, estado de embarazo, estado funcional, voluntades anticipadas, plan de cuidados y relato del paciente según **HL7 FHIR IPS STU 2 (v2.0.1)**.
