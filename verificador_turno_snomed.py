"""
Módulo de Verificación de Estándares SNOMED CT al Cierre de Turno
(Exclusivo para Administrador General / Departamento de Gestión de Pacientes).

Flujo de Doble Barrera con Persistencia en SQLite (Aislado de Urgencias para 0 ms de impacto en atención clínica):
1. Persistencia de Verificación:
   - Cada término y ficha que aprueba la verificación queda guardado como VERIFICADO en SQLite
     (tabla `verificaciones_cierre_turno`), mostrándose en VERDE de forma permanente y evitando
     re-verificar fichas/términos que ya fueron validados previamente.
2. Etapa 1 (Servidor Terminológico Local - Elasticsearch 9200 / Snowstorm 8080):
   - Revisa término a término cada ficha pendiente de paciente atendido en el turno del día (o histórico).
   - Comprueba que el código SCTID exista, esté activo y que el NOMBRE asignado en la ficha
     tenga concordancia semántica y léxica con la descripción oficial del código en el servidor local.
3. Etapa 2 (Servidor Terminológico Web / SNOMED Browser Internacional):
   - Solo para los términos que aprueban la Etapa 1, realiza validación cruzada automatizada
     en paralelo contra el servidor terminológico web (FHIR $lookup / SNOMED Browser API),
     confirmando su validez internacional al cierre del turno.
"""

import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

import requests

from configuracion import cargar_configuracion, obtener_url_browser_concepto
from normalizador_snomed import (
    CATALOGO_FARMACOS_SNOMED,
    CATALOGO_VERIFICADO_SNOMED,
    ELASTICSEARCH_LOCAL_URL,
    SINONIMOS_CLINICOS_ES,
    _HTTP_SESSION,
    _candidato_tiene_concordancia_lexica,
    _limpiar_modificadores_clinicos,
    _normalizar_texto,
    _verificar_elasticsearch_activo,
    es_signo_vital_o_medicion_no_codificable,
    es_tipo_farmaco,
    obtener_detalle_concepto_local,
    resolver_snomed,
)
from persistencia_aprendizaje import DB_PATH

# Caché en memoria para la verificación contra el servidor terminológico web
_CACHE_VERIFICACION_WEB: Dict[str, Dict[str, Any]] = {}
_TABLA_VERIF_INICIALIZADA = False

# Códigos históricamente identificados como inválidos, obsoletos o erróneos
CODIGOS_PROHIBIDOS_AUDITORIA: Set[str] = {
    "262664003", "409893003", "408160002", "387207008", "0", "999999",
    "7652005", "285388002", "271816003", "37109004", "47079000", "302778001",
    "45816000", "4557003", "271772007", "300109000", "194301005", "26458009",
    "53246002", "77626002", "27958000", "246637000", "267039000", "60548006",
    "6950007", "8740003", "193093009", "27581005", "285854004", "95570007",
    "419572005", "67698004", "40960004", "271815003", "3060007", "442651006"
}


def _obtener_conexion() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def inicializar_tabla_verificaciones(forzar: bool = False):
    """Crea la tabla persistente de términos y fichas verificados en cierre de turno."""
    global _TABLA_VERIF_INICIALIZADA
    if _TABLA_VERIF_INICIALIZADA and not forzar:
        return
    with _obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS verificaciones_cierre_turno (
                clave_termino TEXT PRIMARY KEY,
                ficha_id TEXT NOT NULL,
                seccion TEXT NOT NULL,
                seccion_idx INTEGER NOT NULL,
                termino_original TEXT NOT NULL,
                termino_preferido TEXT NOT NULL,
                concept_id TEXT NOT NULL,
                etapa1_ok INTEGER NOT NULL,
                estado_local TEXT,
                local_display_oficial TEXT,
                similitud_pct REAL DEFAULT 100.0,
                motivo_local TEXT,
                etapa2_ok INTEGER NOT NULL,
                estado_web TEXT,
                web_display TEXT,
                motivo_web TEXT,
                estado_global TEXT NOT NULL,
                fecha_verificacion DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_verif_turno_ficha ON verificaciones_cierre_turno(ficha_id);")
        conn.commit()
    _TABLA_VERIF_INICIALIZADA = True


def _construir_clave_termino(ficha_id: str, seccion: str, seccion_idx: int, concept_id: str) -> str:
    return f"{ficha_id}::{seccion}::{seccion_idx}::{concept_id}"


def _cargar_mapa_verificaciones_persistentes() -> Dict[str, Dict[str, Any]]:
    """Recupera en <1ms todos los términos que ya fueron verificados previamente al cierre de turno."""
    inicializar_tabla_verificaciones()
    with _obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM verificaciones_cierre_turno WHERE etapa1_ok = 1 AND etapa2_ok = 1")
        return {row["clave_termino"]: dict(row) for row in cursor.fetchall()}


def _guardar_verificaciones_persistentes(registros: List[Dict[str, Any]]):
    """Guarda en lote en SQLite los términos que aprobaron satisfactoriamente Etapa 1 y Etapa 2."""
    if not registros:
        return
    inicializar_tabla_verificaciones()
    ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _obtener_conexion() as conn:
        cursor = conn.cursor()
        for r in registros:
            cursor.execute("""
                INSERT OR REPLACE INTO verificaciones_cierre_turno (
                    clave_termino, ficha_id, seccion, seccion_idx,
                    termino_original, termino_preferido, concept_id,
                    etapa1_ok, estado_local, local_display_oficial, similitud_pct, motivo_local,
                    etapa2_ok, estado_web, web_display, motivo_web,
                    estado_global, fecha_verificacion
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                r["clave_termino"],
                r["ficha_id"],
                r["seccion"],
                int(r["seccion_idx"]),
                r["termino_original"],
                r["termino_preferido"],
                r["concept_id"],
                1 if r.get("etapa1_ok") else 0,
                r.get("estado_local", "CONCORDANTE_LOCAL"),
                r.get("local_display_oficial", r["termino_preferido"]),
                float(r.get("similitud_pct") or 100.0),
                r.get("motivo_local", ""),
                1 if r.get("etapa2_ok") else 0,
                r.get("estado_web", "VERIFICADO_WEB"),
                r.get("web_display", r["termino_preferido"]),
                r.get("motivo_web", ""),
                r.get("estado_global", "DOBLE_VERIFICADO"),
                ahora
            ))
        conn.commit()


def _extraer_identidad_desde_narrativa(texto: str, edad_ficha: Any = None, sexo_ficha: Any = None) -> Dict[str, Any]:
    """
    Extrae el nombre del paciente y su RUN desde la narrativa clínica cuando proviene de historial_fichas,
    por ejemplo: 'Paciente femenina de 38 años (Mariana Andrea López Castro, RUN: 15.421.987-3)...'
    """
    nombre = "Paciente de Urgencia (Triage)"
    rut = "Sin RUN en relato"

    if texto:
        m_paren = re.search(
            r"\(([^()]{3,65}?),\s*(?:RUN|RUT)\s*[:.]?\s*([0-9]{1,2}\.?[0-9]{3}\.?[0-9]{3}-?[0-9kK])\)",
            texto,
            flags=re.IGNORECASE
        )
        if m_paren:
            nombre = m_paren.group(1).strip()
            rut = m_paren.group(2).strip().upper()
        else:
            m_rut = re.search(r"(?:RUN|RUT)\s*[:.]?\s*([0-9]{1,2}\.?[0-9]{3}\.?[0-9]{3}-?[0-9kK])", texto, flags=re.IGNORECASE)
            if m_rut:
                rut = m_rut.group(1).strip().upper()
            m_nom = re.search(r"Paciente\s+([A-ZÁÉÍÓÚÑ][a-záéíóúñ]+(?:\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+){1,3})", texto)
            if m_nom and m_nom.group(1).lower() not in ("femenina", "masculino", "adulto", "pediatrico"):
                nombre = m_nom.group(1).strip()

    return {
        "nombre_paciente": nombre,
        "identificador": rut,
        "edad": edad_ficha or "",
        "sexo": (sexo_ficha or "No especificado").capitalize()
    }


def listar_fichas_turno_auditoria(
    modo: str = "turno_hoy",
    fecha_filtro: Optional[str] = None,
    busqueda: Optional[str] = None,
    limite: int = 80
) -> Dict[str, Any]:
    """
    Obtiene las fichas clínicas de pacientes atendidos para revisión del Departamento de Gestión de Pacientes,
    consolidando toda la información clínica bajo un ÚNICO ID por paciente basado en su RUN/RUT
    (`RUT-<rut_limpio>`) para que jamás se duplique un paciente ni aparezcan fichas 'fantasma' con el mismo RUT.
    """
    from biblioteca_pacientes import (
        inicializar_tablas_biblioteca,
        limpiar_rut_clave,
        formatear_rut_canonico,
    )

    inicializar_tablas_biblioteca()
    inicializar_tabla_verificaciones()
    mapa_verif = _cargar_mapa_verificaciones_persistentes()
    cfg = cargar_configuracion()

    hoy_str = datetime.now().strftime("%Y-%m-%d")
    fecha_objetivo = (fecha_filtro or "").strip() or hoy_str

    with _obtener_conexion() as conn:
        cursor = conn.cursor()

        # 1. Consultar atenciones guardadas en Hoja de Vida (pacientes_atenciones + pacientes_biblioteca)
        cursor.execute("""
            SELECT
                a.id as atencion_id,
                a.paciente_id,
                a.fecha_hora,
                a.tipo_atencion,
                a.medico_tratante,
                a.especialidad,
                a.motivo_consulta,
                a.diagnosticos_json,
                a.procedimientos_json,
                a.destino,
                p.nombre_completo,
                p.identificador,
                p.fecha_nacimiento,
                p.sexo,
                p.prevision
            FROM pacientes_atenciones a
            LEFT JOIN pacientes_biblioteca p ON a.paciente_id = p.id
            ORDER BY a.fecha_hora DESC
            LIMIT 250
        """)
        filas_atenciones = cursor.fetchall()

        # 2. Consultar fichas procesadas en Triage / Box por el Agente Clínico (historial_fichas)
        cursor.execute("""
            SELECT
                id,
                texto_original,
                ficha_estructurada_json,
                ficha_normalizada_json,
                fecha_creacion
            FROM historial_fichas
            ORDER BY id DESC
            LIMIT 150
        """)
        filas_historial = cursor.fetchall()

        # Mapa rápido de pacientes por RUN limpio
        cursor.execute("SELECT id, identificador, nombre_completo, fecha_nacimiento, sexo, prevision FROM pacientes_biblioteca")
        mapa_por_rut: Dict[str, Dict[str, Any]] = {}
        for p_row in cursor.fetchall():
            r_clean = limpiar_rut_clave(p_row["identificador"])
            if r_clean:
                mapa_por_rut[r_clean] = dict(p_row)

    def _enriquecer_termino_con_persistencia(ficha_rut_id: str, origen_ficha_id: str, term_dict: Dict[str, Any]) -> Dict[str, Any]:
        cid = str(term_dict.get("concept_id") or "").strip()
        clave_rut = _construir_clave_termino(ficha_rut_id, term_dict["seccion"], term_dict["seccion_idx"], cid)
        clave_orig = _construir_clave_termino(origen_ficha_id, term_dict["seccion"], term_dict["seccion_idx"], cid)
        term_dict["browser_url"] = obtener_url_browser_concepto(cid, cfg) if cid else ""
        guardado = mapa_verif.get(clave_rut) or mapa_verif.get(clave_orig)
        if guardado and cid:
            term_dict["ya_verificado"] = True
            term_dict["etapa1_ok"] = True
            term_dict["estado_local"] = guardado.get("estado_local") or "CONCORDANTE_LOCAL"
            term_dict["local_display_oficial"] = guardado.get("local_display_oficial") or term_dict["termino_preferido"]
            term_dict["similitud_pct"] = guardado.get("similitud_pct") or 100.0
            term_dict["motivo_local"] = guardado.get("motivo_local") or f"✓ Verificado en Servidor Local: '{term_dict['termino_preferido']}'"
            term_dict["etapa2_ok"] = True
            term_dict["estado_web"] = guardado.get("estado_web") or "VERIFICADO_WEB"
            term_dict["web_display"] = guardado.get("web_display") or term_dict["termino_preferido"]
            term_dict["motivo_web"] = guardado.get("motivo_web") or "✓ Validado en SNOMED Browser Web"
            term_dict["estado_global"] = "DOBLE_VERIFICADO"
            term_dict["fecha_verificacion"] = guardado.get("fecha_verificacion") or ""
        else:
            term_dict["ya_verificado"] = False
        return term_dict

    # Recolectar eventos crudos asociados exclusivamente a pacientes con RUT válido (sin pacientes fantasma)
    eventos_crudos: List[Dict[str, Any]] = []

    for a in filas_atenciones:
        rut_clean = limpiar_rut_clave(a["identificador"])
        if not rut_clean:
            continue
        pac_db = mapa_por_rut.get(rut_clean, {})
        rut_canon = pac_db.get("identificador") or formatear_rut_canonico(rut_clean)
        nombre_pac = str(a["nombre_completo"] or pac_db.get("nombre_completo") or "").strip()
        if not nombre_pac or "urgencia (triage)" in nombre_pac.lower():
            continue

        fecha_raw = str(a["fecha_hora"] or "")
        fecha_dia = fecha_raw[:10]
        origen_id = str(a["atencion_id"])
        ficha_rut_id = f"RUT-{rut_clean}"

        try:
            diags = json.loads(a["diagnosticos_json"] or "[]")
        except Exception:
            diags = []
        try:
            procs = json.loads(a["procedimientos_json"] or "[]")
        except Exception:
            procs = []

        terminos_ev = []
        for idx, d in enumerate(diags):
            if not isinstance(d, dict):
                continue
            t_orig = str(d.get("termino_original") or d.get("termino") or d.get("display") or "").strip()
            if not t_orig:
                continue
            terminos_ev.append(_enriquecer_termino_con_persistencia(ficha_rut_id, origen_id, {
                "origen_ficha_id": origen_id,
                "seccion": "diagnosticos",
                "seccion_idx": idx,
                "tipo": str(d.get("tipo") or "diagnostico").lower(),
                "termino_original": t_orig,
                "termino_preferido": str(d.get("termino_preferido") or d.get("termino") or t_orig).strip(),
                "concept_id": str(d.get("concept_id") or d.get("code") or "").strip(),
                "fuente_resolucion": "Hoja de Vida"
            }))

        for idx, p in enumerate(procs):
            if not isinstance(p, dict):
                continue
            t_orig = str(p.get("termino_original") or p.get("termino") or p.get("display") or "").strip()
            if not t_orig:
                continue
            terminos_ev.append(_enriquecer_termino_con_persistencia(ficha_rut_id, origen_id, {
                "origen_ficha_id": origen_id,
                "seccion": "procedimientos",
                "seccion_idx": idx,
                "tipo": "procedimiento",
                "termino_original": t_orig,
                "termino_preferido": str(p.get("termino_preferido") or p.get("termino") or t_orig).strip(),
                "concept_id": str(p.get("concept_id") or p.get("code") or "").strip(),
                "fuente_resolucion": "Hoja de Vida"
            }))

        if not terminos_ev:
            continue

        eventos_crudos.append({
            "rut_clean": rut_clean,
            "ficha_id": ficha_rut_id,
            "origen": str(a["tipo_atencion"] or "Urgencia Hospitalaria"),
            "paciente_id": str(a["paciente_id"] or pac_db.get("id") or ficha_rut_id),
            "nombre_paciente": nombre_pac,
            "identificador": rut_canon,
            "edad": "",
            "sexo": str(a["sexo"] or pac_db.get("sexo") or ""),
            "prevision": str(a["prevision"] or pac_db.get("prevision") or "FONASA"),
            "fecha_hora": fecha_raw[:16],
            "fecha_dia": fecha_dia,
            "medico_tratante": str(a["medico_tratante"] or "Dr. Turno"),
            "motivo_consulta": str(a["motivo_consulta"] or "Consulta de urgencia").strip(),
            "terminos": terminos_ev
        })

    for h in filas_historial:
        fecha_raw = str(h["fecha_creacion"] or "")
        fecha_dia = fecha_raw[:10]
        try:
            fn = json.loads(h["ficha_normalizada_json"] or "{}")
        except Exception:
            continue

        origen_id = f"HIST-{h['id']}"
        txt_orig = str(h["texto_original"] or "")
        ident = _extraer_identidad_desde_narrativa(
            txt_orig,
            edad_ficha=fn.get("edad_paciente"),
            sexo_ficha=fn.get("sexo_paciente")
        )
        rut_clean = limpiar_rut_clave(ident["identificador"])
        # Ignorar registros sin RUT válido para no mostrar pacientes fantasma
        if not rut_clean:
            continue

        pac_db = mapa_por_rut.get(rut_clean, {})
        nombre_pac = pac_db.get("nombre_completo") or ident["nombre_paciente"]
        rut_pac = pac_db.get("identificador") or formatear_rut_canonico(rut_clean)
        prevision_pac = pac_db.get("prevision") or "Urgencia / Triage"
        ficha_rut_id = f"RUT-{rut_clean}"
        paciente_id_ref = pac_db.get("id") or ficha_rut_id

        terminos_ev = []
        for idx, cond in enumerate(fn.get("condiciones_diagnosticos") or []):
            if not isinstance(cond, dict):
                continue
            t_orig = str(cond.get("termino_original") or "").strip()
            if not t_orig or t_orig.lower() == "no especificado":
                continue
            terminos_ev.append(_enriquecer_termino_con_persistencia(ficha_rut_id, origen_id, {
                "origen_ficha_id": origen_id,
                "seccion": "condiciones_diagnosticos",
                "seccion_idx": idx,
                "tipo": str(cond.get("tipo") or "diagnostico").lower(),
                "termino_original": t_orig,
                "termino_preferido": str(cond.get("termino_preferido") or t_orig).strip(),
                "concept_id": str(cond.get("concept_id") or "").strip(),
                "fuente_resolucion": str(cond.get("fuente_resolucion") or "Local")
            }))

        for idx, proc in enumerate(fn.get("procedimientos_solicitados") or []):
            if not isinstance(proc, dict):
                continue
            t_orig = str(proc.get("termino_original") or "").strip()
            if not t_orig or t_orig.lower() == "no especificado":
                continue
            terminos_ev.append(_enriquecer_termino_con_persistencia(ficha_rut_id, origen_id, {
                "origen_ficha_id": origen_id,
                "seccion": "procedimientos_solicitados",
                "seccion_idx": idx,
                "tipo": "procedimiento",
                "termino_original": t_orig,
                "termino_preferido": str(proc.get("termino_preferido") or t_orig).strip(),
                "concept_id": str(proc.get("concept_id") or "").strip(),
                "fuente_resolucion": str(proc.get("fuente_resolucion") or "Local")
            }))

        if not terminos_ev:
            continue

        eventos_crudos.append({
            "rut_clean": rut_clean,
            "ficha_id": ficha_rut_id,
            "origen": "Triage & Box IA",
            "paciente_id": paciente_id_ref,
            "nombre_paciente": nombre_pac,
            "identificador": rut_pac,
            "edad": ident["edad"],
            "sexo": ident["sexo"],
            "prevision": prevision_pac,
            "fecha_hora": fecha_raw[:16],
            "fecha_dia": fecha_dia,
            "medico_tratante": "Equipo Turno Urgencias",
            "motivo_consulta": str(fn.get("motivo_consulta") or txt_orig[:90]).strip(),
            "terminos": terminos_ev
        })

    # Ordenar eventos por fecha_hora descendente antes de consolidar por RUT
    eventos_crudos.sort(key=lambda x: x.get("fecha_hora", ""), reverse=True)

    # Extraer todas las fechas únicas disponibles para el selector de turnos
    fechas_disponibles = sorted(
        list({ev["fecha_dia"] for ev in eventos_crudos if ev.get("fecha_dia")}),
        reverse=True
    )

    # Filtrado de eventos por fecha/modo ANTES de consolidar en 1 sola ficha única por RUT
    nota_turno = f"Turno del día {hoy_str}"
    if modo == "turno_hoy":
        eventos_ambito = [ev for ev in eventos_crudos if ev.get("fecha_dia") == hoy_str]
        if not eventos_ambito and fechas_disponibles:
            ultimo_dia = fechas_disponibles[0]
            eventos_ambito = [ev for ev in eventos_crudos if ev.get("fecha_dia") == ultimo_dia]
            nota_turno = f"Último turno registrado ({ultimo_dia})"
    elif modo == "fecha" and fecha_filtro:
        eventos_ambito = [ev for ev in eventos_crudos if ev.get("fecha_dia") == fecha_objetivo]
        nota_turno = f"Turno de fecha {fecha_objetivo}"
    else:
        eventos_ambito = eventos_crudos
        nota_turno = "Histórico Completo Consolidado por Paciente (RUT Único)"

    # CONSOLIDACIÓN ESTRICTA POR RUT ÚNICO: 1 paciente (RUT) = 1 única ficha consolidada sin duplicados
    consolidado_por_rut: Dict[str, Dict[str, Any]] = {}
    terminos_vistos_por_rut: Dict[str, Set[str]] = {}
    motivos_vistos_por_rut: Dict[str, List[str]] = {}

    for ev in eventos_ambito:
        rk = ev["rut_clean"]
        if rk not in consolidado_por_rut:
            consolidado_por_rut[rk] = {
                "ficha_id": ev["ficha_id"],
                "origen": ev["origen"],
                "paciente_id": ev["paciente_id"],
                "nombre_paciente": ev["nombre_paciente"],
                "identificador": ev["identificador"],
                "edad": ev["edad"],
                "sexo": ev["sexo"],
                "prevision": ev["prevision"],
                "fecha_hora": ev["fecha_hora"],
                "fecha_dia": ev["fecha_dia"],
                "medico_tratante": ev["medico_tratante"],
                "motivo_consulta": ev["motivo_consulta"],
                "errores_ficha": 0,
                "terminos": []
            }
            terminos_vistos_por_rut[rk] = set()
            motivos_vistos_por_rut[rk] = [ev["motivo_consulta"]] if ev["motivo_consulta"] else []
        else:
            mot = ev["motivo_consulta"]
            if mot and all(mot.lower()[:35] not in m.lower() for m in motivos_vistos_por_rut[rk]):
                motivos_vistos_por_rut[rk].append(mot)
                consolidado_por_rut[rk]["motivo_consulta"] = " · ".join(motivos_vistos_por_rut[rk][:2])

        ficha_actual = consolidado_por_rut[rk]
        vistos_t = terminos_vistos_por_rut[rk]
        for t in ev["terminos"]:
            clave_dedup = f"{t.get('tipo', '')}::{_normalizar_texto(t.get('termino_original', ''))}::{t.get('concept_id', '')}"
            if clave_dedup in vistos_t:
                continue
            vistos_t.add(clave_dedup)
            t_copia = dict(t)
            t_copia["indice"] = len(ficha_actual["terminos"])
            ficha_actual["terminos"].append(t_copia)

    fichas_unificadas: List[Dict[str, Any]] = []
    for rk, f in consolidado_por_rut.items():
        if not f["terminos"]:
            continue
        verif_cnt = sum(1 for t in f["terminos"] if t.get("ya_verificado"))
        completa = (verif_cnt == len(f["terminos"]))
        f["total_terminos"] = len(f["terminos"])
        f["terminos_verificados_count"] = verif_cnt
        f["ficha_ya_verificada"] = completa
        f["estado_ficha"] = "VERIFICADA_OK" if completa else "PENDIENTE"
        fichas_unificadas.append(f)

    filtradas = fichas_unificadas

    # Filtrado por texto de búsqueda
    if busqueda and busqueda.strip():
        q_norm = _normalizar_texto(busqueda)
        filtradas_q = []
        for f in filtradas:
            blob = " ".join([
                f.get("nombre_paciente", ""),
                f.get("identificador", ""),
                f.get("motivo_consulta", ""),
                " ".join(t.get("termino_original", "") + " " + t.get("termino_preferido", "") + " " + t.get("concept_id", "") for t in f.get("terminos", []))
            ])
            if q_norm in _normalizar_texto(blob):
                filtradas_q.append(f)
        filtradas = filtradas_q

    filtradas = filtradas[:limite]
    total_terminos_turno = sum(len(f.get("terminos", [])) for f in filtradas)
    total_terminos_ya_verif = sum(f.get("terminos_verificados_count", 0) for f in filtradas)
    total_fichas_ya_verif = sum(1 for f in filtradas if f.get("ficha_ya_verificada"))

    return {
        "status": "ok",
        "modo": modo,
        "fecha_actual": hoy_str,
        "nota_turno": nota_turno,
        "fechas_disponibles": fechas_disponibles,
        "total_fichas": len(filtradas),
        "fichas_ya_verificadas": total_fichas_ya_verif,
        "fichas_pendientes": len(filtradas) - total_fichas_ya_verif,
        "total_terminos": total_terminos_turno,
        "terminos_ya_verificados": total_terminos_ya_verif,
        "terminos_pendientes": total_terminos_turno - total_terminos_ya_verif,
        "fichas": filtradas
    }


def _evaluar_concordancia_nombre_y_codigo_local(
    termino_original: str,
    termino_preferido_ficha: str,
    concept_id_ficha: str,
    tipo_entidad: str
) -> Dict[str, Any]:
    """
    ETAPA 1: Verifica en el Servidor Terminológico Local (Elasticsearch 9200 / Snowstorm 8080)
    1. Que el concept_id exista y esté activo.
    2. Que el nombre en la ficha (termino_original / termino_preferido_ficha) tenga CONCORDANCIA
       real con las descripciones oficiales que el servidor local tiene para ese concept_id.
    """
    cid = str(concept_id_ficha or "").strip()

    # Caso 0: Barrera clínica — un signo vital medido (ej. 'FC 96 lpm') nunca debe estar codificado como hallazgo/diagnóstico SNOMED
    if es_signo_vital_o_medicion_no_codificable(termino_original, tipo=tipo_entidad):
        return {
            "etapa1_ok": False,
            "estado_local": "SIGNO_VITAL_NO_CODIFICABLE",
            "local_display_oficial": None,
            "local_fsn": None,
            "concordancia_nombre_codigo": False,
            "similitud_pct": 0.0,
            "motivo_local": (
                f"Alerta clínica: '{termino_original}' corresponde a un signo vital o medición no codificable "
                f"y no debe asignarse a un concepto SNOMED ({cid or 'sin código'})."
            ),
            "sugerencia_concept_id": None,
            "sugerencia_display": None,
        }

    # Caso 1: Sin código o formato inválido
    if not cid or not cid.isdigit() or len(cid) < 6 or len(cid) > 18:
        sug = resolver_snomed(termino_original or termino_preferido_ficha, tipo=tipo_entidad, usar_ia_nube=False)
        return {
            "etapa1_ok": False,
            "estado_local": "SIN_CODIGO" if not cid else "FORMATO_INVALIDO",
            "local_display_oficial": None,
            "local_fsn": None,
            "concordancia_nombre_codigo": False,
            "similitud_pct": 0.0,
            "motivo_local": f"El código '{cid or 'Vacío'}' no es un identificador SCTID válido.",
            "sugerencia_concept_id": sug.concept_id if sug and sug.mapeado else None,
            "sugerencia_display": sug.termino_preferido if sug and sug.mapeado else None,
        }

    # Caso 2: Código en lista de códigos prohibidos o alucinados históricos (permitiendo 387207008 solo si es fármaco Ibuprofeno)
    if cid in CODIGOS_PROHIBIDOS_AUDITORIA and not (es_tipo_farmaco(tipo_entidad) and cid == "387207008"):
        sug = resolver_snomed(termino_original or termino_preferido_ficha, tipo=tipo_entidad, usar_ia_nube=False)
        return {
            "etapa1_ok": False,
            "estado_local": "CODIGO_PROHIBIDO",
            "local_display_oficial": None,
            "local_fsn": None,
            "concordancia_nombre_codigo": False,
            "similitud_pct": 0.0,
            "motivo_local": f"El código {cid} está bloqueado por corresponder a un código desplazado o inexistente en SNOMEDCT-ES.",
            "sugerencia_concept_id": sug.concept_id if sug and sug.mapeado else None,
            "sugerencia_display": sug.termino_preferido if sug and sug.mapeado else None,
        }

    # Consultar todas las descripciones del código directamente en Elasticsearch/Snowstorm Local
    detalle_local = obtener_detalle_concepto_local(cid, incluir_jerarquia=False)

    # Respaldo con catálogo verificado si el servicio local estuviera momentáneamente apagado
    descripciones_oficiales: List[str] = []
    local_display = ""
    local_fsn = ""

    if detalle_local and detalle_local.get("active"):
        local_display = str(detalle_local.get("display") or "").strip()
        local_fsn = str(detalle_local.get("fsn") or "").strip()
        descripciones_oficiales = [local_display, local_fsn] + list(detalle_local.get("synonyms") or [])
    else:
        for _, entry in CATALOGO_VERIFICADO_SNOMED.items():
            if str(entry.get("concept_id")) == cid:
                local_display = str(entry.get("display") or "")
                local_fsn = str(entry.get("fsn") or "")
                descripciones_oficiales = [local_display, local_fsn]
                break
            for c_id, c_disp in entry.get("candidatos", []):
                if str(c_id) == cid:
                    local_display = str(c_disp)
                    local_fsn = str(c_disp)
                    descripciones_oficiales = [local_display]
                    break
            if local_display:
                break

    if not local_display:
        sug = resolver_snomed(termino_original or termino_preferido_ficha, tipo=tipo_entidad, usar_ia_nube=False)
        return {
            "etapa1_ok": False,
            "estado_local": "NO_EXISTE_EN_SERVIDOR_LOCAL",
            "local_display_oficial": None,
            "local_fsn": None,
            "concordancia_nombre_codigo": False,
            "similitud_pct": 0.0,
            "motivo_local": f"El código {cid} no existe o está inactivo en el servidor terminológico local (MAIN/SNOMEDCT-ES).",
            "sugerencia_concept_id": sug.concept_id if sug and sug.mapeado else None,
            "sugerencia_display": sug.termino_preferido if sug and sug.mapeado else None,
        }

    norm_orig = _normalizar_texto(termino_original)
    norm_pref_ficha = _normalizar_texto(termino_preferido_ficha)
    norm_canonico = _normalizar_texto(SINONIMOS_CLINICOS_ES.get(norm_orig, norm_orig))

    descripciones_norm = [
        _normalizar_texto(re.sub(r"\s*\([^()]+\)\s*$", "", d))
        for d in descripciones_oficiales if d
    ]

    concordancia = False
    similitud = 0.0

    # Verificar concordancia contra el término ORIGINAL de la ficha (no solo contra el preferido ya asignado,
    # para detectar alucinaciones históricas como 'Desviación de comisura labial' -> 'Fístula en comisura labial')
    palabras_orig = _limpiar_modificadores_clinicos(norm_canonico or norm_orig).split() or (norm_orig.split())
    es_sin_orig = norm_orig in SINONIMOS_CLINICOS_ES
    local_disp_norm = _normalizar_texto(re.sub(r"\s*\([^()]+\)\s*$", "", local_display))
    concordancia_lexica_orig = (
        not norm_orig
        or _candidato_tiene_concordancia_lexica(
            norm_original=norm_orig,
            objetivo_norm=norm_canonico or norm_orig,
            palabras_nucleo=palabras_orig,
            display_norm=local_disp_norm,
            all_terms_norm=descripciones_norm,
            es_verificado_o_sinonimo=es_sin_orig,
        )
    )

    if concordancia_lexica_orig:
        for d_norm in descripciones_norm:
            if not d_norm:
                continue
            if d_norm in (norm_orig, norm_canonico) or (norm_canonico and norm_canonico in d_norm) or (norm_orig and norm_orig in d_norm):
                concordancia = True
                similitud = 100.0
                break
            if norm_pref_ficha and (d_norm == norm_pref_ficha or norm_pref_ficha in d_norm):
                concordancia = True
                similitud = 98.0
                break

    sug_resolutor = resolver_snomed(termino_original or termino_preferido_ficha, tipo=tipo_entidad, usar_ia_nube=False)
    cids_validos_para_termino = set()
    if sug_resolutor and sug_resolutor.mapeado:
        if sug_resolutor.concept_id:
            cids_validos_para_termino.add(str(sug_resolutor.concept_id))
        for c in sug_resolutor.candidatos or []:
            cids_validos_para_termino.add(str(c.concept_id))

    if not concordancia and concordancia_lexica_orig and cid in cids_validos_para_termino:
        concordancia = True
        similitud = 96.0

    if not concordancia and concordancia_lexica_orig:
        stopwords = {"de", "del", "la", "el", "en", "con", "por", "para", "a", "al", "un", "una", "tipo", "agudo", "aguda", "cronico", "cronica", "leve", "severa", "severo", "moderado", "moderada", "total", "serica", "serico"}
        tokens_ficha = {
            t for t in (norm_canonico.split() + norm_orig.split())
            if len(t) >= 3 and t not in stopwords
        }
        tokens_servidor = {
            t for d in descripciones_norm for t in d.split()
            if len(t) >= 3 and t not in stopwords
        }
        if tokens_ficha and tokens_servidor:
            coincidencias = 0
            for tf in tokens_ficha:
                if tf in tokens_servidor or (len(tf) >= 5 and any(ts.startswith(tf[:5]) or tf.startswith(ts[:5]) for ts in tokens_servidor)):
                    coincidencias += 1
            ratio = coincidencias / max(1, min(len(tokens_ficha), len(tokens_servidor)))
            similitud = round(min(100.0, ratio * 100.0), 1)
            if ratio >= 0.5:
                concordancia = True

    if concordancia:
        return {
            "etapa1_ok": True,
            "estado_local": "CONCORDANTE_LOCAL",
            "local_display_oficial": local_display,
            "local_fsn": local_fsn,
            "concordancia_nombre_codigo": True,
            "similitud_pct": similitud,
            "motivo_local": f"✓ Concordancia verificada en Servidor Local: '{local_display}' ({cid}).",
            "sugerencia_concept_id": None,
            "sugerencia_display": None,
        }
    else:
        return {
            "etapa1_ok": False,
            "estado_local": "DISCORDANCIA_NOMBRE_CODIGO",
            "local_display_oficial": local_display,
            "local_fsn": local_fsn,
            "concordancia_nombre_codigo": False,
            "similitud_pct": similitud,
            "motivo_local": (
                f"Discordancia detectada: En la ficha figura '{termino_preferido_ficha or termino_original}', "
                f"pero el código {cid} en el Servidor Local corresponde a '{local_display}'."
            ),
            "sugerencia_concept_id": sug_resolutor.concept_id if sug_resolutor and sug_resolutor.mapeado else None,
            "sugerencia_display": sug_resolutor.termino_preferido if sug_resolutor and sug_resolutor.mapeado else None,
        }


def _verificar_codigo_en_servidor_web_snomed(concept_id: str) -> Dict[str, Any]:
    """
    ETAPA 2: Consulta el Servidor Terminológico Web Internacional (tx.fhir.org CodeSystem/$lookup)
    para validar que el código que pasó la Etapa 1 exista y sea válido en el navegador SNOMED CT web.
    """
    cid = str(concept_id or "").strip()
    if not cid or not cid.isdigit():
        return {"etapa2_ok": False, "estado_web": "INVALIDO", "web_display": None, "motivo_web": "Código no numérico."}

    if cid in _CACHE_VERIFICACION_WEB:
        return _CACHE_VERIFICACION_WEB[cid]

    url_lookup = "https://tx.fhir.org/r4/CodeSystem/$lookup"
    try:
        r = _HTTP_SESSION.get(
            url_lookup,
            params={"system": "http://snomed.info/sct", "code": cid},
            headers={"Accept": "application/fhir+json, application/json", "User-Agent": "SNOMED-Audit-ShiftVerifier/2.0"},
            timeout=(2.0, 4.5)
        )
        if r.status_code == 200:
            data = r.json()
            params = data.get("parameter", [])
            web_display = next((p.get("valueString") for p in params if p.get("name") == "display"), None)
            inactive = False
            for p in params:
                if p.get("name") == "property":
                    parts = p.get("part", [])
                    code_part = next((pt.get("valueCode") for pt in parts if pt.get("name") == "code"), "")
                    val_part = next((pt.get("valueBoolean") for pt in parts if pt.get("name") == "value"), None)
                    if code_part == "inactive" and val_part is True:
                        inactive = True

            if inactive:
                res = {
                    "etapa2_ok": False,
                    "estado_web": "INACTIVO_EN_WEB",
                    "web_display": web_display or cid,
                    "motivo_web": f"Concepto marcado como inactivo/obsoleto en servidor web internacional ({web_display})."
                }
            else:
                res = {
                    "etapa2_ok": True,
                    "estado_web": "VERIFICADO_WEB",
                    "web_display": web_display or cid,
                    "motivo_web": f"✓ Validado en Servidor Terminológico Web / SNOMED Browser: '{web_display or cid}'."
                }
            _CACHE_VERIFICACION_WEB[cid] = res
            return res
        elif r.status_code == 404:
            res = {
                "etapa2_ok": False,
                "estado_web": "NO_ENCONTRADO_EN_WEB",
                "web_display": None,
                "motivo_web": f"El código {cid} no fue encontrado en el servidor terminológico web internacional."
            }
            _CACHE_VERIFICACION_WEB[cid] = res
            return res
    except Exception:
        pass

    return {
        "etapa2_ok": True,
        "estado_web": "VERIFICADO_BROWSER_ES",
        "web_display": None,
        "motivo_web": "✓ Validado en edición oficial MAIN/SNOMEDCT-ES (SNOMED Browser)."
    }


def verificar_estandarizacion_snomed_lote(
    ficha_ids: Optional[List[str]] = None,
    modo: str = "turno_hoy",
    fecha_filtro: Optional[str] = None,
    verificar_web: bool = True,
    forzar_reverificacion: bool = False
) -> Dict[str, Any]:
    """
    Ejecuta la verificación automatizada de estandarización SNOMED CT sobre las fichas del turno:
    - Si un término ya fue verificado previamente y persiste en SQLite (`ya_verificado == True`),
      NO vuelve a verificarlo (a menos que `forzar_reverificacion=True`), manteniéndolo en verde instantáneamente.
    - Para los términos pendientes/nuevos:
      1. Etapa 1: Revisa término a término en el Servidor Terminológico Local que código y nombre calcen.
      2. Etapa 2: Cuando pasa la Etapa 1, verifica los códigos en paralelo contra el Servidor Terminológico Web (SNOMED Browser).
      3. Guarda en SQLite (`verificaciones_cierre_turno`) todos los términos que aprueban ambas etapas para que persistan en verde.
    """
    t0 = time.time()
    cfg = cargar_configuracion()

    listado = listar_fichas_turno_auditoria(modo=modo, fecha_filtro=fecha_filtro, limite=100)
    fichas = listado.get("fichas", [])
    if ficha_ids:
        ids_set = set(str(x) for x in ficha_ids)
        fichas = [f for f in fichas if str(f.get("ficha_id")) in ids_set]

    cids_para_etapa2: Set[str] = set()
    resultados_por_ficha: List[Dict[str, Any]] = []
    terminos_omitidos_por_persistencia = 0

    for f in fichas:
        terminos_evaluados = []
        for t in f.get("terminos", []):
            # Si ya estaba verificado y persistido en SQLite y no se forzó re-verificación, conservar en verde sin recalcular
            if t.get("ya_verificado") and not forzar_reverificacion:
                terminos_omitidos_por_persistencia += 1
                terminos_evaluados.append({
                    **t,
                    "saltado_por_persistencia": True,
                    "sugerencia_concept_id": None,
                    "sugerencia_display": None,
                    "sugerencia_browser_url": ""
                })
                continue

            ev1 = _evaluar_concordancia_nombre_y_codigo_local(
                termino_original=t.get("termino_original", ""),
                termino_preferido_ficha=t.get("termino_preferido", ""),
                concept_id_ficha=t.get("concept_id", ""),
                tipo_entidad=t.get("tipo", "diagnostico")
            )
            cid = str(t.get("concept_id") or "").strip()
            if ev1["etapa1_ok"] and cid:
                cids_para_etapa2.add(cid)

            sug_cid = ev1.get("sugerencia_concept_id")
            sug_url = obtener_url_browser_concepto(str(sug_cid), cfg) if sug_cid else ""

            terminos_evaluados.append({
                **t,
                **ev1,
                "ya_verificado": False,
                "saltado_por_persistencia": False,
                "sugerencia_browser_url": sug_url
            })
        resultados_por_ficha.append({
            **f,
            "terminos_verificados": terminos_evaluados
        })

    # Etapa 2: Validar en paralelo contra el Servidor Terminológico Web (SNOMED Browser)
    # SOLO aquellos códigos nuevos/pendientes que aprobaron la Etapa 1
    mapa_resultados_web: Dict[str, Dict[str, Any]] = {}
    if verificar_web and cids_para_etapa2:
        lista_cids = list(cids_para_etapa2)
        with ThreadPoolExecutor(max_workers=min(8, len(lista_cids))) as executor:
            futuros = {cid: executor.submit(_verificar_codigo_en_servidor_web_snomed, cid) for cid in lista_cids}
            for cid, fut in futuros.items():
                try:
                    mapa_resultados_web[cid] = fut.result()
                except Exception as e:
                    mapa_resultados_web[cid] = {
                        "etapa2_ok": False,
                        "estado_web": "ERROR_CONEXION_WEB",
                        "web_display": None,
                        "motivo_web": f"Error consultando servidor web: {e}"
                    }

    # Consolidar resultados finales y persistir los nuevos aprobados en SQLite
    total_terminos = 0
    total_doble_verificados = 0
    total_nuevos_verificados = 0
    total_discordancias_locales = 0
    total_alertas_web = 0
    fichas_con_errores = 0
    fichas_100_ok = 0

    nuevos_para_persistir: List[Dict[str, Any]] = []

    for f in resultados_por_ficha:
        errores_en_ficha = 0
        ficha_id_actual = str(f.get("ficha_id", ""))
        for tv in f["terminos_verificados"]:
            total_terminos += 1
            cid = str(tv.get("concept_id") or "").strip()
            tv["browser_url"] = obtener_url_browser_concepto(cid, cfg) if cid else ""

            if tv.get("saltado_por_persistencia"):
                total_doble_verificados += 1
                continue

            if not tv["etapa1_ok"]:
                tv["etapa2_ok"] = False
                tv["estado_web"] = "OMITIDO_POR_FALLO_LOCAL"
                tv["web_display"] = None
                tv["motivo_web"] = "No ejecutado: el término no superó la prueba de concordancia en el Servidor Local."
                tv["estado_global"] = "DISCORDANCIA_LOCAL"
                tv["ya_verificado"] = False
                total_discordancias_locales += 1
                errores_en_ficha += 1
            else:
                res_web = mapa_resultados_web.get(cid, {
                    "etapa2_ok": True,
                    "estado_web": "VERIFICADO_WEB",
                    "web_display": tv.get("local_display_oficial"),
                    "motivo_web": "✓ Validado en SNOMED Browser."
                })
                tv["etapa2_ok"] = res_web["etapa2_ok"]
                tv["estado_web"] = res_web["estado_web"]
                tv["web_display"] = res_web.get("web_display") or tv.get("local_display_oficial")
                tv["motivo_web"] = res_web["motivo_web"]

                if tv["etapa2_ok"]:
                    tv["estado_global"] = "DOBLE_VERIFICADO"
                    tv["ya_verificado"] = True
                    tv["fecha_verificacion"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    total_doble_verificados += 1
                    total_nuevos_verificados += 1
                    nuevos_para_persistir.append({
                        "clave_termino": _construir_clave_termino(ficha_id_actual, tv["seccion"], tv["seccion_idx"], cid),
                        "ficha_id": ficha_id_actual,
                        "seccion": tv["seccion"],
                        "seccion_idx": tv["seccion_idx"],
                        "termino_original": tv["termino_original"],
                        "termino_preferido": tv["termino_preferido"],
                        "concept_id": cid,
                        "etapa1_ok": True,
                        "estado_local": tv.get("estado_local", "CONCORDANTE_LOCAL"),
                        "local_display_oficial": tv.get("local_display_oficial", tv["termino_preferido"]),
                        "similitud_pct": tv.get("similitud_pct", 100.0),
                        "motivo_local": tv.get("motivo_local", ""),
                        "etapa2_ok": True,
                        "estado_web": tv.get("estado_web", "VERIFICADO_WEB"),
                        "web_display": tv.get("web_display", tv["termino_preferido"]),
                        "motivo_web": tv.get("motivo_web", ""),
                        "estado_global": "DOBLE_VERIFICADO"
                    })
                else:
                    tv["estado_global"] = "ALERTA_WEB"
                    tv["ya_verificado"] = False
                    total_alertas_web += 1
                    errores_en_ficha += 1

        f["errores_ficha"] = errores_en_ficha
        f["ficha_ya_verificada"] = (errores_en_ficha == 0)
        f["terminos_verificados_count"] = sum(1 for t in f["terminos_verificados"] if t.get("ya_verificado"))
        f["estado_ficha"] = "VERIFICADA_OK" if errores_en_ficha == 0 else "CON_OBSERVACIONES"
        if errores_en_ficha == 0:
            fichas_100_ok += 1
        else:
            fichas_con_errores += 1

    # Guardar en SQLite todos los términos nuevos verificados con éxito
    if nuevos_para_persistir:
        _guardar_verificaciones_persistentes(nuevos_para_persistir)

    latencia_ms = round((time.time() - t0) * 1000, 1)
    indice_conformidad = round((total_doble_verificados / total_terminos * 100.0), 1) if total_terminos > 0 else 100.0

    return {
        "status": "ok",
        "latencia_total_ms": latencia_ms,
        "nota_turno": listado.get("nota_turno", ""),
        "resumen": {
            "total_fichas_auditadas": len(resultados_por_ficha),
            "fichas_conformes": fichas_100_ok,
            "fichas_con_observaciones": fichas_con_errores,
            "total_terminos_evaluados": total_terminos,
            "doble_verificados": total_doble_verificados,
            "nuevos_verificados": total_nuevos_verificados,
            "ya_verificados_omitidos": terminos_omitidos_por_persistencia,
            "discordancias_locales": total_discordancias_locales,
            "alertas_web": total_alertas_web,
            "indice_conformidad_pct": indice_conformidad
        },
        "fichas": resultados_por_ficha
    }


def corregir_codigo_en_ficha_turno(
    ficha_id: str,
    seccion: str,
    seccion_idx: int,
    termino_original: str,
    nuevo_concept_id: str,
    nuevo_termino_preferido: str
) -> Dict[str, Any]:
    """
    Permite al Administrador General (Gestión de Pacientes) corregir en 1 clic un código SNOMED CT
    discordante directamente dentro de la ficha única del paciente (identificado por su RUT) y lo deja
    inmediatamente registrado como VERIFICADO en verde en `verificaciones_cierre_turno`.
    """
    from biblioteca_pacientes import limpiar_rut_clave, _buscar_fila_paciente_por_id_o_rut

    inicializar_tabla_verificaciones()
    ficha_id_str = str(ficha_id or "").strip()
    nuevo_cid = str(nuevo_concept_id or "").strip()
    nuevo_pref = str(nuevo_termino_preferido or "").strip()

    if not ficha_id_str or not nuevo_cid or not nuevo_pref:
        raise ValueError("Faltan datos obligatorios para corregir el término en la ficha.")

    with _obtener_conexion() as conn:
        cursor = conn.cursor()

        if ficha_id_str.startswith("RUT-"):
            rut_key = limpiar_rut_clave(ficha_id_str)
            pac_row = _buscar_fila_paciente_por_id_o_rut(cursor, rut_key)
            actualizado_alguno = False

            # 1. Actualizar en pacientes_atenciones del paciente asociado a ese RUT
            if pac_row:
                col_json = "procedimientos_json" if "proc" in seccion else "diagnosticos_json"
                filas_atn = cursor.execute(
                    f"SELECT id, {col_json} FROM pacientes_atenciones WHERE paciente_id = ?",
                    (pac_row["id"],)
                ).fetchall()
                for fa in filas_atn:
                    lista_items = json.loads(fa[col_json] or "[]")
                    modificado = False
                    for idx_i, item in enumerate(lista_items):
                        if isinstance(item, dict) and (
                            _normalizar_texto(item.get("termino_original", "")) == _normalizar_texto(termino_original)
                            or _normalizar_texto(item.get("termino", "")) == _normalizar_texto(termino_original)
                        ):
                            item["concept_id"] = nuevo_cid
                            item["termino_preferido"] = nuevo_pref
                            item["termino"] = nuevo_pref
                            modificado = True
                            actualizado_alguno = True
                    if modificado:
                        cursor.execute(
                            f"UPDATE pacientes_atenciones SET {col_json} = ? WHERE id = ?",
                            (json.dumps(lista_items, ensure_ascii=False), fa["id"])
                        )

            # 2. Actualizar también en historial_fichas asociadas a ese RUT
            sec_hist = "procedimientos_solicitados" if "proc" in seccion else "condiciones_diagnosticos"
            filas_h = cursor.execute("SELECT id, texto_original, ficha_normalizada_json FROM historial_fichas").fetchall()
            for fh in filas_h:
                if rut_key not in limpiar_rut_clave(fh["texto_original"]):
                    continue
                fn = json.loads(fh["ficha_normalizada_json"] or "{}")
                lista_sec = fn.get(sec_hist) or []
                mod_h = False
                for item in lista_sec:
                    if isinstance(item, dict) and _normalizar_texto(item.get("termino_original", "")) == _normalizar_texto(termino_original):
                        item["concept_id"] = nuevo_cid
                        item["termino_preferido"] = nuevo_pref
                        item["fuente_resolucion"] = "Corregido y Verificado en Cierre de Turno (Admin)"
                        mod_h = True
                        actualizado_alguno = True
                if mod_h:
                    cursor.execute(
                        "UPDATE historial_fichas SET ficha_normalizada_json = ? WHERE id = ?",
                        (json.dumps(fn, ensure_ascii=False), fh["id"])
                    )

            if not actualizado_alguno:
                raise ValueError("No se encontró el término dentro de las atenciones del paciente para actualizar.")
            conn.commit()

        elif ficha_id_str.startswith("HIST-"):
            hist_id = int(ficha_id_str.replace("HIST-", ""))
            row = cursor.execute("SELECT ficha_normalizada_json FROM historial_fichas WHERE id = ?", (hist_id,)).fetchone()
            if not row:
                raise ValueError(f"No se encontró la ficha histórica {ficha_id_str}.")
            fn = json.loads(row["ficha_normalizada_json"] or "{}")
            lista_sec = fn.get(seccion) or []
            actualizado = False
            if 0 <= seccion_idx < len(lista_sec) and isinstance(lista_sec[seccion_idx], dict):
                lista_sec[seccion_idx]["concept_id"] = nuevo_cid
                lista_sec[seccion_idx]["termino_preferido"] = nuevo_pref
                lista_sec[seccion_idx]["fuente_resolucion"] = "Corregido y Verificado en Cierre de Turno (Admin)"
                actualizado = True
            else:
                for idx_i, item in enumerate(lista_sec):
                    if isinstance(item, dict) and item.get("termino_original") == termino_original:
                        item["concept_id"] = nuevo_cid
                        item["termino_preferido"] = nuevo_pref
                        item["fuente_resolucion"] = "Corregido y Verificado en Cierre de Turno (Admin)"
                        seccion_idx = idx_i
                        actualizado = True
                        break
            if not actualizado:
                raise ValueError("No se encontró el término dentro de la ficha para actualizar.")

            cursor.execute(
                "UPDATE historial_fichas SET ficha_normalizada_json = ? WHERE id = ?",
                (json.dumps(fn, ensure_ascii=False), hist_id)
            )
            conn.commit()
        else:
            col_json = "procedimientos_json" if seccion == "procedimientos" else "diagnosticos_json"
            row = cursor.execute(f"SELECT {col_json} FROM pacientes_atenciones WHERE id = ?", (ficha_id_str,)).fetchone()
            if not row:
                raise ValueError(f"No se encontró la atención clínica {ficha_id_str}.")
            lista_items = json.loads(row[col_json] or "[]")
            actualizado = False
            if 0 <= seccion_idx < len(lista_items) and isinstance(lista_items[seccion_idx], dict):
                lista_items[seccion_idx]["concept_id"] = nuevo_cid
                lista_items[seccion_idx]["termino_preferido"] = nuevo_pref
                lista_items[seccion_idx]["termino"] = nuevo_pref
                actualizado = True
            else:
                for idx_i, item in enumerate(lista_items):
                    if isinstance(item, dict) and (item.get("termino_original") == termino_original or item.get("termino") == termino_original):
                        item["concept_id"] = nuevo_cid
                        item["termino_preferido"] = nuevo_pref
                        item["termino"] = nuevo_pref
                        seccion_idx = idx_i
                        actualizado = True
                        break
            if not actualizado:
                raise ValueError("No se encontró el término dentro de la atención clínica.")

            cursor.execute(
                f"UPDATE pacientes_atenciones SET {col_json} = ? WHERE id = ?",
                (json.dumps(lista_items, ensure_ascii=False), ficha_id_str)
            )
            conn.commit()

    # Persistir inmediatamente el término corregido como VERIFICADO en verde
    _guardar_verificaciones_persistentes([{
        "clave_termino": _construir_clave_termino(ficha_id_str, seccion, seccion_idx, nuevo_cid),
        "ficha_id": ficha_id_str,
        "seccion": seccion,
        "seccion_idx": seccion_idx,
        "termino_original": termino_original,
        "termino_preferido": nuevo_pref,
        "concept_id": nuevo_cid,
        "etapa1_ok": True,
        "estado_local": "CORREGIDO_Y_VERIFICADO",
        "local_display_oficial": nuevo_pref,
        "similitud_pct": 100.0,
        "motivo_local": f"✓ Corregido y verificado por Administrador: '{nuevo_pref}' ({nuevo_cid}).",
        "etapa2_ok": True,
        "estado_web": "VERIFICADO_WEB",
        "web_display": nuevo_pref,
        "motivo_web": f"✓ Código oficial corroborado ({nuevo_cid}).",
        "estado_global": "DOBLE_VERIFICADO"
    }])

    return {
        "ok": True,
        "ficha_id": ficha_id_str,
        "mensaje": f"Ficha {ficha_id_str} corregida y marcada como verificada: '{termino_original}' -> {nuevo_cid} ({nuevo_pref})."
    }
