"""
Módulo de Gestión de Biblioteca de Pacientes y Hoja de Vida Clínica.
Almacena pacientes completos con antecedentes, alergias, fármacos crónicos
y una línea de tiempo (timeline) de atenciones médicas y de urgencias.
"""

import os
import re
import json
import sqlite3
import uuid
from datetime import datetime
from typing import List, Dict, Any, Optional

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "retroalimentacion.db")
_BIBLIOTECA_INICIALIZADA = False


def limpiar_rut_clave(rut: Any) -> str:
    """
    Normaliza cualquier RUN/RUT a su clave alfanumérica única en mayúsculas (solo dígitos y K).
    Ejemplo: '17.842.109-4' -> '178421094', '12654891-k' -> '12654891K'.
    """
    raw = str(rut or "").strip().upper()
    if raw.startswith("RUT-"):
        raw = raw[4:]
    return re.sub(r"[^0-9K]", "", raw)


def formatear_rut_canonico(rut: Any) -> str:
    """
    Formatea cualquier variante de RUN/RUT al estándar canónico chileno XX.XXX.XXX-Y.
    Garantiza que el mismo RUT jamás se guarde con formatos distintos.
    """
    limpio = limpiar_rut_clave(rut)
    if len(limpio) < 2:
        return str(rut or "").strip()
    cuerpo, dv = limpio[:-1], limpio[-1]
    if not cuerpo.isdigit():
        return str(rut or "").strip().upper()
    cuerpo_int = str(int(cuerpo))
    partes = []
    while len(cuerpo_int) > 3:
        partes.insert(0, cuerpo_int[-3:])
        cuerpo_int = cuerpo_int[:-3]
    if cuerpo_int:
        partes.insert(0, cuerpo_int)
    return f"{'.'.join(partes)}-{dv}"


def obtener_conexion() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def inicializar_tablas_biblioteca(forzar: bool = False):
    """Crea las tablas de pacientes y atenciones clínicas si no existen (una sola vez por proceso)."""
    global _BIBLIOTECA_INICIALIZADA
    if _BIBLIOTECA_INICIALIZADA and not forzar:
        return
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        
        # Tabla principal de Pacientes
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pacientes_biblioteca (
                id TEXT PRIMARY KEY,
                identificador TEXT UNIQUE NOT NULL,
                nombres TEXT NOT NULL,
                apellidos TEXT NOT NULL,
                nombre_completo TEXT NOT NULL,
                fecha_nacimiento TEXT NOT NULL,
                sexo TEXT NOT NULL,
                grupo_sanguineo TEXT,
                prevision TEXT NOT NULL,
                telefono TEXT,
                email TEXT,
                direccion TEXT,
                contacto_emergencia_nombre TEXT,
                contacto_emergencia_telefono TEXT,
                contacto_emergencia_parentesco TEXT,
                alergias_json TEXT DEFAULT '[]',
                antecedentes_morbidos_json TEXT DEFAULT '[]',
                antecedentes_quirurgicos_json TEXT DEFAULT '[]',
                medicamentos_habituales_json TEXT DEFAULT '[]',
                habitos_json TEXT DEFAULT '{}',
                fecha_creacion DATETIME DEFAULT CURRENT_TIMESTAMP,
                fecha_actualizacion DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Tabla de Episodios / Atenciones de Urgencia y Consultas
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pacientes_atenciones (
                id TEXT PRIMARY KEY,
                paciente_id TEXT NOT NULL,
                fecha_hora TEXT NOT NULL,
                tipo_atencion TEXT NOT NULL,
                medico_tratante TEXT NOT NULL,
                especialidad TEXT DEFAULT 'Medicina de Urgencia',
                motivo_consulta TEXT NOT NULL,
                anamnesis TEXT NOT NULL,
                signos_vitales_json TEXT DEFAULT '{}',
                diagnosticos_json TEXT DEFAULT '[]',
                procedimientos_json TEXT DEFAULT '[]',
                medicamentos_json TEXT DEFAULT '[]',
                receta_medica_json TEXT DEFAULT '[]',
                indicaciones TEXT,
                destino TEXT DEFAULT 'Alta a domicilio',
                texto_original_agente TEXT,
                fecha_registro DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (paciente_id) REFERENCES pacientes_biblioteca(id) ON DELETE CASCADE
            )
        """)

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_paciente_identificador ON pacientes_biblioteca(identificador);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_paciente_nombre ON pacientes_biblioteca(nombre_completo);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_atencion_paciente ON pacientes_atenciones(paciente_id);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_atencion_fecha ON pacientes_atenciones(fecha_hora);")

        cursor.execute("PRAGMA table_info(pacientes_atenciones)")
        cols_atn = {r["name"] if isinstance(r, sqlite3.Row) else r[1] for r in cursor.fetchall()}
        if "receta_medica_json" not in cols_atn:
            cursor.execute("ALTER TABLE pacientes_atenciones ADD COLUMN receta_medica_json TEXT DEFAULT '[]'")

        # Extensión no destructiva HL7 FHIR R4 IPS en pacientes_biblioteca
        cursor.execute("PRAGMA table_info(pacientes_biblioteca)")
        cols_pac = {r["name"] if isinstance(r, sqlite3.Row) else r[1] for r in cursor.fetchall()}
        if "ips_secciones_extra_json" not in cols_pac:
            cursor.execute("ALTER TABLE pacientes_biblioteca ADD COLUMN ips_secciones_extra_json TEXT DEFAULT '{}'")
        if "ips_metadata_json" not in cols_pac:
            cursor.execute("ALTER TABLE pacientes_biblioteca ADD COLUMN ips_metadata_json TEXT DEFAULT '{}'")

        # Repositorio versionado de documentos HL7 FHIR R4 IPS (Bundle type="document")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pacientes_fhir_ips_documentos (
                id TEXT PRIMARY KEY,
                paciente_id TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                bundle_uuid TEXT NOT NULL,
                fhir_version TEXT DEFAULT '4.0.1',
                ips_ig_version TEXT DEFAULT '2.0.1',
                fecha_generacion DATETIME DEFAULT CURRENT_TIMESTAMP,
                autor_nombre TEXT,
                autor_rol TEXT,
                origen TEXT DEFAULT 'local_auto',
                valido_ips INTEGER DEFAULT 1,
                validacion_json TEXT DEFAULT '{}',
                bundle_fhir_json TEXT NOT NULL,
                FOREIGN KEY (paciente_id) REFERENCES pacientes_biblioteca(id) ON DELETE CASCADE
            )
        """)

        # Índice de recursos discretos del último IPS activo por paciente
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pacientes_fhir_recursos (
                id TEXT PRIMARY KEY,
                paciente_id TEXT NOT NULL,
                bundle_doc_id TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                full_url TEXT,
                code_system TEXT,
                code_value TEXT,
                code_display TEXT,
                resource_json TEXT NOT NULL,
                fecha_registro DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (paciente_id) REFERENCES pacientes_biblioteca(id) ON DELETE CASCADE
            )
        """)

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ips_doc_paciente ON pacientes_fhir_ips_documentos(paciente_id, version DESC);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ips_rec_paciente ON pacientes_fhir_recursos(paciente_id, resource_type);")

        conn.commit()

    # Sembrar los 50 pacientes si la base está vacía
    sembrar_50_pacientes_iniciales()
    # Consolidar y deduplicar cualquier registro repetido o fantasma bajo su RUT único
    consolidar_pacientes_por_rut_unico()
    _BIBLIOTECA_INICIALIZADA = True


def calcular_edad(fecha_nacimiento_str: str) -> int:
    """Calcula la edad en años a partir de YYYY-MM-DD."""
    try:
        nac = datetime.strptime(fecha_nacimiento_str, "%Y-%m-%d")
        hoy = datetime.now()
        edad = hoy.year - nac.year - ((hoy.month, hoy.day) < (nac.month, nac.day))
        return max(0, edad)
    except Exception:
        return 0


def listar_pacientes(
    filtro: Optional[str] = None, 
    limite: int = 100, 
    orden: str = "recientes", 
    filtro_tipo: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Lista pacientes con información resumida, filtros especializados y ordenamiento."""
    inicializar_tablas_biblioteca()
    query = """
        SELECT 
            p.id, p.identificador, p.nombres, p.apellidos, p.nombre_completo,
            p.fecha_nacimiento, p.sexo, p.grupo_sanguineo, p.prevision,
            p.telefono, p.alergias_json, p.antecedentes_morbidos_json,
            p.fecha_creacion, p.fecha_actualizacion,
            COUNT(a.id) as total_atenciones,
            MAX(a.fecha_hora) as ultima_atencion_fecha,
            (SELECT motivo_consulta FROM pacientes_atenciones WHERE paciente_id = p.id ORDER BY fecha_hora DESC LIMIT 1) as ultimo_motivo
        FROM pacientes_biblioteca p
        LEFT JOIN pacientes_atenciones a ON p.id = a.paciente_id
    """
    where_clauses = []
    params = []

    if filtro and filtro.strip():
        raw_f = filtro.strip().lower()
        term = f"%{raw_f}%"
        rut_f = limpiar_rut_clave(raw_f) if any(ch.isdigit() for ch in raw_f) else ""
        if rut_f:
            term_rut = f"%{rut_f}%"
            where_clauses.append("""(
                LOWER(p.nombre_completo) LIKE ? 
                OR LOWER(p.identificador) LIKE ? 
                OR REPLACE(REPLACE(LOWER(p.identificador), '.', ''), '-', '') LIKE ?
                OR LOWER(p.antecedentes_morbidos_json) LIKE ?
            )""")
            params.extend([term, term, term_rut, term])
        else:
            where_clauses.append("""(
                LOWER(p.nombre_completo) LIKE ? 
                OR LOWER(p.identificador) LIKE ? 
                OR LOWER(p.antecedentes_morbidos_json) LIKE ?
            )""")
            params.extend([term, term, term])

    if filtro_tipo == "con_alergias":
        where_clauses.append("""(
            p.alergias_json IS NOT NULL 
            AND p.alergias_json != '[]' 
            AND p.alergias_json != '' 
            AND LOWER(p.alergias_json) NOT LIKE '%sin alergia%'
            AND LOWER(p.alergias_json) NOT LIKE '%ninguna%'
        )""")
    elif filtro_tipo == "fonasa":
        where_clauses.append("LOWER(p.prevision) LIKE '%fonasa%'")
    elif filtro_tipo == "isapre":
        where_clauses.append("LOWER(p.prevision) LIKE '%isapre%'")
    elif filtro_tipo == "adultos_mayores":
        where_clauses.append("p.fecha_nacimiento <= date('now', '-60 years')")
    elif filtro_tipo == "pediatricos":
        where_clauses.append("p.fecha_nacimiento >= date('now', '-18 years')")

    if where_clauses:
        query += " WHERE " + " AND ".join(where_clauses)

    query += " GROUP BY p.id"

    if filtro_tipo == "con_atenciones":
        query += " HAVING COUNT(a.id) > 0"

    orden_norm = (orden or "recientes").lower().strip()
    if orden_norm in ("recientes", "reciente", "recent"):
        query += " ORDER BY COALESCE(MAX(a.fecha_hora), p.fecha_actualizacion, p.fecha_creacion, p.id) DESC"
    elif orden_norm in ("antiguos", "antiguo", "oldest"):
        query += " ORDER BY COALESCE(p.fecha_creacion, p.id) ASC"
    elif orden_norm in ("az", "alfabetico", "alfabético", "nombre"):
        query += " ORDER BY p.apellidos ASC, p.nombres ASC"
    elif orden_norm in ("za", "alfabetico_desc"):
        query += " ORDER BY p.apellidos DESC, p.nombres DESC"
    elif orden_norm in ("atenciones", "urgencias"):
        query += " ORDER BY total_atenciones DESC, p.apellidos ASC"
    elif orden_norm == "edad_desc":
        query += " ORDER BY p.fecha_nacimiento ASC"
    elif orden_norm == "edad_asc":
        query += " ORDER BY p.fecha_nacimiento DESC"
    else:
        query += " ORDER BY COALESCE(MAX(a.fecha_hora), p.fecha_actualizacion, p.fecha_creacion, p.id) DESC"

    query += " LIMIT ?"
    params.append(limite)

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute(query, params)
        filas = cursor.fetchall()
        
        resultado = []
        for f in filas:
            item = dict(f)
            item["edad"] = calcular_edad(item["fecha_nacimiento"])
            try:
                raw_alergias = json.loads(item["alergias_json"] or "[]")
                item["alergias"] = [
                    {
                        "sustancia": a.get("sustancia") or a.get("alergeno") or a.get("termino") or "Alergia",
                        "alergeno": a.get("alergeno") or a.get("sustancia") or a.get("termino") or "Alergia",
                        "concept_id": a.get("concept_id") or "",
                        "tipo": a.get("tipo") or "Hipersensibilidad",
                        "severidad": a.get("severidad") or "Moderada"
                    }
                    for a in raw_alergias if isinstance(a, dict)
                ]
            except Exception:
                item["alergias"] = []

            try:
                raw_morbidos = json.loads(item["antecedentes_morbidos_json"] or "[]")
                item["antecedentes_morbidos"] = [
                    {
                        "termino": m.get("termino") or m.get("termino_preferido") or m.get("termino_original") or "Patología",
                        "termino_preferido": m.get("termino_preferido") or m.get("termino") or m.get("termino_original") or "Patología",
                        "termino_original": m.get("termino_original") or m.get("termino") or m.get("termino_preferido") or "Patología",
                        "concept_id": m.get("concept_id") or "",
                        "estado": m.get("estado") or "En control"
                    }
                    for m in raw_morbidos if isinstance(m, dict)
                ]
            except Exception:
                item["antecedentes_morbidos"] = []

            del item["alergias_json"]
            del item["antecedentes_morbidos_json"]
            resultado.append(item)

        # Garantizar unicidad absoluta por RUT limpio (sin pacientes fantasma ni duplicados)
        vistos_rut = set()
        resultado_unico = []
        for p in resultado:
            rk = limpiar_rut_clave(p.get("identificador")) or str(p.get("id"))
            if rk in vistos_rut:
                continue
            vistos_rut.add(rk)
            resultado_unico.append(p)
        return resultado_unico


def _buscar_fila_paciente_por_id_o_rut(cursor: sqlite3.Cursor, id_o_rut: str) -> Optional[sqlite3.Row]:
    """
    Busca un paciente por su ID interno o por su RUT (ignorando puntos, guiones y mayúsculas/minúsculas).
    """
    val = str(id_o_rut or "").strip()
    if not val:
        return None
    rut_canon = formatear_rut_canonico(val)
    rut_key = limpiar_rut_clave(val)
    cursor.execute(
        "SELECT * FROM pacientes_biblioteca WHERE id = ? OR identificador = ? OR identificador = ? COLLATE NOCASE",
        (val, val, rut_canon)
    )
    fila = cursor.fetchone()
    if fila:
        return fila
    if rut_key and len(rut_key) >= 6:
        cursor.execute("SELECT * FROM pacientes_biblioteca")
        for r in cursor.fetchall():
            if limpiar_rut_clave(r["identificador"]) == rut_key:
                return r
    return None


def consolidar_pacientes_por_rut_unico():
    """
    Unifica automáticamente cualquier paciente repetido o 'fantasma' bajo un único registro por RUT:
    1. Normaliza el formato de todos los RUT en `pacientes_biblioteca` a XX.XXX.XXX-Y.
    2. Si existen dos o más filas con el mismo RUT limpio, fusiona todas sus atenciones en un único registro y elimina el duplicado.
    3. Revisa `historial_fichas`:
       - Los relatos con Nombre y RUT (ej. '(Nombre Apellido, RUN: XX.XXX.XXX-X)') se vinculan al único paciente con ese RUT en `pacientes_biblioteca` y su atención se consolida en `pacientes_atenciones` sin duplicarse.
       - Elimina de `historial_fichas` las filas repetidas del mismo RUT en el mismo día y los registros anónimos sin RUT ('Sin RUN') que generaban pacientes fantasma.
    """
    with obtener_conexion() as conn:
        cursor = conn.cursor()

        # 1. Agrupar pacientes de biblioteca por RUT limpio y fusionar duplicados si existieran
        cursor.execute("SELECT * FROM pacientes_biblioteca ORDER BY fecha_creacion ASC")
        filas_pac = cursor.fetchall()
        por_rut: Dict[str, List[Dict[str, Any]]] = {}
        for fp in filas_pac:
            rk = limpiar_rut_clave(fp["identificador"])
            if not rk:
                continue
            por_rut.setdefault(rk, []).append(dict(fp))

        for rk, grupo in por_rut.items():
            rut_canon = formatear_rut_canonico(rk)
            principal = grupo[0]
            pid_principal = principal["id"]
            if principal["identificador"] != rut_canon:
                try:
                    cursor.execute("UPDATE pacientes_biblioteca SET identificador = ? WHERE id = ?", (rut_canon, pid_principal))
                except sqlite3.IntegrityError:
                    pass

            if len(grupo) > 1:
                for dup in grupo[1:]:
                    dup_id = dup["id"]
                    cursor.execute("UPDATE pacientes_atenciones SET paciente_id = ? WHERE paciente_id = ?", (pid_principal, dup_id))
                    cursor.execute("DELETE FROM pacientes_biblioteca WHERE id = ?", (dup_id,))

        # Recargar mapa de pacientes por RUT limpio
        cursor.execute("SELECT * FROM pacientes_biblioteca")
        mapa_pac_por_rut: Dict[str, Dict[str, Any]] = {}
        for fp in cursor.fetchall():
            rk = limpiar_rut_clave(fp["identificador"])
            if rk:
                mapa_pac_por_rut[rk] = dict(fp)

        # 2. Sincronizar y depurar historial_fichas para evitar pacientes fantasma o fichas duplicadas por RUT
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='historial_fichas'")
        if cursor.fetchone():
            cursor.execute("SELECT id, texto_original, ficha_estructurada_json, ficha_normalizada_json, fecha_creacion FROM historial_fichas ORDER BY id DESC")
            filas_hist = cursor.fetchall()
            vistos_rut_dia = set()
            ids_hist_eliminar = []

            for h in filas_hist:
                hid = h["id"]
                txt = str(h["texto_original"] or "")
                fecha_raw = str(h["fecha_creacion"] or "")[:16]
                fecha_dia = fecha_raw[:10]

                m_paren = re.search(
                    r"\(([^()]{3,65}?),\s*(?:RUN|RUT)\s*[:.]?\s*([0-9]{1,2}\.?[0-9]{3}\.?[0-9]{3}-?[0-9kK])\)",
                    txt,
                    flags=re.IGNORECASE
                )
                nombre_ext = ""
                rut_ext = ""
                if m_paren:
                    nombre_ext = m_paren.group(1).strip()
                    rut_ext = m_paren.group(2).strip()
                else:
                    m_rut = re.search(r"(?:RUN|RUT)\s*[:.]?\s*([0-9]{1,2}\.?[0-9]{3}\.?[0-9]{3}-?[0-9kK])", txt, flags=re.IGNORECASE)
                    if m_rut:
                        rut_ext = m_rut.group(1).strip()

                rk = limpiar_rut_clave(rut_ext)
                if not rk:
                    # Registro de prueba anónimo sin RUT -> eliminar para que no aparezca como paciente fantasma
                    ids_hist_eliminar.append(hid)
                    continue

                clave_unica_hist = f"{rk}::{fecha_dia}"
                if clave_unica_hist in vistos_rut_dia:
                    # Ficha repetida del mismo RUT en el mismo día -> eliminar duplicado
                    ids_hist_eliminar.append(hid)
                    continue
                vistos_rut_dia.add(clave_unica_hist)

                try:
                    fn = json.loads(h["ficha_normalizada_json"] or "{}")
                except Exception:
                    fn = {}

                rut_canon = formatear_rut_canonico(rk)
                pac_existente = mapa_pac_por_rut.get(rk)

                if not pac_existente:
                    # Crear el paciente único en pacientes_biblioteca con ID basado en su RUT
                    nuevo_pid = f"RUT-{rk}"
                    partes_nom = (nombre_ext or "Paciente Registrado").split()
                    noms = " ".join(partes_nom[:-1]) if len(partes_nom) >= 2 else (nombre_ext or "Paciente")
                    apes = partes_nom[-1] if len(partes_nom) >= 2 else "Urgencias"
                    edad_val = fn.get("edad_paciente")
                    try:
                        anio_nac = datetime.now().year - int(edad_val) if edad_val else 1988
                    except Exception:
                        anio_nac = 1988
                    sexo_raw = str(fn.get("sexo_paciente") or "No especificado").capitalize()
                    sexo_val = "Femenino" if sexo_raw.lower().startswith("fem") else ("Masculino" if sexo_raw.lower().startswith("masc") else sexo_raw)

                    cursor.execute("""
                        INSERT OR IGNORE INTO pacientes_biblioteca (
                            id, identificador, nombres, apellidos, nombre_completo,
                            fecha_nacimiento, sexo, grupo_sanguineo, prevision
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        nuevo_pid, rut_canon, noms, apes, nombre_ext or f"{noms} {apes}",
                        f"{anio_nac}-01-01", sexo_val, "O+", "FONASA B"
                    ))
                    pac_existente = {"id": nuevo_pid, "identificador": rut_canon, "nombre_completo": nombre_ext}
                    mapa_pac_por_rut[rk] = pac_existente

                pid_unico = pac_existente["id"]
                # Verificar si ya tiene una atención ese día en pacientes_atenciones; si no, consolidarla en su Hoja de Vida
                cursor.execute(
                    "SELECT id FROM pacientes_atenciones WHERE paciente_id = ? AND substr(fecha_hora, 1, 10) = ?",
                    (pid_unico, fecha_dia)
                )
                atn_row = cursor.fetchone()
                diags_fn = fn.get("condiciones_diagnosticos") or []
                procs_fn = fn.get("procedimientos_solicitados") or []
                meds_fn = fn.get("medicamentos") or []
                motivo_fn = str(fn.get("motivo_consulta") or txt[:100]).strip()
                anamnesis_fn = str(fn.get("anamnesis_resumen") or txt).strip()

                if not atn_row and (diags_fn or procs_fn):
                    atn_id = f"ATN-{rk}-{fecha_dia.replace('-', '')}"
                    cursor.execute("""
                        INSERT OR REPLACE INTO pacientes_atenciones (
                            id, paciente_id, fecha_hora, tipo_atencion, medico_tratante, especialidad,
                            motivo_consulta, anamnesis, signos_vitales_json, diagnosticos_json,
                            procedimientos_json, medicamentos_json, indicaciones, destino, texto_original_agente
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        atn_id, pid_unico, fecha_raw or f"{fecha_dia} 12:00",
                        "Urgencia / Triage IA", "Equipo Turno Urgencias", "Medicina de Urgencia",
                        motivo_fn, anamnesis_fn, "{}",
                        json.dumps(diags_fn, ensure_ascii=False),
                        json.dumps(procs_fn, ensure_ascii=False),
                        json.dumps(meds_fn, ensure_ascii=False),
                        "Ficha clínica normalizada y asociada automáticamente al RUT único del paciente.",
                        "Evaluación en Servicio de Urgencias",
                        txt
                    ))

            if ids_hist_eliminar:
                placeholders = ",".join("?" for _ in ids_hist_eliminar)
                cursor.execute(f"DELETE FROM historial_fichas WHERE id IN ({placeholders})", ids_hist_eliminar)

        # 3. Deduplicar atenciones repetidas del mismo paciente en el mismo día y con el mismo motivo
        cursor.execute("SELECT id, paciente_id, substr(fecha_hora, 1, 10) as dia, motivo_consulta FROM pacientes_atenciones ORDER BY fecha_hora DESC")
        vistos_atn = set()
        atn_duplicadas = []
        for a in cursor.fetchall():
            clave_atn = (a["paciente_id"], a["dia"], (a["motivo_consulta"] or "").strip().lower()[:50])
            if clave_atn in vistos_atn:
                atn_duplicadas.append(a["id"])
            else:
                vistos_atn.add(clave_atn)
        if atn_duplicadas:
            ph = ",".join("?" for _ in atn_duplicadas)
            cursor.execute(f"DELETE FROM pacientes_atenciones WHERE id IN ({ph})", atn_duplicadas)

        conn.commit()


def obtener_hoja_vida_paciente(paciente_id: str) -> Optional[Dict[str, Any]]:
    """Recupera la hoja de vida clínica completa de un paciente con todo su timeline de atenciones."""
    inicializar_tablas_biblioteca()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        paciente_row = _buscar_fila_paciente_por_id_o_rut(cursor, paciente_id)
        if not paciente_row:
            return None
        
        paciente = dict(paciente_row)
        paciente["edad"] = calcular_edad(paciente["fecha_nacimiento"])
        
        # Deserializar campos JSON con normalización de claves
        for campo in ["alergias", "antecedentes_morbidos", "antecedentes_quirurgicos", "medicamentos_habituales", "habitos", "ips_secciones_extra", "ips_metadata"]:
            col = f"{campo}_json"
            es_dict = campo in ("habitos", "ips_secciones_extra", "ips_metadata")
            try:
                paciente[campo] = json.loads(paciente.get(col) or ("{}" if es_dict else "[]"))
            except Exception:
                paciente[campo] = {} if es_dict else []
            if col in paciente:
                del paciente[col]

        from fhir_ips import normalizar_ips_secciones_extra
        paciente["ips_secciones_extra"] = normalizar_ips_secciones_extra(paciente.get("ips_secciones_extra"))
        if not isinstance(paciente.get("ips_metadata"), dict):
            paciente["ips_metadata"] = {}

        # Normalizar alergias
        paciente["alergias"] = [
            {
                "sustancia": a.get("sustancia") or a.get("alergeno") or a.get("termino") or "Alergeno",
                "alergeno": a.get("alergeno") or a.get("sustancia") or a.get("termino") or "Alergeno",
                "concept_id": a.get("concept_id") or "",
                "tipo": a.get("tipo") or "Alergia/Intolerancia",
                "severidad": a.get("severidad") or "Moderada"
            }
            if isinstance(a, dict) else {"sustancia": str(a), "alergeno": str(a), "concept_id": "", "tipo": "Alergia", "severidad": "Moderada"}
            for a in paciente["alergias"]
        ]

        # Normalizar antecedentes mórbidos
        paciente["antecedentes_morbidos"] = [
            {
                "termino": m.get("termino") or m.get("termino_preferido") or m.get("termino_original") or "Diagnóstico",
                "termino_preferido": m.get("termino_preferido") or m.get("termino") or m.get("termino_original") or "Diagnóstico",
                "termino_original": m.get("termino_original") or m.get("termino") or m.get("termino_preferido") or "Diagnóstico",
                "concept_id": m.get("concept_id") or "",
                "estado": m.get("estado") or "En control",
                "ano_diagnostico": m.get("ano_diagnostico") or m.get("año_diagnostico") or ""
            }
            if isinstance(m, dict) else {"termino": str(m), "termino_preferido": str(m), "termino_original": str(m), "concept_id": "", "estado": "En control"}
            for m in paciente["antecedentes_morbidos"]
        ]

        # Normalizar quirúrgicos
        paciente["antecedentes_quirurgicos"] = [
            {
                "procedimiento": s.get("procedimiento") or s.get("termino") or "Cirugía previa",
                "termino": s.get("termino") or s.get("procedimiento") or "Cirugía previa",
                "ano": s.get("ano") or s.get("año") or s.get("fecha") or "",
                "año": s.get("año") or s.get("ano") or s.get("fecha") or "",
                "concept_id": s.get("concept_id") or ""
            }
            if isinstance(s, dict) else {"procedimiento": str(s), "termino": str(s), "ano": "", "año": "", "concept_id": ""}
            for s in paciente["antecedentes_quirurgicos"]
        ]

        # Normalizar medicamentos habituales
        meds_norm = []
        for med in paciente["medicamentos_habituales"]:
            if isinstance(med, dict):
                farmaco = med.get("farmaco") or med.get("nombre") or med.get("droga") or "Fármaco"
                dosis = med.get("dosis") or ""
                via = med.get("via") or ""
                meds_norm.append({"farmaco": farmaco, "dosis": dosis, "via": via, "texto": f"{farmaco} {dosis} {via}".strip()})
            else:
                med_str = str(med).strip()
                meds_norm.append({"farmaco": med_str, "dosis": "", "via": "", "texto": med_str})
        paciente["medicamentos_habituales"] = meds_norm

        # Obtener todas las atenciones ordenadas cronológicamente (más recientes primero)
        cursor.execute("""
            SELECT * FROM pacientes_atenciones 
            WHERE paciente_id = ? 
            ORDER BY fecha_hora DESC
        """, (paciente["id"],))
        atenciones_rows = cursor.fetchall()
        
        atenciones = []
        for a in atenciones_rows:
            atn = dict(a)
            for jcol in ["signos_vitales", "diagnosticos", "procedimientos", "medicamentos", "receta_medica"]:
                try:
                    atn[jcol] = json.loads(atn.get(f"{jcol}_json") or ("{}" if jcol == "signos_vitales" else "[]"))
                except Exception:
                    atn[jcol] = {} if jcol == "signos_vitales" else []
                if f"{jcol}_json" in atn:
                    del atn[f"{jcol}_json"]

            if not atn.get("receta_medica") and isinstance(atn.get("medicamentos"), list):
                atn["receta_medica"] = [
                    m for m in atn["medicamentos"]
                    if isinstance(m, dict) and m.get("tipo_prescripcion") == "receta_ambulatoria"
                ]

            # Normalizar claves de signos vitales (permitir mayúsculas y minúsculas)
            vs = atn.get("signos_vitales") or {}
            atn["signos_vitales"] = {
                "pa": vs.get("pa") or vs.get("PA") or "",
                "fc": vs.get("fc") or vs.get("FC") or "",
                "fr": vs.get("fr") or vs.get("FR") or "",
                "temp": vs.get("temp") or vs.get("T") or vs.get("Temp") or vs.get("temperatura") or "",
                "sato2": vs.get("sato2") or vs.get("SatO2") or vs.get("sat") or "",
                "eva": vs.get("eva") or vs.get("EVA") or ""
            }

            # Normalizar diagnósticos
            atn["diagnosticos"] = [
                {
                    "termino_original": d.get("termino_original") or d.get("termino") or d.get("display") or "Diagnóstico",
                    "termino_preferido": d.get("termino_preferido") or d.get("termino") or d.get("display") or d.get("termino_original") or "Diagnóstico",
                    "concept_id": d.get("concept_id") or d.get("code") or "",
                    "tipo": d.get("tipo") or "diagnostico"
                }
                if isinstance(d, dict) else {"termino_original": str(d), "termino_preferido": str(d), "concept_id": "", "tipo": "diagnostico"}
                for d in (atn.get("diagnosticos") or [])
            ]

            # Normalizar procedimientos (preservando estado de ejecución en Box / Enfermería)
            atn["procedimientos"] = [
                {
                    "termino_original": pr.get("termino_original") or pr.get("termino") or pr.get("display") or "Procedimiento",
                    "termino_preferido": pr.get("termino_preferido") or pr.get("termino") or pr.get("display") or pr.get("termino_original") or "Procedimiento",
                    "concept_id": pr.get("concept_id") or pr.get("code") or "",
                    "tipo": pr.get("tipo") or "procedimiento",
                    "categoria": pr.get("categoria") or pr.get("tipo") or "procedimiento",
                    "estado": pr.get("estado") or "",
                    "realizado_por": pr.get("realizado_por") or "",
                    "hora_realizado": pr.get("hora_realizado") or "",
                }
                if isinstance(pr, dict) else {"termino_original": str(pr), "termino_preferido": str(pr), "concept_id": "", "tipo": "procedimiento"}
                for pr in (atn.get("procedimientos") or [])
            ]

            atenciones.append(atn)
            
        paciente["atenciones"] = atenciones
        return paciente


def agregar_atencion_paciente(paciente_id: str, datos: Dict[str, Any]) -> Dict[str, Any]:
    """
    Registra o actualiza una atención médica o de urgencia en la hoja de vida del paciente.
    Si el paciente ya tiene una atención registrada en el mismo día con el mismo motivo,
    unifica/actualiza esa atención para no crear fichas duplicadas.
    """
    inicializar_tablas_biblioteca()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        pac_row = _buscar_fila_paciente_por_id_o_rut(cursor, paciente_id)
        if not pac_row:
            raise ValueError(f"No existe el paciente con ID/RUT {paciente_id}")

        real_paciente_id = pac_row["id"]
        rut_key = limpiar_rut_clave(pac_row["identificador"])
        fecha_hora = datos.get("fecha_hora") or datetime.now().strftime("%Y-%m-%d %H:%M")
        fecha_dia = str(fecha_hora)[:10]
        tipo_atencion = datos.get("tipo_atencion") or "Urgencia Adulto"
        medico_tratante = datos.get("medico_tratante") or "Dr. Residente de Turno"
        especialidad = datos.get("especialidad") or "Medicina de Urgencia"
        motivo_consulta = str(datos.get("motivo_consulta", "")).strip()
        anamnesis = str(datos.get("anamnesis", "")).strip()

        if not motivo_consulta:
            raise ValueError("El motivo de consulta es obligatorio.")

        signos_vitales_json = json.dumps(datos.get("signos_vitales", {}), ensure_ascii=False)
        diagnosticos_json = json.dumps(datos.get("diagnosticos", []), ensure_ascii=False)
        procedimientos_json = json.dumps(datos.get("procedimientos", []), ensure_ascii=False)
        medicamentos_json = json.dumps(datos.get("medicamentos", []), ensure_ascii=False)
        receta_medica_json = json.dumps(datos.get("receta_medica", []), ensure_ascii=False)
        indicaciones = datos.get("indicaciones") or ""
        destino = datos.get("destino") or "Alta médica a domicilio"
        texto_original = datos.get("texto_original_agente") or ""

        # Verificar si ya existe una atención en el mismo turno/día para este paciente único
        cursor.execute("""
            SELECT id FROM pacientes_atenciones
            WHERE paciente_id = ? AND substr(fecha_hora, 1, 10) = ?
            ORDER BY fecha_hora DESC LIMIT 1
        """, (real_paciente_id, fecha_dia))
        atn_existente = cursor.fetchone()

        if atn_existente:
            atencion_id = atn_existente["id"]
            cursor.execute("""
                UPDATE pacientes_atenciones SET
                    fecha_hora = ?, tipo_atencion = ?, medico_tratante = ?, especialidad = ?,
                    motivo_consulta = ?, anamnesis = ?, signos_vitales_json = ?, diagnosticos_json = ?,
                    procedimientos_json = ?, medicamentos_json = ?, receta_medica_json = ?,
                    indicaciones = ?, destino = ?,
                    texto_original_agente = COALESCE(NULLIF(?, ''), texto_original_agente)
                WHERE id = ?
            """, (
                fecha_hora, tipo_atencion, medico_tratante, especialidad,
                motivo_consulta, anamnesis, signos_vitales_json, diagnosticos_json,
                procedimientos_json, medicamentos_json, receta_medica_json,
                indicaciones, destino, texto_original, atencion_id
            ))
        else:
            atencion_id = f"ATN-{rut_key}-{fecha_dia.replace('-', '')}" if rut_key else f"ATN-{uuid.uuid4().hex[:8].upper()}"
            cursor.execute("""
                INSERT OR REPLACE INTO pacientes_atenciones (
                    id, paciente_id, fecha_hora, tipo_atencion, medico_tratante, especialidad,
                    motivo_consulta, anamnesis, signos_vitales_json, diagnosticos_json,
                    procedimientos_json, medicamentos_json, receta_medica_json,
                    indicaciones, destino, texto_original_agente
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                atencion_id, real_paciente_id, fecha_hora, tipo_atencion, medico_tratante, especialidad,
                motivo_consulta, anamnesis, signos_vitales_json, diagnosticos_json,
                procedimientos_json, medicamentos_json, receta_medica_json,
                indicaciones, destino, texto_original
            ))

        # Actualizar fecha de modificación del paciente
        cursor.execute("UPDATE pacientes_biblioteca SET fecha_actualizacion = CURRENT_TIMESTAMP WHERE id = ?", (real_paciente_id,))
        conn.commit()

    try:
        sincronizar_documento_ips_paciente(
            real_paciente_id,
            autor={"nombre_completo": medico_tratante, "rol": especialidad},
            attester={"nombre_completo": medico_tratante},
            origen="local_auto",
        )
    except Exception:
        pass

    return {
        "status": "ok",
        "atencion_id": atencion_id,
        "paciente_id": real_paciente_id,
        "fecha_hora": fecha_hora,
        "motivo_consulta": motivo_consulta
    }


def sincronizar_ordenes_en_atencion_actual(
    paciente_id: str,
    procedimientos: List[Dict[str, Any]],
    medicamentos: List[Dict[str, Any]],
    receta_medica: Optional[List[Dict[str, Any]]] = None
):
    """Actualiza el estado de procedimientos realizados, fármacos administrados y receta en la atención del día."""
    inicializar_tablas_biblioteca()
    fecha_dia = datetime.now().strftime("%Y-%m-%d")
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        pac_row = _buscar_fila_paciente_por_id_o_rut(cursor, paciente_id)
        if not pac_row:
            return
        cursor.execute("""
            SELECT id FROM pacientes_atenciones
            WHERE paciente_id = ? AND substr(fecha_hora, 1, 10) = ?
            ORDER BY fecha_hora DESC LIMIT 1
        """, (pac_row["id"], fecha_dia))
        atn = cursor.fetchone()
        if not atn:
            return
        if receta_medica is not None:
            cursor.execute("""
                UPDATE pacientes_atenciones
                SET procedimientos_json = ?, medicamentos_json = ?, receta_medica_json = ?
                WHERE id = ?
            """, (
                json.dumps(procedimientos, ensure_ascii=False),
                json.dumps(medicamentos, ensure_ascii=False),
                json.dumps(receta_medica, ensure_ascii=False),
                atn["id"],
            ))
        else:
            cursor.execute("""
                UPDATE pacientes_atenciones
                SET procedimientos_json = ?, medicamentos_json = ?
                WHERE id = ?
            """, (
                json.dumps(procedimientos, ensure_ascii=False),
                json.dumps(medicamentos, ensure_ascii=False),
                atn["id"],
            ))
        conn.commit()
    try:
        sincronizar_documento_ips_paciente(pac_row["id"], origen="local_auto")
    except Exception:
        pass


def purgar_pacientes_y_atenciones_demo() -> Dict[str, int]:
    """
    Purga de la biblioteca de pacientes todas las atenciones y pacientes creados
    para pruebas, demos o evaluaciones sintéticas (por ID con prefijo DEMO-, TEST-,
    identificador con DEMO/TEST, o atenciones creadas con motivos de prueba).
    Retorna un diccionario con el total de pacientes y atenciones eliminados.
    """
    inicializar_tablas_biblioteca()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        
        # 1. Identificar pacientes marcados como demo o de pruebas
        cursor.execute("""
            SELECT id FROM pacientes_biblioteca 
            WHERE id LIKE 'DEMO-%' 
               OR id LIKE 'TEST-%'
               OR UPPER(identificador) LIKE '%DEMO%'
               OR UPPER(identificador) LIKE '%TEST%'
               OR UPPER(nombre_completo) LIKE '%PRUEBA%'
               OR UPPER(nombre_completo) LIKE '%DEMO%'
               OR UPPER(nombre_completo) LIKE '%PACIENTE DE EJEMPLO%'
        """)
        ids_demo_pacientes = [row["id"] for row in cursor.fetchall()]
        
        atenciones_eliminadas = 0
        pacientes_eliminados = 0
        
        # Eliminar atenciones e IPS asociados a esos pacientes
        for pid in ids_demo_pacientes:
            cursor.execute("DELETE FROM pacientes_atenciones WHERE paciente_id = ?", (pid,))
            atenciones_eliminadas += cursor.rowcount
            cursor.execute("DELETE FROM pacientes_fhir_recursos WHERE paciente_id = ?", (pid,))
            cursor.execute("DELETE FROM pacientes_fhir_ips_documentos WHERE paciente_id = ?", (pid,))
            cursor.execute("DELETE FROM pacientes_biblioteca WHERE id = ?", (pid,))
            pacientes_eliminados += 1
            
        # 2. Eliminar atenciones sueltas que hayan sido generadas expresamente con etiquetas demo
        cursor.execute("""
            DELETE FROM pacientes_atenciones 
            WHERE id LIKE 'DEMO-%' 
               OR id LIKE 'TEST-%'
               OR UPPER(motivo_consulta) LIKE '%DEMO %'
               OR UPPER(motivo_consulta) LIKE '%CASO DEMO%'
               OR UPPER(motivo_consulta) LIKE '%PACIENTE DE PRUEBA%'
        """)
        atenciones_eliminadas += cursor.rowcount
        
        conn.commit()
        return {
            "pacientes_eliminados": pacientes_eliminados,
            "atenciones_eliminadas": atenciones_eliminadas
        }


def eliminar_paciente(paciente_id: str) -> bool:
    """
    Elimina un paciente y todas sus atenciones e historiales asociados por su RUT o ID único (Solo Administrador).
    Retorna True si el paciente fue eliminado, False si no existía.
    """
    inicializar_tablas_biblioteca()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        paciente = _buscar_fila_paciente_por_id_o_rut(cursor, paciente_id)
        if not paciente:
            return False

        real_id = paciente["id"]
        rut_canon = paciente["identificador"]
        rut_key = limpiar_rut_clave(rut_canon)
        cursor.execute("DELETE FROM pacientes_atenciones WHERE paciente_id = ?", (real_id,))
        cursor.execute("DELETE FROM pacientes_fhir_recursos WHERE paciente_id = ?", (real_id,))
        cursor.execute("DELETE FROM pacientes_fhir_ips_documentos WHERE paciente_id = ?", (real_id,))
        cursor.execute("DELETE FROM pacientes_biblioteca WHERE id = ?", (real_id,))
        # También limpiar de historial_fichas cualquier relato asociado a ese RUT
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='historial_fichas'")
        if cursor.fetchone() and rut_canon:
            cursor.execute("DELETE FROM historial_fichas WHERE texto_original LIKE ?", (f"%{rut_canon}%",))
        conn.commit()
        return True


def registrar_paciente_biblioteca(datos: Dict[str, Any]) -> Dict[str, Any]:
    """
    Registra un paciente en la biblioteca clínica usando su RUN/RUT como identificador único.
    Si ya existe un paciente con el mismo RUN/RUT (con o sin puntos/guión), unifica los datos
    en esa única ficha sin crear jamás un paciente duplicado o fantasma.
    """
    inicializar_tablas_biblioteca()

    identificador_raw = str(datos.get("identificador") or datos.get("rut") or datos.get("run") or datos.get("identifier", "")).strip()
    nombres = str(datos.get("nombres") or datos.get("name", "")).strip()
    apellidos = str(datos.get("apellidos", "")).strip()

    if not identificador_raw:
        raise ValueError("El RUN / RUT del paciente es obligatorio para el ingreso.")
    if not nombres:
        raise ValueError("El nombre del paciente es obligatorio.")

    identificador = formatear_rut_canonico(identificador_raw)
    rut_key = limpiar_rut_clave(identificador)
    if not rut_key:
        raise ValueError("El RUN / RUT ingresado no es válido.")

    if not apellidos:
        partes = nombres.split()
        if len(partes) >= 2:
            nombres = " ".join(partes[:-1])
            apellidos = partes[-1]
        else:
            apellidos = "No registrado"

    nombre_completo = str(datos.get("nombre_completo") or f"{nombres} {apellidos}").strip()
    fecha_nacimiento = str(datos.get("fecha_nacimiento") or datos.get("birthDate", "")).strip()

    if not fecha_nacimiento:
        edad = datos.get("edad")
        if edad is not None and str(edad).strip():
            try:
                anio = datetime.now().year - int(edad)
                fecha_nacimiento = f"{anio}-01-01"
            except (ValueError, TypeError):
                fecha_nacimiento = "1990-01-01"
        else:
            fecha_nacimiento = "1990-01-01"

    sexo = str(datos.get("sexo", "Femenino")).strip()
    grupo_sanguineo = str(datos.get("grupo_sanguineo", "Desconocido")).strip()
    prevision = str(datos.get("prevision", "FONASA B")).strip()
    telefono = str(datos.get("telefono", "")).strip()
    email = str(datos.get("email", "")).strip()
    direccion = str(datos.get("direccion", "")).strip()

    contacto_emergencia_nombre = str(datos.get("contacto_emergencia_nombre", "")).strip()
    contacto_emergencia_telefono = str(datos.get("contacto_emergencia_telefono", "")).strip()
    contacto_emergencia_parentesco = str(datos.get("contacto_emergencia_parentesco", "")).strip()

    def normalizar_lista(val):
        if isinstance(val, list):
            out = []
            for x in val:
                if isinstance(x, dict):
                    out.append(x)
                elif str(x).strip():
                    out.append(str(x).strip())
            return out
        if isinstance(val, str):
            val = val.strip()
            if not val:
                return []
            if val.startswith("[") and val.endswith("]"):
                try:
                    parsed = json.loads(val)
                    if isinstance(parsed, list):
                        return [x if isinstance(x, dict) else str(x).strip() for x in parsed if isinstance(x, dict) or str(x).strip()]
                except Exception:
                    pass
            return [x.strip() for x in val.split(",") if x.strip()]
        return []

    alergias = normalizar_lista(datos.get("alergias"))
    antecedentes_morbidos = normalizar_lista(datos.get("antecedentes_morbidos"))
    antecedentes_quirurgicos = normalizar_lista(datos.get("antecedentes_quirurgicos"))
    medicamentos_habituales = normalizar_lista(datos.get("medicamentos_habituales"))
    habitos = datos.get("habitos") if isinstance(datos.get("habitos"), dict) else {}
    from fhir_ips import normalizar_ips_secciones_extra
    ips_secciones_extra = normalizar_ips_secciones_extra(datos.get("ips_secciones_extra")) if datos.get("ips_secciones_extra") is not None else None

    # ID determinístico basado en el RUT único para nuevos ingresos
    paciente_id = f"RUT-{rut_key}"

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        existente = _buscar_fila_paciente_por_id_o_rut(cursor, identificador)
        if existente:
            paciente_id = existente["id"]
            extra_actual_json = existente["ips_secciones_extra_json"] if "ips_secciones_extra_json" in existente.keys() else "{}"
            extra_guardar_json = json.dumps(ips_secciones_extra, ensure_ascii=False) if ips_secciones_extra is not None else (extra_actual_json or "{}")
            cursor.execute("""
                UPDATE pacientes_biblioteca SET
                    identificador = ?, nombres = ?, apellidos = ?, nombre_completo = ?, fecha_nacimiento = ?,
                    sexo = ?, grupo_sanguineo = ?, prevision = ?, telefono = ?, email = ?, direccion = ?,
                    contacto_emergencia_nombre = ?, contacto_emergencia_telefono = ?, contacto_emergencia_parentesco = ?,
                    alergias_json = ?, antecedentes_morbidos_json = ?, antecedentes_quirurgicos_json = ?,
                    medicamentos_habituales_json = ?, habitos_json = ?, ips_secciones_extra_json = ?,
                    fecha_actualizacion = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (
                identificador, nombres, apellidos, nombre_completo, fecha_nacimiento, sexo, grupo_sanguineo, prevision,
                telefono, email, direccion, contacto_emergencia_nombre, contacto_emergencia_telefono,
                contacto_emergencia_parentesco, json.dumps(alergias, ensure_ascii=False),
                json.dumps(antecedentes_morbidos, ensure_ascii=False),
                json.dumps(antecedentes_quirurgicos, ensure_ascii=False),
                json.dumps(medicamentos_habituales, ensure_ascii=False),
                json.dumps(habitos, ensure_ascii=False), extra_guardar_json, paciente_id
            ))
        else:
            extra_guardar_json = json.dumps(ips_secciones_extra or normalizar_ips_secciones_extra({}), ensure_ascii=False)
            cursor.execute("""
                INSERT INTO pacientes_biblioteca (
                    id, identificador, nombres, apellidos, nombre_completo, fecha_nacimiento,
                    sexo, grupo_sanguineo, prevision, telefono, email, direccion,
                    contacto_emergencia_nombre, contacto_emergencia_telefono, contacto_emergencia_parentesco,
                    alergias_json, antecedentes_morbidos_json, antecedentes_quirurgicos_json,
                    medicamentos_habituales_json, habitos_json, ips_secciones_extra_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                paciente_id, identificador, nombres, apellidos, nombre_completo, fecha_nacimiento,
                sexo, grupo_sanguineo, prevision, telefono, email, direccion,
                contacto_emergencia_nombre, contacto_emergencia_telefono, contacto_emergencia_parentesco,
                json.dumps(alergias, ensure_ascii=False),
                json.dumps(antecedentes_morbidos, ensure_ascii=False),
                json.dumps(antecedentes_quirurgicos, ensure_ascii=False),
                json.dumps(medicamentos_habituales, ensure_ascii=False),
                json.dumps(habitos, ensure_ascii=False),
                extra_guardar_json
            ))
        conn.commit()

    try:
        sincronizar_documento_ips_paciente(paciente_id, origen="local_auto")
    except Exception:
        pass
    return obtener_hoja_vida_paciente(paciente_id)


def extraer_alergias_y_cronicos_de_texto(texto: str, condiciones_extraidas: Optional[List[Dict[str, Any]]] = None) -> Dict[str, List[str]]:
    """
    Detecta alergias y patologías crónicas mencionadas en un relato clínico (ej. durante el Triage)
    para agregarlas automáticamente a la ficha del paciente si el acompañante no las conocía en Admisión.
    Ignora menciones negadas (ej. 'niega alergias', 'sin alergias conocidas').
    """
    txt = str(texto or "").strip()
    if not txt:
        return {"alergias": [], "patologias_cronicas": []}

    alergias_detectadas: List[str] = []
    cronicos_detectados: List[str] = []

    # Enmascarar cláusulas negadas para no detectar falsos positivos
    txt_positivo = re.sub(
        r"\b(?:sin\s+alergias?(?:\s+conocidas?)?|niega\s+alergias?[^.,;\n]*|no\s+(?:tiene|presenta|refiere)\s+alergias?[^.,;\n]*|sin\s+antecedentes?\s+m[óo]rbidos?)",
        " ",
        txt,
        flags=re.IGNORECASE
    )

    # 1. Detectar alergias explícitas en el relato positivo
    patrones_alergia = [
        r"al[ée]rgic[oa]\s+a(?:\s+la|\s+los|\s+las|l)?\s+([a-záéíóúñ0-9\s,/-]{3,65}?)(?=[.,;:\n)]|\s+y\s+(?:presenta|consulta|refiere|tiene|toma|antecedente|padece|sufre|adem[áa]s|con\s+antecedente)|\s+con\s+antecedente|$)",
        r"alergia(?:\s+conocida|\s+severa|\s+medicamentosa|\s+alimentaria)?\s+a(?:\s+la|\s+los|\s+las|l)?\s+([a-záéíóúñ0-9\s,/-]{3,65}?)(?=[.,;:\n)]|\s+y\s+(?:presenta|consulta|refiere|tiene|toma|antecedente|padece|sufre|adem[áa]s|con\s+antecedente)|\s+con\s+antecedente|$)"
    ]
    for pat in patrones_alergia:
        for m in re.finditer(pat, txt_positivo, flags=re.IGNORECASE):
            sust = m.group(1).strip(" .,;:-")
            if sust and len(sust) >= 3 and not any(neg in sust.lower() for neg in ("ninguna", "nada", "no ", "niega")):
                partes = re.split(r"\s+y\s+|\s+e\s+|\s*,\s*", sust)
                for p in partes:
                    p_clean = re.sub(r"^(?:la|el|los|las|al)\s+", "", p.strip(), flags=re.IGNORECASE).strip()
                    if any(w in p_clean.lower() for w in ("antecedente", "hipertensi", "diabet", "asma", "hipotiroid")):
                        continue
                    p_cap = p_clean.capitalize()
                    if len(p_cap) >= 3 and p_cap.lower() not in [a.lower() for a in alergias_detectadas]:
                        alergias_detectadas.append(p_cap)

    # 2. Detectar patologías crónicas desde las entidades extraídas por el Agente IA (tipo == 'antecedente')
    if isinstance(condiciones_extraidas, list):
        for cond in condiciones_extraidas:
            if not isinstance(cond, dict):
                continue
            tipo_c = str(cond.get("tipo") or "").lower()
            term_pref = str(cond.get("termino_preferido") or cond.get("termino_original") or "").strip()
            cid = str(cond.get("concept_id") or "").strip()
            if tipo_c == "antecedente" and term_pref:
                etiqueta = f"{term_pref} (SNOMED: {cid})" if cid and "snomed" not in term_pref.lower() else term_pref
                if etiqueta.lower() not in [c.lower() for c in cronicos_detectados]:
                    cronicos_detectados.append(etiqueta)

    # 3. Patrones directos de patologías crónicas frecuentes mencionadas en Triage
    catalogo_cronicos = [
        (r"\bhipertensi[óo]n(?:\s+arterial)?\b|\bhta\b|\bhipertens[oa]\b", "Hipertensión arterial (SNOMED: 38341003)"),
        (r"\bdiabetes\s+mellitus\s+tipo\s*2\b|\bdiab[ée]tic[oa]\s+tipo\s*2\b|\bdm2\b", "Diabetes mellitus tipo 2 (SNOMED: 44054006)"),
        (r"\bdiabetes(?:\s+mellitus)?\b|\bdiab[ée]tic[oa]\b", "Diabetes mellitus (SNOMED: 73211009)"),
        (r"\bhipotiroidismo\b|\bhipotiroide[oa]\b", "Hipotiroidismo (SNOMED: 40930008)"),
        (r"\basma(?:\s+bronquial)?\b|\basm[áa]tic[oa]\b", "Asma bronquial (SNOMED: 195967001)"),
        (r"\bfibrilaci[óo]n\s+auricular\b", "Fibrilación auricular (SNOMED: 49436004)"),
        (r"\bepoc\b|\benfermedad\s+pulmonar\s+obstructiva\s+cr[óo]nica\b", "EPOC (SNOMED: 13645005)"),
        (r"\binsuficiencia\s+renal\s+cr[óo]nica\b|\benfermedad\s+renal\s+cr[óo]nica\b|\berc\b", "Enfermedad renal crónica (SNOMED: 709044004)"),
        (r"\binsuficiencia\s+card[íi]aca\b", "Insuficiencia cardíaca (SNOMED: 84114007)"),
        (r"\bdislipidemia\b", "Dislipidemia (SNOMED: 370992007)"),
        (r"\bartrosis\b", "Artrosis (SNOMED: 396275006)"),
        (r"\bepilepsia\b|\bepil[ée]ptic[oa]\b", "Epilepsia (SNOMED: 84757009)")
    ]
    for regex_cron, nombre_canon in catalogo_cronicos:
        if re.search(regex_cron, txt_positivo, flags=re.IGNORECASE):
            base_name = nombre_canon.split("(")[0].strip().lower()
            m_cid = re.search(r"SNOMED:\s*(\d+)", nombre_canon)
            cid_canon = m_cid.group(1) if m_cid else ""
            if not any(
                base_name in c.lower() or (cid_canon and f"snomed: {cid_canon}" in c.lower())
                for c in cronicos_detectados
            ):
                cronicos_detectados.append(nombre_canon)

    return {
        "alergias": alergias_detectadas,
        "patologias_cronicas": cronicos_detectados
    }


def actualizar_antecedentes_paciente(
    id_o_rut: str,
    nuevas_alergias: Optional[Any] = None,
    nuevas_patologias: Optional[Any] = None,
    nuevos_medicamentos: Optional[Any] = None,
    reemplazar: bool = False
) -> Optional[Dict[str, Any]]:
    """
    Actualiza o fusiona alergias, patologías crónicas (antecedentes mórbidos) y medicamentos habituales
    en el registro único del paciente (usado por Usuario 1 Registro y Usuario 2 Triage + Agente IA).
    """
    inicializar_tablas_biblioteca()
    if not id_o_rut:
        return None

    def _a_lista(val: Any) -> List[str]:
        if val is None:
            return []
        if isinstance(val, list):
            out = []
            for x in val:
                if isinstance(x, dict):
                    s = str(x.get("sustancia") or x.get("termino") or x.get("farmaco") or x.get("display") or "").strip()
                else:
                    s = str(x).strip()
                if s:
                    out.append(s)
            return out
        if isinstance(val, str):
            return [x.strip() for x in val.split(",") if x.strip()]
        return []

    def _es_vacio_o_negado(texto_item: str) -> bool:
        t = texto_item.lower().strip()
        return t in ("sin alergias conocidas", "sin alergias", "ninguno", "ninguna", "sin antecedentes", "sin antecedentes mórbidos", "no refiere", "-")

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        fila = _buscar_fila_paciente_por_id_o_rut(cursor, id_o_rut)
        if not fila:
            return None

        pid = fila["id"]
        try:
            alergias_act = json.loads(fila["alergias_json"] or "[]")
        except Exception:
            alergias_act = []
        try:
            morbidos_act = json.loads(fila["antecedentes_morbidos_json"] or "[]")
        except Exception:
            morbidos_act = []
        try:
            meds_act = json.loads(fila["medicamentos_habituales_json"] or "[]")
        except Exception:
            meds_act = []

        alergias_agregadas = []
        patologias_agregadas = []
        medicamentos_agregados = []

        if nuevas_alergias is not None:
            entrantes = _a_lista(nuevas_alergias)
            if reemplazar:
                alergias_act = entrantes or ["Sin alergias conocidas"]
            else:
                for item in entrantes:
                    if _es_vacio_o_negado(item):
                        continue
                    alergias_act = [a for a in alergias_act if not _es_vacio_o_negado(str(a))]
                    if not any(item.lower() in str(a).lower() or str(a).lower() in item.lower() for a in alergias_act):
                        alergias_act.append(item)
                        alergias_agregadas.append(item)

        if nuevas_patologias is not None:
            entrantes = _a_lista(nuevas_patologias)
            if reemplazar:
                morbidos_act = entrantes
            else:
                for item in entrantes:
                    if _es_vacio_o_negado(item):
                        continue
                    morbidos_act = [m for m in morbidos_act if not _es_vacio_o_negado(str(m))]
                    base_in = item.split("(")[0].strip().lower()
                    if not any(base_in in str(m).lower() for m in morbidos_act):
                        morbidos_act.append(item)
                        patologias_agregadas.append(item)

        if nuevos_medicamentos is not None:
            entrantes = _a_lista(nuevos_medicamentos)
            if reemplazar:
                meds_act = entrantes
            else:
                for item in entrantes:
                    if _es_vacio_o_negado(item):
                        continue
                    meds_act = [m for m in meds_act if not _es_vacio_o_negado(str(m))]
                    base_in = item.split()[0].strip().lower() if item.split() else item.lower()
                    if not any(base_in in str(m).lower() for m in meds_act):
                        meds_act.append(item)
                        medicamentos_agregados.append(item)

        cursor.execute("""
            UPDATE pacientes_biblioteca
            SET alergias_json = ?,
                antecedentes_morbidos_json = ?,
                medicamentos_habituales_json = ?,
                fecha_actualizacion = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (
            json.dumps(alergias_act, ensure_ascii=False),
            json.dumps(morbidos_act, ensure_ascii=False),
            json.dumps(meds_act, ensure_ascii=False),
            pid
        ))
        conn.commit()

    try:
        sincronizar_documento_ips_paciente(pid, origen="local_auto")
    except Exception:
        pass

    hoja = obtener_hoja_vida_paciente(pid)
    if hoja is not None:
        hoja["alergias_agregadas"] = alergias_agregadas
        hoja["patologias_agregadas"] = patologias_agregadas
        hoja["medicamentos_agregados"] = medicamentos_agregados
    return hoja


# =========================================================================
# GESTIÓN, PERSISTENCIA VERSIONADA E IMPORTACIÓN HL7 FHIR R4 IPS
# =========================================================================

def _obtener_custodio_ips_config() -> Dict[str, str]:
    """Lee el establecimiento Custodio (Organization-uv-ips) desde la configuración del sistema."""
    try:
        from configuracion import cargar_configuracion
        cfg = cargar_configuracion()
        return {
            "nombre": str(cfg.get("ips_custodio_nombre") or "Hospital Clínico · Servicio de Urgencia (Chile)").strip(),
            "oid": str(cfg.get("ips_custodio_oid") or "urn:oid:2.16.152.1.10.1").strip(),
        }
    except Exception:
        return {
            "nombre": "Hospital Clínico · Servicio de Urgencia (Chile)",
            "oid": "urn:oid:2.16.152.1.10.1",
        }


def sincronizar_documento_ips_paciente(
    id_o_rut: str,
    autor: Optional[Dict[str, Any]] = None,
    attester: Optional[Dict[str, Any]] = None,
    origen: str = "local_auto",
    bundle_externo: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Genera (o registra si viene importado) una nueva versión del documento HL7 FHIR R4 IPS
    en `pacientes_fhir_ips_documentos`, indexa sus recursos en `pacientes_fhir_recursos`
    y actualiza los metadatos IPS del paciente en `pacientes_biblioteca`.
    """
    from fhir_ips import (
        FHIR_VERSION,
        IPS_IG_VERSION,
        construir_bundle_ips_r4,
        construir_resumen_ui_ips,
        extraer_recursos_indice_ips,
        validar_bundle_ips_r4,
    )

    hoja = obtener_hoja_vida_paciente(id_o_rut)
    if not hoja:
        raise ValueError(f"No existe el paciente con identificador '{id_o_rut}'.")

    pid = hoja["id"]
    custodio = _obtener_custodio_ips_config()
    bundle = bundle_externo if isinstance(bundle_externo, dict) else construir_bundle_ips_r4(
        hoja,
        autor=autor,
        attester=attester,
        custodio=custodio,
    )
    validacion = validar_bundle_ips_r4(bundle)
    resumen_ui = construir_resumen_ui_ips(bundle, validacion)
    recursos_idx = extraer_recursos_indice_ips(bundle)

    bundle_uuid = str(bundle.get("id") or uuid.uuid4())
    autor_nombre = str(
        (autor or {}).get("nombre_completo")
        or (autor or {}).get("nombre")
        or resumen_ui.get("document_info", {}).get("author")
        or "Sistema Clínico HIS"
    ).strip()
    autor_rol = str((autor or {}).get("rol") or "sistema").strip()

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COALESCE(MAX(version), 0) AS max_ver FROM pacientes_fhir_ips_documentos WHERE paciente_id = ?",
            (pid,),
        )
        row_v = cursor.fetchone()
        nueva_ver = int(row_v["max_ver"] if row_v else 0) + 1
        doc_id = f"IPS-{pid}-v{nueva_ver}-{uuid.uuid4().hex[:6].upper()}"

        cursor.execute("""
            INSERT INTO pacientes_fhir_ips_documentos (
                id, paciente_id, version, bundle_uuid, fhir_version, ips_ig_version,
                autor_nombre, autor_rol, origen, valido_ips, validacion_json, bundle_fhir_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            doc_id,
            pid,
            nueva_ver,
            bundle_uuid,
            FHIR_VERSION,
            IPS_IG_VERSION,
            autor_nombre,
            autor_rol,
            origen,
            1 if validacion.get("valido") else 0,
            json.dumps(validacion, ensure_ascii=False),
            json.dumps(bundle, ensure_ascii=False),
        ))

        # Reemplazar índice de recursos discretos para reflejar el último IPS activo
        cursor.execute("DELETE FROM pacientes_fhir_recursos WHERE paciente_id = ?", (pid,))
        for idx_i, rec in enumerate(recursos_idx):
            rec_pk = f"{doc_id}-{idx_i:03d}"
            cursor.execute("""
                INSERT INTO pacientes_fhir_recursos (
                    id, paciente_id, bundle_doc_id, resource_type, full_url,
                    code_system, code_value, code_display, resource_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                rec_pk,
                pid,
                doc_id,
                rec["resource_type"],
                rec["full_url"],
                rec["code_system"],
                rec["code_value"],
                rec["code_display"],
                json.dumps(rec["resource"], ensure_ascii=False),
            ))

        meta_ips = {
            "version_actual": nueva_ver,
            "doc_id": doc_id,
            "bundle_uuid": bundle_uuid,
            "fhir_version": FHIR_VERSION,
            "ips_ig_version": IPS_IG_VERSION,
            "valido_ips": bool(validacion.get("valido")),
            "ultimo_autor": autor_nombre,
            "custodio_nombre": resumen_ui.get("document_info", {}).get("custodian") or custodio["nombre"],
            "custodio_oid": custodio["oid"],
            "origen": origen,
            "ultima_actualizacion_ips": bundle.get("timestamp") or datetime.now().isoformat(),
        }
        cursor.execute(
            "UPDATE pacientes_biblioteca SET ips_metadata_json = ? WHERE id = ?",
            (json.dumps(meta_ips, ensure_ascii=False), pid),
        )
        conn.commit()

    return {
        "ok": True,
        "doc_id": doc_id,
        "paciente_id": pid,
        "version": nueva_ver,
        "bundle": bundle,
        "validacion": validacion,
        "resumen_ui": resumen_ui,
        "metadata": meta_ips,
    }


def obtener_documento_ips_paciente(
    id_o_rut: str,
    forzar_regenerar: bool = False,
    autor: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Obtiene el documento HL7 FHIR R4 IPS actual del paciente, su vista agrupada por secciones IPS,
    validación y el historial de versiones guardadas. Si aún no existe versión guardada, la genera automáticamente.
    """
    from fhir_ips import construir_resumen_ui_ips, validar_bundle_ips_r4

    inicializar_tablas_biblioteca()
    hoja = obtener_hoja_vida_paciente(id_o_rut)
    if not hoja:
        raise ValueError(f"No existe el paciente con identificador '{id_o_rut}'.")
    pid = hoja["id"]

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, version, bundle_uuid, fhir_version, ips_ig_version,
                   fecha_generacion, autor_nombre, autor_rol, origen,
                   valido_ips, validacion_json, bundle_fhir_json
            FROM pacientes_fhir_ips_documentos
            WHERE paciente_id = ?
            ORDER BY version DESC
            LIMIT 10
        """, (pid,))
        filas = cursor.fetchall()

    if not filas or forzar_regenerar:
        sinc = sincronizar_documento_ips_paciente(pid, autor=autor, origen="local_auto")
        with obtener_conexion() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, version, bundle_uuid, fecha_generacion, autor_nombre, origen, valido_ips
                FROM pacientes_fhir_ips_documentos
                WHERE paciente_id = ?
                ORDER BY version DESC
                LIMIT 10
            """, (pid,))
            hist = [dict(r) for r in cursor.fetchall()]
        return {
            "ok": True,
            "paciente_id": pid,
            "identificador": hoja.get("identificador") or "",
            "nombre_completo": hoja.get("nombre_completo") or "",
            "version": sinc["version"],
            "bundle": sinc["bundle"],
            "validacion": sinc["validacion"],
            "resumen_ui": sinc["resumen_ui"],
            "ips_secciones_extra": hoja.get("ips_secciones_extra") or {},
            "historial_versiones": hist,
        }

    actual = dict(filas[0])
    try:
        bundle = json.loads(actual["bundle_fhir_json"])
    except Exception:
        return obtener_documento_ips_paciente(pid, forzar_regenerar=True, autor=autor)

    try:
        validacion = json.loads(actual.get("validacion_json") or "{}")
        if "valido" not in validacion:
            validacion = validar_bundle_ips_r4(bundle)
    except Exception:
        validacion = validar_bundle_ips_r4(bundle)

    resumen_ui = construir_resumen_ui_ips(bundle, validacion)
    hist = [
        {
            "id": r["id"],
            "version": r["version"],
            "bundle_uuid": r["bundle_uuid"],
            "fecha_generacion": r["fecha_generacion"],
            "autor_nombre": r["autor_nombre"],
            "origen": r["origen"],
            "valido_ips": bool(r["valido_ips"]),
        }
        for r in filas
    ]

    return {
        "ok": True,
        "paciente_id": pid,
        "identificador": hoja.get("identificador") or "",
        "nombre_completo": hoja.get("nombre_completo") or "",
        "version": int(actual["version"]),
        "bundle": bundle,
        "validacion": validacion,
        "resumen_ui": resumen_ui,
        "ips_secciones_extra": hoja.get("ips_secciones_extra") or {},
        "historial_versiones": hist,
    }


def actualizar_secciones_ips_paciente(
    id_o_rut: str,
    datos_secciones: Dict[str, Any],
    autor: Optional[Dict[str, Any]] = None,
    reemplazar: bool = False,
) -> Dict[str, Any]:
    """
    Actualiza o agrega registros en las secciones IPS Recomendadas y Opcionales del paciente
    (inmunizaciones, resultados, dispositivos médicos, alertas, problemas pasados, embarazo,
    estado funcional, voluntades anticipadas, plan de cuidado, relato del paciente y hábitos),
    guardando automáticamente una nueva versión validada del Bundle FHIR R4 IPS.
    """
    from fhir_ips import normalizar_ips_secciones_extra

    inicializar_tablas_biblioteca()
    if not isinstance(datos_secciones, dict):
        raise ValueError("Payload de secciones IPS inválido.")

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        fila = _buscar_fila_paciente_por_id_o_rut(cursor, id_o_rut)
        if not fila:
            raise ValueError(f"No existe el paciente '{id_o_rut}'.")
        pid = fila["id"]
        try:
            extra_actual = normalizar_ips_secciones_extra(json.loads(fila["ips_secciones_extra_json"] or "{}"))
        except Exception:
            extra_actual = normalizar_ips_secciones_extra({})
        try:
            habitos_actual = json.loads(fila["habitos_json"] or "{}")
            if not isinstance(habitos_actual, dict):
                habitos_actual = {}
        except Exception:
            habitos_actual = {}

        claves_lista = (
            "inmunizaciones", "resultados", "dispositivos_medicos", "alertas",
            "problemas_pasados", "estado_funcional", "voluntades_anticipadas", "plan_cuidado",
        )
        for k in claves_lista:
            if k not in datos_secciones or datos_secciones[k] is None:
                continue
            entrante = datos_secciones[k]
            if not isinstance(entrante, list):
                entrante = [entrante]
            entrante = [x for x in entrante if x]
            if reemplazar:
                extra_actual[k] = entrante
            else:
                existentes = extra_actual.get(k) or []
                for it in entrante:
                    firma = json.dumps(it, sort_keys=True, ensure_ascii=False).lower()
                    if not any(json.dumps(e, sort_keys=True, ensure_ascii=False).lower() == firma for e in existentes):
                        existentes.append(it)
                extra_actual[k] = existentes

        if "embarazo" in datos_secciones and isinstance(datos_secciones["embarazo"], dict):
            if reemplazar:
                extra_actual["embarazo"] = {k: v for k, v in datos_secciones["embarazo"].items() if str(v or "").strip()}
            else:
                emb_merged = dict(extra_actual.get("embarazo") or {})
                for ek, ev in datos_secciones["embarazo"].items():
                    if str(ev or "").strip():
                        emb_merged[ek] = str(ev).strip()
                    elif ek in emb_merged:
                        del emb_merged[ek]
                extra_actual["embarazo"] = emb_merged

        if "relato_paciente" in datos_secciones and datos_secciones["relato_paciente"] is not None:
            extra_actual["relato_paciente"] = str(datos_secciones["relato_paciente"]).strip()

        if "habitos" in datos_secciones and isinstance(datos_secciones["habitos"], dict):
            for hk, hv in datos_secciones["habitos"].items():
                if str(hv or "").strip():
                    habitos_actual[hk] = str(hv).strip()

        cursor.execute("""
            UPDATE pacientes_biblioteca
            SET ips_secciones_extra_json = ?,
                habitos_json = ?,
                fecha_actualizacion = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (
            json.dumps(extra_actual, ensure_ascii=False),
            json.dumps(habitos_actual, ensure_ascii=False),
            pid,
        ))
        conn.commit()

    sinc = sincronizar_documento_ips_paciente(pid, autor=autor, origen="manual_ips")
    hoja = obtener_hoja_vida_paciente(pid)
    return {
        "ok": True,
        "paciente": hoja,
        "ips": sinc,
    }


def importar_paciente_desde_ips_fhir(
    bundle_dict: Dict[str, Any],
    autor: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Valida e importa un documento HL7 FHIR R4 IPS externo (`Bundle` type="document")
    a la Biblioteca de Pacientes, unificando por RUN si ya existe y conservando el
    Bundle original versionado en `pacientes_fhir_ips_documentos`.
    """
    from fhir_ips import importar_bundle_ips_r4

    inicializar_tablas_biblioteca()
    parseado = importar_bundle_ips_r4(bundle_dict)
    pac_data = parseado["paciente"]
    meta_doc = parseado["metadata_documento"]

    hoja = registrar_paciente_biblioteca(pac_data)
    pid = hoja["id"]

    # Si el IPS importado traía signos vitales y no hay atención hoy, registrar un episodio de ingreso IPS
    sv_imp = parseado.get("signos_vitales_importados") or {}
    if sv_imp:
        try:
            agregar_atencion_paciente(pid, {
                "fecha_hora": str(meta_doc.get("fecha_documento") or datetime.now().strftime("%Y-%m-%d %H:%M"))[:16].replace("T", " "),
                "tipo_atencion": "Importación Resumen Clínico IPS (FHIR R4)",
                "medico_tratante": meta_doc.get("autor_nombre") or "Origen Externo IPS",
                "especialidad": "Interoperabilidad HL7 FHIR IPS",
                "motivo_consulta": f"Resumen importado desde {meta_doc.get('custodio_nombre', 'Institución externa')}",
                "anamnesis": (pac_data.get("ips_secciones_extra") or {}).get("relato_paciente") or "Documento HL7 FHIR R4 IPS importado e indexado automáticamente.",
                "signos_vitales": sv_imp,
                "diagnosticos": pac_data.get("antecedentes_morbidos") or [],
                "procedimientos": pac_data.get("antecedentes_quirurgicos") or [],
                "medicamentos": pac_data.get("medicamentos_habituales") or [],
                "indicaciones": "Documento IPS importado y verificado.",
                "destino": "Registro en Biblioteca de Pacientes",
            })
        except Exception:
            pass

    # Persistir también el Bundle IPS importado como versión oficial auditada
    sinc = sincronizar_documento_ips_paciente(
        pid,
        autor=autor or {"nombre_completo": meta_doc.get("autor_nombre") or "Importación FHIR IPS", "rol": "importacion_ips"},
        origen="importado_fhir",
        bundle_externo=bundle_dict,
    )
    hoja_final = obtener_hoja_vida_paciente(pid)
    return {
        "ok": True,
        "paciente": hoja_final,
        "ips": sinc,
        "validacion": parseado["validacion"],
        "metadata_documento": meta_doc,
    }


def listar_recursos_fhir_paciente(id_o_rut: str, resource_type: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lista los recursos FHIR individuales indexados del último documento IPS del paciente."""
    inicializar_tablas_biblioteca()
    hoja = obtener_hoja_vida_paciente(id_o_rut)
    if not hoja:
        return []
    pid = hoja["id"]
    # Garantizar que exista al menos una versión IPS generada
    obtener_documento_ips_paciente(pid)
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        if resource_type:
            cursor.execute(
                "SELECT resource_json FROM pacientes_fhir_recursos WHERE paciente_id = ? AND resource_type = ?",
                (pid, resource_type),
            )
        else:
            cursor.execute(
                "SELECT resource_json FROM pacientes_fhir_recursos WHERE paciente_id = ?",
                (pid,),
            )
        out = []
        for r in cursor.fetchall():
            try:
                out.append(json.loads(r["resource_json"]))
            except Exception:
                continue
        return out

def sembrar_50_pacientes_iniciales():
    """Genera y almacena 50 registros clínicos realistas y completos en la base de datos."""
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as total FROM pacientes_biblioteca")
        if cursor.fetchone()["total"] >= 50:
            return  # Ya sembrados

    pacientes_datos = _generar_catalogo_50_pacientes()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        for p in pacientes_datos:
            atenciones = p.pop("atenciones", [])
            cursor.execute("""
                INSERT OR REPLACE INTO pacientes_biblioteca (
                    id, identificador, nombres, apellidos, nombre_completo,
                    fecha_nacimiento, sexo, grupo_sanguineo, prevision,
                    telefono, email, direccion, contacto_emergencia_nombre,
                    contacto_emergencia_telefono, contacto_emergencia_parentesco,
                    alergias_json, antecedentes_morbidos_json, antecedentes_quirurgicos_json,
                    medicamentos_habituales_json, habitos_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                p["id"], p["identificador"], p["nombres"], p["apellidos"], p["nombre_completo"],
                p["fecha_nacimiento"], p["sexo"], p["grupo_sanguineo"], p["prevision"],
                p["telefono"], p["email"], p["direccion"], p["contacto_emergencia_nombre"],
                p["contacto_emergencia_telefono"], p["contacto_emergencia_parentesco"],
                json.dumps(p["alergias"], ensure_ascii=False),
                json.dumps(p["antecedentes_morbidos"], ensure_ascii=False),
                json.dumps(p["antecedentes_quirurgicos"], ensure_ascii=False),
                json.dumps(p["medicamentos_habituales"], ensure_ascii=False),
                json.dumps(p["habitos"], ensure_ascii=False)
            ))

            for atn in atenciones:
                cursor.execute("""
                    INSERT OR REPLACE INTO pacientes_atenciones (
                        id, paciente_id, fecha_hora, tipo_atencion, medico_tratante, especialidad,
                        motivo_consulta, anamnesis, signos_vitales_json, diagnosticos_json,
                        procedimientos_json, medicamentos_json, indicaciones, destino
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    atn["id"], p["id"], atn["fecha_hora"], atn["tipo_atencion"],
                    atn["medico_tratante"], atn.get("especialidad", "Urgencias"),
                    atn["motivo_consulta"], atn["anamnesis"],
                    json.dumps(atn.get("signos_vitales", {}), ensure_ascii=False),
                    json.dumps(atn.get("diagnosticos", []), ensure_ascii=False),
                    json.dumps(atn.get("procedimientos", []), ensure_ascii=False),
                    json.dumps(atn.get("medicamentos", []), ensure_ascii=False),
                    atn.get("indicaciones", ""), atn.get("destino", "Alta médica")
                ))

        conn.commit()


def _generar_catalogo_50_pacientes() -> List[Dict[str, Any]]:
    """Construye los datos clínicos detallados de 50 pacientes con antecedentes y atenciones previas."""
    # Plantillas de antecedentes SNOMED comunes
    HTA = {"termino": "Hipertensión arterial", "concept_id": "38341003", "estado": "Crónico en tratamiento"}
    DM2 = {"termino": "Diabetes mellitus tipo 2", "concept_id": "44054006", "estado": "Crónico compensado"}
    ASMA = {"termino": "Asma bronquial", "concept_id": "195967001", "estado": "En tratamiento"}
    DISLIPIDEMIA = {"termino": "Dislipidemia", "concept_id": "370992007", "estado": "En tratamiento"}
    HIPOTIROIDISMO = {"termino": "Hipotiroidismo primario", "concept_id": "40930008", "estado": "En sustitución hormonal"}
    EPOC = {"termino": "Enfermedad pulmonar obstructiva crónica", "concept_id": "13645005", "estado": "Severo"}
    INSUF_CARDIACA = {"termino": "Insuficiencia cardíaca", "concept_id": "84114007", "estado": "Estable"}
    ARTROSIS = {"termino": "Artrosis de rodilla", "concept_id": "239873007", "estado": "Crónico"}

    # Cirugías previas SNOMED
    APENDICECTOMIA = {"termino": "Apendicectomía previa", "concept_id": "80146002", "año": "2018"}
    COLECISTECTOMIA = {"termino": "Colecistectomía previa", "concept_id": "38102005", "año": "2021"}
    CESAREA = {"termino": "Cesárea previa", "concept_id": "11466000", "año": "2019"}
    HERNIORRAFIA = {"termino": "Herniorrafia inguinal", "concept_id": "442436005", "año": "2015"}

    # Alergias SNOMED
    ALERGIA_PENICILINA = {"sustancia": "Penicilina", "concept_id": "91936005", "tipo": "Alergia a fármaco", "severidad": "Grave (Anafilaxia previa)"}
    ALERGIA_AINES = {"sustancia": "Antiinflamatorios no esteroidales (AINEs)", "concept_id": "293586001", "tipo": "Intolerancia/Alergia", "severidad": "Moderada (Broncoespasmo)"}
    ALERGIA_SULFA = {"sustancia": "Sulfamidas", "concept_id": "91931000", "tipo": "Alergia a fármaco", "severidad": "Moderada (Urticaria)"}
    ALERGIA_LATEX = {"sustancia": "Látex", "concept_id": "300916003", "tipo": "Alergia de contacto", "severidad": "Moderada"}

    nombres_base = [
        ("María José", "Morales Silva", "1994-06-15", "Femenino", "FONASA B", "18.529.741-4", "O+", [ALERGIA_PENICILINA], [ASMA], [APENDICECTOMIA], ["Salbutamol 100 mcg c/8h inhalado", "Budesonida 200 mcg"]),
        ("Carlos Eduardo", "Valenzuela Tapia", "1972-03-22", "Masculino", "FONASA C", "11.458.203-9", "A+", [], [HTA, DM2], [HERNIORRAFIA], ["Losartán 50 mg c/12h", "Metformina 850 mg c/12h"]),
        ("Valentina Sofía", "Gómez Muñoz", "1998-11-04", "Femenino", "ISAPRE Colmena", "19.840.112-K", "B+", [ALERGIA_AINES], [], [], ["Anticonceptivos orales"]),
        ("Ignacio Andrés", "Castro Herrera", "1985-08-19", "Masculino", "ISAPRE Banmédica", "15.902.341-2", "O+", [], [DISLIPIDEMIA], [COLECISTECTOMIA], ["Atorvastatina 20 mg noche"]),
        ("Rosa Elvira", "Contreras Soto", "1954-12-30", "Femenino", "FONASA D", "7.842.119-8", "A-", [ALERGIA_PENICILINA, ALERGIA_SULFA], [HTA, ARTROSIS, HIPOTIROIDISMO], [], ["Enalapril 10 mg c/12h", "Levotiroxina 75 mcg ayuno", "Paracetamol 1g SOS"]),
        ("Matías Alejandro", "Pérez Rojas", "2001-02-14", "Masculino", "FONASA B", "20.781.332-1", "O+", [], [], [APENDICECTOMIA], []),
        ("Camila Ignacia", "Araya Fuentes", "1991-09-27", "Femenino", "ISAPRE Cruz Blanca", "17.650.923-5", "B+", [], [HIPOTIROIDISMO], [CESAREA], ["Levotiroxina 50 mcg"]),
        ("Jorge Patricio", "Lagos Venegas", "1960-05-18", "Masculino", "FONASA C", "8.992.410-3", "AB+", [], [HTA, EPOC], [], ["Tiotropio 18 mcg", "Amlodipino 10 mg"]),
        ("Francisca Paz", "Miranda Alarcón", "1996-04-09", "Femenino", "ISAPRE Consalud", "19.112.450-8", "O+", [ALERGIA_LATEX], [], [], []),
        ("Esteban Mauricio", "Navarro Díaz", "1979-10-12", "Masculino", "FONASA D", "13.882.901-7", "A+", [], [HTA, DISLIPIDEMIA], [], ["Losartán 50 mg", "Rosuvastatina 10 mg"]),
        ("Gloria del Carmen", "Espinoza Rivas", "1950-01-25", "Femenino", "FONASA A", "6.711.230-1", "O-", [], [HTA, DM2, INSUF_CARDIACA], [COLECISTECTOMIA], ["Carvedilol 12.5 mg c/12h", "Furosemida 40 mg mañana", "Insulina NPH 18 UI"]),
        ("Felipe Antonio", "Reyes Cárdenas", "2005-07-03", "Masculino", "FONASA B", "21.940.118-2", "B-", [ALERGIA_AINES], [ASMA], [], ["Salbutamol inhalador"]),
        ("Daniela Andrea", "Mendoza Figueroa", "1988-03-16", "Femenino", "ISAPRE Nueva Masvida", "16.892.441-K", "A+", [], [], [CESAREA], []),
        ("Rodrigo Hernán", "Poblete Guzmán", "1976-11-20", "Masculino", "ISAPRE Colmena", "12.771.309-4", "O+", [], [HTA], [HERNIORRAFIA], ["Valsartán 80 mg"]),
        ("Ana María", "Salazar Vidal", "1965-08-08", "Femenino", "FONASA C", "10.334.821-6", "A+", [], [HIPOTIROIDISMO, ARTROSIS], [], ["Levotiroxina 100 mcg", "Celecoxib 200 mg SOS"]),
        ("Gonzalo Javier", "Sandoval Orellana", "1993-01-11", "Masculino", "FONASA B", "18.119.450-3", "O+", [], [], [], []),
        ("Beatriz Elena", "Bravo Sepúlveda", "1958-04-04", "Femenino", "FONASA D", "8.441.902-7", "B+", [ALERGIA_PENICILINA], [HTA, DM2], [COLECISTECTOMIA], ["Glibenclamida 5 mg", "Losartán 50 mg"]),
        ("Sebastián Alonso", "Vergara Pino", "1999-12-24", "Masculino", "ISAPRE Banmédica", "20.103.889-1", "A+", [], [], [APENDICECTOMIA], []),
        ("Patricia Soledad", "Carrasco Molina", "1970-07-17", "Femenino", "FONASA C", "11.890.342-8", "O-", [], [DISLIPIDEMIA], [], ["Atorvastatina 10 mg"]),
        ("Mauricio Andrés", "Zúñiga Bustos", "1983-09-05", "Masculino", "ISAPRE Cruz Blanca", "15.441.229-5", "O+", [], [], [], []),
        ("Claudia Marcela", "Aguilera Toledo", "1990-06-21", "Femenino", "FONASA B", "17.119.840-2", "A+", [], [ASMA], [], ["Budesonida/Formoterol"]),
        ("Héctor Manuel", "Farías San Martín", "1948-02-19", "Masculino", "FONASA A", "5.991.440-K", "B+", [], [HTA, EPOC, INSUF_CARDIACA], [], ["Espironolactona 25 mg", "Losartán 50 mg", "Salmeterol"]),
        ("Natalia Carolina", "Vargas Leiva", "1995-10-31", "Femenino", "ISAPRE Consalud", "18.990.231-6", "O+", [ALERGIA_AINES], [], [], []),
        ("Víctor Hugo", "Pizarro Henríquez", "1968-12-14", "Masculino", "FONASA C", "10.884.112-0", "A+", [], [HTA, DM2], [HERNIORRAFIA], ["Metformina 1000 mg", "Enalapril 20 mg"]),
        ("Teresa de Jesús", "Leiva Godoy", "1955-03-08", "Femenino", "FONASA D", "7.992.341-5", "O+", [ALERGIA_PENICILINA], [ARTROSIS, HIPOTIROIDISMO], [], ["Levotiroxina 50 mcg", "Paracetamol"]),
        ("Gabriel Ignacio", "Cisternas Palma", "2003-05-12", "Masculino", "FONASA B", "21.340.891-3", "A-", [], [], [], []),
        ("Loreto Andrea", "Peralta Campos", "1986-08-23", "Femenino", "ISAPRE Colmena", "16.119.402-9", "O+", [], [], [CESAREA], []),
        ("Cristian Eduardo", "Soto Barrera", "1974-04-16", "Masculino", "FONASA C", "12.229.401-4", "B+", [], [HTA], [], ["Atenolol 50 mg"]),
        ("Mónica Alejandra", "Correa Pacheco", "1981-11-09", "Femenino", "ISAPRE Banmédica", "14.992.110-8", "A+", [ALERGIA_SULFA], [HIPOTIROIDISMO], [APENDICECTOMIA], ["Eutirox 75 mcg"]),
        ("Alonso David", "Garrido Becerra", "1997-07-28", "Masculino", "FONASA B", "19.440.321-1", "O+", [], [], [], []),
        ("Carmen Gloria", "Salas Quintana", "1962-09-02", "Femenino", "FONASA D", "9.112.449-3", "A+", [], [HTA, DM2, DISLIPIDEMIA], [COLECISTECTOMIA], ["Metformina 850 mg", "Losartán 50 mg", "Simvastatina 20 mg"]),
        ("Joaquín Tomás", "Vera Benítez", "2000-01-30", "Masculino", "ISAPRE Cruz Blanca", "20.339.812-7", "O+", [], [ASMA], [], ["Salbutamol inhalador"]),
        ("Paola Andrea", "Osorio Ibáñez", "1989-12-18", "Femenino", "FONASA B", "17.002.391-4", "B+", [], [], [], []),
        ("Manuel Jesús", "Ahumada Villalobos", "1953-06-07", "Masculino", "FONASA A", "7.112.940-5", "O-", [], [HTA, INSUF_CARDIACA], [], ["Digoxina 0.25 mg", "Furosemida 40 mg"]),
        ("Silvia Cristina", "Maldonado Arriagada", "1966-10-15", "Femenino", "ISAPRE Consalud", "10.450.902-8", "A+", [ALERGIA_PENICILINA], [HIPOTIROIDISMO], [CESAREA], ["Levotiroxina 100 mcg"]),
        ("Lucas Emilio", "Bustos Cáceres", "2004-08-22", "Masculino", "FONASA B", "21.660.119-2", "O+", [], [], [], []),
        ("Javiera Ignacia", "Henríquez Mardones", "1992-03-05", "Femenino", "ISAPRE Nueva Masvida", "17.882.341-9", "A-", [], [], [APENDICECTOMIA], []),
        ("Álvaro Patricio", "Lorca Meneses", "1978-05-29", "Masculino", "FONASA C", "13.441.902-3", "B+", [], [HTA, DISLIPIDEMIA], [], ["Losartán 50 mg", "Atorvastatina 20 mg"]),
        ("Elena del Pilar", "Cárdenas Urrutia", "1959-11-14", "Femenino", "FONASA D", "8.662.110-7", "O+", [ALERGIA_AINES], [ARTROSIS, HTA], [COLECISTECTOMIA], ["Enalapril 10 mg", "Paracetamol"]),
        ("Nicolás Andrés", "Tapia Villegas", "1995-02-18", "Masculino", "ISAPRE Colmena", "18.771.209-6", "A+", [], [], [], []),
        ("Marcela Viviana", "Donoso Huerta", "1971-08-26", "Femenino", "FONASA C", "11.660.441-2", "O+", [], [HIPOTIROIDISMO], [], ["Levotiroxina 50 mcg"]),
        ("Raúl Antonio", "Barrientos Almonacid", "1964-04-11", "Masculino", "FONASA D", "9.882.301-4", "B+", [], [HTA, DM2], [HERNIORRAFIA], ["Metformina 850 mg", "Losartán 50 mg"]),
        ("Constanza Belén", "Peña Montenegro", "1998-09-09", "Femenino", "ISAPRE Banmédica", "19.660.442-1", "O-", [], [ASMA], [], ["Salbutamol SOS"]),
        ("Fernando José", "Escobar Carvajal", "1982-12-03", "Masculino", "FONASA B", "14.881.902-8", "A+", [], [], [], []),
        ("Margarita Rosa", "Guerrero Valdés", "1945-07-20", "Femenino", "FONASA A", "5.112.339-1", "O+", [ALERGIA_PENICILINA], [HTA, ARTROSIS, INSUF_CARDIACA], [COLECISTECTOMIA], ["Carvedilol 6.25 mg", "Furosemida 20 mg"]),
        ("Tomás Ignacio", "Ríos Santibáñez", "2002-11-17", "Masculino", "ISAPRE Cruz Blanca", "21.119.840-5", "B-", [], [], [APENDICECTOMIA], []),
        ("Valeria Nicole", "Lagos Troncoso", "1993-05-24", "Femenino", "FONASA B", "18.330.119-7", "A+", [], [], [], []),
        ("Oscar Eduardo", "Medina Sanhueza", "1975-01-08", "Masculino", "FONASA C", "12.991.402-6", "O+", [], [HTA], [], ["Losartán 50 mg"]),
        ("Cecilia Aurora", "Araya Vivanco", "1967-03-31", "Femenino", "ISAPRE Consalud", "10.772.441-9", "A+", [ALERGIA_LATEX], [DISLIPIDEMIA], [CESAREA], ["Atorvastatina 10 mg"]),
        ("Diego Alexander", "Muñoz Parra", "1987-10-06", "Masculino", "FONASA B", "16.441.902-5", "O+", [], [], [], [])
    ]

    comunas = ["Providencia, Santiago", "Las Condes, Santiago", "Ñuñoa, Santiago", "Maipú, Santiago", "La Florida, Santiago", "Santiago Centro", "Viña del Mar", "Concepción", "Valparaíso", "Temuco"]
    
    catalogo = []
    for idx, item in enumerate(nombres_base, start=1):
        paciente_id = f"PAC-{idx:03d}"
        nombres, apellidos, fnac, sexo, prev, rut, gs, alergias, morbidos, quirurgicos, meds = item
        comuna = comunas[idx % len(comunas)]
        telefono = f"+56 9 {60000000 + idx * 739}"
        email = f"{nombres.split()[0].lower()}.{apellidos.split()[0].lower()}@email.cl"
        
        # Generar 1 o 2 atenciones previas representativas
        atenciones = []
        if idx % 3 == 0:
            atenciones.append({
                "id": f"ATN-{idx:03d}-1",
                "fecha_hora": "2026-08-14 18:30",
                "tipo_atencion": "Urgencia Adulto",
                "medico_tratante": "Dra. Macarena Valdés",
                "especialidad": "Medicina de Urgencia",
                "motivo_consulta": "Dolor abdominal agudo en hipocondrio derecho de 6 horas",
                "anamnesis": "Paciente consulta por dolor tipo cólico postprandial tardío en CSD, con náuseas sin vómitos. Signo de Murphy dudoso.",
                "signos_vitales": {"PA": "128/82 mmHg", "FC": "84 lpm", "FR": "16 rpm", "T": "36.7 °C", "SatO2": "98%", "EVA": "7/10"},
                "diagnosticos": [
                    {"termino_original": "Cólico biliar", "concept_id": "87920005", "termino_preferido": "Cólico biliar", "tipo": "diagnostico"}
                ],
                "procedimientos": [
                    {"termino_original": "Ecografía abdominal", "concept_id": "116144002", "termino_preferido": "Ecografía de abdomen", "tipo": "procedimiento"}
                ],
                "medicamentos": [
                    {"farmaco": "Viadil compuesto", "dosis": "1 ampolla", "via": "EV"},
                    {"farmaco": "Ketorolaco", "dosis": "30 mg", "via": "EV"}
                ],
                "indicaciones": "Régimen liviano bajo en grasas, control en policlínico de cirugía para resolución programada.",
                "destino": "Alta a domicilio con analgesia oral"
            })
        elif idx % 2 == 0:
            atenciones.append({
                "id": f"ATN-{idx:03d}-1",
                "fecha_hora": "2026-09-02 11:15",
                "tipo_atencion": "Consulta Médica General",
                "medico_tratante": "Dr. Fernando Soto",
                "especialidad": "Medicina General",
                "motivo_consulta": "Control periódico de salud y cefalea ocasional",
                "anamnesis": "Paciente asintomático cardiovascular. Refiere cefalea tensional vespertina asociada a estrés laboral. Examen físico neurológico normal.",
                "signos_vitales": {"PA": "120/78 mmHg", "FC": "72 lpm", "FR": "14 rpm", "T": "36.5 °C", "SatO2": "99%", "EVA": "3/10"},
                "diagnosticos": [
                    {"termino_original": "Cefalea tensional", "concept_id": "398957008", "termino_preferido": "Cefalea de tipo tensional", "tipo": "diagnostico"}
                ],
                "procedimientos": [],
                "medicamentos": [
                    {"farmaco": "Paracetamol", "dosis": "500 mg", "via": "Oral SOS"}
                ],
                "indicaciones": "Higiene del sueño, pausas activas, paracetamol en caso de dolor.",
                "destino": "Alta con control anual"
            })
        else:
            atenciones.append({
                "id": f"ATN-{idx:03d}-1",
                "fecha_hora": "2026-07-20 21:40",
                "tipo_atencion": "Urgencia Adulto",
                "medico_tratante": "Dr. Cristián Morales",
                "especialidad": "Medicina de Urgencia",
                "motivo_consulta": "Traumatismo de tobillo derecho por torsión al bajar escala",
                "anamnesis": "Paciente sufre inversión forzada de tobillo derecho hace 2 horas. Presenta aumento de volumen maleolar lateral e impotencia funcional relativa.",
                "signos_vitales": {"PA": "130/80 mmHg", "FC": "78 lpm", "FR": "16 rpm", "T": "36.6 °C", "SatO2": "98%", "EVA": "6/10"},
                "diagnosticos": [
                    {"termino_original": "Esguince de tobillo derecho", "concept_id": "44465007", "termino_preferido": "Esguince de tobillo", "tipo": "diagnostico"}
                ],
                "procedimientos": [
                    {"termino_original": "Radiografía de tobillo", "concept_id": "268440000", "termino_preferido": "Radiografía de tobillo", "tipo": "procedimiento"}
                ],
                "medicamentos": [
                    {"farmaco": "Ibuprofeno", "dosis": "400 mg", "via": "Oral c/8h por 5 días"}
                ],
                "indicaciones": "Hielo local 15 min 3 veces al día, reposo relativo con extremidad elevada, inmovilizador elástico.",
                "destino": "Alta médica con indicación ortopédica"
            })

        catalogo.append({
            "id": paciente_id,
            "identificador": rut,
            "nombres": nombres,
            "apellidos": apellidos,
            "nombre_completo": f"{nombres} {apellidos}",
            "fecha_nacimiento": fnac,
            "sexo": sexo,
            "grupo_sanguineo": gs,
            "prevision": prev,
            "telefono": telefono,
            "email": email,
            "direccion": f"Calle Las Flores #{100 + idx * 15}, {comuna}",
            "contacto_emergencia_nombre": f"Contacto de {nombres.split()[0]}",
            "contacto_emergencia_telefono": f"+56 9 {70000000 + idx * 512}",
            "contacto_emergencia_parentesco": "Familiar directo",
            "alergias": alergias,
            "antecedentes_morbidos": morbidos,
            "antecedentes_quirurgicos": quirurgicos,
            "medicamentos_habituales": meds,
            "habitos": {"tabaco": "No fumador" if idx % 2 == 0 else "Fumador ocasional", "alcohol": "Social"},
            "atenciones": atenciones
        })

    return catalogo


if __name__ == "__main__":
    inicializar_tablas_biblioteca()
    pacientes = listar_pacientes(limite=5)
    print(f"Total pacientes iniciales listados: {len(pacientes)}")
    if pacientes:
        p1 = obtener_hoja_vida_paciente(pacientes[0]["id"])
        print("\nEjemplo de Hoja de Vida:")
        print(f"Nombre: {p1['nombre_completo']} | RUN: {p1['identificador']} | Edad: {p1['edad']} años | Previsión: {p1['prevision']}")
        print(f"Alergias: {p1['alergias']}")
        print(f"Total atenciones registradas: {len(p1['atenciones'])}")
