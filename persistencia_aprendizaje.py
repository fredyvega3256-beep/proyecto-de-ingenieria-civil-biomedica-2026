import os
import sqlite3
import json
from datetime import datetime
from typing import List, Dict, Optional, Any

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "retroalimentacion.db")
_BD_INICIALIZADA = False


def obtener_conexion() -> sqlite3.Connection:
    """Crea y retorna una conexión a la base de datos SQLite."""
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def inicializar_bd(forzar: bool = False):
    """Crea las tablas necesarias para la persistencia del conocimiento y retroalimentación (una sola vez por proceso)."""
    global _BD_INICIALIZADA
    if _BD_INICIALIZADA and not forzar:
        return
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")

        # Tabla de términos y conceptos médicos validados/corregidos por humanos
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS terminos_validados (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                termino_original TEXT NOT NULL UNIQUE COLLATE NOCASE,
                concept_id TEXT NOT NULL,
                termino_preferido TEXT NOT NULL,
                tipo TEXT NOT NULL,
                veces_confirmado INTEGER DEFAULT 1,
                comentario TEXT,
                fecha_registro DATETIME DEFAULT CURRENT_TIMESTAMP,
                fecha_actualizacion DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Tabla de historial completo de fichas procesadas
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS historial_fichas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                texto_original TEXT NOT NULL,
                ficha_estructurada_json TEXT NOT NULL,
                ficha_normalizada_json TEXT NOT NULL,
                fecha_creacion DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Índices para búsquedas rápidas
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_termino_orig ON terminos_validados(termino_original);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_concept_id ON terminos_validados(concept_id);")

        conn.commit()

    # Sembrar ejemplos clínicos iniciales si la tabla está vacía
    sembrar_conocimiento_inicial()
    _BD_INICIALIZADA = True


def sembrar_conocimiento_inicial(forzar: bool = False):
    """Siembra siglas y abreviaturas médicas estándar generales (NO frases ni jergas de casos de prueba)."""
    ejemplos_base = [
        ("hta", "38341003", "Hipertensión arterial", "antecedente", "Abreviatura médica internacional"),
        ("dm2", "44054006", "Diabetes mellitus tipo 2", "antecedente", "Abreviatura médica internacional"),
        ("iam", "22298006", "Infarto agudo de miocardio", "diagnostico", "Abreviatura médica internacional"),
        ("epoc", "13645005", "Enfermedad pulmonar obstructiva crónica", "antecedente", "Abreviatura médica internacional"),
        ("itu", "68566005", "Infección urinaria", "diagnostico", "Abreviatura médica internacional"),
    ]
    
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        if forzar:
            cursor.execute("DELETE FROM terminos_validados")
            total = 0
        else:
            cursor.execute("SELECT COUNT(*) as total FROM terminos_validados")
            total = cursor.fetchone()["total"]
        if total == 0:
            for item in ejemplos_base:
                cursor.execute("""
                    INSERT OR IGNORE INTO terminos_validados 
                    (termino_original, concept_id, termino_preferido, tipo, comentario)
                    VALUES (?, ?, ?, ?, ?)
                """, item)
            conn.commit()


def guardar_retroalimentacion(
    termino_original: str,
    concept_id: str,
    termino_preferido: str,
    tipo: str,
    comentario: Optional[str] = None
) -> Dict[str, Any]:
    """
    Inserta o actualiza un término validado/corregido por el médico (Human-in-the-Loop).
    Si ya existía, incrementa el contador de confirmaciones y actualiza la fecha.
    """
    termino_limpio = termino_original.strip()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO terminos_validados 
            (termino_original, concept_id, termino_preferido, tipo, comentario, veces_confirmado, fecha_actualizacion)
            VALUES (?, ?, ?, ?, ?, 1, CURRENT_TIMESTAMP)
            ON CONFLICT(termino_original) DO UPDATE SET
                concept_id = excluded.concept_id,
                termino_preferido = excluded.termino_preferido,
                tipo = excluded.tipo,
                comentario = COALESCE(excluded.comentario, terminos_validados.comentario),
                veces_confirmado = terminos_validados.veces_confirmado + 1,
                fecha_actualizacion = CURRENT_TIMESTAMP
        """, (termino_limpio, concept_id.strip(), termino_preferido.strip(), tipo.strip(), comentario))
        conn.commit()
    
    return {
        "status": "ok",
        "termino_original": termino_limpio,
        "concept_id": concept_id,
        "termino_preferido": termino_preferido
    }


def buscar_termino_validado(termino: str) -> Optional[Dict[str, Any]]:
    """Busca si un término clínico ya fue previamente validado o corregido en la base de datos."""
    termino_limpio = termino.strip()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT termino_original, concept_id, termino_preferido, tipo, veces_confirmado, comentario
            FROM terminos_validados
            WHERE termino_original = ? COLLATE NOCASE 
               OR termino_preferido = ? COLLATE NOCASE
            ORDER BY veces_confirmado DESC
            LIMIT 1
        """, (termino_limpio, termino_limpio))
        fila = cursor.fetchone()
        if fila:
            return dict(fila)
    return None


def obtener_ejemplos_few_shot(limite: int = 8) -> str:
    """
    Genera un bloque de texto formateado con los ejemplos validados más confiables/frecuentes
    para inyectarlo dinámicamente en el System Prompt de Gemini.
    """
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT termino_original, concept_id, termino_preferido, tipo
            FROM terminos_validados
            ORDER BY veces_confirmado DESC, fecha_actualizacion DESC
            LIMIT ?
        """, (limite,))
        filas = cursor.fetchall()
        
    if not filas:
        return ""
    
    lineas = ["EJEMPLOS DE ENTIDADES MÉDICAS VALIDADAS PREVIAMENTE POR CLÍNICOS (Few-Shot Dinámico):"]
    for f in filas:
        lineas.append(
            f'- Expresión clínica: "{f["termino_original"]}" -> '
            f'[{f["tipo"].upper()}] Concepto SNOMED: "{f["termino_preferido"]}" (ID: {f["concept_id"]})'
        )
    return "\n".join(lineas)


def guardar_ficha_historial(
    texto_original: str,
    ficha_estructurada_dict: Dict[str, Any],
    ficha_normalizada_dict: Dict[str, Any]
) -> int:
    """
    Guarda la ficha procesada asociándola al ID único del paciente (su RUN/RUT).
    - Si la nota clínica incluye Nombre y RUN/RUT, unifica la ficha en el único registro
      del paciente (tanto en `pacientes_biblioteca` / `pacientes_atenciones` como en `historial_fichas`)
      evitando duplicados o pacientes fantasma con el mismo RUT.
    - Si es una prueba anónima sin RUN/RUT, no contamina la biblioteca ni el cierre de turno con pacientes fantasma.
    """
    import re
    from biblioteca_pacientes import (
        limpiar_rut_clave,
        formatear_rut_canonico,
        _buscar_fila_paciente_por_id_o_rut,
        agregar_atencion_paciente
    )

    txt = str(texto_original or "").strip()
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

    rut_key = limpiar_rut_clave(rut_ext)
    if not rut_key:
        # Caso clínico genérico/anónimo sin RUT: no guardar paciente fantasma en la base de datos
        return 0

    rut_canon = formatear_rut_canonico(rut_key)
    hoy_str = datetime.now().strftime("%Y-%m-%d")
    fe_json = json.dumps(ficha_estructurada_dict, ensure_ascii=False)
    fn_json = json.dumps(ficha_normalizada_dict, ensure_ascii=False)

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        # 1. Asegurar que el paciente exista una única vez en pacientes_biblioteca por su RUT
        pac_row = _buscar_fila_paciente_por_id_o_rut(cursor, rut_canon)
        if not pac_row:
            pid_unico = f"RUT-{rut_key}"
            partes = (nombre_ext or "Paciente Urgencias").split()
            noms = " ".join(partes[:-1]) if len(partes) >= 2 else (nombre_ext or "Paciente")
            apes = partes[-1] if len(partes) >= 2 else "Registrado"
            edad_val = ficha_normalizada_dict.get("edad_paciente")
            try:
                anio_nac = datetime.now().year - int(edad_val) if edad_val else 1988
            except Exception:
                anio_nac = 1988
            sexo_raw = str(ficha_normalizada_dict.get("sexo_paciente") or "No especificado").capitalize()
            sexo_val = "Femenino" if sexo_raw.lower().startswith("fem") else ("Masculino" if sexo_raw.lower().startswith("masc") else sexo_raw)
            cursor.execute("""
                INSERT OR IGNORE INTO pacientes_biblioteca (
                    id, identificador, nombres, apellidos, nombre_completo,
                    fecha_nacimiento, sexo, grupo_sanguineo, prevision
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                pid_unico, rut_canon, noms, apes, nombre_ext or f"{noms} {apes}",
                f"{anio_nac}-01-01", sexo_val, "O+", "FONASA B"
            ))
        else:
            pid_unico = pac_row["id"]

        # 2. Actualizar la única ficha de historial_fichas para este RUT en el día actual (sin duplicar filas)
        cursor.execute("""
            SELECT id, texto_original FROM historial_fichas
            WHERE substr(fecha_creacion, 1, 10) = ?
            ORDER BY id DESC
        """, (hoy_str,))
        hist_id_existente = None
        for r in cursor.fetchall():
            if rut_key in limpiar_rut_clave(r["texto_original"]):
                hist_id_existente = r["id"]
                break

        if hist_id_existente:
            cursor.execute("""
                UPDATE historial_fichas SET
                    texto_original = ?,
                    ficha_estructurada_json = ?,
                    ficha_normalizada_json = ?,
                    fecha_creacion = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (txt, fe_json, fn_json, hist_id_existente))
            row_id = hist_id_existente
        else:
            cursor.execute("""
                INSERT INTO historial_fichas 
                (texto_original, ficha_estructurada_json, ficha_normalizada_json)
                VALUES (?, ?, ?)
            """, (txt, fe_json, fn_json))
            row_id = cursor.lastrowid

        conn.commit()

    # 3. Consolidar/actualizar automáticamente la atención en la única Hoja de Vida del paciente (por RUT)
    try:
        diags = ficha_normalizada_dict.get("condiciones_diagnosticos") or []
        procs = ficha_normalizada_dict.get("procedimientos_solicitados") or []
        meds = ficha_normalizada_dict.get("medicamentos") or []
        if diags or procs:
            agregar_atencion_paciente(pid_unico, {
                "fecha_hora": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "tipo_atencion": "Triage & Urgencias IA",
                "medico_tratante": "Equipo Turno Urgencias",
                "especialidad": "Medicina de Urgencia",
                "motivo_consulta": str(ficha_normalizada_dict.get("motivo_consulta") or txt[:100]).strip(),
                "anamnesis": str(ficha_normalizada_dict.get("anamnesis_resumen") or txt).strip(),
                "diagnosticos": diags,
                "procedimientos": procs,
                "medicamentos": meds,
                "indicaciones": "Ficha estructurada y unificada bajo el RUT único del paciente.",
                "destino": "Evaluación en Servicio de Urgencias",
                "texto_original_agente": txt
            })
    except Exception:
        pass

    return row_id


def listar_terminos_validados(limite: int = 100) -> List[Dict[str, Any]]:
    """Lista todos los términos validados para supervisión o interfaz de control."""
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, termino_original, concept_id, termino_preferido, tipo, veces_confirmado, fecha_actualizacion, comentario
            FROM terminos_validados
            ORDER BY veces_confirmado DESC, fecha_actualizacion DESC
            LIMIT ?
        """, (limite,))
        return [dict(fila) for fila in cursor.fetchall()]


def eliminar_termino_validado(termino_id: int) -> bool:
    """Elimina un término específico de la memoria clínica (acción protegida de Administrador)."""
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM terminos_validados WHERE id = ?", (termino_id,))
        conn.commit()
        return cursor.rowcount > 0


def actualizar_termino_validado(
    termino_id: int,
    termino_original: str,
    concept_id: str,
    termino_preferido: str,
    tipo: str,
    comentario: Optional[str] = None
) -> bool:
    """Actualiza o corrige un mapeo terminológico existente (acción protegida de Administrador)."""
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE terminos_validados SET
                termino_original = ?,
                concept_id = ?,
                termino_preferido = ?,
                tipo = ?,
                comentario = COALESCE(?, comentario),
                fecha_actualizacion = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (termino_original.strip(), concept_id.strip(), termino_preferido.strip(), tipo.strip(), comentario, termino_id))
        conn.commit()
        return cursor.rowcount > 0


def eliminar_todos_los_terminos() -> int:
    """Elimina todos los términos de la tabla (acción protegida de Administrador)."""
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM terminos_validados")
        eliminados = cursor.rowcount
        conn.commit()
        return eliminados


def restaurar_terminos_base() -> int:
    """Restaura los términos clínicos iniciales verificados de fábrica."""
    sembrar_conocimiento_inicial(forzar=True)
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as total FROM terminos_validados")
        return cursor.fetchone()["total"]


def auditar_terminos_validados() -> Dict[str, Any]:
    """
    Realiza una auditoría exhaustiva de todos los términos aprendidos en SQLite.
    Verifica que los ConceptIDs sean numéricos, tengan longitud legal de SNOMED CT (6 a 18 dígitos),
    no correspondan a códigos alucinados/obsoletos y que no existan discrepancias semánticas
    (ej: patología mapeada por error a un procedimiento quirúrgico o fármaco).
    """
    from normalizador_snomed import CATALOGO_VERIFICADO_SNOMED, obtener_detalle_concepto_local
    
    # Construir índice inverso de conceptos verificados oficiales
    mapa_conceptos_oficiales = {}
    for clave, entry in CATALOGO_VERIFICADO_SNOMED.items():
        cid = str(entry.get("concept_id") or "").strip()
        if cid:
            mapa_conceptos_oficiales[cid] = entry
            # Indexar también candidatos verificados
            for cand in entry.get("candidatos", []):
                if isinstance(cand, (list, tuple)) and len(cand) >= 2:
                    cand_id, cand_display = str(cand[0]), str(cand[1])
                    if cand_id not in mapa_conceptos_oficiales:
                        mapa_conceptos_oficiales[cand_id] = {
                            "concept_id": cand_id,
                            "display": cand_display,
                            "tipo": entry.get("tipo", "diagnostico")
                        }

    # Códigos identificados históricamente como alucinaciones, obsoletos o mapeos erróneos previos
    CODIGOS_PROHIBIDOS = {
        "262664003", "409893003", "408160002", "387207008", "0", "999999",
        "7652005", "285388002", "271816003", "37109004", "47079000", "302778001",
        "45816000", "4557003", "271772007", "300109000", "194301005", "26458009",
        "53246002", "77626002", "27958000", "246637000", "267039000", "60548006",
        "6950007", "8740003", "193093009", "27581005", "285854004", "95570007",
        "419572005", "67698004", "40960004", "271815003", "3060007", "442651006"
    }

    terminos = listar_terminos_validados(limite=500)
    resultados = []
    total_validos = 0
    total_sospechosos = 0
    total_invalidos = 0

    for item in terminos:
        cid = str(item.get("concept_id") or "").strip()
        t_orig = item.get("termino_original", "")
        t_pref = item.get("termino_preferido", "")
        tipo = (item.get("tipo") or "diagnostico").lower()
        
        estado = "valido"
        motivo = "Concepto conforme con los estándares de SNOMED CT."
        oficial_display = t_pref

        # 1. Validación de Formato Estructural SNOMED CT
        if not cid.isdigit() or len(cid) < 6 or len(cid) > 18:
            estado = "invalido"
            motivo = f"Formato inválido: '{cid}' no es un identificador numérico SNOMED CT legal (6 a 18 dígitos)."
            total_invalidos += 1
        elif cid in CODIGOS_PROHIBIDOS:
            estado = "invalido"
            motivo = f"Código prohibido: '{cid}' está identificado como código no estándar o alucinación previa."
            total_invalidos += 1
        elif cid in mapa_conceptos_oficiales:
            # 2. Validación Semántica contra Catálogo Clínico Oficial Verificado
            oficial_data = mapa_conceptos_oficiales[cid]
            oficial_display = oficial_data.get("display") or t_pref
            tipo_esperado = (oficial_data.get("tipo") or "").lower()

            # Detectar si un procedimiento fue asignado a diagnóstico o viceversa
            if tipo_esperado and tipo != tipo_esperado and not (tipo == "antecedente" and tipo_esperado == "diagnostico"):
                estado = "sospechoso"
                motivo = f"Discrepancia de categoría: El código {cid} es un '{tipo_esperado}' oficial ({oficial_display}), pero fue registrado como '{tipo}'."
                total_sospechosos += 1
            else:
                estado = "valido"
                motivo = f"✓ Verificado oficialmente en catálogo SNOMED CT: '{oficial_display}'."
                total_validos += 1
        else:
            # 3. Comprobar en Elasticsearch / Snowstorm local (sin consultar jerarquía completa para respuesta instantánea)
            detalle_local = obtener_detalle_concepto_local(cid, incluir_jerarquia=False)
            if detalle_local and detalle_local.get("active"):
                oficial_display = detalle_local.get("display") or t_pref
                estado = "valido"
                motivo = f"✓ Verificado en servidor Snowstorm/Elasticsearch local: '{oficial_display}'."
                total_validos += 1
            else:
                estado = "sospechoso"
                motivo = f"No verificado en catálogo local ni Snowstorm activo. Verificar asignación para evitar falsos positivos."
                total_sospechosos += 1

        resultados.append({
            "id": item["id"],
            "termino_original": t_orig,
            "concept_id": cid,
            "termino_preferido": t_pref,
            "oficial_display": oficial_display,
            "tipo": item["tipo"],
            "veces_confirmado": item["veces_confirmado"],
            "fecha_actualizacion": item["fecha_actualizacion"],
            "comentario": item.get("comentario") or "",
            "estado": estado,
            "motivo": motivo
        })

    total = len(terminos)
    porcentaje_confianza = round((total_validos / total * 100), 1) if total > 0 else 100.0

    return {
        "status": "ok",
        "total": total,
        "validos": total_validos,
        "sospechosos": total_sospechosos,
        "invalidos": total_invalidos,
        "porcentaje_confianza": porcentaje_confianza,
        "terminos": resultados
    }


def purgar_terminos_demo_y_pruebas() -> int:
    """
    Purga de la memoria SQLite cualquier término o jerga relacionada con casos de prueba o demos,
    asegurando evaluaciones zero-shot limpias y latencias no sesgadas.
    Retorna el número de registros eliminados.
    """
    terminos_demo = [
        "guata dura con rebote",
        "apendice a punto de perforarse",
        "sacar apendice por laparoscopia",
        "sacar apendice",
        "dolor en fid",
        "azúcar alta en la sangre",
        "azucar alta en la sangre",
        "esguince grado 3",
        "calculos en la vesicula",
        "sacar vesicula",
    ]
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        total_eliminados = 0
        for t in terminos_demo:
            cursor.execute("DELETE FROM terminos_validados WHERE LOWER(termino_original) = LOWER(?)", (t,))
            total_eliminados += cursor.rowcount
        # También eliminar cualquier término cuyo comentario mencione prueba o demo
        cursor.execute("DELETE FROM terminos_validados WHERE LOWER(comentario) LIKE '%demo%' OR LOWER(comentario) LIKE '%prueba%'")
        total_eliminados += cursor.rowcount
        conn.commit()
        return total_eliminados


if __name__ == "__main__":
    inicializar_bd()
    print("Base de datos inicializada con éxito.")
    print("\nEjemplo de Few-Shot dinámico recuperado:")
    print(obtener_ejemplos_few_shot(5))
