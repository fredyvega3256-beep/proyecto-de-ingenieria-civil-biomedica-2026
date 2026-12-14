# Anexo B — Manual de Despliegue Reproducible, Operación y Continuidad Futura

Este documento provee el procedimiento técnico paso a paso para **reproducir íntegramente el sistema** en una estación de trabajo hospitalaria o laboratorio académico, así como la hoja de ruta recomendada para su **continuidad y paso a producción** en establecimientos de salud chilenos.

---

## B.1 Requisitos de Hardware y Software

### Hardware recomendado (validado en entorno real)
| Componente | Mínimo operativo (sin Docker local) | Recomendado completo (Docker + Ollama GPU local) |
|---|---|---|
| **CPU** | 4 núcleos x86_64 | 6–8 núcleos x86_64 |
| **Memoria RAM** | 8 GB | **16 GB** (Elasticsearch 3,5 GB + Snowstorm 3 GB + SO/Python) |
| **GPU (Opcional para LLM local)** | CPU (modo extractor NLP + Gemini Cloud) | **NVIDIA con ≥ 4 GB VRAM** (validado en RTX 2050 4 GB VRAM) |
| **Almacenamiento libre** | 2 GB | **20 GB SSD** (imágenes Docker, índice Elasticsearch y RF2) |
| **Red** | LAN/Wi-Fi local (puerto 8000) | LAN/Wi-Fi + acceso saliente opcional para túnel HTTPS Cloudflare y respaldo FHIR/Gemini |

### Software base
- **Sistema Operativo**: Windows 10/11 (probado con WSL2) o Linux (Ubuntu 22.04+).
- **Python**: 3.11 o superior (validado en Python 3.13).
- **Docker Desktop** (con Docker Compose v2) para desplegar Elasticsearch 8.11.1, Snowstorm y SNOMED CT Browser.
- **Ollama** (opcional, altamente recomendado para inferencia IA privada sin dependencia de Internet).
- **Navegador moderno**: Google Chrome, Microsoft Edge o Safari móvil (para Web Speech API y acceso a cámara).

---

## B.2 Instalación y Configuración Paso a Paso

### Paso 1. Clonar el repositorio y crear el entorno virtual Python
```powershell
git clone https://github.com/fredyvega3256-beep/proyecto-de-ingenieria-civil-biomedica-2026.git
cd proyecto-de-ingenieria-civil-biomedica-2026

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r requirements.txt
```

### Paso 2. Configurar variables de entorno (`.env`)
Copiar la plantilla segura `.env.example` a `.env` y completar la clave de Google Gemini si se desea habilitar respaldo en nube, transcripción de audio servidor y visión multimodal en nube:
```powershell
Copy-Item .env.example .env
```
Editar `.env`:
```env
GEMINI_API_KEY=TU_API_KEY_DE_GEMINI_AQUI
SNOWSTORM_URL=http://127.0.0.1:8080/fhir
SNOWSTORM_LOCAL_URL=http://127.0.0.1:8080
ELASTICSEARCH_LOCAL_URL=http://127.0.0.1:9200
OLLAMA_BASE_URL=http://127.0.0.1:11434
PORT=8000
DISABLE_HTTPS_TUNNEL=0
```
> **Nota técnica crítica en Windows**: Mantener siempre `127.0.0.1` en lugar de `localhost` para evitar el retardo de ~2.000 ms por resolución IPv6 (`::1`) detectado durante el desarrollo.

### Paso 3. Desplegar el Servidor Terminológico SNOMED CT en Docker
El archivo [`deploy/docker-compose.snowstorm.yml`](../deploy/docker-compose.snowstorm.yml) incluye el afinamiento de memoria validado para estaciones locales de 16 GB RAM (`ES_JAVA_OPTS=-Xms3g -Xmx3500m`, `mem_reservation: 3g` y Snowstorm `-Xms2g -Xmx3g`):

```powershell
docker compose -f deploy/docker-compose.snowstorm.yml up -d
docker ps
```

Verificar salud de los 3 contenedores:
- **Elasticsearch 8.11.1**: `http://127.0.0.1:9200`
- **SNOMED Snowstorm REST/FHIR**: `http://127.0.0.1:8080/branches` y `http://127.0.0.1:8080/fhir/metadata`
- **SNOMED CT Browser local**: `http://127.0.0.1:80`

### Paso 4. Ingesta automatizada de paquetes SNOMED CT RF2
Los paquetes oficiales RF2 están sujetos a licencia de SNOMED International (portal MLDS / MINSAL Chile) y por ello no se distribuyen en GitHub. Una vez descargados en la carpeta `~/Downloads` (o ajustando las constantes `ZIP_INT_NAME` / `ZIP_ES_NAME` en [`importar_snomed.py`](../importar_snomed.py)):
1. `SnomedCT_InternationalRF2_PRODUCTION_*.zip` → se importa en rama `MAIN`.
2. `SnomedCT_SpanishRelease-es_PRODUCTION_*.zip` → crea `CodeSystem` `SNOMEDCT-ES` y se importa en rama `MAIN/SNOMEDCT-ES`.
3. Opcionalmente, la **Extensión Nacional de Chile** (`módulo 11000172109`) cuenta con soporte estructural en [`configuracion.py`](../configuracion.py).

Ejecutar la ingesta automatizada:
```powershell
python importar_snomed.py
```
El script crea los jobs `SNAPSHOT`, sube los archivos ZIP, monitorea el progreso cada 15 segundos y valida al finalizar una consulta en español (`apendicitis`) sobre `MAIN/SNOMEDCT-ES`.

> **Operación sin Docker**: Si se desea evaluar la plataforma sin levantar contenedores Docker, la cascada híbrida de 5 niveles de [`normalizador_snomed.py`](../normalizador_snomed.py) recurre automáticamente al catálogo clínico verificado local y a los servidores públicos HL7 FHIR R4 (`https://tx.fhir.org/r4` y `https://r4.ontoserver.csiro.au/fhir`).

### Paso 5. Configurar Ollama para inferencia IA local (4 GB VRAM)
Instalar Ollama y descargar al menos un modelo compacto de 3B–4B parámetros (opcionalmente un modelo de visión para digitalización offline por cámara):
```powershell
ollama pull qwen3:4b
ollama pull qwen2.5:3b
# Opcional para digitalización por cámara 100% offline:
ollama pull qwen2.5vl:3b
```
Al iniciar `buscar_snomed.py`, el sistema invoca automáticamente `precalentar_modelo_ollama()` en segundo plano con `keep_alive="30m"` y `think=False` (en familia Qwen3) para evitar latencias de arranque en frío.

### Paso 6. Iniciar el Sistema Clínico de Urgencias
```powershell
python buscar_snomed.py
```
Al arrancar:
1. Inicializa automáticamente las 13 tablas SQLite WAL en `retroalimentacion.db`, siembra los 6 usuarios RBAC oficiales, los 8 boxes de urgencia y los pacientes sintéticos iniciales si la base aún no existe.
2. Inicia `ThreadingHTTPServer` en `http://0.0.0.0:8000` (accesible desde cualquier PC/tablet en la misma LAN/Wi-Fi).
3. Si `DISABLE_HTTPS_TUNNEL=0`, descarga automáticamente `cloudflared` (si no existe en `tools/`) y levanta un túnel HTTPS oficial verificado (`https://*.trycloudflare.com`), habilitando contexto seguro para **micrófono y cámara** en teléfonos Android y iPhone sin avisos de certificado autofirmado.
4. Para operar 100% offline en intranet sin túnel externo:
```powershell
$env:DISABLE_HTTPS_TUNNEL="1"; python buscar_snomed.py
```

---

## B.3 Verificación Funcional Rápida (Smoke Tests)

1. **Verificación sintáctica completa**:
```powershell
python -m py_compile *.py
```
2. **Prueba unitaria del ciclo de 4 capas del Agente IA y memoria SQLite**:
```powershell
python test_agente.py
```
3. **Verificación de endpoints operativos** (con `buscar_snomed.py` activo):
- `GET http://127.0.0.1:8000/` → Portal de acceso con 5 tarjetas visibles (`admin` oculto).
- `GET http://127.0.0.1:8000/api/search?term=apendicitis` → Resultados SNOMED CT JSON.
- `GET http://127.0.0.1:8000/api/agente/estado` → Estado de Ollama local y Gemini Cloud.
- `GET http://127.0.0.1:8000/api/server/network-info` → IP LAN y URL del túnel HTTPS.

---

## B.4 Resolución de Problemas Frecuentes (Troubleshooting)

| Síntoma | Causa raíz | Solución |
|---|---|---|
| Respuestas lentas de Ollama (~2.000 ms extra en Windows) | Resolución DNS de `localhost` hacia IPv6 `::1` antes de IPv4. | Verificar `OLLAMA_BASE_URL=http://127.0.0.1:11434` en `.env` (forzado por defecto en `gestor_modelos.py`). |
| OOM / reinicio de Elasticsearch en Docker | Memoria insuficiente asignada a WSL2/Docker Desktop. | Asegurar ≥ 8 GB en `.wslconfig` (`memory=8GB`) y usar `deploy/docker-compose.snowstorm.yml` (heap 3,5 GB). |
| Cámara o micrófono bloqueados en celular por HTTP LAN | Los navegadores modernos exigen *Secure Context* (`https://`) para `getUserMedia` y Web Speech API fuera de `localhost`. | Mantener `DISABLE_HTTPS_TUNNEL=0` y acceder mediante la URL `https://*.trycloudflare.com` mostrada al arrancar. |
| Error HTTP 503 en Gemini Cloud | Congestión temporal o cuota agotada de un modelo específico. | El sistema rota automáticamente mediante *cooldown* hacia modelos alternativos o desciende a Ollama / extractor NLP local. |
| Puertos `8000` u `8080` ocupados | Instancia previa activa. | Configurar `PORT=8001` en `.env` o detener procesos previos; `tunel_https_seguro.py` limpia automáticamente procesos `cloudflared` huérfanos. |

---

## B.5 Hoja de Ruta para Continuidad Futura y Paso a Producción Hospitalaria

Para proyectar esta plataforma desde un prototipo validado en entorno LAN hacia un entorno asistencial productivo conforme a la **Ley N° 19.628** (Protección de la Vida Privada), **Ley N° 21.719** (nueva Ley de Protección de Datos Personales) y **Ley N° 20.584** (Derechos y Deberes de los Pacientes) en Chile:

1. **Seguridad y Cifrado Institucional**: reemplazar el túnel rápido `trycloudflare` por proxy inverso institucional (**Nginx / Caddy** con certificado TLS X.509 interno), migrar el almacén de sesiones en memoria hacia **Redis** o SQLite con expiración estricta, habilitar políticas restrictivas de CORS, hashing con **Argon2id/bcrypt** y federación de identidades con **Active Directory / LDAP / OIDC** del hospital.
2. **Base de Datos de Alta Concurrencia**: migrar el backend de persistencia de SQLite WAL hacia **PostgreSQL** con particionamiento de auditoría y replicación síncrona cuando la concurrencia supere múltiples servicios de urgencia simultáneos.
3. **Integración RCE / Interoperabilidad MINSAL**: conectar los endpoints `/api/fhir/Patient/{id}/$summary` y `/api/fhir/ips/importar` al bus de interoperabilidad institucional (HL7 Chile Core / HAPI FHIR) e incorporar el paquete oficial de la **Extensión Nacional SNOMED CT Chile** (DEIS/MINSAL, módulo `11000172109`) en la rama dedicada de Snowstorm.
4. **Evaluación Clínica Prospectiva**: conducir una evaluación ciega con estándar de oro anotado por especialistas en Medicina de Urgencia para reportar precisión, sensibilidad (*recall*) y puntaje F1 estratificados por categoría ESI, jerga coloquial chilena y calidad de fotografía manuscrita.
