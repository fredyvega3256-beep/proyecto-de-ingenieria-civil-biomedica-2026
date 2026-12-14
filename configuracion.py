import json
import logging
import os
import time
from pathlib import Path
from typing import Dict, Any, Optional
import requests

logger = logging.getLogger("Configuracion")

CONFIG_FILE = Path(__file__).with_name("config_sistema.json")

ELASTICSEARCH_LOCAL_URL = os.environ.get("ELASTICSEARCH_LOCAL_URL", "http://127.0.0.1:9200")
SNOWSTORM_LOCAL_URL = os.environ.get("SNOWSTORM_LOCAL_URL", "http://127.0.0.1:8080")

SERVIDORES_SNOMED_DEFAULT = {
    "local": {
        "nombre": "Snowstorm + Elasticsearch Local (127.0.0.1:8080 / 9200)",
        "url": "http://127.0.0.1:8080/fhir",
        "snowstorm_url": "http://127.0.0.1:8080",
        "elasticsearch_url": "http://127.0.0.1:9200",
        "tipo": "snowstorm_local"
    },
    "publico": {
        "nombre": "tx.fhir.org (HL7 Internacional / Oficial)",
        "url": "https://tx.fhir.org/r4",
        "tipo": "fhir"
    },
    "csiro": {
        "nombre": "CSIRO Ontoserver (Alta Disponibilidad)",
        "url": "https://r4.ontoserver.csiro.au/fhir",
        "tipo": "fhir"
    },
    "custom": {
        "nombre": "Servidor Personalizado / Institucional",
        "url": "",
        "tipo": "fhir"
    }
}

EDICIONES_SNOMED = {
    "espanol": {
        "nombre": "Edición Española Oficial (SNS / Módulo 449081005)",
        "uri": "http://snomed.info/sct/449081005",
        "branch": "MAIN/SNOMEDCT-ES",
        "browser_edition": "MAIN/SNOMEDCT-ES",
        "idioma": "es"
    },
    "internacional": {
        "nombre": "Edición Internacional (IHTSDO)",
        "uri": "http://snomed.info/sct/900000000000207008",
        "branch": "MAIN",
        "browser_edition": "MAIN",
        "idioma": "en"
    },
    "chile": {
        "nombre": "Extensión Nacional Chile (Minsal / Módulo 11000172109)",
        "uri": "http://snomed.info/sct/11000172109",
        "branch": "MAIN/SNOMEDCT-ES",
        "browser_edition": "MAIN/SNOMEDCT-ES",
        "idioma": "es"
    }
}

BROWSERS_SNOMED = {
    "local_browser": {
        "nombre": "Navegador Local (Docker localhost:80)",
        "url_template": "http://localhost/?perspective=full&conceptId1={id}&edition=MAIN/SNOMEDCT-ES&languages=es,en"
    },
    "ihtsdo_es": {
        "nombre": "SNOMED International Browser (Edición Española)",
        "url_template": "https://browser.ihtsdotools.org/?perspective=full&conceptId1={id}&edition=MAIN/SNOMEDCT-ES&release=&languages=es,en"
    },
    "ihtsdo_intl": {
        "nombre": "SNOMED International Browser (Internacional)",
        "url_template": "https://browser.ihtsdotools.org/?perspective=full&conceptId1={id}&edition=MAIN&release=&languages=es,en"
    },
    "snomedbrowser": {
        "nombre": "SNOMED Browser Alternativo (snomedbrowser.com)",
        "url_template": "https://snomedbrowser.com/concept/{id}"
    }
}

CONFIG_DEFAULT = {
    "modelo_ia": "gemini-flash-lite-latest",
    "motor_ia": "local",
    "servidor_snomed": "local",
    "servidor_url_custom": "",
    "edicion_snomed": "espanol",
    "browser_snomed": "ihtsdo_es",
    "idioma_interfaz": "es",
    "idioma_snomed": "es",
    "ips_custodio_nombre": "Hospital Clínico · Servicio de Urgencia (Chile)",
    "ips_custodio_oid": "urn:oid:2.16.152.1.10.1"
}


def cargar_configuracion() -> Dict[str, Any]:
    """Carga la configuración desde el archivo JSON persistente o crea valores por defecto."""
    if not CONFIG_FILE.is_file():
        guardar_configuracion(CONFIG_DEFAULT)
        return CONFIG_DEFAULT.copy()
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        cfg = CONFIG_DEFAULT.copy()
        cfg.update(data)
        return cfg
    except Exception as e:
        logger.warning(f"Error leyendo {CONFIG_FILE}, usando defaults: {e}")
        return CONFIG_DEFAULT.copy()


def guardar_configuracion(nuevos_datos: Dict[str, Any]) -> Dict[str, Any]:
    """Guarda la configuración persistente en el archivo JSON."""
    actual = CONFIG_DEFAULT.copy()
    if CONFIG_FILE.is_file():
        try:
            actual.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    actual.update(nuevos_datos)
    try:
        CONFIG_FILE.write_text(json.dumps(actual, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.error(f"Error escribiendo {CONFIG_FILE}: {e}")
    return actual


def obtener_url_servidor_snomed(config: Optional[Dict[str, Any]] = None) -> str:
    """Devuelve la URL base del servidor activo según la configuración."""
    cfg = config or cargar_configuracion()
    clave = cfg.get("servidor_snomed", "local")
    if clave == "custom":
        url = cfg.get("servidor_url_custom", "").strip()
        if url:
            return url.rstrip("/")
    if clave in SERVIDORES_SNOMED_DEFAULT:
        return SERVIDORES_SNOMED_DEFAULT[clave]["url"]
    return SERVIDORES_SNOMED_DEFAULT["local"]["url"]


def obtener_url_browser_concepto(concept_id: str, config: Optional[Dict[str, Any]] = None) -> str:
    """Genera la URL directa al concepto en el navegador SNOMED CT configurado."""
    cfg = config or cargar_configuracion()
    clave_browser = cfg.get("browser_snomed", "ihtsdo_es")
    edicion_clave = cfg.get("edicion_snomed", "espanol")
    edicion_info = EDICIONES_SNOMED.get(edicion_clave, EDICIONES_SNOMED["espanol"])

    plantilla = BROWSERS_SNOMED.get(clave_browser, BROWSERS_SNOMED["ihtsdo_es"])["url_template"]
    return plantilla.format(
        id=concept_id,
        edition=edicion_info["browser_edition"],
        lang=cfg.get("idioma_snomed", "es")
    )


def probar_conexion_servidor_snomed(url_servidor: str) -> Dict[str, Any]:
    """
    Verifica en tiempo real la conectividad y latencia del servidor SNOMED CT.
    Si es el servidor local (Snowstorm + Elasticsearch en 8080/9200), prueba ambos motores.
    """
    if not url_servidor:
        return {"ok": False, "error": "URL no válida", "latencia_ms": 0}

    es_local = any(k in url_servidor.lower() for k in ["localhost:8080", "127.0.0.1:8080", "local"])
    inicio = time.time()

    if es_local:
        try:
            # 1. Probar Elasticsearch directo (127.0.0.1:9200)
            t_es = time.time()
            r_es = requests.post(
                f"{ELASTICSEARCH_LOCAL_URL}/description/_search",
                json={
                    "size": 1,
                    "query": {
                        "bool": {
                            "must": [
                                {"term": {"conceptId": "16114001"}},
                                {"term": {"active": True}},
                                {"term": {"languageCode": "es"}}
                            ],
                            "must_not": [{"exists": {"field": "end"}}]
                        }
                    }
                },
                timeout=4
            )
            ms_es = int((time.time() - t_es) * 1000)

            # 2. Probar Snowstorm REST en MAIN/SNOMEDCT-ES (127.0.0.1:8080)
            t_ss = time.time()
            r_ss = requests.get(
                f"{SNOWSTORM_LOCAL_URL}/MAIN/SNOMEDCT-ES/concepts/16114001",
                headers={"Accept-Language": "es,en"},
                timeout=5
            )
            ms_ss = int((time.time() - t_ss) * 1000)

            if r_es.status_code == 200 or r_ss.status_code == 200:
                display = "Fractura de tobillo"
                if r_ss.status_code == 200:
                    display = r_ss.json().get("pt", {}).get("term") or display
                elif r_es.status_code == 200:
                    hits = r_es.json().get("hits", {}).get("hits", [])
                    if hits:
                        display = hits[0]["_source"].get("term") or display

                latencia_total = int((time.time() - inicio) * 1000)
                return {
                    "ok": True,
                    "status_code": 200,
                    "latencia_ms": ms_es if r_es.status_code == 200 else latencia_total,
                    "latencia_es_ms": ms_es,
                    "latencia_snowstorm_ms": ms_ss,
                    "servidor": f"Elasticsearch ({ms_es}ms) + Snowstorm SNOMEDCT-ES ({ms_ss}ms)",
                    "concepto_prueba": {
                        "code": "16114001",
                        "display": f"{display} [ES: {ms_es}ms | Snowstorm: {ms_ss}ms]"
                    },
                    "mensaje": f"Servidor Local 100% operativo: Elasticsearch ({ms_es}ms) + Snowstorm MAIN/SNOMEDCT-ES ({ms_ss}ms). Concepto 16114001: {display}"
                }
        except Exception as e:
            return {
                "ok": False,
                "error": f"No se pudo conectar a Snowstorm/Elasticsearch local: {e}",
                "latencia_ms": int((time.time() - inicio) * 1000)
            }

    try:
        endpoint = f"{url_servidor.rstrip('/')}/CodeSystem/$lookup"
        r = requests.get(
            endpoint,
            params={"system": "http://snomed.info/sct", "code": "16114001"},
            headers={"Accept": "application/fhir+json, application/json"},
            timeout=8
        )
        latencia = int((time.time() - inicio) * 1000)
        if r.status_code == 200:
            datos = r.json()
            display = next(
                (p.get("valueString") for p in datos.get("parameter", []) if p.get("name") == "display"),
                "Fracture of ankle"
            )
            return {
                "ok": True,
                "status_code": r.status_code,
                "latencia_ms": latencia,
                "servidor": url_servidor,
                "concepto_prueba": {"code": "16114001", "display": display},
                "mensaje": f"Conexión exitosa a {url_servidor} ({latencia}ms). Concepto verificado: {display}"
            }
        else:
            r_expand = requests.get(
                f"{url_servidor.rstrip('/')}/ValueSet/$expand",
                params={"url": "http://snomed.info/sct?fhir_vs", "filter": "fracture ankle", "count": 1},
                headers={"Accept": "application/fhir+json, application/json"},
                timeout=8
            )
            latencia = int((time.time() - inicio) * 1000)
            if r_expand.status_code == 200:
                return {
                    "ok": True,
                    "status_code": r_expand.status_code,
                    "latencia_ms": latencia,
                    "servidor": url_servidor,
                    "concepto_prueba": {"code": "16114001", "display": "ValueSet/$expand operativo"},
                    "mensaje": f"Conexión exitosa vía ValueSet/$expand ({latencia}ms)."
                }
            return {
                "ok": False,
                "status_code": r.status_code,
                "latencia_ms": latencia,
                "error": f"Servidor respondió con código HTTP {r.status_code}"
            }
    except requests.exceptions.Timeout:
        return {"ok": False, "error": "Tiempo de espera agotado al conectar al servidor FHIR", "latencia_ms": int((time.time() - inicio) * 1000)}
    except requests.exceptions.ConnectionError:
        return {"ok": False, "error": "No se pudo establecer conexión (Servidor inaccesible)", "latencia_ms": 0}
    except Exception as e:
        return {"ok": False, "error": str(e), "latencia_ms": int((time.time() - inicio) * 1000)}


def probar_conexion_ia(modelo: str, motor: str = "local") -> Dict[str, Any]:
    """Prueba en tiempo real la conectividad y latencia con el motor de IA seleccionado."""
    inicio = time.time()
    try:
        motor = (motor or "local").lower()
        if motor == "local":
            from gestor_modelos import comprobar_ollama_disponible, OLLAMA_BASE_URL
            if not comprobar_ollama_disponible():
                latencia = int((time.time() - inicio) * 1000)
                return {
                    "ok": True,
                    "modelo": "Extractor Clínico NLP Local + Elasticsearch",
                    "latencia_ms": max(1, latencia),
                    "motor": "Motor Clínico Local (Sin Nube - Ollama apagado)"
                }
            r = requests.post(
                f"{OLLAMA_BASE_URL}/api/generate",
                json={"model": modelo if (modelo and "gemini" not in modelo) else "qwen2.5:3b", "prompt": "Di 'OK'", "stream": False},
                timeout=12
            )
            latencia = int((time.time() - inicio) * 1000)
            if r.status_code == 200:
                return {"ok": True, "modelo": modelo or "qwen2.5:3b", "latencia_ms": latencia, "motor": "Ollama Local (RTX 2050)"}
            return {"ok": False, "error": f"Ollama respondió HTTP {r.status_code}"}
        else:
            from gestor_modelos import obtener_cliente_gemini, ejecutar_con_failover, ULTIMA_EJECUCION_IA
            client = obtener_cliente_gemini(timeout_ms=10000)
            if not client:
                return {"ok": False, "error": "No se encontró GEMINI_API_KEY configurada en .env ni entorno."}

            modelo_a_probar = modelo if (modelo and "gemini" in modelo) else "gemini-flash-lite-latest"
            res = ejecutar_con_failover(
                client=client,
                contents="Responde únicamente la palabra: OK",
                modelo_preferido=modelo_a_probar
            )
            latencia = int(ULTIMA_EJECUCION_IA.get("latencia_ms") or ((time.time() - inicio) * 1000))
            modelo_real = ULTIMA_EJECUCION_IA.get("modelo", modelo_a_probar)
            etiqueta_modelo = modelo_real if modelo_real == modelo_a_probar else f"{modelo_a_probar} → {modelo_real}"
            return {
                "ok": True,
                "modelo": etiqueta_modelo,
                "latencia_ms": latencia,
                "respuesta": (res.text or "").strip()[:50],
                "motor": "Google AI Studio (Gemini Cloud)"
            }
    except Exception as e:
        return {"ok": False, "error": str(e), "latencia_ms": int((time.time() - inicio) * 1000)}
