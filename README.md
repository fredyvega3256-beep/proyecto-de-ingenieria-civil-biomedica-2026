# Sistema Clínico de Urgencias con Agente de IA, Servidor Terminológico SNOMED CT e Interoperabilidad HL7 FHIR R4 IPS

> **2da Parte — Guía de Implementación y Repositorio Técnico (Proyecto de Título / Tesis)**  
> **Universidad de Valparaíso · Facultad de Ingeniería · Escuela de Ingeniería Civil Biomédica**  
> **Asignatura:** CBM 621 — Proyecto de Ingeniería Biomédica  
> **Autor:** Fredy John Vega Nuñez  
> **Comisión:** Prof. Guía César Galindo · Prof. Co-guía Dr. Juan Ortega · Prof. Corrector Antonio Rienzo  
> **Fecha de cierre técnico:** Diciembre 2026 · Valparaíso, Chile

[![Python](https://img.shields.io/badge/Python-3.11%2B-0B3D60?logo=python&logoColor=white)](requirements.txt)
[![SNOMED CT](https://img.shields.io/badge/SNOMED%20CT-RF2%20Intl%20%7C%20ES%20%7C%20Chile-0E7490)](deploy/docker-compose.snowstorm.yml)
[![HL7 FHIR R4](https://img.shields.io/badge/HL7%20FHIR%20R4-IPS%20v2.0.1%20%7C%20Chile%20Core-DC2626)](fhir_ips.py)
[![Docker](https://img.shields.io/badge/Docker-Snowstorm%20%2B%20Elastic%208.11-1D4ED8?logo=docker&logoColor=white)](deploy/docker-compose.snowstorm.yml)
[![SQLite WAL](https://img.shields.io/badge/SQLite-WAL%20%2B%20Hot%20Backup-059669)](gestion_backups.py)

---

## Tabla de Contenidos

1. [Descripción General del Proyecto](#1-descripción-general-del-proyecto)
2. [Objetivo General y Objetivos Específicos Desarrollados](#2-objetivo-general-y-objetivos-específicos-desarrollados)
3. [Planificación y Bitácora de Desarrollo (Contraste Carta Gantt vs. Ejecución Real)](#3-planificación-y-bitácora-de-desarrollo-contraste-carta-gantt-vs-ejecución-real)
4. [Arquitectura y Descripción de las Etapas Implementadas](#4-arquitectura-y-descripción-de-las-etapas-implementadas)
5. [Configuración Detallada de Sistemas, Aplicaciones y Métodos](#5-configuración-detallada-de-sistemas-aplicaciones-y-métodos)
6. [Guía Rápida de Reproducción (Despliegue Paso a Paso)](#6-guía-rápida-de-reproducción-despliegue-paso-a-paso)
7. [Resultados Cuantitativos Verificados](#7-resultados-cuantitativos-verificados)
8. [Estructura del Repositorio](#8-estructura-del-repositorio)
9. [Continuidad Futura y Proyección a Producción](#9-continuidad-futura-y-proyección-a-producción)
10. [Anexos e Informe Técnico](#10-anexos-e-informe-técnico)

---

## 1. Descripción General del Proyecto

En los servicios hospitalarios de atención de urgencia, el registro clínico bajo alta presión asistencial suele efectuarse en texto libre no estructurado, provocando dispersión terminológica, abreviaturas locales ambiguas y pérdida de interoperabilidad semántica.

Este repositorio contiene el código fuente completo (**41.437 líneas**: 19 módulos Python con 20.660 líneas y una aplicación SPA de 20.777 líneas) y la **Guía de Implementación reproducible** de una plataforma asistencial integral de urgencias multidispositivo en red local (**LAN/Wi-Fi + Túnel HTTPS/TLS verificado**) que opera sin dependencia obligatoria de conectividad externa permanente.

La solución integra en un solo ecosistema:
- **Servidor Terminológico SNOMED CT local** en Docker (Elasticsearch 8.11.1 + SNOMED Snowstorm + SNOMED CT Browser) con ingesta RF2 (Edición Internacional, Español `SNOMEDCT-ES` y soporte estructural para la Extensión Nacional de Chile `11000172109`) y cascada híbrida de resolución de **5 niveles**.
- **Arquitectura Dual de Agentes IA con Pydantic** optimizada para hardware hospitalario de borde (**4 GB VRAM** vía Ollama `qwen3:4b`/`qwen2.5:3b`/`llama3.2:3b` con respaldo en nube Google GenAI SDK y aprendizaje continuo *Dynamic Few-Shot*).
- **Captura Clínica Multimodal**: dictado clínico por voz con normalización ASR y rescate automático de signos vitales (`normalizador_voz_clinica.py`) y digitalización de fichas clínicas en papel mediante cámara e IA Multimodal (`digitalizador_fichas_camara.py`).
- **Flujo Asistencial Completo y Gobernanza Clínica**: Control de Acceso Basado en Roles (**RBAC** para 6 perfiles), mapa visual interactivo de **8 boxes** con reubicación *Drag & Drop*, reloj semafórico inalterable de Enfermería/TENS (`<30m`, `≥30m`, `≥60m`), bitácora inmutable anti-favoritismo (`auditoria_turno.py`), copias de seguridad en caliente SQLite WAL (`sqlite3.backup()`) y **Verificación Terminológica de Doble Barrera** al cierre de turno (**0 ms de impacto** en la atención crítica).
- **Interoperabilidad Estándar HL7 FHIR R4 IPS (STU 2 / v2.0.1)**: generación, validación estructural/semántica, exportación e importación de documentos `Bundle` (`Composition-uv-ips`) compatibles con **HL7 Chile Core** (identificador RUN nacional).

> **Propósito de esta Guía:** Entregar un documento base auto-contenido que permita **reproducir íntegramente el sistema**, auditar cada decisión de ingeniería y facilitar su **continuidad futura** en establecimientos de salud o líneas de investigación posteriores.

---

## 2. Objetivo General y Objetivos Específicos Desarrollados

### Objetivo General
Desarrollar e implementar un **Sistema Clínico-Hospitalario de Urgencias y Servidor Terminológico SNOMED CT** multidispositivo en red local (con transporte seguro HTTPS), capaz de transformar narrativa clínica libre —escrita, dictada por voz o capturada desde papel por cámara— en fichas estructuradas e interoperables bajo estándares **SNOMED CT** y **HL7 FHIR R4 (IPS)** en tiempo real, coordinar el flujo asistencial entre roles mediante control de acceso **RBAC** y validar la calidad terminológica al cierre de turno sin interferir en la oportunidad de la atención médica.

### Objetivos Específicos Desarrollados

| # | Objetivo Específico | Estado | Implementación Verificada en el Repositorio |
|---|---|---|---|
| **OE1** | Desplegar una infraestructura terminológica local basada en SNOMED CT (ediciones Internacional, Español y soporte Extensión Nacional Chile) y estándar HL7 FHIR R4 mediante contenedores Docker con respaldo híbrido. | **Cumplido y Superado** | [`deploy/docker-compose.snowstorm.yml`](deploy/docker-compose.snowstorm.yml), [`importar_snomed.py`](importar_snomed.py), [`normalizador_snomed.py`](normalizador_snomed.py) (cascada 5 niveles) y motor completo **HL7 FHIR R4 IPS v2.0.1** en [`fhir_ips.py`](fhir_ips.py) (`53/53` Bundles válidos, `1.010` recursos). |
| **OE2** | Diseñar e implementar una arquitectura cliente-servidor concurrente en red LAN/Wi-Fi con control de acceso RBAC para seis roles clínicos y administrativos y captura multimodal. | **Cumplido y Superado** | [`buscar_snomed.py`](buscar_snomed.py) (`ThreadingHTTPServer :8000`, 59 rutas REST), [`interfaz_snomed.html`](interfaz_snomed.html) (SPA sin frameworks), [`gestion_seguridad.py`](gestion_seguridad.py) (6 roles, SHA-256 + salt, Bearer Token) y [`tunel_https_seguro.py`](tunel_https_seguro.py) (HTTPS/TLS verificado Cloudflare para cámara y micrófono móvil). |
| **OE3** | Desarrollar un sistema dual de agentes de Inteligencia Artificial con salida estructurada Pydantic para Triage y Evaluación Médica, optimizado para hardware local con respaldo en nube, aprendizaje continuo y captura por voz/cámara. | **Cumplido y Superado** | [`agente_clinico.py`](agente_clinico.py), [`schemas.py`](schemas.py), [`gestor_modelos.py`](gestor_modelos.py) (Ollama 3B/4B + fix IPv4 `127.0.0.1` + failover Gemini), [`persistencia_aprendizaje.py`](persistencia_aprendizaje.py) (*Dynamic Few-Shot*), [`normalizador_voz_clinica.py`](normalizador_voz_clinica.py) y [`digitalizador_fichas_camara.py`](digitalizador_fichas_camara.py). |
| **OE4** | Implementar mecanismos de gobernanza clínica, incluyendo gestión visual de ocho boxes, control semafórico de tiempos de espera, auditoría inmutable de eventos de turno y verificación terminológica de doble barrera. | **Cumplido** | [`gestion_boxes_urgencia.py`](gestion_boxes_urgencia.py) (8 boxes Drag & Drop + semáforo inalterable), [`auditoria_turno.py`](auditoria_turno.py) (`235` eventos, `22` alertas anti-favoritismo, CSV), [`verificador_turno_snomed.py`](verificador_turno_snomed.py) (`95/95` doble verificado) y [`gestion_backups.py`](gestion_backups.py) (backups en caliente SQLite WAL). |

---

## 3. Planificación y Bitácora de Desarrollo (Contraste Carta Gantt vs. Ejecución Real)

### 3.1 Carta Gantt Original (Planificación Inicial)

<p align="center">
  <img src="docs/images/carta_gantt_original.png" alt="Carta Gantt Original Proyecto S.T." width="92%" />
</p>

### 3.2 Contraste Visual: Planificado vs. Ejecutado Real

A partir de las marcas temporales verificables del repositorio (clonación Snowstorm, afinamiento Docker, backups periódicos en caliente y registros cronológicos de `retroalimentacion.db`), la figura y tabla siguientes contrastan las fechas previstas en la Carta Gantt contra la ejecución real entre **agosto y diciembre de 2026**:

<p align="center">
  <img src="docs/images/fig4_gantt_vs_bitacora.png" alt="Contraste Carta Gantt vs Bitácora Real" width="95%" />
</p>

### 3.3 Bitácora Consolidada de Cambios Periódicos y Desviaciones

| Fase | Tarea Planificada (Gantt) | Planificado | Real Verificado | Estado y Análisis de Contraste |
|---|---|---|---|---|
| **1. Infraestructura y FHIR** | Despliegue servidor SNOMED | `15/08 – 30/09` | `01/09 – 27/10` | **Cumplido.** Clonación `01/09`; optimización de heap Docker (`Elastic 3,5 GB` / `Snowstorm 3 GB`) e ingesta RF2 Intl+ES (`importar_snomed.py`) completada el `27/10`. |
| **1. Infraestructura y FHIR** | Conectividad API HL7 FHIR | `15/09 – 15/10` | `08/10 – 11/12` | **Superado.** Conectividad FHIR R4 (`$expand`/`$lookup`) operativa en octubre; extendida el `11/12` con motor completo **HL7 FHIR R4 IPS v2.0.1 / Chile Core** (`fhir_ips.py`, 53 Bundles / 1.010 recursos). |
| **1. Infraestructura y FHIR** | Motor predictivo (Typeahead) | `15/08 – 30/10` *(barra `15/09–30/10`)* | `08/10 – 26/11` | **Cumplido.** Cascada híbrida de 5 niveles (`normalizador_snomed.py`) con autocompletado y catálogo clínico verificado. |
| **2. Agente IA y Mapeo** | Definir agente IA y entrenamiento | `01/10 – 30/10` | `08/10 – 10/12` | **Superado.** Evolucionó a **sistema dual** (Triage + Médico/Recetas) con Pydantic, Ollama 3B/4B en 4 GB VRAM, failover Gemini y *Dynamic Few-Shot* (`11/11`, precalentamiento GPU `01/12`). |
| **2. Agente IA y Mapeo** | Mapeo semántico vectorial | `01/10 – 30/10` | `08/10 – 26/11` | **Pivoteado y Superado.** Se reemplazó RoBERTa+SapBERT/FAISS (inviable en 4 GB VRAM) por SLM compactos + extractor NLP local + Elasticsearch + **Doble Barrera** al cierre (`11/11–26/11`). |
| **3. PoC y Transferencia** | Desarrollo App de prueba (PoC) | `08/10 – 08/11` | `08/10 – 27/11` *(refin. `11/12`)* | **Superado.** Plataforma integral LAN/HTTPS con 6 perfiles RBAC (`13/11`), 8 boxes Drag & Drop, semáforo inalterable, auditoría inmutable (`12/11`), backups calientes (`09/11`) y túnel Cloudflare HTTPS (`26/11`). |
| **3. PoC y Transferencia** | Módulo dictado por voz y extracción por cámara | `26/10 – 25/11` | `25/11 – 10/12` | **Cumplido.** Extracción por cámara (`digitalizador_fichas_camara.py`) cerrada el `25/11` (en plazo); túnel HTTPS móvil el `26/11`; dictado clínico por voz (`normalizador_voz_clinica.py`) cerrado el `10/12`. |
| **4. Viabilidad y Evaluación** | Evaluación latencia y precisión | `01/11 – 08/12` | `04/11 – 11/12` | **Cumplido.** Telemetría real en 15 fichas (`99,21%` mapeo, mediana `426 ms`), `95/95` doble barrera (`99,96%` similitud), `53/53` IPS (`0,45 ms/bundle`) y benchmark voz (`1,4–25,5 ms`). |
| **4. Viabilidad y Evaluación** | Redacción final de tesis y Repositorio | `01/11 – 08/12` | `13/11 – 14/12` | **Cumplido.** Informe de avance en nov-2026; consolidación de Guía de Implementación GitHub, anexos técnicos e informe mejorado (≤ 8 págs.) el `14/12/2026`. |

> Ver la bitácora cronológica completa día a día en [**Anexo C — Bitácora y Resultados**](docs/ANEXO_C_BITACORA_Y_RESULTADOS.md).

---

## 4. Arquitectura y Descripción de las Etapas Implementadas

<p align="center">
  <img src="docs/images/fig1_arquitectura_sistema.png" alt="Arquitectura del Sistema Clínico de Urgencias" width="96%" />
</p>

El desarrollo siguió una metodología iterativa e incremental distribuida en **cinco etapas técnicas**:

### Etapa 1 — Infraestructura Terminológica SNOMED CT y Motor Híbrido (5 Niveles)
Despliegue containerizado en Docker de **Elasticsearch 8.11.1** (`:9200`), **SNOMED Snowstorm** (`:8080`) y **SNOMED CT Browser** (`:80`) con ingesta automatizada de snapshots RF2 (`importar_snomed.py`) en las ramas `MAIN` (Internacional) y `MAIN/SNOMEDCT-ES` (Español), más soporte estructural para la Extensión Chile (`11000172109`). Para asegurar operación resiliente incluso offline, `normalizador_snomed.py` resuelve conceptos mediante una **cascada de 5 niveles**:
1. **Nivel 1:** Memoria local validada por clínicos en SQLite (`terminos_validados`, `< 1 ms`).
2. **Nivel 2:** Catálogo clínico verificado integrado (`CATALOGO_VERIFICADO_SNOMED` y `CATALOGO_FARMACOS_SNOMED`).
3. **Nivel 3:** Consulta directa al índice local de Elasticsearch 8.11.1 y API REST/FHIR de Snowstorm.
4. **Nivel 4:** Desambiguación semántica asistida por el orquestador de IA.
5. **Nivel 5:** Respaldo externo HL7 FHIR R4 (`https://tx.fhir.org/r4` y `https://r4.ontoserver.csiro.au/fhir`) con sesiones HTTP *Keep-Alive*.

### Etapa 2 — Backend Concurrente LAN/HTTPS, SPA Clínica y Seguridad RBAC (6 Perfiles)
Servidor multihilo en Python (`ThreadingHTTPServer` en `buscar_snomed.py`, puerto `:8000`) que expone **59 rutas REST JSON** y sirve la SPA `interfaz_snomed.html` (HTML5, CSS3 Grid/Flexbox con `@media print` para órdenes y recetas, JavaScript Vanilla sin frameworks). Implementa RBAC estricto (`gestion_seguridad.py`, SHA-256 + salt aleatorio + Bearer Token) para 6 perfiles (`registro`, `triage`, `medico`, `enfermeria`, `gestion` y `admin` oculto) y un **túnel HTTPS oficial Cloudflare** (`tunel_https_seguro.py`) que provee contexto seguro TLS en PC y teléfonos móviles sin advertencias de certificado.

### Etapa 3 — Orquestación Dual de Agentes IA, Dictado por Voz y Digitalización por Cámara
- **Agentes IA Duales (`agente_clinico.py`, `schemas.py`, `gestor_modelos.py`)**: validación estricta de esquemas JSON con **Pydantic v2** separando el **Agente Triage** (`FichaClinicaEstructurada`) del **Agente Médico** (`EvaluacionMedicaIA`: diagnósticos SNOMED CT, tareas estructuradas para Enfermería/TENS y receta médica ambulatoria imprimible). Prioriza modelos compactos en Ollama (`qwen3:4b`, `qwen2.5:3b`, `llama3.2:3b`, `phi3:mini`) residentes en **4 GB de VRAM** con precalentamiento GPU (`keep_alive="30m"`, `think=False`), direccionamiento explícito IPv4 (`127.0.0.1` para eliminar retardos IPv6 de ~2.000 ms en Windows), failover automático con *cooldown* hacia Google GenAI SDK y memoria continua *Dynamic Few-Shot* (`persistencia_aprendizaje.py`).
- **Dictado Clínico por Voz (`normalizador_voz_clinica.py`)**: combina Web Speech API en navegador y respaldo servidor Gemini Audio (`/api/voz/transcribir-audio`), aplicando un pipeline determinista (`1,4–25,5 ms`) que repara autocorrecciones habladas (*"145 con 80 no perdón 165 con 95"*), corrige errores fonéticos ASR, elimina muletillas y ruido ambiental, convierte números hablados en español a dígitos clínicos y rescata automáticamente signos vitales (`PA`, `FC`, `FR`, `T°`, `SatO2`, `EVA`, `HGT`) y categoría `ESI`.
- **Digitalización por Cámara Multimodal (`digitalizador_fichas_camara.py`)**: preprocesa fotografías de fichas en papel con Pillow (corrección EXIF, contraste, nitidez, máx. `1600 px`), extrae los campos clínicos validados mediante Gemini Vision (`store=False` por privacidad) o Ollama Vision local (`qwen2.5vl`, `llama3.2-vision`, `llava`) y normaliza diagnósticos/procedimientos contra SNOMED CT en paralelo (`ThreadPoolExecutor`).

### Etapa 4 — Flujo de 8 Boxes, Auditoría Inmutable y Doble Barrera al Cierre de Turno

<p align="center">
  <img src="docs/images/fig2_doble_barrera_y_fhir.png" alt="Doble Barrera Terminológica y HL7 FHIR R4 IPS" width="96%" />
</p>

- **Mapa de 8 Boxes (`gestion_boxes_urgencia.py`)**: dos alas (Boxes 1–4 y 5–8) con reubicación *Drag & Drop*, cronómetro inalterable para Enfermería/TENS (`< 30 min` verde, `≥ 30 min` amarillo, `≥ 60 min` rojo) y checklist interactivo de ejecución.
- **Auditoría Inmutable Anti-Favoritismo (`auditoria_turno.py`)**: registro *append-only* exportable a CSV que detecta saltos en la cola de llegada, movimientos de box, reinicios de cronómetro y accesos fallidos.
- **Doble Barrera Asíncrona (`verificador_turno_snomed.py`)**: desacoplada al cierre de turno (**0 ms de latencia en atención urgente**). La **Barrera 1** valida vigencia ontológica y concordancia léxica contra Elasticsearch/Snowstorm bloqueando `CODIGOS_PROHIBIDOS_AUDITORIA`; la **Barrera 2** ejecuta validación cruzada en paralelo contra FHIR `$lookup` / SNOMED Browser internacional y persiste el resultado en SQLite (`< 1 ms` en lecturas posteriores).

### Etapa 5 — Persistencia SQLite WAL, Backups en Caliente y Motor HL7 FHIR R4 IPS
- **Persistencia (`retroalimentacion.db`)**: 13 tablas en SQLite 3 modo **WAL** (`Write-Ahead Logging`) con copias de seguridad en caliente consistentes mediante `sqlite3.backup()` (`gestion_backups.py`).
- **Interoperabilidad HL7 FHIR R4 IPS (`fhir_ips.py`)**: genera, valida (`validar_bundle_ips_r4`), versiona, exporta e importa documentos `Bundle` (`type="document"`) basados en `Composition-uv-ips` (**FHIR R4 4.0.1 / IPS STU 2 v2.0.1**), integrando **HL7 Chile Core** para el RUN nacional (`urn:oid:2.16.152.1.2.1.1`), secciones obligatorias/recomendadas/opcionales LOINC (`60591-5`, `11450-4`, `48765-2`, `10160-0`, `8716-3`, etc.) y codificación SNOMED CT / UCUM.

---

## 5. Configuración Detallada de Sistemas, Aplicaciones y Métodos

| Capa / Subsistema | Tecnología / Estándar | Parámetros Clave de Configuración | Archivo de Referencia |
|---|---|---|---|
| **Servidor Web y API** | Python 3.11+ · `ThreadingHTTPServer` · `Requests` (Keep-Alive) | Enlace `0.0.0.0:8000` (`PORT`), 59 rutas REST JSON, `daemon_threads=True` | [`buscar_snomed.py`](buscar_snomed.py) |
| **Transporte Seguro** | Cloudflare Tunnel (`cloudflared`) | Reutilización de túnel activo, limpieza de huérfanos vía `kernel32`, `DISABLE_HTTPS_TUNNEL=0/1` | [`tunel_https_seguro.py`](tunel_https_seguro.py) |
| **Frontend Clínico** | HTML5 · CSS3 (`Grid`/`Flexbox`, `@media print`) · JS Vanilla | SPA autocontenida (20.777 líneas), 0 dependencias externas, impresión de recetas/órdenes | [`interfaz_snomed.html`](interfaz_snomed.html) |
| **Terminología Local** | Docker Compose · Elasticsearch 8.11.1 · Snowstorm · Browser | `ES_JAVA_OPTS=-Xms3g -Xmx3500m`, Snowstorm `-Xms2g -Xmx3g`, puertos `9200`/`8080`/`80`, `restart: always` | [`deploy/docker-compose.snowstorm.yml`](deploy/docker-compose.snowstorm.yml) |
| **Ingesta RF2** | API REST Snowstorm (`SNAPSHOT`) | Ramas `MAIN` (Intl) y `MAIN/SNOMEDCT-ES` (ES), soporte módulo Chile `11000172109` | [`importar_snomed.py`](importar_snomed.py), [`configuracion.py`](configuracion.py) |
| **IA Local & Nube** | Ollama (`127.0.0.1:11434`) · Google GenAI SDK · Pydantic v2 | Prioridad `qwen3:4b`/`qwen2.5:3b`/`llama3.2:3b`, `keep_alive=30m`, `think=False`, cooldown failover Gemini | [`gestor_modelos.py`](gestor_modelos.py), [`schemas.py`](schemas.py) |
| **Voz & Cámara** | Web Speech API · Gemini Audio · Pillow · Gemini/Ollama Vision | Imágenes máx. `12 MB` / `1600 px`, mejora EXIF/contraste, `store=False`, filtro determinista ASR `< 3 ms` | [`normalizador_voz_clinica.py`](normalizador_voz_clinica.py), [`digitalizador_fichas_camara.py`](digitalizador_fichas_camara.py) |
| **Interoperabilidad** | HL7 FHIR R4 `4.0.1` · IPS STU 2 `v2.0.1` · HL7 Chile Core | Perfiles `Bundle-uv-ips`, `Composition-uv-ips`, `Patient-uv-ips`, LOINC, SNOMED CT, UCUM | [`fhir_ips.py`](fhir_ips.py) |
| **Persistencia & Seg.** | SQLite 3 (`WAL`) · `sqlite3.backup()` · SHA-256 + salt · Bearer | 13 tablas relacionales, salt aleatorio 16 bytes, sesiones 7 días, backups calientes en `backups/` | [`gestion_seguridad.py`](gestion_seguridad.py), [`gestion_backups.py`](gestion_backups.py) |

> Para el catálogo completo de los **59 endpoints REST**, las **13 tablas SQLite** y los esquemas Pydantic, consultar el [**Anexo A**](docs/ANEXO_A_API_Y_DATOS.md).

---

## 6. Guía Rápida de Reproducción (Despliegue Paso a Paso)

> Guía extendida con requisitos de hardware, solución de problemas y pruebas de verificación en [**Anexo B — Manual de Despliegue Reproducible**](docs/ANEXO_B_INSTALACION_REPRODUCIBLE.md).

### 1) Clonar e instalar dependencias Python
```powershell
git clone https://github.com/fredyvega3256-beep/proyecto-de-ingenieria-civil-biomedica-2026.git
cd proyecto-de-ingenieria-civil-biomedica-2026
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2) Configurar variables de entorno (`.env`)
```powershell
Copy-Item .env.example .env
# Editar .env y configurar GEMINI_API_KEY (opcional si se opera 100% local con Ollama)
```

### 3) Levantar el Servidor Terminológico SNOMED CT (Docker) e importar RF2
```powershell
docker compose -f deploy/docker-compose.snowstorm.yml up -d
# Con los archivos ZIP oficiales RF2 (Internacional y Español) en ~/Downloads:
python importar_snomed.py
```
*(Si Docker no está activo, la cascada híbrida de 5 niveles opera automáticamente con catálogo local verificado y respaldo FHIR público).*

### 4) Preparar modelos locales Ollama (GPU ≥ 4 GB VRAM)
```powershell
ollama pull qwen3:4b
ollama pull qwen2.5:3b
```

### 5) Ejecutar el Sistema Clínico de Urgencias
```powershell
python buscar_snomed.py
```
- **Acceso LAN local:** `http://<IP_LAN>:8000` (o `http://127.0.0.1:8000`).
- **Acceso HTTPS móvil (Cámara y Micrófono):** URL `https://*.trycloudflare.com` informada en consola.
- **Modo 100% intranet sin túnel:** `$env:DISABLE_HTTPS_TUNNEL="1"; python buscar_snomed.py`.

### Credenciales Demostrativas Iniciales (6 Perfiles RBAC)
| Perfil | Usuario | Contraseña demo | Ámbito |
|---|---|---|---|
| Admisión | `registro` | `registro123` | Registro RUN, Biblioteca y cola de llegada |
| Triage | `triage` | `triage123` | Signos vitales, Voz, Agente IA #1 y asignación de box |
| Médico de Turno | `medico` | `medico123` | Mapa 8 Boxes Drag & Drop, Agente IA #2, órdenes y recetas |
| Enfermería / TENS | `enfermeria` | `enfermeria123` | Semáforo inalterable (`30m`/`60m`) y checklist de órdenes |
| Gestión de Datos | `gestion` | `gestion123` | Biblioteca, HL7 FHIR R4 IPS y Cierre de Turno Doble Barrera |
| Administrador *(oculto)* | `admin` | `admin123` | Auditoría Inmutable, configuración IA/SNOMED y backups en caliente |

---

## 7. Resultados Cuantitativos Verificados

Todos los resultados provienen de la inspección directa de `retroalimentacion.db` (cierre Diciembre 2026) y benchmarks ejecutados sobre los módulos productivos del repositorio:

<p align="center">
  <img src="docs/images/fig3_metricas_operativas_latencia.png" alt="Resultados Cuantitativos y Latencias Medidas" width="96%" />
</p>

| Dimensión Evaluada | Hito Noviembre 2026 | Cierre Diciembre 2026 | Evidencia y Significado Clínico-Técnico |
|---|---:|---:|---|
| **Pacientes únicos con RUN canónico** | 53 | **53** | Validación de dígito verificador y hoja de vida longitudinal sin duplicados. |
| **Atenciones clínicas registradas** | 62 | **69** | Circuito completo Admisión → Triage → Box Médico → Enfermería → Alta. |
| **Entidades normalizadas (`historial_fichas`)** | — | **126 / 127 (99,21%)** | Motor NLP local + Elasticsearch: media **`641,9 ms`**, mediana **`426,0 ms`** (`n=12`). |
| **Verificaciones Doble Barrera** | 78 | **95 / 95 (100%)** | `100%` `DOBLE_VERIFICADO` (56 Web + 39 Browser ES), similitud media **`99,96%`**, impacto asistencial **`0,0 ms`**. |
| **Eventos de Auditoría Inmutable** | 79 | **235** | 204 `info`, 11 `alerta`, 20 `critica`; **`22` alertas anti-favoritismo** trazadas en los 6 perfiles. |
| **Bundles HL7 FHIR R4 IPS (`v2.0.1`)** | 0 *(no impl.)* | **53 / 53 (100%)** | **`1.010` recursos R4** (440 LOINC, 227 SNOMED CT), **`0` errores / `0` advertencias**, **`0,45 ms/bundle`**. |
| **Normalización Dictado Clínico por Voz** | 0 *(no impl.)* | **1,39 – 25,52 ms** | Rescate automático de signos vitales, ESI, reparación de autocorrecciones y filtrado de ruido de fondo. |
| **Transporte Seguro HTTPS/TLS** | HTTP `:8000` | **Cloudflare HTTPS** | Habilitación de cámara y micrófono móvil en Android/iPhone + eliminación de retardo IPv6 (`~2.000 ms`). |
| **Integridad Estática de Código** | Verificada | **19 / 19 Python OK** | `41.437` líneas totales (`20.660` Python + `20.777` SPA) sin errores de sintaxis. |

---

## 8. Estructura del Repositorio

```text
servidor-terminologico/
├── README.md                          # Guía de Implementación principal (este documento)
├── .env.example                       # Plantilla segura de variables de entorno (sin secretos)
├── .gitignore                         # Exclusión de .env, .venv, SQLite operativa, RF2 y binarios
├── requirements.txt                   # Dependencias Python (requests, pydantic, google-genai, pillow, etc.)
├── config_sistema.json                # Configuración persistente por defecto (motor IA y edición SNOMED)
│
├── buscar_snomed.py                   # Servidor HTTP concurrente LAN (:8000) y enrutador de 59 APIs REST
├── interfaz_snomed.html               # Aplicación SPA clínica responsiva (HTML5 / CSS3 / JS Vanilla)
├── configuracion.py                   # Gestión de configuración, servidores SNOMED y ediciones Intl/ES/Chile
├── schemas.py                         # Esquemas Pydantic v2 (Triage, Evaluación Médica, IPS)
│
├── normalizador_snomed.py             # Motor híbrido SNOMED CT (cascada de 5 niveles + catálogo verificado)
├── importar_snomed.py                 # Script automatizado de ingesta RF2 (Intl + ES) hacia Snowstorm Docker
├── verificador_turno_snomed.py        # Auditoría terminológica de Doble Barrera al cierre de turno (0 ms)
│
├── agente_clinico.py                  # Orquestador dual de Agentes IA (Triage + Médico/Recetas)
├── gestor_modelos.py                  # Gestión Ollama local 4 GB VRAM (IPv4, keep_alive) + failover Gemini
├── persistencia_aprendizaje.py        # Memoria Human-in-the-Loop y aprendizaje Dynamic Few-Shot (SQLite)
├── normalizador_voz_clinica.py        # Dictado clínico por voz, filtro de ruido/muletillas y rescate vitales
├── digitalizador_fichas_camara.py     # Digitalización multimodal de fichas en papel por cámara (Pillow + Visión)
│
├── biblioteca_pacientes.py            # Hoja de vida longitudinal y normalización canónica de RUN chileno
├── gestion_boxes_urgencia.py          # Flujo de urgencias, cola Triage, mapa 8 boxes Drag & Drop y semáforo
├── fhir_ips.py                        # Motor HL7 FHIR R4 International Patient Summary (STU 2 / Chile Core)
├── gestion_seguridad.py               # RBAC 6 perfiles, SHA-256 + salt aleatorio y autenticación Bearer Token
├── auditoria_turno.py                 # Bitácora inmutable append-only anti-favoritismo y exportación CSV
├── gestion_backups.py                 # Copias de seguridad en caliente SQLite WAL (sqlite3.backup)
├── tunel_https_seguro.py              # Gestor de túnel HTTPS verificado (Cloudflare) con limpieza de huérfanos
├── test_agente.py                     # Prueba de verificación integral del ciclo de 4 capas del Agente IA
│
├── deploy/
│   └── docker-compose.snowstorm.yml   # Despliegue Docker optimizado (Elastic 8.11.1 + Snowstorm + Browser)
│
└── docs/
    ├── ANEXO_A_API_Y_DATOS.md         # Anexo A: 59 endpoints REST, 13 tablas SQLite, RBAC y Pydantic
    ├── ANEXO_B_INSTALACION_REPRODUCIBLE.md # Anexo B: Despliegue reproducible, troubleshooting y continuidad
    ├── ANEXO_C_BITACORA_Y_RESULTADOS.md    # Anexo C: Contraste Gantt vs Bitácora real y tablas cuantitativas
    ├── INFORME_TESIS_MEJORADO.pdf     # Informe Técnico-Académico actualizado (≤ 8 págs. sin portada ni anexos)
    ├── INFORME_TESIS_MEJORADO.html    # Fuente maquetada del informe para edición y reimpresión
    └── images/                        # Carta Gantt original y 4 figuras técnicas de alta resolución (300 DPI)
```

---

## 9. Continuidad Futura y Proyección a Producción

Para transferir esta plataforma hacia producción hospitalaria bajo la normativa chilena vigente (**Ley N° 19.628**, **Ley N° 21.719** y **Ley N° 20.584**), se establece una hoja de ruta de 4 ejes (detallada en [Anexo B § B.5](docs/ANEXO_B_INSTALACION_REPRODUCIBLE.md#b5-hoja-de-ruta-para-continuidad-futura-y-paso-a-producción-hospitalaria)):
1. **Endurecimiento de Ciberseguridad Institucional:** proxy inverso TLS (Nginx/Caddy) con certificado X.509 interno, sesiones persistentes en Redis, CORS estricto, hashing Argon2id/bcrypt e integración LDAP/Active Directory.
2. **Escalamiento de Persistencia:** migración transparente a PostgreSQL para alta concurrencia multi-servicio.
3. **Interoperabilidad Nacional MINSAL:** carga oficial de la Extensión Nacional SNOMED CT Chile (`11000172109`) e integración directa de `/api/fhir/Patient/{id}/$summary` con el Registro Clínico Electrónico (RCE) y HL7 Chile Core.
4. **Validación Clínica Prospectiva:** evaluación ciega frente a estándar de oro anotado por médicos urgenciólogos (Precisión, *Recall*, F1) en notas manuscritas y dictado en box real.

---

## 10. Anexos e Informe Técnico

- **Informe Técnico-Académico Mejorado (≤ 8 páginas cuerpo principal):** [`docs/INFORME_TESIS_MEJORADO.pdf`](docs/INFORME_TESIS_MEJORADO.pdf) *(fuente editable en [`docs/INFORME_TESIS_MEJORADO.html`](docs/INFORME_TESIS_MEJORADO.html))*
- **Anexo A — Arquitectura de Datos, RBAC, Pydantic y 59 Endpoints REST:** [`docs/ANEXO_A_API_Y_DATOS.md`](docs/ANEXO_A_API_Y_DATOS.md)
- **Anexo B — Manual de Despliegue Reproducible, Operación y Continuidad:** [`docs/ANEXO_B_INSTALACION_REPRODUCIBLE.md`](docs/ANEXO_B_INSTALACION_REPRODUCIBLE.md)
- **Anexo C — Bitácora Cronológica (Contraste Gantt) y Resultados Cuantitativos:** [`docs/ANEXO_C_BITACORA_Y_RESULTADOS.md`](docs/ANEXO_C_BITACORA_Y_RESULTADOS.md)

---

### Licencia y Aviso Académico
Este repositorio constituye la **2da Parte (Guía de Implementación / Repositorio GitHub)** desarrollada en el marco de la asignatura *CBM 621 — Proyecto de Ingeniería Biomédica* de la Escuela de Ingeniería Civil Biomédica, Universidad de Valparaíso, Chile. Los archivos RF2 oficiales de SNOMED CT se rigen por la licencia de **SNOMED International** y deben ser obtenidos directamente mediante cuenta autorizada en el portal MLDS / MINSAL Chile.
