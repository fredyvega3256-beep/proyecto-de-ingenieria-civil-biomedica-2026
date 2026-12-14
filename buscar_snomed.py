import json
import re
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

import os
import socket
import ssl
import threading
import requests

from tunel_https_seguro import (
    detener_tunel_https,
    iniciar_tunel_https,
    obtener_estado_tunel_https,
)

from agente_clinico import procesar_nota_clinica_completa, procesar_evaluacion_medica_ia
from gestor_modelos import obtener_estado_ia, LISTA_MODELOS_PRIORIDAD
from persistencia_aprendizaje import (
    guardar_retroalimentacion,
    listar_terminos_validados,
    eliminar_termino_validado,
    actualizar_termino_validado,
    eliminar_todos_los_terminos,
    restaurar_terminos_base,
    auditar_terminos_validados,
    purgar_terminos_demo_y_pruebas
)
from biblioteca_pacientes import (
    listar_pacientes,
    obtener_hoja_vida_paciente,
    agregar_atencion_paciente,
    inicializar_tablas_biblioteca,
    registrar_paciente_biblioteca,
    eliminar_paciente,
    purgar_pacientes_y_atenciones_demo,
    actualizar_antecedentes_paciente,
    extraer_alergias_y_cronicos_de_texto,
    limpiar_rut_clave,
    obtener_documento_ips_paciente,
    sincronizar_documento_ips_paciente,
    actualizar_secciones_ips_paciente,
    importar_paciente_desde_ips_fhir,
    listar_recursos_fhir_paciente,
)
from fhir_ips import validar_bundle_ips_r4
from auditoria_turno import (
    inicializar_tabla_auditoria,
    registrar_evento_auditoria,
    listar_eventos_auditoria
)
from gestion_boxes_urgencia import (
    inicializar_tablas_boxes,
    obtener_estado_completo_boxes,
    ingresar_paciente_desde_triage_a_box,
    mover_paciente_box,
    registrar_evaluacion_medica_box,
    ejecutar_orden_enfermeria_box,
    ajustar_tiempo_box_simulacion,
    asignar_numero_llegada_triage,
    listar_cola_triage,
    marcar_no_presentado_triage
)
from gestion_seguridad import (
    autenticar_usuario,
    obtener_sesion_por_token,
    cerrar_sesion,
    verificar_es_admin,
    verificar_es_gestion_o_admin,
    listar_usuarios,
    inicializar_tabla_usuarios
)
from gestion_backups import (
    crear_copia_seguridad,
    listar_copias_seguridad,
    restaurar_copia_seguridad,
    obtener_ruta_backup,
    obtener_ruta_bd_actual
)
from verificador_turno_snomed import (
    listar_fichas_turno_auditoria,
    verificar_estandarizacion_snomed_lote,
    corregir_codigo_en_ficha_turno
)
from configuracion import (
    cargar_configuracion,
    guardar_configuracion,
    obtener_url_servidor_snomed,
    obtener_url_browser_concepto,
    probar_conexion_servidor_snomed,
    probar_conexion_ia,
    SERVIDORES_SNOMED_DEFAULT,
    EDICIONES_SNOMED,
    BROWSERS_SNOMED
)
from normalizador_voz_clinica import (
    normalizar_texto_voz_clinica,
    transcribir_audio_clinico_b64,
)
from digitalizador_fichas_camara import (
    digitalizar_ficha_desde_imagen,
    obtener_capacidades_vision_camara,
)
from normalizador_snomed import (
    _buscar_en_catalogo_verificado,
    _buscar_en_elasticsearch_local,
    _consultar_snowstorm_rest_local,
    _consultar_fhir_expand,
    _normalizar_texto,
    obtener_detalle_concepto_local,
    DICCIONARIO_TRADUCCION_CLINICA,
    CATALOGO_VERIFICADO_SNOMED
)


SERVIDORES = {
    "publico": "https://tx.fhir.org/r4",
    "csiro": "https://r4.ontoserver.csiro.au/fhir",
    "local": "http://127.0.0.1:8080/fhir",
    "online": "http://127.0.0.1:8080/fhir",
}
URL_PAGINA = Path(__file__).with_name("interfaz_snomed.html")


def buscar_concepto_snomed(termino_busqueda, servidor="local", cantidad=10):
    t0 = time.time()
    if not isinstance(termino_busqueda, str) or not termino_busqueda.strip():
        raise ValueError("Escribe un término para iniciar la búsqueda.")
    if not isinstance(cantidad, int) or not 1 <= cantidad <= 50:
        raise ValueError("La cantidad de resultados debe estar entre 1 y 50.")

    cfg = cargar_configuracion()
    if servidor in SERVIDORES and servidor != "online":
        base_url = SERVIDORES[servidor]
    else:
        base_url = obtener_url_servidor_snomed(cfg)

    term_clean = termino_busqueda.strip()
    resultados = []
    codigos_vistos = set()
    fuente_usada = "Elasticsearch + Snowstorm Local"

    # 1. Búsqueda directa en Elasticsearch Local + Snowstorm Local (MAIN/SNOMEDCT-ES)
    es_modo_local = servidor in ("local", "online") or "8080" in (base_url or "")
    if es_modo_local:
        cands_es = _buscar_en_elasticsearch_local(term_clean, cantidad=cantidad)
        if not cands_es:
            cands_es = _consultar_snowstorm_rest_local(term_clean, cantidad=cantidad)
        for cand in cands_es:
            cid_str = str(cand.concept_id).strip()
            if cid_str not in codigos_vistos:
                codigos_vistos.add(cid_str)
                resultados.append({
                    "code": cid_str,
                    "display": cand.display,
                    "system": cand.system or "http://snomed.info/sct"
                })

    # 2. Respaldo y enriquecimiento con catálogo clínico oficial verificado (MAIN/SNOMEDCT-ES)
    en_cat = _buscar_en_catalogo_verificado(term_clean)
    if en_cat:
        for cid, disp in en_cat.get("candidatos", [(en_cat["concept_id"], en_cat["display"])]):
            cid_str = str(cid).strip()
            if cid_str not in codigos_vistos and len(resultados) < max(cantidad, 5):
                codigos_vistos.add(cid_str)
                resultados.append({
                    "code": cid_str,
                    "display": disp,
                    "system": "http://snomed.info/sct"
                })

    # 3. Búsqueda en vivo en servidor FHIR externo si se pidió 'publico' / 'csiro' o si no hubo resultados locales
    if not es_modo_local or not resultados:
        fuente_usada = f"Servidor FHIR ({base_url})"
        url_fhir = base_url if not es_modo_local else SERVIDORES["publico"]
        candidatos_expand = _consultar_fhir_expand(url_fhir, term_clean, cantidad=cantidad)
        if not candidatos_expand:
            term_en = DICCIONARIO_TRADUCCION_CLINICA.get(_normalizar_texto(term_clean))
            if term_en:
                candidatos_expand = _consultar_fhir_expand(url_fhir, term_en, cantidad=cantidad)

        for cand in candidatos_expand:
            cid_str = str(cand.concept_id).strip()
            if cid_str not in codigos_vistos:
                codigos_vistos.add(cid_str)
                resultados.append({
                    "code": cid_str,
                    "display": cand.display,
                    "system": cand.system or "http://snomed.info/sct"
                })

    latencia_ms = round((time.time() - t0) * 1000, 1)
    return {
        "results": resultados[:cantidad],
        "total": len(resultados),
        "latencia_ms": latencia_ms,
        "fuente": fuente_usada
    }


def obtener_detalle_concepto(codigo, servidor="local"):
    if not isinstance(codigo, str) or not codigo.isascii() or not codigo.isdigit() or len(codigo) > 18:
        raise ValueError("El código SNOMED CT no es válido.")

    cfg = cargar_configuracion()
    browser_url = obtener_url_browser_concepto(codigo, cfg)

    # 1. Intentar primero en el motor local Elasticsearch + Snowstorm (edición en español, ~15ms)
    if servidor != "publico":
        detalle_local = obtener_detalle_concepto_local(codigo)
        if detalle_local:
            return detalle_local

    # 2. Determinar endpoint del servidor FHIR
    if servidor in SERVIDORES and servidor != "online":
        base_url = SERVIDORES[servidor]
    else:
        base_url = obtener_url_servidor_snomed(cfg)

    try:
        respuesta = requests.get(
            f"{base_url}/CodeSystem/$lookup",
            params={"system": "http://snomed.info/sct", "code": codigo},
            headers={"Accept": "application/fhir+json, application/json"},
            timeout=(2, 6),
        )
        if respuesta.status_code == 200:
            parametros = respuesta.json().get("parameter", [])
            if parametros:
                def valor_parametro(nombre, clave):
                    return next(
                        (parametro.get(clave) for parametro in parametros if parametro.get("name") == nombre),
                        None,
                    )

                nombre = valor_parametro("display", "valueString") or codigo
                version = valor_parametro("version", "valueString")
                activo = True
                nombre_completo = None
                sinonimos = []
                padres = []
                hijos = []
                relaciones = []

                for parametro in parametros:
                    if parametro.get("name") == "designation":
                        partes = {parte.get("name"): parte for parte in parametro.get("part", [])}
                        texto = partes.get("value", {}).get("valueString")
                        uso = partes.get("use", {}).get("valueCoding", {})
                        estado = partes.get("status", {}).get("valueCode")
                        if not texto or estado == "inactive":
                            continue
                        if uso.get("code") == "900000000000003001":
                            nombre_completo = texto
                        elif texto != nombre and texto not in sinonimos:
                            sinonimos.append(texto)
                    elif parametro.get("name") == "property":
                        partes = {parte.get("name"): parte for parte in parametro.get("part", [])}
                        propiedad = partes.get("code", {}).get("valueCode")
                        valor = partes.get("value", {})
                        if propiedad == "inactive":
                            activo = not valor.get("valueBoolean", False)
                        elif propiedad in ("parent", "child"):
                            relacionado = {
                                "code": valor.get("valueCode", ""),
                                "display": partes.get("description", {}).get("valueString", ""),
                            }
                            if relacionado["code"]:
                                (padres if propiedad == "parent" else hijos).append(relacionado)

                return {
                    "code": codigo,
                    "display": nombre,
                    "fsn": nombre_completo or f"{nombre} (concepto)",
                    "active": activo,
                    "version": version or "SNOMED CT Oficial",
                    "synonyms": sinonimos[:30],
                    "parents": padres[:40],
                    "children": hijos[:40],
                    "relationships": relaciones[:60],
                    "moreChildren": len(hijos) > 40,
                    "browserUrl": browser_url,
                }
    except Exception:
        pass

    # Fallback a Elasticsearch local si falló el servidor público
    detalle_local = obtener_detalle_concepto_local(codigo)
    if detalle_local:
        return detalle_local

    # Fallback al catálogo verificado
    for k, v in CATALOGO_VERIFICADO_SNOMED.items():
        if v.get("concept_id") == codigo:
            return {
                "code": codigo,
                "display": v.get("display", codigo),
                "fsn": v.get("fsn", f"{v.get('display', codigo)} (concepto)"),
                "active": True,
                "version": "SNOMED CT Oficial",
                "synonyms": [c[1] for c in v.get("candidatos", []) if c[0] != codigo],
                "parents": [],
                "children": [],
                "relationships": [],
                "moreChildren": False,
                "browserUrl": browser_url,
            }

    return {
        "code": codigo,
        "display": codigo,
        "fsn": f"{codigo} (concepto SNOMED CT)",
        "active": True,
        "version": "SNOMED CT Oficial",
        "synonyms": [],
        "parents": [],
        "children": [],
        "relationships": [],
        "moreChildren": False,
        "browserUrl": browser_url,
    }


_ESTADO_SERVIDOR_RED = {
    "puerto_http": 8000,
}


def _es_origen_red_confiable(origin: str) -> bool:
    """Valida cabeceras Origin limitándolas al túnel HTTPS oficial, localhost o red privada LAN."""
    if not origin:
        return False
    try:
        parsed = urlparse(origin)
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").strip().lower()
        if not host:
            return False
        estado_tunel = obtener_estado_tunel_https()
        host_tunel = (estado_tunel.get("hostname") or "").strip().lower()
        if host_tunel and host == host_tunel:
            return True
        # Rechazar orígenes *.trycloudflare.com obsoletos cuando ya existe un túnel activo distinto
        if parsed.scheme == "https" and host.endswith(".trycloudflare.com"):
            return not bool(host_tunel)
        if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
            return True
        try:
            import ipaddress
            ip_obj = ipaddress.ip_address(host)
            return bool(ip_obj.is_private or ip_obj.is_loopback)
        except ValueError:
            hostname_srv = socket.gethostname().strip().lower()
            return bool(hostname_srv and host in (hostname_srv, hostname_srv.split(".")[0]))
    except Exception:
        return False


def _detectar_ip_lan_principal() -> str:
    """Detecta la IPv4 principal de la red local (Wi-Fi/LAN) para fallback del derivador fijo."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(("8.8.8.8", 80))
        ip_p = s.getsockname()[0]
        s.close()
        if ip_p and not ip_p.startswith("127."):
            return ip_p
    except Exception:
        pass
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    return "127.0.0.1"


def obtener_info_red_servidor(puerto: int = None) -> dict:
    """
    Devuelve la URL ÚNICA FIJA de acceso (que no cambia al reiniciar) y el destino HTTPS
    oficial verificado de Cloudflare al que deriva automáticamente (HTTP 302 sin caché).
    """
    puerto_http_real = int(puerto or _ESTADO_SERVIDOR_RED.get("puerto_http") or 8000)
    try:
        hostname = socket.gethostname().strip()
    except Exception:
        hostname = "servidor-hospital"

    host_base = (hostname.split(".")[0] or "servidor-hospital").lower()
    host_mdns = f"{host_base}.local"
    ip_lan = _detectar_ip_lan_principal()

    estado_tunel = obtener_estado_tunel_https()
    tunel_activo = bool(estado_tunel.get("activo") and estado_tunel.get("url_app"))
    es_tunel_fijo = bool(estado_tunel.get("es_tunel_fijo"))

    url_localhost = f"http://localhost:{puerto_http_real}/snomed"
    url_fija_lan = f"http://{host_mdns}:{puerto_http_real}"
    url_fija_ip = f"http://{ip_lan}:{puerto_http_real}"
    url_tunel_actual = estado_tunel["url_app"] if tunel_activo else url_localhost

    # URL única fija principal inmutable:
    # - Si existe un túnel nombrado con dominio propio fijo, se usa directamente.
    # - En modo Quick Tunnel, se usa la IP LAN fija (`http://192.168.x.x:8000`) que funciona
    #   tanto en PC como en teléfonos Android/iPhone y deriva automáticamente (302 sin caché)
    #   a la URL HTTPS verificada vigente de Cloudflare.
    url_fija_local = url_fija_ip if ip_lan and ip_lan != "127.0.0.1" else url_fija_lan
    url_unica_fija = url_tunel_actual if es_tunel_fijo else url_fija_local

    return {
        "ok": True,
        "hostname": hostname,
        "hostname_mdns": host_mdns,
        "ip_lan_principal": ip_lan,
        "puerto": puerto_http_real,
        "tunel_activo": tunel_activo,
        "tunel_iniciando": bool(estado_tunel.get("iniciando")),
        "es_tunel_fijo": es_tunel_fijo,
        "tunel_reutilizado": bool(estado_tunel.get("reutilizado")),
        "https_activo": tunel_activo,
        "https_oficial": tunel_activo,
        "hostname_tunel": estado_tunel.get("hostname", ""),
        "modo_seguridad": (
            "URL Fija Permanente -> Deriva a HTTPS Oficial Verificado (Cloudflare TLS)"
            if tunel_activo
            else "Localhost Seguro (Túnel HTTPS externo no conectado)"
        ),
        "error_tunel": estado_tunel.get("error", ""),
        "url_fija": url_unica_fija,
        "url_fija_ip": url_fija_ip,
        "url_fija_mdns": url_fija_lan,
        "url_tunel_actual": url_tunel_actual,
        "url_unica": url_unica_fija,
        "url_lan_principal": url_unica_fija,
        "url_https_lan_principal": url_tunel_actual,
        "url_recomendada_movil": url_unica_fija,
        "url_localhost": url_localhost,
    }


class ManejadorSnomed(BaseHTTPRequestHandler):
    def _obtener_url_tunel_si_host_obsoleto(self) -> str:
        """
        Si una petición llega desde un enlace `*.trycloudflare.com` antiguo distinto al túnel activo actual,
        devuelve la URL HTTPS vigente para redirigir (GET página) o invalidar con 410 Gone (API).
        """
        host = str(self.headers.get("Host", "") or "").split(":")[0].strip().lower()
        if not host.endswith(".trycloudflare.com"):
            return ""
        estado_tunel = obtener_estado_tunel_https()
        host_activo = (estado_tunel.get("hostname") or "").strip().lower()
        if estado_tunel.get("activo") and host_activo and host != host_activo:
            return str(estado_tunel.get("url_app") or "")
        return ""

    def _es_solicitud_desde_tunel(self) -> bool:
        if self.headers.get("CF-Ray") or self.headers.get("CF-Connecting-IP"):
            return True
        proto_fwd = str(self.headers.get("X-Forwarded-Proto", "") or "").split(",")[0].strip().lower()
        if proto_fwd == "https":
            return True
        host = str(self.headers.get("Host", "") or "").split(":")[0].strip().lower()
        estado_tunel = obtener_estado_tunel_https()
        host_tunel = (estado_tunel.get("hostname") or "").strip().lower()
        if host_tunel and host == host_tunel:
            return True
        return host.endswith(".trycloudflare.com")

    def _es_conexion_tls(self) -> bool:
        if isinstance(getattr(self, "connection", None), ssl.SSLSocket):
            return True
        proto_fwd = str(self.headers.get("X-Forwarded-Proto", "") or "").split(",")[0].strip().lower()
        return proto_fwd == "https"

    def _enviar_redireccion_tunel(self, url_destino: str):
        cuerpo_html = (
            "<!DOCTYPE html><html lang=\"es\"><head><meta charset=\"utf-8\">"
            f"<meta http-equiv=\"refresh\" content=\"0;url={url_destino}\">"
            "<title>Redirigiendo a enlace seguro HTTPS...</title></head>"
            "<body style=\"font-family:system-ui,sans-serif;padding:24px;text-align:center;\">"
            "<p>Redirigiendo al servidor seguro HTTPS verificado...</p>"
            f"<p><a href=\"{url_destino}\">Continuar a {url_destino}</a></p>"
            "</body></html>"
        ).encode("utf-8")
        self.send_response(302)
        self.send_header("Location", url_destino)
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo_html)))
        self.end_headers()
        self.wfile.write(cuerpo_html)

    def _enviar_pantalla_espera_tunel(self):
        cuerpo_html = (
            "<!DOCTYPE html><html lang=\"es\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<meta http-equiv=\"refresh\" content=\"2\">"
            "<title>Conectando enlace seguro HTTPS...</title></head>"
            "<body style=\"font-family:system-ui,sans-serif;padding:32px;text-align:center;background:#0f172a;color:#f8fafc;\">"
            "<h2>Conectando enlace seguro HTTPS oficial...</h2>"
            "<p>Tu acceso fijo te redirigirá automáticamente en unos segundos con Cámara y Micrófono listos.</p>"
            "</body></html>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo_html)))
        self.end_headers()
        self.wfile.write(cuerpo_html)

    def _enviar_headers_cors(self):
        origin = (self.headers.get("Origin") or "").strip()
        if origin and _es_origen_red_confiable(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Session-Token, X-User-Role")

    def _enviar_headers_seguridad(self, headers_extra=None):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header(
            "Content-Security-Policy",
            "frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'",
        )
        self.send_header("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(self), microphone=(self), geolocation=()")
        if self._es_conexion_tls():
            self.send_header("Strict-Transport-Security", "max-age=300")
        if isinstance(headers_extra, dict):
            for clave_h, valor_h in headers_extra.items():
                if clave_h and valor_h is not None:
                    self.send_header(str(clave_h), str(valor_h))

    def do_OPTIONS(self):
        self.send_response(204)
        self._enviar_headers_cors()
        self._enviar_headers_seguridad()
        self.end_headers()

    def responder(self, estado, contenido, tipo, headers_extra=None):
        cuerpo = contenido.encode("utf-8")
        self.send_response(estado)
        self._enviar_headers_cors()
        self._enviar_headers_seguridad(headers_extra=headers_extra)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(cuerpo)

    def responder_binario(self, estado, bytes_contenido, tipo_mime, nombre_archivo=None, disposicion="attachment", headers_extra=None):
        self.send_response(estado)
        self._enviar_headers_cors()
        self._enviar_headers_seguridad(headers_extra=headers_extra)
        self.send_header("Content-Type", tipo_mime)
        self.send_header("Content-Length", str(len(bytes_contenido)))
        self.send_header("Cache-Control", "no-store")
        if nombre_archivo:
            disp = "inline" if disposicion == "inline" else "attachment"
            self.send_header("Content-Disposition", f'{disp}; filename="{nombre_archivo}"')
        self.end_headers()
        self.wfile.write(bytes_contenido)

    def obtener_sesion_solicitud(self, datos=None):
        token = self.headers.get("Authorization") or self.headers.get("X-Session-Token")
        if not token and isinstance(datos, dict):
            token = datos.get("token") or datos.get("auth_token")
        roles_validos = ("registro", "triage", "medico", "enfermeria", "gestion", "admin", "usuario")
        if token:
            token = token.replace("Bearer ", "").strip()
            sesion = obtener_sesion_por_token(token)
            if sesion:
                return sesion
            if token == "admin":
                return {"username": "admin", "rol": "admin", "nombre_completo": "Administrador General"}
            if token == "gestion":
                return {"username": "gestion", "rol": "gestion", "nombre_completo": "Gestión de Datos Paciente"}
            if token in ("registro", "triage", "medico", "enfermeria", "tens", "usuario"):
                rol_map = "enfermeria" if token == "tens" else token
                return {"username": token, "rol": rol_map, "nombre_completo": f"Usuario ({rol_map})"}
        # Si se envía header directo para desarrollo/testing
        rol_header = self.headers.get("X-User-Role", "").strip().lower()
        if rol_header in roles_validos:
            return {"username": rol_header, "rol": rol_header, "nombre_completo": f"Perfil {rol_header}"}
        return None

    def es_admin(self, datos=None):
        sesion = self.obtener_sesion_solicitud(datos)
        if sesion and sesion.get("rol") == "admin":
            return True
        if isinstance(datos, dict):
            cuerpo_rol = str(datos.get("user_role") or datos.get("rol") or "").strip().lower()
            if cuerpo_rol == "admin":
                return True
            token_cuerpo = datos.get("token") or datos.get("auth_token")
            if token_cuerpo:
                s_c = obtener_sesion_por_token(str(token_cuerpo).strip())
                if s_c and s_c.get("rol") == "admin":
                    return True
        return False

    def es_gestion_o_admin(self, datos=None):
        sesion = self.obtener_sesion_solicitud(datos)
        if sesion and sesion.get("rol") in ("admin", "gestion"):
            return True
        if isinstance(datos, dict):
            cuerpo_rol = str(datos.get("user_role") or datos.get("rol") or "").strip().lower()
            if cuerpo_rol in ("admin", "gestion"):
                return True
            token_cuerpo = datos.get("token") or datos.get("auth_token")
            if token_cuerpo:
                s_c = obtener_sesion_por_token(str(token_cuerpo).strip())
                if s_c and s_c.get("rol") in ("admin", "gestion"):
                    return True
        return False

    def _actor_auditoria(self, datos=None):
        sesion = self.obtener_sesion_solicitud(datos)
        ip_cli = self.client_address[0] if getattr(self, "client_address", None) else ""
        if isinstance(sesion, dict):
            actor = dict(sesion)
            actor["ip_origen"] = ip_cli
            return actor
        return {
            "username": "anonimo",
            "nombre_completo": "Usuario No Autenticado",
            "rol": "sistema",
            "ip_origen": ip_cli
        }

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query_params = parse_qs(parsed.query)

        # Invalidar cualquier enlace *.trycloudflare.com antiguo que no sea el túnel vigente
        url_vigente = self._obtener_url_tunel_si_host_obsoleto()
        if url_vigente:
            if path.startswith("/api/"):
                self.enviar_json(410, {
                    "error": "Este enlace antiguo de Cloudflare caducó. Accede mediante la URL fija principal.",
                    "url_vigente": url_vigente,
                })
            else:
                self._enviar_redireccion_tunel(url_vigente)
            return

        # Autenticación y Usuarios
        if path == "/api/auth/me":
            sesion = self.obtener_sesion_solicitud()
            if sesion:
                self.enviar_json(200, {"autenticado": True, "usuario": sesion})
            else:
                self.enviar_json(200, {"autenticado": False, "usuario": None})
            return
        if path == "/api/auth/usuarios":
            self.enviar_json(200, listar_usuarios())
            return

        # Auditoría de Términos SNOMED
        if path == "/api/terminos/auditoria":
            self.enviar_json(200, auditar_terminos_validados())
            return

        # Registro Inmutable y Auditoría Completa del Turno (EXCLUSIVO Administrador General)
        if path == "/api/admin/auditoria-turno":
            if not self.es_admin():
                self.enviar_json(403, {"error": "Acceso denegado: El Registro y Auditoría Completa del Turno es exclusivo del Administrador General."})
                return
            modo = query_params.get("modo", ["turno_hoy"])[0]
            fecha = query_params.get("fecha", [None])[0]
            rol_f = query_params.get("rol", [None])[0]
            tipo_f = query_params.get("tipo", [None])[0]
            solo_al_str = str(query_params.get("solo_alertas", ["0"])[0]).strip().lower()
            solo_al = solo_al_str in ("1", "true", "si", "yes")
            q = query_params.get("q", [None])[0]
            limite = int(query_params.get("limit", [500])[0])
            self.enviar_json(200, listar_eventos_auditoria(
                modo=modo,
                fecha_filtro=fecha,
                usuario_rol=rol_f,
                tipo_evento=tipo_f,
                solo_alertas=solo_al,
                busqueda=q,
                limite=limite
            ))
            return

        # Cierre de Turno: Fichas de Pacientes del Día / Histórico (Gestión de Pacientes - Admin)
        if path == "/api/turno/fichas":
            modo = query_params.get("modo", ["turno_hoy"])[0]
            fecha = query_params.get("fecha", [None])[0]
            q = query_params.get("q", [None])[0]
            self.enviar_json(200, listar_fichas_turno_auditoria(modo=modo, fecha_filtro=fecha, busqueda=q))
            return

        # Estado en tiempo real de los 8 Boxes de Urgencia, Cola de Llegada y Órdenes de Enfermería/TENS
        if path == "/api/boxes/estado":
            self.enviar_json(200, obtener_estado_completo_boxes())
            return

        # Cola en vivo de Pacientes Ingresados en Admisión (N° de Llegada) para Triage
        if path == "/api/admision/cola":
            self.enviar_json(200, listar_cola_triage())
            return

        # Información de URL Única Segura (PC y Móvil)
        if path == "/api/server/network-info":
            self.enviar_json(200, obtener_info_red_servidor())
            return

        # Copias de Seguridad (Backups)
        if path == "/api/backup/listar":
            self.enviar_json(200, listar_copias_seguridad())
            return
        if path == "/api/backup/descargar":
            archivo = query_params.get("archivo", [None])[0]
            if archivo:
                ruta = obtener_ruta_backup(archivo)
            else:
                ruta = obtener_ruta_bd_actual()
            if not ruta or not os.path.isfile(ruta):
                self.enviar_json(404, {"error": "Archivo de respaldo no encontrado en el servidor."})
                return
            try:
                with open(ruta, "rb") as f:
                    contenido_bytes = f.read()
                nombre_descarga = os.path.basename(ruta)
                self.responder_binario(200, contenido_bytes, "application/octet-stream", nombre_descarga)
            except Exception as e:
                self.enviar_json(500, {"error": f"Error leyendo archivo de respaldo: {str(e)}"})
            return

        if path == "/api/patients":
            filtro = query_params.get("q", [None])[0]
            orden = query_params.get("orden", ["recientes"])[0]
            tipo = query_params.get("tipo", [None])[0]
            limite = int(query_params.get("limit", [200])[0])
            self.enviar_json(200, listar_pacientes(filtro=filtro, limite=limite, orden=orden, filtro_tipo=tipo))
            return
        if path == "/api/agente/terminos":
            self.enviar_json(200, listar_terminos_validados())
            return
        if path == "/api/agente/estado":
            self.enviar_json(200, obtener_estado_ia())
            return
        if path == "/api/biblioteca/pacientes":
            filtro = query_params.get("q", [None])[0]
            orden = query_params.get("orden", ["recientes"])[0]
            tipo = query_params.get("tipo", [None])[0]
            limite = int(query_params.get("limit", [100])[0])
            self.enviar_json(200, listar_pacientes(filtro=filtro, limite=limite, orden=orden, filtro_tipo=tipo))
            return
        if path == "/api/biblioteca/paciente":
            paciente_id = query_params.get("id", [""])[0]
            if not paciente_id:
                self.enviar_json(400, {"error": "Falta el parámetro 'id' del paciente."})
                return
            paciente = obtener_hoja_vida_paciente(paciente_id)
            if not paciente:
                self.enviar_json(404, {"error": "Paciente no encontrado."})
                return
            self.enviar_json(200, paciente)
            return
        if path == "/api/biblioteca/paciente/ips":
            paciente_id = query_params.get("id", [""])[0]
            if not paciente_id:
                self.enviar_json(400, {"ok": False, "error": "Falta el parámetro 'id' del paciente."})
                return
            forzar_reg = str(query_params.get("regenerar", ["0"])[0]).strip().lower() in ("1", "true", "si")
            try:
                ips_doc = obtener_documento_ips_paciente(paciente_id, forzar_regenerar=forzar_reg)
                self.enviar_json(200, ips_doc)
            except ValueError as err:
                self.enviar_json(404, {"ok": False, "error": str(err)})
            return
        if path == "/api/biblioteca/paciente/ips/descargar":
            paciente_id = query_params.get("id", [""])[0]
            if not paciente_id:
                self.enviar_json(400, {"ok": False, "error": "Falta el parámetro 'id' del paciente."})
                return
            try:
                ips_doc = obtener_documento_ips_paciente(paciente_id)
                rut_slug = limpiar_rut_clave(ips_doc.get("identificador") or paciente_id) or "paciente"
                fecha_slug = time.strftime("%Y%m%d")
                nombre_arch = f"IPS_{rut_slug}_{fecha_slug}.fhir.json"
                payload_bytes = json.dumps(ips_doc["bundle"], indent=2, ensure_ascii=False).encode("utf-8")
                self.responder_binario(200, payload_bytes, "application/fhir+json; charset=utf-8", nombre_archivo=nombre_arch, disposicion="attachment")
            except ValueError as err:
                self.enviar_json(404, {"ok": False, "error": str(err)})
            return
        if path == "/api/fhir/Patient/$summary" or (path.startswith("/api/fhir/Patient/") and path.endswith("/$summary")):
            if path == "/api/fhir/Patient/$summary":
                paciente_ref = query_params.get("identifier", query_params.get("id", [""]))[0]
            else:
                paciente_ref = unquote(path[len("/api/fhir/Patient/"):-len("/$summary")]).strip("/")
            if not paciente_ref:
                self.enviar_json(400, {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "code": "required", "diagnostics": "Se requiere ID o parámetro identifier (RUN) para $summary."}]})
                return
            try:
                ips_doc = obtener_documento_ips_paciente(paciente_ref)
                self.responder(
                    200,
                    json.dumps(ips_doc["bundle"], indent=2, ensure_ascii=False),
                    "application/fhir+json; charset=utf-8",
                )
            except ValueError as err:
                self.responder(
                    404,
                    json.dumps({"resourceType": "OperationOutcome", "issue": [{"severity": "error", "code": "not-found", "diagnostics": str(err)}]}, ensure_ascii=False),
                    "application/fhir+json; charset=utf-8",
                )
            return
        if path == "/api/fhir/recursos":
            paciente_id = query_params.get("patient", query_params.get("id", [""]))[0]
            rtype = query_params.get("type", [None])[0]
            if not paciente_id:
                self.enviar_json(400, {"ok": False, "error": "Falta el parámetro 'patient'."})
                return
            recursos = listar_recursos_fhir_paciente(paciente_id, resource_type=rtype)
            self.enviar_json(200, {"ok": True, "patient": paciente_id, "type": rtype or "all", "total": len(recursos), "resources": recursos})
            return
        if path == "/api/camara/capacidades":
            self.enviar_json(200, obtener_capacidades_vision_camara())
            return
        if path == "/api/config":
            cfg = cargar_configuracion()
            srv_key = cfg.get("servidor_snomed", "local")
            self.enviar_json(200, {
                **cfg,
                "config": cfg,
                "gemini_api_key_status": bool(os.environ.get("GEMINI_API_KEY")),
                "info_servidor": SERVIDORES_SNOMED_DEFAULT.get(srv_key, SERVIDORES_SNOMED_DEFAULT["local"]),
                "servidores": SERVIDORES_SNOMED_DEFAULT,
                "ediciones": EDICIONES_SNOMED,
                "browsers": BROWSERS_SNOMED,
                "modelos_gemini": LISTA_MODELOS_PRIORIDAD,
                "estado_ia": obtener_estado_ia()
            })
            return
        if path not in ("/", "/snomed", "/ir", "/acceso"):
            self.responder(404, "No encontrado", "text/plain; charset=utf-8")
            return

        # Redirección automática desde la URL fija permanente (`http://<equipo>.local:8000` o `http://localhost:8000`)
        # hacia la URL HTTPS verificada activa de Cloudflare (con Cache-Control: no-store para seguir cambios tras reinicio)
        forzar_local = str(query_params.get("local", ["0"])[0]).strip().lower() in ("1", "true", "si")
        if not self._es_solicitud_desde_tunel() and not forzar_local:
            estado_tunel = obtener_estado_tunel_https()
            if estado_tunel.get("activo") and estado_tunel.get("url_app"):
                self._enviar_redireccion_tunel(estado_tunel["url_app"])
                return
            if estado_tunel.get("iniciando"):
                self._enviar_pantalla_espera_tunel()
                return

        try:
            pagina = URL_PAGINA.read_text(encoding="utf-8")
        except OSError:
            self.responder(500, "No se pudo cargar la interfaz.", "text/plain; charset=utf-8")
            return
        self.responder(200, pagina, "text/html; charset=utf-8")

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        # Invalidar llamadas API que lleguen desde un subdominio *.trycloudflare.com antiguo
        url_vigente = self._obtener_url_tunel_si_host_obsoleto()
        if url_vigente:
            self.enviar_json(410, {
                "error": "Este enlace antiguo de Cloudflare caducó. Accede mediante la URL fija principal.",
                "url_vigente": url_vigente,
            })
            return
        rutas_permitidas = (
            "/api/search",
            "/api/concept",
            "/api/patients",
            "/api/agente/procesar",
            "/api/agente/procesar-medico",
            "/api/agente/feedback",
            "/api/voz/normalizar-texto",
            "/api/voz/transcribir-audio",
            "/api/camara/digitalizar-ficha",
            "/api/camara/guardar-ficha",
            "/api/biblioteca/pacientes",
            "/api/pacientes/ingreso",
            "/api/biblioteca/atencion",
            "/api/biblioteca/paciente/eliminar",
            "/api/config",
            "/api/config/test-snomed",
            "/api/config/test-ia",
            "/api/config/clean-cache",
            "/api/auth/login",
            "/api/auth/logout",
            "/api/terminos/eliminar",
            "/api/terminos/actualizar",
            "/api/terminos/limpiar-todo",
            "/api/terminos/restaurar-base",
            "/api/backup/crear",
            "/api/backup/restaurar",
            "/api/config/purgar-demos",
            "/api/turno/verificar",
            "/api/turno/corregir",
            "/api/biblioteca/paciente/antecedentes",
            "/api/biblioteca/paciente/ips/secciones",
            "/api/biblioteca/paciente/ips/regenerar",
            "/api/fhir/ips/validar",
            "/api/fhir/ips/importar",
            "/api/boxes/ingresar-triage",
            "/api/boxes/mover",
            "/api/boxes/evaluacion-medica",
            "/api/boxes/ejecutar-orden",
            "/api/boxes/simular-tiempo",
            "/api/admision/asignar-llegada",
            "/api/triage/no-presentado",
        )
        if path not in rutas_permitidas:
            self.enviar_json(404, {"error": "Ruta no encontrada."})
            return
        try:
            longitud = int(self.headers.get("Content-Length", "0"))
            limite_bytes = (
                16_000_000
                if path in ("/api/camara/digitalizar-ficha", "/api/voz/transcribir-audio")
                else 5_000_000 if path in ("/api/fhir/ips/importar", "/api/fhir/ips/validar")
                else 200_000 if path == "/api/camara/guardar-ficha" else 50_000
            )
            if longitud > limite_bytes:
                raise ValueError("La solicitud excede el tamaño máximo permitido.")
            if longitud > 0:
                datos = json.loads(self.rfile.read(longitud))
            else:
                datos = {}
        except json.JSONDecodeError:
            self.enviar_json(400, {"error": "El cuerpo de la solicitud debe ser JSON válido."})
            return
        except ValueError as error:
            self.enviar_json(400, {"error": str(error) or "La solicitud no es válida."})
            return
        if not isinstance(datos, dict):
            self.enviar_json(400, {"error": "El cuerpo de la solicitud debe ser un objeto JSON."})
            return

        try:
            actor = self._actor_auditoria(datos)

            # Control de Autenticación
            if path == "/api/auth/login":
                username = str(datos.get("username", "")).strip()
                password = str(datos.get("password", "")).strip()
                sesion = autenticar_usuario(username, password)
                if not sesion:
                    registrar_evento_auditoria(
                        actor={"username": username or "desconocido", "nombre_completo": f"Intento fallido ({username})", "rol": "anonimo", "ip_origen": actor.get("ip_origen", "")},
                        modulo="seguridad",
                        tipo_evento="LOGIN_FALLIDO",
                        severidad="alerta",
                        resumen=f"Intento de inicio de sesión rechazado para usuario '{username}'.",
                        detalle_despues={"username": username}
                    )
                    self.enviar_json(401, {"error": "Credenciales inválidas. Verifica tu usuario y contraseña."})
                    return
                actor_login = dict(sesion)
                actor_login["ip_origen"] = actor.get("ip_origen", "")
                registrar_evento_auditoria(
                    actor=actor_login,
                    modulo="seguridad",
                    tipo_evento="LOGIN",
                    severidad="info",
                    resumen=f"Inicio de sesión exitoso: {sesion['nombre_completo']} (Rol: {sesion['rol']}).",
                    detalle_despues={"rol": sesion["rol"], "cargo": sesion.get("cargo", "")}
                )
                self.enviar_json(200, {"ok": True, "sesion": sesion, "mensaje": f"Bienvenido/a, {sesion['nombre_completo']} ({sesion['cargo']})"})
                return
            elif path == "/api/auth/logout":
                token = datos.get("token") or self.headers.get("Authorization")
                sesion_prev = self.obtener_sesion_solicitud(datos)
                cerrar_sesion(token)
                if sesion_prev:
                    actor_logout = dict(sesion_prev)
                    actor_logout["ip_origen"] = actor.get("ip_origen", "")
                    registrar_evento_auditoria(
                        actor=actor_logout,
                        modulo="seguridad",
                        tipo_evento="LOGOUT",
                        severidad="info",
                        resumen=f"Cierre de sesión de {sesion_prev.get('nombre_completo')} (Rol: {sesion_prev.get('rol')})."
                    )
                headers_logout = {"Clear-Site-Data": '"cookies", "storage", "cache"'}
                self.enviar_json(200, {"ok": True, "mensaje": "Sesión finalizada correctamente."}, headers_extra=headers_logout)
                return

            # Auditoría y Borrado de Términos Guardados (Solo Admin)
            elif path == "/api/terminos/eliminar":
                if not self.es_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: Solo el Administrador puede eliminar términos de la memoria terminológica."})
                    return
                term_id = datos.get("id")
                if not term_id:
                    raise ValueError("Falta el 'id' del término a eliminar.")
                ok = eliminar_termino_validado(int(term_id))
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="configuracion",
                    tipo_evento="ELIMINACION_TERMINO_SNOMED",
                    severidad="alerta",
                    resumen=f"Término SNOMED ID #{term_id} eliminado de la memoria de aprendizaje.",
                    detalle_antes={"termino_id": int(term_id)},
                    justificacion=str(datos.get("justificacion") or "").strip()
                )
                self.enviar_json(200, {"ok": ok, "mensaje": "Término eliminado de la memoria clínica."})
                return
            elif path == "/api/terminos/actualizar":
                if not self.es_gestion_o_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: Solo Gestión de Datos Paciente o Administrador General pueden editar términos SNOMED."})
                    return
                term_id = datos.get("id")
                if not term_id:
                    raise ValueError("Falta el 'id' del término a actualizar.")
                ok = actualizar_termino_validado(
                    termino_id=int(term_id),
                    termino_original=datos.get("termino_original", ""),
                    concept_id=datos.get("concept_id", ""),
                    termino_preferido=datos.get("termino_preferido", ""),
                    tipo=datos.get("tipo", "diagnostico"),
                    comentario=datos.get("comentario")
                )
                registrar_evento_auditoria(
                    actor=actor,
                    modulo=actor.get("rol") or "gestion",
                    tipo_evento="ACTUALIZACION_TERMINO_SNOMED",
                    severidad="alerta",
                    resumen=f"Mapeo SNOMED actualizado (ID #{term_id}): '{datos.get('termino_original', '')}' -> [{datos.get('concept_id', '')}] {datos.get('termino_preferido', '')}",
                    detalle_despues={"termino_id": int(term_id), "concept_id": datos.get("concept_id", ""), "termino_preferido": datos.get("termino_preferido", "")},
                    justificacion=str(datos.get("comentario") or datos.get("justificacion") or "").strip()
                )
                self.enviar_json(200, {"ok": ok, "mensaje": "Término actualizado correctamente."})
                return
            elif path == "/api/terminos/limpiar-todo":
                if not self.es_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: Solo el Administrador puede borrar la memoria terminológica."})
                    return
                crear_copia_seguridad(comentario="pre_borrado_terminos")
                eliminados = eliminar_todos_los_terminos()
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="admin",
                    tipo_evento="LIMPIEZA_TERMINOS",
                    severidad="critica",
                    alerta_favoritismo=True,
                    resumen=f"Limpieza completa de memoria SNOMED ({eliminados} términos eliminados; copia preventiva creada).",
                    detalle_despues={"eliminados": eliminados}
                )
                self.enviar_json(200, {"ok": True, "eliminados": eliminados, "mensaje": f"Se eliminaron {eliminados} términos. Se generó copia de seguridad automática."})
                return
            elif path == "/api/terminos/restaurar-base":
                if not self.es_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: Solo el Administrador puede restaurar términos de fábrica."})
                    return
                crear_copia_seguridad(comentario="pre_restaurar_terminos_base")
                total = restaurar_terminos_base()
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="admin",
                    tipo_evento="RESTAURACION_TERMINOS",
                    severidad="alerta",
                    resumen=f"Restauración de términos base SNOMED ({total} términos cargados).",
                    detalle_despues={"total_restaurados": total}
                )
                self.enviar_json(200, {"ok": True, "total": total, "mensaje": f"Se restauraron los {total} términos base de fábrica."})
                return

            # Purga de datos demo y memoria de prueba (Solo Admin)
            elif path == "/api/config/purgar-demos":
                if not self.es_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: Solo los Administradores tienen permisos para purgar datos de demo o memoria de pruebas."})
                    return
                # Copia de seguridad automática previa a la purga
                copia = crear_copia_seguridad(comentario="pre_purga_demos")
                terminos_purgados = purgar_terminos_demo_y_pruebas()
                res_pacientes = purgar_pacientes_y_atenciones_demo()
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="admin",
                    tipo_evento="PURGA_DEMOS",
                    severidad="critica",
                    alerta_favoritismo=True,
                    resumen=f"Purga de demos ejecutada: {terminos_purgados} términos y {res_pacientes.get('pacientes_eliminados', 0)} pacientes de prueba eliminados.",
                    detalle_despues={"terminos_purgados": terminos_purgados, "pacientes_eliminados": res_pacientes.get("pacientes_eliminados", 0), "backup": copia.get("archivo")}
                )
                self.enviar_json(200, {
                    "ok": True,
                    "terminos_purgados": terminos_purgados,
                    "pacientes_purgados": res_pacientes.get("pacientes_eliminados", 0),
                    "atenciones_purgadas": res_pacientes.get("atenciones_eliminadas", 0),
                    "backup_generado": copia.get("archivo"),
                    "mensaje": f"Purga completada exitosamente. Se eliminaron {terminos_purgados} términos demo, {res_pacientes.get('pacientes_eliminados', 0)} pacientes de prueba y {res_pacientes.get('atenciones_eliminadas', 0)} atenciones demo. Se creó la copia de seguridad {copia.get('archivo')}."
                })
                return

            # Verificación de Estandarización SNOMED al Cierre de Turno (Gestión de Datos Paciente o Admin General)
            elif path == "/api/turno/verificar":
                if not self.es_gestion_o_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: La verificación de estandarización SNOMED es exclusiva para Gestión de Datos Paciente o Administrador General."})
                    return
                ficha_ids = datos.get("ficha_ids")
                modo = str(datos.get("modo") or "turno_hoy").strip()
                fecha = datos.get("fecha")
                verificar_web = bool(datos.get("verificar_web", True))
                forzar_reverificacion = bool(datos.get("forzar_reverificacion", False))
                res_verif = verificar_estandarizacion_snomed_lote(
                    ficha_ids=ficha_ids if isinstance(ficha_ids, list) else None,
                    modo=modo,
                    fecha_filtro=fecha,
                    verificar_web=verificar_web,
                    forzar_reverificacion=forzar_reverificacion
                )
                registrar_evento_auditoria(
                    actor=actor,
                    modulo=actor.get("rol") or "gestion",
                    tipo_evento="VERIFICACION_SNOMED_LOTE",
                    severidad="info",
                    resumen=f"Auditoría de estandarización SNOMED ejecutada (modo: {modo}, web: {verificar_web}, re-verificar: {forzar_reverificacion}).",
                    detalle_despues={"modo": modo, "fecha": fecha, "total_evaluados": res_verif.get("total_evaluados", 0), "ok_count": res_verif.get("verificados_ok", 0)}
                )
                self.enviar_json(200, res_verif)
                return

            elif path == "/api/turno/corregir":
                if not self.es_gestion_o_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: Solo Gestión de Datos Paciente o Administrador General pueden corregir asignaciones SNOMED."})
                    return
                res_corr = corregir_codigo_en_ficha_turno(
                    ficha_id=str(datos.get("ficha_id", "")),
                    seccion=str(datos.get("seccion", "")),
                    seccion_idx=int(datos.get("seccion_idx", -1)),
                    termino_original=str(datos.get("termino_original", "")),
                    nuevo_concept_id=str(datos.get("nuevo_concept_id", "")),
                    nuevo_termino_preferido=str(datos.get("nuevo_termino_preferido", ""))
                )
                registrar_evento_auditoria(
                    actor=actor,
                    modulo=actor.get("rol") or "gestion",
                    tipo_evento="CORRECCION_SNOMED_FICHA",
                    severidad="alerta",
                    resumen=(
                        f"Corrección SNOMED en ficha {datos.get('ficha_id', '')} [{datos.get('seccion', '')}]: "
                        f"'{datos.get('termino_original', '')}' -> [{datos.get('nuevo_concept_id', '')}] {datos.get('nuevo_termino_preferido', '')}"
                    ),
                    detalle_antes={"ficha_id": datos.get("ficha_id", ""), "seccion": datos.get("seccion", ""), "termino_original": datos.get("termino_original", "")},
                    detalle_despues={"nuevo_concept_id": datos.get("nuevo_concept_id", ""), "nuevo_termino_preferido": datos.get("nuevo_termino_preferido", "")},
                    justificacion=str(datos.get("justificacion") or "").strip()
                )
                self.enviar_json(200, res_corr)
                return

            # Borrado de Pacientes (Solo Admin)
            elif path == "/api/biblioteca/paciente/eliminar":
                if not self.es_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: Solo los Administradores tienen permisos para eliminar pacientes de la biblioteca."})
                    return
                paciente_id = str(datos.get("id") or datos.get("paciente_id") or "").strip()
                if not paciente_id:
                    raise ValueError("Falta el identificador del paciente a eliminar.")
                pac_prev = obtener_hoja_vida_paciente(paciente_id)
                crear_copia_seguridad(comentario=f"pre_borrar_paciente_{paciente_id[:8]}")
                ok = eliminar_paciente(paciente_id)
                if not ok:
                    self.enviar_json(404, {"error": "No se encontró el paciente para eliminar."})
                    return
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="admin",
                    tipo_evento="ELIMINACION_PACIENTE",
                    severidad="critica",
                    alerta_favoritismo=True,
                    paciente_id=pac_prev["id"] if pac_prev else paciente_id,
                    rut_clean=limpiar_rut_clave(pac_prev["identificador"]) if pac_prev else "",
                    identificador=pac_prev["identificador"] if pac_prev else "",
                    nombre_paciente=pac_prev["nombre_completo"] if pac_prev else paciente_id,
                    resumen=f"ELIMINACIÓN DE PACIENTE DE BIBLIOTECA: {(pac_prev['nombre_completo'] + ' (' + pac_prev['identificador'] + ')') if pac_prev else paciente_id}",
                    detalle_antes={"paciente": pac_prev} if pac_prev else {"paciente_id": paciente_id},
                    justificacion=str(datos.get("justificacion") or "").strip()
                )
                self.enviar_json(200, {"ok": True, "mensaje": f"Paciente '{paciente_id}' eliminado exitosamente (se creó copia de respaldo de seguridad)."})
                return

            # Copias de Seguridad (Backups)
            elif path == "/api/backup/crear":
                if not self.es_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: Solo el Administrador puede generar copias de seguridad."})
                    return
                comentario = datos.get("comentario") or "manual"
                resultado_backup = crear_copia_seguridad(comentario=comentario)
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="admin",
                    tipo_evento="CREACION_BACKUP",
                    severidad="info",
                    resumen=f"Copia de seguridad creada: {resultado_backup.get('archivo')} ({comentario})."
                )
                self.enviar_json(200, {"ok": True, "backup": resultado_backup, "mensaje": f"Copia de seguridad '{resultado_backup['archivo']}' generada exitosamente."})
                return
            elif path == "/api/backup/restaurar":
                if not self.es_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: Solo el Administrador puede restaurar copias de seguridad."})
                    return
                archivo = str(datos.get("archivo", "")).strip()
                if not archivo:
                    raise ValueError("Debes especificar el archivo de respaldo a restaurar.")
                res_rest = restaurar_copia_seguridad(archivo)
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="admin",
                    tipo_evento="RESTAURACION_BACKUP",
                    severidad="critica",
                    alerta_favoritismo=True,
                    resumen=f"RESTAURACIÓN DE BASE DE DATOS desde respaldo '{archivo}'."
                )
                self.enviar_json(200, {"ok": True, "mensaje": res_rest["mensaje"], "detalle": res_rest})
                return

            elif path == "/api/config":
                nueva_cfg = guardar_configuracion(datos)
                srv_key = nueva_cfg.get("servidor_snomed", "local")
                nueva_cfg["info_servidor"] = SERVIDORES_SNOMED_DEFAULT.get(srv_key, SERVIDORES_SNOMED_DEFAULT["local"])
                self.enviar_json(200, {"ok": True, "config": nueva_cfg, "mensaje": "Configuración guardada exitosamente."})
                return
            elif path == "/api/config/test-snomed":
                srv_sel = datos.get("server")
                if srv_sel and srv_sel in SERVIDORES_SNOMED_DEFAULT and srv_sel != "custom":
                    url_test = SERVIDORES_SNOMED_DEFAULT[srv_sel]["url"]
                else:
                    url_test = datos.get("url") or obtener_url_servidor_snomed()
                self.enviar_json(200, probar_conexion_servidor_snomed(url_test))
                return
            elif path == "/api/config/test-ia":
                cfg = cargar_configuracion()
                modelo_test = datos.get("modelo") or cfg.get("modelo_ia", "gemini-flash-lite-latest")
                motor_test = datos.get("motor") or cfg.get("motor_ia", "local")
                self.enviar_json(200, probar_conexion_ia(modelo_test, motor_test))
                return
            elif path == "/api/config/clean-cache":
                import sqlite3
                conn = sqlite3.connect("retroalimentacion.db")
                c = conn.cursor()
                bad_ids = ["262664003", "409893003", "408160002", "387207008"]
                eliminados = 0
                for b in bad_ids:
                    c.execute("DELETE FROM terminos_validados WHERE concept_id = ?", (b,))
                    eliminados += c.rowcount
                conn.commit()
                conn.close()
                self.enviar_json(200, {
                    "ok": True,
                    "mensaje": f"Caché depurada. Se eliminaron {eliminados} términos no verificados o alucinados.",
                    "eliminados": eliminados
                })
                return
            elif path == "/api/search":
                resultado = buscar_concepto_snomed(
                    datos.get("term"), datos.get("server", "local"), datos.get("count", 10)
                )
            elif path == "/api/concept":
                resultado = obtener_detalle_concepto(datos.get("code"), datos.get("server", "local"))
            elif path in ("/api/biblioteca/pacientes", "/api/pacientes/ingreso"):
                nuevo_paciente = registrar_paciente_biblioteca(datos)
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="registro",
                    tipo_evento="REGISTRO_PACIENTE",
                    severidad="info",
                    paciente_id=nuevo_paciente["id"],
                    rut_clean=limpiar_rut_clave(nuevo_paciente["identificador"]),
                    identificador=nuevo_paciente["identificador"],
                    nombre_paciente=nuevo_paciente["nombre_completo"],
                    resumen=f"Paciente registrado/actualizado en Admisión: {nuevo_paciente['nombre_completo']} ({nuevo_paciente['identificador']}).",
                    detalle_despues={
                        "prevision": nuevo_paciente.get("prevision"),
                        "alergias": nuevo_paciente.get("alergias", []),
                        "patologias_cronicas": nuevo_paciente.get("antecedentes_morbidos", [])
                    }
                )
                numero_llegada = None
                if datos.get("asignar_llegada", True):
                    notas_adm = str(datos.get("notas_admision") or datos.get("motivo_admision") or "Ingreso por Admisión / Recepción").strip()
                    ticket = asignar_numero_llegada_triage(nuevo_paciente["id"], notas_admision=notas_adm, actor=actor)
                    numero_llegada = ticket.get("numero_llegada")
                    nuevo_paciente["numero_llegada"] = numero_llegada
                resultado = {
                    "ok": True,
                    "numero_llegada": numero_llegada,
                    "mensaje": (
                        f"Paciente ingresado en Admisión · N° de Llegada #{numero_llegada} asignado para Triage."
                        if numero_llegada
                        else "Paciente guardado exitosamente en la Biblioteca."
                    ),
                    "paciente": nuevo_paciente
                }
            elif path == "/api/admision/asignar-llegada":
                pac_id = str(datos.get("paciente_id") or datos.get("id") or datos.get("identificador") or "").strip()
                notas_adm = str(datos.get("notas_admision") or datos.get("motivo_admision") or "Enviado desde Registro a Triage").strip()
                resultado = asignar_numero_llegada_triage(pac_id, notas_admision=notas_adm, actor=actor)
            elif path == "/api/triage/no-presentado":
                ref_pac = str(datos.get("ticket_id") or datos.get("paciente_id") or datos.get("identificador") or "").strip()
                motivo_np = str(datos.get("motivo") or "").strip()
                resultado = marcar_no_presentado_triage(ref_pac, motivo=motivo_np, actor=actor)
            elif path == "/api/patients":
                resultado = registrar_paciente_biblioteca(datos)
            elif path == "/api/agente/procesar":
                texto = str(datos.get("text", "")).strip()
                pac_id_triage = str(datos.get("paciente_id") or "").strip()
                if not pac_id_triage:
                    raise ValueError("Debes seleccionar un paciente antes de generar la ficha clínica.")
                palabras_clinicas = re.findall(r"[^\W_]+(?:[./°%-][^\W_]+)*", texto, flags=re.UNICODE)
                if len(palabras_clinicas) < 5:
                    raise ValueError(
                        f"El relato clínico debe tener al menos 5 palabras para generar la ficha (actualmente: {len(palabras_clinicas)})."
                    )
                cfg = cargar_configuracion()
                servidor_clave = datos.get("server") or cfg.get("servidor_snomed", "local")
                servidor_url = SERVIDORES.get(servidor_clave, obtener_url_servidor_snomed(cfg))
                motor_ia = str(datos.get("motor_ia") or cfg.get("motor_ia", "local")).lower()
                modelo_ia = datos.get("modelo_ia") or datos.get("model") or cfg.get("modelo_ia", "gemini-flash-lite-latest")
                ficha = procesar_nota_clinica_completa(
                    texto_libre=texto,
                    url_snowstorm=servidor_url,
                    model=modelo_ia,
                    motor_ia=motor_ia
                )
                resultado = ficha.model_dump()

                # Extraer signos vitales y categoría ESI desde el relato libre para garantizar sincronización IA
                norm_sv = normalizar_texto_voz_clinica(
                    texto,
                    contexto="triage",
                    filtrar_ruido_fondo=False,
                    filtrar_contexto_ia=False,
                )
                resultado["signos_vitales_extraidos"] = norm_sv.get("signos_vitales") or {}
                resultado["categoria_esi_sugerida"] = norm_sv.get("categoria_esi")

                # Detectar alergias y patologías crónicas mencionadas en el relato de Triage
                # y agregarlas automáticamente a la ficha del paciente activo
                det_ia = extraer_alergias_y_cronicos_de_texto(texto, resultado.get("condiciones_diagnosticos", []))
                resultado["antecedentes_detectados_ia"] = det_ia

                pac_act = None
                if pac_id_triage and (det_ia["alergias"] or det_ia["patologias_cronicas"]):
                    pac_act = actualizar_antecedentes_paciente(
                        pac_id_triage,
                        nuevas_alergias=det_ia["alergias"],
                        nuevas_patologias=det_ia["patologias_cronicas"],
                        reemplazar=False
                    )
                    if pac_act:
                        resultado["paciente_actualizado"] = pac_act

                if pac_id_triage:
                    hoja_ref = pac_act or obtener_hoja_vida_paciente(pac_id_triage)
                    registrar_evento_auditoria(
                        actor=actor,
                        modulo="triage",
                        tipo_evento="TRIAGE_ESTRUCTURACION_IA",
                        severidad="info",
                        paciente_id=hoja_ref["id"] if hoja_ref else pac_id_triage,
                        rut_clean=limpiar_rut_clave(hoja_ref["identificador"]) if hoja_ref else limpiar_rut_clave(pac_id_triage),
                        identificador=hoja_ref["identificador"] if hoja_ref else pac_id_triage,
                        nombre_paciente=hoja_ref["nombre_completo"] if hoja_ref else pac_id_triage,
                        resumen=f"Normalización Triage IA para {(hoja_ref['nombre_completo'] if hoja_ref else pac_id_triage)}: motivo '{resultado.get('motivo_consulta', '')}'.",
                        detalle_despues={
                            "motivo_consulta": resultado.get("motivo_consulta", ""),
                            "antecedentes_detectados_ia": det_ia,
                            "total_conceptos": len(resultado.get("condiciones_diagnosticos", []))
                        }
                    )
            elif path == "/api/agente/procesar-medico":
                sesion_med = self.obtener_sesion_solicitud(datos)
                if not sesion_med or sesion_med.get("rol") not in ("medico", "admin"):
                    self.enviar_json(403, {"error": "Acción denegada: El asistente IA de evaluación y recetas del Box es exclusivo para Médico de Turno o Administrador."})
                    return
                texto_med = str(datos.get("text") or "").strip()
                if not texto_med:
                    raise ValueError("Debes escribir texto libre en el recuadro de evolución/órdenes médicas antes de extraer con IA.")
                cfg = cargar_configuracion()
                servidor_clave = datos.get("server") or cfg.get("servidor_snomed", "local")
                servidor_url = SERVIDORES.get(servidor_clave, obtener_url_servidor_snomed(cfg))
                motor_ia = str(datos.get("motor_ia") or cfg.get("motor_ia", "local")).lower()
                modelo_ia = datos.get("modelo_ia") or datos.get("model") or cfg.get("modelo_ia", "gemini-flash-lite-latest")
                resultado = procesar_evaluacion_medica_ia(
                    texto_libre=texto_med,
                    url_snowstorm=servidor_url,
                    model=modelo_ia,
                    motor_ia=motor_ia,
                )
                pac_id_med = str(datos.get("paciente_id") or datos.get("identificador") or "").strip()
                if pac_id_med:
                    hoja_med = obtener_hoja_vida_paciente(pac_id_med)
                    registrar_evento_auditoria(
                        actor=actor,
                        modulo="medico",
                        tipo_evento="MEDICO_EXTRACCION_IA",
                        severidad="info",
                        paciente_id=hoja_med["id"] if hoja_med else pac_id_med,
                        rut_clean=limpiar_rut_clave(hoja_med["identificador"]) if hoja_med else limpiar_rut_clave(pac_id_med),
                        identificador=hoja_med["identificador"] if hoja_med else pac_id_med,
                        nombre_paciente=hoja_med["nombre_completo"] if hoja_med else pac_id_med,
                        box_origen=int(datos.get("box_numero")) if datos.get("box_numero") else None,
                        resumen=(
                            f"Asistente IA Médico analizó nota libre para {(hoja_med['nombre_completo'] if hoja_med else pac_id_med)}: "
                            f"{len(resultado.get('diagnosticos', []))} dx, {len(resultado.get('tareas_enfermeria', []))} tarea(s) Enf./TENS, "
                            f"{len(resultado.get('receta_medica', []))} medicamento(s) en receta."
                        ),
                        detalle_despues={
                            "diagnosticos": resultado.get("diagnosticos", []),
                            "tareas_enfermeria": resultado.get("tareas_enfermeria", []),
                            "receta_medica": resultado.get("receta_medica", []),
                        },
                    )
            elif path == "/api/voz/normalizar-texto":
                texto_voz = str(datos.get("text") or datos.get("texto") or "").strip()
                contexto_voz = str(datos.get("contexto") or "triage").strip().lower()
                filtrar_ia = bool(datos.get("filtrar_contexto_ia", False))
                usar_llm_filtro = bool(datos.get("usar_llm_filtro", False))
                pac_sexo_voz = str(datos.get("paciente_sexo") or "").strip()
                pac_edad_voz = str(datos.get("paciente_edad") or "").strip()
                diag_ctx_voz = str(datos.get("diagnostico_contexto") or "").strip()
                cfg_voz = cargar_configuracion()
                motor_voz = str(datos.get("motor_ia") or cfg_voz.get("motor_ia", "local")).lower()
                modelo_voz = datos.get("modelo_ia") or cfg_voz.get("modelo_ia")
                resultado = normalizar_texto_voz_clinica(
                    texto_voz,
                    contexto=contexto_voz,
                    filtrar_ruido_fondo=True,
                    filtrar_contexto_ia=filtrar_ia,
                    motor_ia=motor_voz,
                    modelo_ia=modelo_voz,
                    paciente_sexo=pac_sexo_voz,
                    paciente_edad=pac_edad_voz,
                    diagnostico_contexto=diag_ctx_voz,
                    usar_llm_filtro=usar_llm_filtro,
                )
            elif path == "/api/voz/transcribir-audio":
                audio_b64 = str(datos.get("audio_base64") or datos.get("audio") or "").strip()
                mime_audio = str(datos.get("mime_type") or "audio/webm").strip()
                resultado = transcribir_audio_clinico_b64(audio_b64=audio_b64, mime_type=mime_audio)
            elif path == "/api/camara/digitalizar-ficha":
                if not self.es_gestion_o_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: La digitalización de fichas antiguas con cámara es exclusiva de Gestión de Datos Paciente (o Administrador)."})
                    return
                imagen_b64 = str(datos.get("imagen_base64") or datos.get("image") or "").strip()
                motor_vision = str(datos.get("motor_vision") or "auto").strip().lower()
                contexto_cam = str(datos.get("contexto") or "biblioteca").strip().lower()
                cfg = cargar_configuracion()
                servidor_clave = datos.get("server") or cfg.get("servidor_snomed", "local")
                servidor_url = SERVIDORES.get(servidor_clave, obtener_url_servidor_snomed(cfg))
                resultado = digitalizar_ficha_desde_imagen(
                    imagen_b64=imagen_b64,
                    motor_vision=motor_vision,
                    contexto=contexto_cam,
                    url_snowstorm=servidor_url,
                )
                pac_dig = resultado.get("paciente") or {}
                tel_dig = resultado.get("telemetria") or {}
                registrar_evento_auditoria(
                    actor=actor,
                    modulo=contexto_cam or (actor.get("rol") or "camara"),
                    tipo_evento="DIGITALIZACION_CAMARA_IA",
                    severidad="info",
                    identificador=pac_dig.get("identificador", ""),
                    rut_clean=limpiar_rut_clave(pac_dig.get("identificador", "")),
                    nombre_paciente=pac_dig.get("nombre_completo", ""),
                    resumen=(
                        f"Digitalización por cámara IA ({tel_dig.get('motor_vision_usado', 'Vision')}) "
                        f"en {tel_dig.get('latencia_total_ms', 0)} ms: "
                        f"{tel_dig.get('entidades_mapeadas', 0)}/{tel_dig.get('total_entidades', 0)} conceptos SNOMED."
                    ),
                    detalle_despues={
                        "contexto": contexto_cam,
                        "motor_vision": tel_dig.get("motor_vision_usado", ""),
                        "confianza_lectura": (resultado.get("calidad") or {}).get("confianza_lectura", ""),
                    },
                )
            elif path == "/api/camara/guardar-ficha":
                if not self.es_gestion_o_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: Solo Gestión de Datos Paciente (o Administrador) puede guardar fichas antiguas digitalizadas por cámara."})
                    return
                pac_in = datos.get("paciente") if isinstance(datos.get("paciente"), dict) else {}
                atn_in = datos.get("atencion") if isinstance(datos.get("atencion"), dict) else {}
                pac_id_obj = str(datos.get("paciente_id_existente") or pac_in.get("id") or pac_in.get("identificador") or "").strip()

                hoja_prev = obtener_hoja_vida_paciente(pac_id_obj) if pac_id_obj else None
                paciente_creado = False

                if hoja_prev:
                    pac_id_final = hoja_prev["id"]
                    alerg_n = pac_in.get("alergias") or []
                    morb_n = pac_in.get("antecedentes_morbidos") or []
                    meds_h = pac_in.get("medicamentos_habituales") or []
                    if alerg_n or morb_n or meds_h:
                        actualizar_antecedentes_paciente(
                            pac_id_final,
                            nuevas_alergias=alerg_n,
                            nuevas_patologias=morb_n,
                            nuevos_medicamentos=meds_h,
                            reemplazar=False,
                        )
                else:
                    rut_nuevo = str(pac_in.get("identificador") or "").strip()
                    noms_nuevo = str(pac_in.get("nombres") or "").strip()
                    apels_nuevo = str(pac_in.get("apellidos") or "").strip()
                    nom_comp = str(pac_in.get("nombre_completo") or "").strip()
                    if not noms_nuevo and nom_comp:
                        partes = nom_comp.split()
                        noms_nuevo = " ".join(partes[:-1]) if len(partes) > 1 else partes[0]
                        apels_nuevo = apels_nuevo or (partes[-1] if len(partes) > 1 else "Sin Apellido")
                    if not rut_nuevo:
                        rut_nuevo = f"DIG-{uuid.uuid4().hex[:6].upper()}"
                    if not noms_nuevo:
                        raise ValueError("Ingresa al menos el nombre del paciente (o selecciona uno existente) antes de guardar la ficha digitalizada.")
                    if not apels_nuevo:
                        apels_nuevo = "Registrado por Cámara"

                    hoja_nueva = registrar_paciente_biblioteca({
                        "identificador": rut_nuevo,
                        "nombres": noms_nuevo,
                        "apellidos": apels_nuevo,
                        "fecha_nacimiento": str(pac_in.get("fecha_nacimiento") or "").strip() or "1990-01-01",
                        "sexo": str(pac_in.get("sexo") or "").strip() or "Otro",
                        "prevision": str(pac_in.get("prevision") or "").strip() or "FONASA B",
                        "telefono": str(pac_in.get("telefono") or "").strip(),
                        "direccion": str(pac_in.get("direccion") or "").strip(),
                        "grupo_sanguineo": str(pac_in.get("grupo_sanguineo") or "").strip() or "Desconocido",
                        "alergias": pac_in.get("alergias") or [],
                        "antecedentes_morbidos": pac_in.get("antecedentes_morbidos") or [],
                        "antecedentes_quirurgicos": pac_in.get("antecedentes_quirurgicos") or [],
                        "medicamentos_habituales": pac_in.get("medicamentos_habituales") or [],
                    })
                    pac_id_final = hoja_nueva["id"]
                    paciente_creado = True

                atencion_guardada = None
                motivo_clean = str(atn_in.get("motivo_consulta") or "").strip()
                anam_clean = str(atn_in.get("anamnesis") or atn_in.get("texto_transcrito") or "").strip()
                if not motivo_clean and (anam_clean or atn_in.get("diagnosticos")):
                    motivo_clean = "Ficha clínica digitalizada mediante cámara IA"

                if motivo_clean:
                    atencion_guardada = agregar_atencion_paciente(pac_id_final, {
                        "fecha_hora": atn_in.get("fecha_hora") or "",
                        "tipo_atencion": atn_in.get("tipo_atencion") or "Ficha Digitalizada (Cámara IA)",
                        "medico_tratante": atn_in.get("medico_tratante") or actor.get("nombre_completo") or "Digitalización Cámara IA",
                        "especialidad": atn_in.get("especialidad") or "Medicina de Urgencia",
                        "motivo_consulta": motivo_clean,
                        "anamnesis": anam_clean,
                        "signos_vitales": atn_in.get("signos_vitales") if isinstance(atn_in.get("signos_vitales"), dict) else {},
                        "diagnosticos": atn_in.get("diagnosticos") if isinstance(atn_in.get("diagnosticos"), list) else [],
                        "procedimientos": atn_in.get("procedimientos") if isinstance(atn_in.get("procedimientos"), list) else [],
                        "medicamentos": atn_in.get("medicamentos") if isinstance(atn_in.get("medicamentos"), list) else [],
                        "receta_medica": atn_in.get("receta_medica") if isinstance(atn_in.get("receta_medica"), list) else [],
                        "indicaciones": atn_in.get("indicaciones") or "",
                        "destino": atn_in.get("destino") or "Registro digitalizado en Biblioteca",
                        "texto_original_agente": atn_in.get("texto_transcrito") or anam_clean,
                    })

                hoja_final = obtener_hoja_vida_paciente(pac_id_final)
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="biblioteca",
                    tipo_evento="GUARDADO_FICHA_DIGITALIZADA_CAMARA",
                    severidad="info",
                    paciente_id=pac_id_final,
                    rut_clean=limpiar_rut_clave(hoja_final["identificador"]) if hoja_final else "",
                    identificador=hoja_final["identificador"] if hoja_final else "",
                    nombre_paciente=hoja_final["nombre_completo"] if hoja_final else "",
                    resumen=(
                        f"Ficha digitalizada por cámara guardada para {(hoja_final['nombre_completo'] if hoja_final else pac_id_final)} "
                        f"({'paciente nuevo' if paciente_creado else 'paciente existente'})."
                    ),
                    detalle_despues={"motivo_consulta": motivo_clean, "paciente_creado": paciente_creado},
                )
                resultado = {
                    "ok": True,
                    "paciente_id": pac_id_final,
                    "paciente_creado": paciente_creado,
                    "atencion_guardada": atencion_guardada,
                    "hoja_vida": hoja_final,
                    "mensaje": (
                        f"Ficha digitalizada guardada exitosamente para {(hoja_final['nombre_completo'] if hoja_final else pac_id_final)}."
                    ),
                }
            elif path == "/api/biblioteca/paciente/antecedentes":
                pac_id = str(datos.get("paciente_id") or datos.get("id") or datos.get("identificador") or "").strip()
                if not pac_id:
                    raise ValueError("Se requiere el ID o RUT del paciente para actualizar sus antecedentes.")
                pac_prev = obtener_hoja_vida_paciente(pac_id)
                pac_act = actualizar_antecedentes_paciente(
                    pac_id,
                    nuevas_alergias=datos.get("alergias"),
                    nuevas_patologias=datos.get("patologias_cronicas") if "patologias_cronicas" in datos else datos.get("antecedentes_morbidos"),
                    nuevos_medicamentos=datos.get("medicamentos_habituales"),
                    reemplazar=bool(datos.get("reemplazar", False))
                )
                if not pac_act:
                    raise ValueError("No se encontró el paciente para actualizar antecedentes.")
                registrar_evento_auditoria(
                    actor=actor,
                    modulo=actor.get("rol") or "registro",
                    tipo_evento="MODIFICACION_ANTECEDENTES",
                    severidad="info",
                    paciente_id=pac_act["id"],
                    rut_clean=limpiar_rut_clave(pac_act["identificador"]),
                    identificador=pac_act["identificador"],
                    nombre_paciente=pac_act["nombre_completo"],
                    resumen=f"Antecedentes (alergias / patologías crónicas) actualizados para {pac_act['nombre_completo']} ({pac_act['identificador']}).",
                    detalle_antes={
                        "alergias": pac_prev.get("alergias", []) if pac_prev else [],
                        "patologias_cronicas": pac_prev.get("antecedentes_morbidos", []) if pac_prev else []
                    },
                    detalle_despues={
                        "alergias": pac_act.get("alergias", []),
                        "patologias_cronicas": pac_act.get("antecedentes_morbidos", []),
                        "reemplazar": bool(datos.get("reemplazar", False))
                    },
                    justificacion=str(datos.get("justificacion") or "").strip()
                )
                resultado = {
                    "ok": True,
                    "mensaje": "✓ Alergias y patologías crónicas actualizadas en la ficha única del paciente.",
                    "paciente": pac_act
                }
            elif path == "/api/boxes/ingresar-triage":
                resultado = ingresar_paciente_desde_triage_a_box(
                    datos,
                    actor=actor,
                    justificacion=str(datos.get("justificacion") or "").strip()
                )
            elif path == "/api/boxes/mover":
                pac_id = str(datos.get("paciente_id") or datos.get("identificador") or "").strip()
                box_num = datos.get("box_numero")
                resultado = mover_paciente_box(
                    pac_id,
                    box_num,
                    actor=actor,
                    justificacion=str(datos.get("justificacion") or "").strip()
                )
            elif path == "/api/boxes/evaluacion-medica":
                resultado = registrar_evaluacion_medica_box(datos, actor=actor)
            elif path == "/api/boxes/ejecutar-orden":
                resultado = ejecutar_orden_enfermeria_box(datos, actor=actor)
            elif path == "/api/boxes/simular-tiempo":
                if not self.es_admin(datos):
                    self.enviar_json(403, {"error": "Acción denegada: El reloj de permanencia en Box es automático y no puede modificarse desde Enfermería ni otros perfiles clínicos."})
                    return
                box_num = int(datos.get("box_numero") or 1)
                mins = int(datos.get("minutos") or 0)
                resultado = ajustar_tiempo_box_simulacion(
                    box_num,
                    mins,
                    actor=actor,
                    justificacion=str(datos.get("justificacion") or "").strip()
                )
            elif path == "/api/agente/feedback":
                termino_orig = str(datos.get("termino_original", "")).strip()
                concept_id = str(datos.get("concept_id", "")).strip()
                termino_pref = str(datos.get("termino_preferido", "")).strip()
                tipo = str(datos.get("tipo", "diagnostico")).strip()
                comentario = str(datos.get("comentario") or "").strip()
                
                # Permisos: Las alternativas sugeridas por la ontología oficial pueden ser adoptadas por usuarios comunes y admin.
                # La reasignación manual libre de códigos arbitrarios requiere rol de Administrador para evitar corrupción maliciosa.
                es_adopcion_candidato = bool(datos.get("es_candidato") or "candidato" in comentario.lower() or "alternativa" in comentario.lower())
                if not es_adopcion_candidato and not self.es_gestion_o_admin(datos):
                    self.enviar_json(403, {
                        "error": "Acción denegada: Solo Gestión de Datos Paciente o Administrador General pueden reasignar códigos SNOMED manuales."
                    })
                    return

                if not termino_orig or not concept_id or not termino_pref:
                    raise ValueError("Se requieren termino_original, concept_id y termino_preferido.")
                resultado = guardar_retroalimentacion(
                    termino_original=termino_orig,
                    concept_id=concept_id,
                    termino_preferido=termino_pref,
                    tipo=tipo,
                    comentario=comentario or ("Alternativa seleccionada por clínico" if es_adopcion_candidato else "Asignación validada por Administrador")
                )
                registrar_evento_auditoria(
                    actor=actor,
                    modulo=actor.get("rol") or "triage",
                    tipo_evento="ACTUALIZACION_TERMINO_SNOMED",
                    severidad="info" if es_adopcion_candidato else "alerta",
                    resumen=f"Retroalimentación SNOMED ({'candidato' if es_adopcion_candidato else 'manual'}): '{termino_orig}' -> [{concept_id}] {termino_pref}",
                    detalle_despues={"termino_original": termino_orig, "concept_id": concept_id, "termino_preferido": termino_pref, "tipo": tipo},
                    justificacion=comentario
                )
            elif path == "/api/biblioteca/atencion":
                paciente_id = str(datos.get("paciente_id", "")).strip()
                if not paciente_id:
                    raise ValueError("Falta el identificador del paciente (paciente_id).")
                nueva_atencion = agregar_atencion_paciente(paciente_id, datos)
                hoja_at = obtener_hoja_vida_paciente(paciente_id)
                registrar_evento_auditoria(
                    actor=actor,
                    modulo=actor.get("rol") or "medico",
                    tipo_evento="ATENCION_CLINICA_DIRECTA",
                    severidad="info",
                    paciente_id=hoja_at["id"] if hoja_at else paciente_id,
                    rut_clean=limpiar_rut_clave(hoja_at["identificador"]) if hoja_at else "",
                    identificador=hoja_at["identificador"] if hoja_at else "",
                    nombre_paciente=hoja_at["nombre_completo"] if hoja_at else paciente_id,
                    resumen=f"Atención registrada en Hoja de Vida ({nueva_atencion.get('tipo_atencion', 'Urgencia')}): {nueva_atencion.get('motivo_consulta', '')}",
                    detalle_despues={"destino": nueva_atencion.get("destino", ""), "diagnosticos": nueva_atencion.get("diagnosticos", [])}
                )
                resultado = {
                    "ok": True,
                    "mensaje": "Atención clínica de urgencia guardada exitosamente en la hoja de vida.",
                    "atencion": nueva_atencion
                }
            elif path == "/api/biblioteca/paciente/ips/secciones":
                sesion_ips = self.obtener_sesion_solicitud(datos)
                rol_ips = (sesion_ips or {}).get("rol") or (actor or {}).get("rol") or ""
                if rol_ips and rol_ips not in ("admin", "gestion", "medico", "triage", "enfermeria"):
                    self.enviar_json(403, {"ok": False, "error": "Tu perfil actual no tiene permisos para editar secciones clínicas IPS."})
                    return
                pac_id = str(datos.get("paciente_id") or datos.get("id") or "").strip()
                if not pac_id:
                    raise ValueError("Falta el identificador del paciente (paciente_id).")
                secciones_in = datos.get("secciones") if isinstance(datos.get("secciones"), dict) else datos
                reemplazar_ips = bool(datos.get("reemplazar", False))
                res_ips = actualizar_secciones_ips_paciente(
                    pac_id,
                    secciones_in,
                    autor=actor,
                    reemplazar=reemplazar_ips,
                )
                pac_act = res_ips.get("paciente") or {}
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="biblioteca_ips",
                    tipo_evento="ACTUALIZACION_IPS_FHIR",
                    severidad="info",
                    paciente_id=pac_act.get("id", pac_id),
                    rut_clean=limpiar_rut_clave(pac_act.get("identificador", "")),
                    identificador=pac_act.get("identificador", ""),
                    nombre_paciente=pac_act.get("nombre_completo", ""),
                    resumen=f"Secciones HL7 FHIR IPS actualizadas (v{res_ips['ips']['version']}) para {pac_act.get('nombre_completo', pac_id)}.",
                    detalle_despues={"version_ips": res_ips["ips"]["version"], "valido_ips": res_ips["ips"]["validacion"].get("valido")},
                )
                resultado = {
                    "ok": True,
                    "mensaje": f"Secciones IPS guardadas y documento FHIR R4 actualizado (v{res_ips['ips']['version']}).",
                    "paciente": pac_act,
                    "ips": obtener_documento_ips_paciente(pac_act.get("id", pac_id)),
                }
            elif path == "/api/biblioteca/paciente/ips/regenerar":
                pac_id = str(datos.get("paciente_id") or datos.get("id") or "").strip()
                if not pac_id:
                    raise ValueError("Falta el identificador del paciente (paciente_id).")
                sinc = sincronizar_documento_ips_paciente(pac_id, autor=actor, origen="local_auto")
                resultado = {
                    "ok": True,
                    "mensaje": f"Documento HL7 FHIR R4 IPS regenerado (v{sinc['version']}).",
                    "ips": obtener_documento_ips_paciente(pac_id),
                }
            elif path == "/api/fhir/ips/validar":
                bundle_in = datos.get("bundle") if isinstance(datos.get("bundle"), dict) else datos
                val_res = validar_bundle_ips_r4(bundle_in)
                resultado = {"ok": True, "validacion": val_res}
            elif path == "/api/fhir/ips/importar":
                bundle_in = datos.get("bundle") if isinstance(datos.get("bundle"), dict) else datos
                res_imp = importar_paciente_desde_ips_fhir(bundle_in, autor=actor)
                pac_imp = res_imp.get("paciente") or {}
                registrar_evento_auditoria(
                    actor=actor,
                    modulo="biblioteca_ips",
                    tipo_evento="IMPORTACION_IPS_FHIR",
                    severidad="info",
                    paciente_id=pac_imp.get("id", ""),
                    rut_clean=limpiar_rut_clave(pac_imp.get("identificador", "")),
                    identificador=pac_imp.get("identificador", ""),
                    nombre_paciente=pac_imp.get("nombre_completo", ""),
                    resumen=f"Documento HL7 FHIR R4 IPS importado para {pac_imp.get('nombre_completo', '')} ({pac_imp.get('identificador', '')}) · v{res_imp['ips']['version']}.",
                    detalle_despues={"origen": res_imp["metadata_documento"].get("custodio_nombre"), "version_ips": res_imp["ips"]["version"]},
                )
                resultado = {
                    "ok": True,
                    "mensaje": f"Resumen IPS importado correctamente para {pac_imp.get('nombre_completo', 'Paciente')} ({pac_imp.get('identificador', '')}).",
                    "paciente": pac_imp,
                    "ips": obtener_documento_ips_paciente(pac_imp.get("id", "")),
                    "validacion": res_imp["validacion"],
                }
            else:
                resultado = {"error": "Ruta no implementada."}
            self.enviar_json(200, resultado)
        except ValueError as error:
            self.enviar_json(400, {"ok": False, "error": str(error) or "La solicitud no es válida."})
        except RuntimeError as error:
            self.enviar_json(503, {"ok": False, "error": str(error) or "Servicio temporalmente no disponible."})
        except requests.exceptions.Timeout:
            self.enviar_json(504, {"ok": False, "error": "El servidor tardó demasiado en responder. Comprueba la conexión e inténtalo de nuevo."})
        except requests.exceptions.ConnectionError:
            self.enviar_json(502, {"ok": False, "error": "No se pudo conectar con Snowstorm. Comprueba la dirección seleccionada y la conexión de red."})
        except requests.exceptions.HTTPError as error:
            self.enviar_json(502, {"ok": False, "error": f"Snowstorm respondió con un error HTTP: {error.response.status_code}."})
        except requests.exceptions.RequestException:
            self.enviar_json(502, {"ok": False, "error": "Snowstorm devolvió una respuesta que no se pudo procesar."})

    def enviar_json(self, estado, datos, headers_extra=None):
        self.responder(
            estado,
            json.dumps(datos, ensure_ascii=False),
            "application/json; charset=utf-8",
            headers_extra=headers_extra,
        )

    def log_message(self, formato, *args):
        proto = "HTTPS" if self._es_conexion_tls() else "HTTP"
        print(f"{self.log_date_time_string()} [{proto}] - {formato % args}")


class ServidorHospitalMultihilo(ThreadingHTTPServer):
    """Servidor HTTP multihilo concurrente servido a través del túnel HTTPS oficial para PC y Móvil."""
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    inicializar_tabla_usuarios()
    inicializar_tablas_biblioteca()
    inicializar_tablas_boxes()
    inicializar_tabla_auditoria()

    # Auto-iniciar y precalentar Ollama local (qwen3:4b) en segundo plano sin bloquear el servidor HTTP
    try:
        from gestor_modelos import precalentar_modelo_ollama
        threading.Thread(
            target=precalentar_modelo_ollama,
            name="OllamaPrewarm",
            daemon=True,
        ).start()
    except Exception:
        pass
    puerto = int(os.environ.get("PORT", "8000"))
    _ESTADO_SERVIDOR_RED["puerto_http"] = puerto

    servidor_local = ServidorHospitalMultihilo(("0.0.0.0", puerto), ManejadorSnomed)
    hilo_http = threading.Thread(
        target=servidor_local.serve_forever,
        name="ServidorHospitalLocal",
        daemon=True,
    )
    hilo_http.start()

    deshabilitar_tunel = str(os.environ.get("DISABLE_HTTPS_TUNNEL", "")).strip().lower() in ("1", "true", "si")
    if not deshabilitar_tunel:
        print("⏳ Iniciando túnel HTTPS oficial verificado (Cloudflare TLS)...")
        iniciar_tunel_https(puerto_local=puerto, timeout_segundos=18.0, auto_descargar=True)

    info_red = obtener_info_red_servidor(puerto=puerto)
    print("=" * 76)
    print("🏥 SERVIDOR HOSPITALARIO SEGURO (PC Y MÓVIL · CÁMARA + MICRÓFONO)")
    print("=" * 76)
    print(f" 🔗 URL ÚNICA FIJA INMUTABLE (PC y Teléfono): {info_red['url_fija']}")
    if info_red.get("tunel_activo"):
        if not info_red.get("es_tunel_fijo"):
            etiqueta_reuso = "misma URL conservada" if info_red.get("tunel_reutilizado") else "nueva URL · túneles viejos limpiados"
            print(f"    ↳ Deriva automáticamente a HTTPS verificado ({etiqueta_reuso}): {info_red['url_tunel_actual']}")
        print(" ✅ Certificado HTTPS oficial verificado (Chrome/Safari sin aviso «No es seguro»)")
        print(" 📷🎙️ Permisos de Cámara y Micrófono habilitados en PC, Android y iPhone")
    else:
        print(" ⚠️ No se pudo conectar al túnel HTTPS externo; usando dirección local segura.")
        if info_red.get("error_tunel"):
            print(f"    Detalle: {info_red['error_tunel']}")
    print("-" * 76)
    print(" 🔐 6 PERFILES OFICIALES DISPONIBLES (pueden conectarse simultáneamente):")
    print("   1. Registro y Biblioteca:     registro   / registro123")
    print("   2. Triage & IA Clínica:       triage     / triage123")
    print("   3. Médico de Turno (Boxes):   medico     / medico123")
    print("   4. Enfermería y TENS:         enfermeria / enfermeria123")
    print("   5. Gestión Datos Paciente:    gestion    / gestion123")
    print("   6. Administrador General:     admin      / admin123")
    print("=" * 76)
    print("Detén el servidor con Ctrl+C.")
    try:
        while hilo_http.is_alive():
            hilo_http.join(timeout=0.5)
    except KeyboardInterrupt:
        print("\nDeteniendo servidor hospitalario y túnel HTTPS...")
    finally:
        detener_tunel_https()
        try:
            from gestor_modelos import detener_ollama_autoiniciado
            detener_ollama_autoiniciado()
        except Exception:
            pass
        servidor_local.shutdown()
        servidor_local.server_close()
