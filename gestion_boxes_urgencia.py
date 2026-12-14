"""
Módulo de Gestión de Turno, Mapa de 8 Boxes de Urgencia, Atención Médica y Ejecución de Enfermería/TENS.
Flujo clínico hospitalario completo:
1. Registro de Paciente (Admisión)
2. Triage & IA Clínica -> Asignación Automática a uno de los 8 Boxes disponibles
3. Gestión Médica de Boxes (Médico de Turno):
   - Lista de pacientes en orden de llegada
   - Mini-Mapa de 8 Boxes (4 a un lado [Boxes 1-4], Pasillo Central, 4 al otro [Boxes 5-8])
   - Movimiento manual/automático de pacientes entre boxes
   - Diagnóstico de patologías (SNOMED CT) y prescripción de sueros, fármacos y procedimientos
4. Enfermería y TENS:
   - Mapa de 8 Boxes con Contador de Tiempo en Vivo y Semáforo (<30m Verde, >=30m Amarillo, >=60m Rojo)
   - Lista de pacientes con su ficha clínica, diagnóstico médico y checklist de órdenes a realizar
5. Cierre de Turno (Administrador / Gestor de Pacientes):
   - Estadísticas de pacientes atendidos en el turno y validación completa SNOMED CT.
"""

import json
import os
import sqlite3
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from biblioteca_pacientes import (
    DB_PATH,
    inicializar_tablas_biblioteca,
    limpiar_rut_clave,
    formatear_rut_canonico,
    obtener_hoja_vida_paciente,
    agregar_atencion_paciente,
    sincronizar_ordenes_en_atencion_actual
)
from auditoria_turno import (
    inicializar_tabla_auditoria,
    registrar_evento_auditoria,
    verificar_saltos_cola_triage
)

_BOXES_INICIALIZADOS = False
TOTAL_BOXES = 8


def obtener_conexion() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _calcular_semaforo_tiempo(timestamp_inicio: Optional[float]) -> Dict[str, Any]:
    """
    Calcula el tiempo transcurrido en el box y determina el estado del semáforo:
    - < 30 minutos: 'verde'
    - >= 30 minutos y < 60 minutos: 'amarillo'
    - >= 60 minutos (1 hora o más): 'rojo'
    """
    if not timestamp_inicio:
        return {
            "segundos": 0,
            "minutos": 0,
            "formateado": "00:00",
            "color_alerta": "libre",
            "etiqueta_alerta": "Box Libre"
        }
    ahora = time.time()
    segundos = max(0, int(ahora - float(timestamp_inicio)))
    minutos = segundos // 60
    horas = minutos // 60
    mins_rest = minutos % 60
    segs_rest = segundos % 60

    if horas > 0:
        formateado = f"{horas}h {mins_rest:02d}m {segs_rest:02d}s"
    else:
        formateado = f"{minutos:02d}m {segs_rest:02d}s"

    if minutos >= 60:
        color = "rojo"
        etiqueta = f"Crítico: {horas}h {mins_rest:02d}m (> 1 hora)"
    elif minutos >= 30:
        color = "amarillo"
        etiqueta = f"Alerta: {minutos} min (> 30 min)"
    else:
        color = "verde"
        etiqueta = f"En tiempo: {minutos} min (< 30 min)"

    return {
        "segundos": segundos,
        "minutos": minutos,
        "formateado": formateado,
        "color_alerta": color,
        "etiqueta_alerta": etiqueta
    }


def inicializar_tablas_boxes(forzar: bool = False):
    """Inicializa las tablas de los 8 boxes de urgencia y el flujo de pacientes del turno."""
    global _BOXES_INICIALIZADOS
    if _BOXES_INICIALIZADOS and not forzar:
        return

    inicializar_tablas_biblioteca()

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS urgencia_flujo_pacientes (
                id TEXT PRIMARY KEY,
                paciente_id TEXT NOT NULL,
                rut_clean TEXT UNIQUE NOT NULL,
                identificador TEXT NOT NULL,
                nombre_completo TEXT NOT NULL,
                edad TEXT,
                sexo TEXT,
                prevision TEXT,
                alergias_json TEXT DEFAULT '[]',
                patologias_cronicas_json TEXT DEFAULT '[]',
                medicamentos_habituales_json TEXT DEFAULT '[]',
                categoria_esi TEXT DEFAULT 'C3 - Urgencia Mediana',
                motivo_triage TEXT,
                anamnesis_triage TEXT,
                signos_vitales_json TEXT DEFAULT '{}',
                diagnosticos_snomed_json TEXT DEFAULT '[]',
                procedimientos_snomed_json TEXT DEFAULT '[]',
                indicaciones_enfermeria_json TEXT DEFAULT '[]',
                receta_medica_json TEXT DEFAULT '[]',
                notas_medico TEXT DEFAULT '',
                medico_tratante TEXT DEFAULT 'Dra. Camila Morales',
                notas_enfermeria TEXT DEFAULT '',
                box_asignado INTEGER,
                atendido_por_medico INTEGER DEFAULT 0,
                estado_flujo TEXT DEFAULT 'en_box_esperando_medico',
                orden_llegada INTEGER DEFAULT 1,
                timestamp_ingreso_urgencia REAL,
                timestamp_ingreso_box REAL,
                fecha_hora_ingreso TEXT,
                activo_en_turno INTEGER DEFAULT 1
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS urgencia_boxes_config (
                box_numero INTEGER PRIMARY KEY,
                nombre_box TEXT NOT NULL,
                sector TEXT NOT NULL,
                descripcion_ubicacion TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS urgencia_cola_triage (
                id TEXT PRIMARY KEY,
                numero_llegada INTEGER NOT NULL,
                paciente_id TEXT NOT NULL,
                rut_clean TEXT NOT NULL,
                identificador TEXT NOT NULL,
                nombre_completo TEXT NOT NULL,
                edad TEXT,
                sexo TEXT,
                prevision TEXT,
                alergias_json TEXT DEFAULT '[]',
                patologias_cronicas_json TEXT DEFAULT '[]',
                medicamentos_habituales_json TEXT DEFAULT '[]',
                notas_admision TEXT DEFAULT '',
                estado TEXT NOT NULL DEFAULT 'esperando_triage',
                fecha_hora_registro TEXT,
                timestamp_llegada REAL,
                timestamp_estado REAL
            )
        """)

        # Asegurar los 8 boxes (4 a la izquierda, pasillo central, 4 a la derecha)
        for num in range(1, TOTAL_BOXES + 1):
            sector = "Ala Izquierda (Boxes 1-4)" if num <= 4 else "Ala Derecha (Boxes 5-8)"
            desc = f"Box {num} · {'Lado Izquierdo del Pasillo' if num <= 4 else 'Lado Derecho del Pasillo'}"
            cursor.execute("""
                INSERT OR IGNORE INTO urgencia_boxes_config (box_numero, nombre_box, sector, descripcion_ubicacion)
                VALUES (?, ?, ?, ?)
            """, (num, f"Box {num}", sector, desc))

        conn.commit()

        cursor.execute("PRAGMA table_info(urgencia_flujo_pacientes)")
        cols_flujo = {r["name"] if isinstance(r, sqlite3.Row) else r[1] for r in cursor.fetchall()}
        if "receta_medica_json" not in cols_flujo:
            cursor.execute("ALTER TABLE urgencia_flujo_pacientes ADD COLUMN receta_medica_json TEXT DEFAULT '[]'")
            conn.commit()

        # Sembrar casos iniciales en los boxes si la tabla está vacía, o limpiar semillas antiguas
        # que tenían fármacos/diagnósticos precargados antes de la atención del Médico de Turno.
        cursor.execute("SELECT COUNT(*) as c FROM urgencia_flujo_pacientes")
        total_flujo = cursor.fetchone()["c"]
        cursor.execute("""
            SELECT COUNT(*) as c FROM urgencia_flujo_pacientes
            WHERE indicaciones_enfermeria_json LIKE '%"ORD-101"%'
               OR indicaciones_enfermeria_json LIKE '%"ORD-201"%'
               OR indicaciones_enfermeria_json LIKE '%"ORD-301"%'
               OR indicaciones_enfermeria_json LIKE '%"ORD-401"%'
               OR indicaciones_enfermeria_json LIKE '%Protocolo Triage%'
        """)
        semillas_antiguas = cursor.fetchone()["c"]
        if total_flujo == 0 or semillas_antiguas > 0:
            _sembrar_flujo_inicial_boxes(cursor)
            conn.commit()

        cursor.execute("SELECT COUNT(*) as c FROM urgencia_cola_triage")
        if cursor.fetchone()["c"] == 0:
            _sembrar_cola_inicial_triage(cursor)
            conn.commit()

    _BOXES_INICIALIZADOS = True


def _sembrar_flujo_inicial_boxes(cursor: sqlite3.Cursor):
    """
    Siembra pacientes reales existentes en `pacientes_biblioteca` dentro del flujo post-Triage en Boxes.
    Importante: Los casos precargados NO incluyen fármacos dados, diagnósticos confirmados ni
    procedimientos indicados; solo signos vitales, motivo, anamnesis de Triage y sospechas clínicas,
    ya que únicamente el Médico de Turno diagnostica y prescribe.
    """
    ahora = time.time()
    hoy_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    semillas = [
        {
            "rut": "17.842.109-4",
            "box": 1,
            "minutos_en_box": 68,  # ROJO (> 60 min)
            "categoria_esi": "C2 - Alta Complejidad",
            "motivo_triage": "Dolor en fosa ilíaca derecha y fiebre 38.3°C (Sospecha de apendicitis aguda)",
            "anamnesis_triage": "Paciente femenina de 28 años ingresa desde Triage por dolor abdominal migratorio a fosa ilíaca derecha con signo de Blumberg positivo y fiebre cuantificada en 38.3°C. Sospecha clínica de abdomen agudo apendicular.",
            "signos_vitales": {"PA": "124/78 mmHg", "FC": "98 lpm", "FR": "20 rpm", "T": "38.3 °C", "SatO2": "98%", "EVA": "8/10"},
            "atendido_por_medico": 0,
            "estado_flujo": "en_box_esperando_medico",
            "notas_medico": "",
            "diagnosticos": [
                {"termino_original": "Sospecha de apendicitis aguda", "termino_preferido": "Apendicitis aguda (Sospecha Triage)", "concept_id": "85189001", "tipo": "sospecha"},
                {"termino_original": "Dolor en fosa ilíaca derecha", "termino_preferido": "Dolor de la fosa ilíaca derecha", "concept_id": "289816006", "tipo": "sintoma"},
                {"termino_original": "Fiebre", "termino_preferido": "Fiebre", "concept_id": "386661006", "tipo": "sintoma"}
            ],
            "procedimientos": [],
            "indicaciones": []
        },
        {
            "rut": "12.654.891-K",
            "box": 2,
            "minutos_en_box": 39,  # AMARILLO (> 30 min)
            "categoria_esi": "C2 - Emergencia Cardiovascular",
            "motivo_triage": "Dolor torácico opresivo irradiado a brazo izquierdo (Sospecha de síndrome coronario agudo)",
            "anamnesis_triage": "Paciente masculino de 64 años hipertenso, inicia dolor retroesternal opresivo en reposo hace 45 minutos asociado a diaforesis fría. Sospecha de evento coronario agudo; pendiente evaluación médica e indicación de estudios.",
            "signos_vitales": {"PA": "165/95 mmHg", "FC": "94 lpm", "FR": "22 rpm", "T": "36.7 °C", "SatO2": "94%", "EVA": "9/10"},
            "atendido_por_medico": 0,
            "estado_flujo": "en_box_esperando_medico",
            "notas_medico": "",
            "diagnosticos": [
                {"termino_original": "Sospecha de síndrome coronario agudo", "termino_preferido": "Síndrome coronario agudo (Sospecha Triage)", "concept_id": "394659003", "tipo": "sospecha"},
                {"termino_original": "Dolor torácico opresivo", "termino_preferido": "Dolor torácico", "concept_id": "29857009", "tipo": "sintoma"}
            ],
            "procedimientos": [],
            "indicaciones": []
        },
        {
            "rut": "15.421.987-3",
            "box": 5,
            "minutos_en_box": 14,  # VERDE (< 30 min)
            "categoria_esi": "C3 - Urgencia Metabólica",
            "motivo_triage": "HGT capilar elevada 420 mg/dL, polidipsia y poliuria (Sospecha de descompensación hiperglicémica)",
            "anamnesis_triage": "Paciente femenina diabética tipo 2 con cuadro de 3 días de poliuria, polidipsia, decaimiento y control de HGT capilar en Triage de 420 mg/dL. En espera de evaluación médica.",
            "signos_vitales": {"PA": "132/82 mmHg", "FC": "90 lpm", "FR": "19 rpm", "T": "36.8 °C", "SatO2": "97%", "EVA": "3/10"},
            "atendido_por_medico": 0,
            "estado_flujo": "en_box_esperando_medico",
            "notas_medico": "",
            "diagnosticos": [
                {"termino_original": "Sospecha de descompensación hiperglicémica", "termino_preferido": "Hiperglucemia (Sospecha Triage)", "concept_id": "80394007", "tipo": "sospecha"},
                {"termino_original": "Polidipsia y signos clínicos de deshidratación", "termino_preferido": "Deshidratación", "concept_id": "34095006", "tipo": "sintoma"}
            ],
            "procedimientos": [],
            "indicaciones": []
        },
        {
            "rut": "19.876.543-2",
            "box": 6,
            "minutos_en_box": 21,  # VERDE (< 30 min)
            "categoria_esi": "C3 - Urgencia Respiratoria",
            "motivo_triage": "Odinofagia intensa, fiebre 38.5°C y malestar general (Sospecha de amigdalitis aguda)",
            "anamnesis_triage": "Cuadro de 48 horas de dolor faríngeo febril intenso que dificulta la deglución y decaimiento general. Signos vitales controlados en Triage; espera diagnóstico y conducta médica.",
            "signos_vitales": {"PA": "118/74 mmHg", "FC": "86 lpm", "FR": "18 rpm", "T": "38.5 °C", "SatO2": "99%", "EVA": "6/10"},
            "atendido_por_medico": 0,
            "estado_flujo": "en_box_esperando_medico",
            "notas_medico": "",
            "diagnosticos": [
                {"termino_original": "Sospecha de faringoamigdalitis aguda", "termino_preferido": "Faringitis aguda (Sospecha Triage)", "concept_id": "363746003", "tipo": "sospecha"},
                {"termino_original": "Odinofagia", "termino_preferido": "Dolor al tragar", "concept_id": "30233002", "tipo": "sintoma"}
            ],
            "procedimientos": [],
            "indicaciones": []
        }
    ]

    for idx, s in enumerate(semillas, start=1):
        rk = limpiar_rut_clave(s["rut"])
        cursor.execute("SELECT * FROM pacientes_biblioteca WHERE identificador = ?", (s["rut"],))
        row_p = cursor.fetchone()
        if not row_p:
            continue
        p = dict(row_p)
        ts_box = ahora - (s["minutos_en_box"] * 60)
        ts_urg = ts_box - 300

        cursor.execute("""
            INSERT OR REPLACE INTO urgencia_flujo_pacientes (
                id, paciente_id, rut_clean, identificador, nombre_completo, edad, sexo, prevision,
                alergias_json, patologias_cronicas_json, medicamentos_habituales_json,
                categoria_esi, motivo_triage, anamnesis_triage, signos_vitales_json,
                diagnosticos_snomed_json, procedimientos_snomed_json, indicaciones_enfermeria_json,
                notas_medico, medico_tratante, notas_enfermeria,
                box_asignado, atendido_por_medico, estado_flujo, orden_llegada,
                timestamp_ingreso_urgencia, timestamp_ingreso_box, fecha_hora_ingreso, activo_en_turno
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        """, (
            f"URG-{rk}",
            p["id"],
            rk,
            p["identificador"],
            p["nombre_completo"],
            "35 años",
            p["sexo"],
            p["prevision"],
            p["alergias_json"],
            p["antecedentes_morbidos_json"],
            p["medicamentos_habituales_json"],
            s["categoria_esi"],
            s["motivo_triage"],
            s["anamnesis_triage"],
            json.dumps(s["signos_vitales"], ensure_ascii=False),
            json.dumps(s["diagnosticos"], ensure_ascii=False),
            json.dumps(s["procedimientos"], ensure_ascii=False),
            json.dumps(s["indicaciones"], ensure_ascii=False),
            s["notas_medico"],
            "En espera de Médico de Turno",
            "",
            s["box"],
            s["atendido_por_medico"],
            s["estado_flujo"],
            idx,
            ts_urg,
            ts_box,
            hoy_str
        ))


def _sembrar_cola_inicial_triage(cursor: sqlite3.Cursor):
    """Siembra 3 pacientes recientemente registrados en Admisión con N° de Llegada esperando Triage."""
    ruts_en_box = {"178421094", "12654891K", "154219873", "198765432"}
    cursor.execute("SELECT * FROM pacientes_biblioteca ORDER BY id ASC LIMIT 12")
    filas = [dict(r) for r in cursor.fetchall()]
    ahora = time.time()
    hoy_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    notas_demo = [
        "Ingreso por ventanilla de Urgencias · Consulta por cuadro respiratorio agudo.",
        "Ingreso por Admisión · Trae derivación de SAPU, acompañante desconoce algunos fármacos.",
        "Ingreso por ventanilla · Dolor lumbar de inicio reciente, pendiente evaluación en Triage."
    ]
    num = 0
    for p in filas:
        rk = limpiar_rut_clave(p["identificador"])
        if rk in ruts_en_box:
            continue
        num += 1
        ts = ahora - ((4 - num) * 240)
        cursor.execute("""
            INSERT INTO urgencia_cola_triage (
                id, numero_llegada, paciente_id, rut_clean, identificador, nombre_completo,
                edad, sexo, prevision, alergias_json, patologias_cronicas_json, medicamentos_habituales_json,
                notas_admision, estado, fecha_hora_registro, timestamp_llegada, timestamp_estado
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'esperando_triage', ?, ?, ?)
        """, (
            f"TRI-{num:03d}-{rk}",
            num,
            p["id"],
            rk,
            p["identificador"],
            p["nombre_completo"],
            f"{p.get('edad', '')} años" if p.get("edad") else "",
            p.get("sexo", ""),
            p.get("prevision", "FONASA"),
            p.get("alergias_json", "[]"),
            p.get("antecedentes_morbidos_json", "[]"),
            p.get("medicamentos_habituales_json", "[]"),
            notas_demo[(num - 1) % len(notas_demo)],
            hoy_str,
            ts,
            ts
        ))
        if num >= 3:
            break


def _buscar_box_disponible(cursor: sqlite3.Cursor) -> Optional[int]:
    """Encuentra el primer box libre entre el Box 1 y el Box 8."""
    cursor.execute("""
        SELECT box_asignado FROM urgencia_flujo_pacientes
        WHERE activo_en_turno = 1 AND box_asignado IS NOT NULL
    """)
    ocupados = {int(r["box_asignado"]) for r in cursor.fetchall() if r["box_asignado"]}
    for b in range(1, TOTAL_BOXES + 1):
        if b not in ocupados:
            return b
    return None


def ingresar_paciente_desde_triage_a_box(
    datos: Dict[str, Any],
    actor: Optional[Dict[str, Any]] = None,
    justificacion: str = ""
) -> Dict[str, Any]:
    """
    Registra o actualiza a un paciente que acaba de pasar por Triage y lo asigna
    AUTOMÁTICAMENTE a uno de los 8 boxes disponibles (o a la lista de espera en orden de llegada si los 8 están llenos).
    Detecta y audita si hubo saltos en la cola de llegada de Triage.
    """
    inicializar_tablas_boxes()
    inicializar_tabla_auditoria()
    paciente_id_raw = str(datos.get("paciente_id") or datos.get("identificador") or "").strip()
    if not paciente_id_raw:
        raise ValueError("Se requiere identificar al paciente (RUT o ID) para asignarlo a un Box.")

    hoja = obtener_hoja_vida_paciente(paciente_id_raw)
    if not hoja:
        raise ValueError(f"No se encontró el paciente '{paciente_id_raw}' en la Biblioteca.")

    rk = limpiar_rut_clave(hoja["identificador"])
    ahora = time.time()
    hoy_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    justif_final = str(justificacion or datos.get("justificacion") or "").strip()

    categoria_esi = str(datos.get("categoria_esi") or "C3 - Urgencia Mediana").strip()
    motivo = str(datos.get("motivo_consulta") or datos.get("motivo_triage") or "Consulta de urgencia").strip()
    anamnesis = str(datos.get("anamnesis") or datos.get("anamnesis_triage") or "").strip()
    signos_vitales = datos.get("signos_vitales") if isinstance(datos.get("signos_vitales"), dict) else {
        "PA": "125/80 mmHg", "FC": "84 lpm", "FR": "18 rpm", "T": "36.8 °C", "SatO2": "98%", "EVA": "5/10"
    }
    raw_diags = datos.get("diagnosticos") if isinstance(datos.get("diagnosticos"), list) else []
    diagnosticos = []
    for d in raw_diags:
        if not isinstance(d, dict):
            continue
        item = dict(d)
        # Triage solo registra síntomas, hallazgos o sospechas clínicas; únicamente el Médico diagnostica.
        if item.get("tipo", "diagnostico") == "diagnostico":
            item["tipo"] = "sospecha"
        diagnosticos.append(item)
    procedimientos = []
    # Solo el Médico de Turno prescribe sueros/fármacos o pide procedimientos/exámenes; Triage no crea órdenes.
    indicaciones_iniciales = []

    box_forzado = datos.get("box_numero")
    saltos_info: Dict[str, Any] = {"salto_detectado": False, "cantidad_saltados": 0, "tickets_saltados": [], "resumen_saltados": ""}
    salto_detectado = False

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM urgencia_flujo_pacientes WHERE rut_clean = ?", (rk,))
        existente = cursor.fetchone()

        # Buscar si el paciente tenía N° de Llegada asignado en la cola de admisión/triage
        cursor.execute(
            "SELECT numero_llegada FROM urgencia_cola_triage WHERE rut_clean = ? AND estado = 'esperando_triage' ORDER BY timestamp_llegada DESC LIMIT 1",
            (rk,)
        )
        row_cola = cursor.fetchone()
        num_llegada_cola = int(row_cola["numero_llegada"]) if row_cola else None

        # Evaluar antes de marcar 'completado' si había pacientes previos esperando en Triage
        desplazado_por_forzado = None
        if not (existente and existente["box_asignado"] and not box_forzado):
            saltos_info = verificar_saltos_cola_triage(cursor, num_llegada_cola, rk)
            salto_detectado = bool(saltos_info.get("salto_detectado"))

        if existente and existente["box_asignado"] and not box_forzado:
            box_destino = int(existente["box_asignado"])
            ts_box = float(existente["timestamp_ingreso_box"] or ahora)
            ts_urg = float(existente["timestamp_ingreso_urgencia"] or ahora)
            orden_lleg = num_llegada_cola or int(existente["orden_llegada"] or 1)
            # Preservar indicaciones previas solo si el Médico ya las había indicado antes
            try:
                ind_prev = json.loads(existente["indicaciones_enfermeria_json"] or "[]")
            except Exception:
                ind_prev = []
            if ind_prev:
                indicaciones_iniciales = ind_prev
        else:
            cursor.execute("SELECT COALESCE(MAX(orden_llegada), 0) + 1 AS sig FROM urgencia_flujo_pacientes")
            orden_lleg = num_llegada_cola or int(cursor.fetchone()["sig"])
            ts_urg = ahora
            if box_forzado and 1 <= int(box_forzado) <= TOTAL_BOXES:
                box_destino = int(box_forzado)
                cursor.execute(
                    "SELECT rut_clean, identificador, nombre_completo, timestamp_ingreso_box FROM urgencia_flujo_pacientes WHERE box_asignado = ? AND activo_en_turno = 1 AND rut_clean != ?",
                    (box_destino, rk)
                )
                desplazado_por_forzado = cursor.fetchone()
                # Si otro paciente tenía ese box, dejarlo en espera
                cursor.execute(
                    "UPDATE urgencia_flujo_pacientes SET box_asignado = NULL, estado_flujo = 'en_cola_box' WHERE box_asignado = ? AND rut_clean != ?",
                    (box_destino, rk)
                )
            else:
                box_destino = _buscar_box_disponible(cursor)
            ts_box = ahora if box_destino else None

        # Marcar como completado en cola de triage si estaba esperando
        cursor.execute(
            "UPDATE urgencia_cola_triage SET estado = 'completado', timestamp_estado = ? WHERE rut_clean = ? AND estado = 'esperando_triage'",
            (ahora, rk)
        )

        estado_flujo = "en_box_esperando_medico" if box_destino else "en_cola_box"

        cursor.execute("""
            INSERT INTO urgencia_flujo_pacientes (
                id, paciente_id, rut_clean, identificador, nombre_completo, edad, sexo, prevision,
                alergias_json, patologias_cronicas_json, medicamentos_habituales_json,
                categoria_esi, motivo_triage, anamnesis_triage, signos_vitales_json,
                diagnosticos_snomed_json, procedimientos_snomed_json, indicaciones_enfermeria_json,
                notas_medico, medico_tratante, notas_enfermeria,
                box_asignado, atendido_por_medico, estado_flujo, orden_llegada,
                timestamp_ingreso_urgencia, timestamp_ingreso_box, fecha_hora_ingreso, activo_en_turno
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, 1)
            ON CONFLICT(rut_clean) DO UPDATE SET
                identificador = excluded.identificador,
                nombre_completo = excluded.nombre_completo,
                alergias_json = excluded.alergias_json,
                patologias_cronicas_json = excluded.patologias_cronicas_json,
                medicamentos_habituales_json = excluded.medicamentos_habituales_json,
                categoria_esi = excluded.categoria_esi,
                motivo_triage = excluded.motivo_triage,
                anamnesis_triage = excluded.anamnesis_triage,
                signos_vitales_json = excluded.signos_vitales_json,
                diagnosticos_snomed_json = excluded.diagnosticos_snomed_json,
                procedimientos_snomed_json = excluded.procedimientos_snomed_json,
                indicaciones_enfermeria_json = excluded.indicaciones_enfermeria_json,
                box_asignado = excluded.box_asignado,
                estado_flujo = excluded.estado_flujo,
                timestamp_ingreso_box = COALESCE(urgencia_flujo_pacientes.timestamp_ingreso_box, excluded.timestamp_ingreso_box),
                activo_en_turno = 1
        """, (
            f"URG-{rk}",
            hoja["id"],
            rk,
            hoja["identificador"],
            hoja["nombre_completo"],
            f"{hoja.get('edad', '')} años",
            hoja["sexo"],
            hoja["prevision"],
            json.dumps(hoja.get("alergias", []), ensure_ascii=False),
            json.dumps(hoja.get("antecedentes_morbidos", []), ensure_ascii=False),
            json.dumps(hoja.get("medicamentos_habituales", []), ensure_ascii=False),
            categoria_esi,
            motivo,
            anamnesis,
            json.dumps(signos_vitales, ensure_ascii=False),
            json.dumps(diagnosticos, ensure_ascii=False),
            json.dumps(procedimientos, ensure_ascii=False),
            json.dumps(indicaciones_iniciales, ensure_ascii=False),
            "",
            "En espera de Médico de Turno",
            "",
            box_destino,
            estado_flujo,
            orden_lleg,
            ts_urg,
            ts_box,
            hoy_str
        ))

        if salto_detectado:
            resumen_ev = (
                f"SALTO DE FILA EN TRIAGE: Se atendió e ingresó a {f'Box {box_destino}' if box_destino else 'Lista de Espera'} "
                f"a {hoja['nombre_completo']} (Ticket #{num_llegada_cola or 'S/N'}) teniendo por delante {saltos_info['cantidad_saltados']} "
                f"paciente(s) esperando: {saltos_info['resumen_saltados']}"
            )
            registrar_evento_auditoria(
                actor=actor,
                modulo="triage",
                tipo_evento="ATENCION_TRIAGE_SALTANDO_FILA",
                severidad="alerta",
                alerta_favoritismo=True,
                paciente_id=hoja["id"],
                rut_clean=rk,
                identificador=hoja["identificador"],
                nombre_paciente=hoja["nombre_completo"],
                ticket_origen=num_llegada_cola,
                box_destino=box_destino,
                resumen=resumen_ev,
                detalle_antes={
                    "tickets_pendientes_anteriores": saltos_info["tickets_saltados"],
                    "estado_previo": existente["estado_flujo"] if existente else "esperando_triage"
                },
                detalle_despues={
                    "ticket_atendido": num_llegada_cola,
                    "orden_llegada": orden_lleg,
                    "box_destino": box_destino,
                    "categoria_esi": categoria_esi,
                    "motivo": motivo,
                    "signos_vitales": signos_vitales
                },
                justificacion=justif_final or "Sin justificación registrada por el usuario de Triage",
                cursor=cursor
            )
        else:
            registrar_evento_auditoria(
                actor=actor,
                modulo="triage",
                tipo_evento="ATENCION_TRIAGE_BOX",
                severidad="info",
                alerta_favoritismo=False,
                paciente_id=hoja["id"],
                rut_clean=rk,
                identificador=hoja["identificador"],
                nombre_paciente=hoja["nombre_completo"],
                ticket_origen=num_llegada_cola,
                box_destino=box_destino,
                resumen=(
                    f"Triage completado ({categoria_esi}): {hoja['nombre_completo']} pasó a "
                    f"{f'Box {box_destino}' if box_destino else 'Sala de Espera de Boxes'} (Ticket #{num_llegada_cola or orden_lleg})."
                ),
                detalle_antes={
                    "estado_previo": existente["estado_flujo"] if existente else "esperando_triage"
                },
                detalle_despues={
                    "categoria_esi": categoria_esi,
                    "motivo": motivo,
                    "signos_vitales": signos_vitales,
                    "box_destino": box_destino,
                    "sospechas_snomed": diagnosticos
                },
                justificacion=justif_final,
                cursor=cursor
            )

        if desplazado_por_forzado:
            registrar_evento_auditoria(
                actor=actor,
                modulo="triage",
                tipo_evento="ENVIO_A_SALA_ESPERA",
                severidad="alerta",
                alerta_favoritismo=True,
                rut_clean=desplazado_por_forzado["rut_clean"],
                identificador=desplazado_por_forzado["identificador"],
                nombre_paciente=desplazado_por_forzado["nombre_completo"],
                box_origen=box_destino,
                box_destino=0,
                resumen=f"{desplazado_por_forzado['nombre_completo']} fue desplazado de Box {box_destino} a Sala de Espera al asignar box forzado a {hoja['nombre_completo']}.",
                detalle_antes={"box_asignado": box_destino},
                detalle_despues={"box_asignado": None, "estado_flujo": "en_cola_box"},
                justificacion=justif_final,
                cursor=cursor
            )

        conn.commit()

    # Sincronizar también en la hoja de vida del paciente (solo ficha Triage, sin fármacos ni procedimientos indicados)
    agregar_atencion_paciente(hoja["id"], {
        "fecha_hora": hoy_str,
        "tipo_atencion": f"Triage Urgencia · {f'Box {box_destino}' if box_destino else 'Cola de Espera'}",
        "medico_tratante": "Enfermería Triage (En espera de Médico)",
        "especialidad": "Triage Urgencias",
        "motivo_consulta": motivo,
        "anamnesis": anamnesis,
        "signos_vitales": signos_vitales,
        "diagnosticos": diagnosticos,
        "procedimientos": [],
        "medicamentos": [],
        "indicaciones": f"Categorización {categoria_esi}. Asignado a {'Box ' + str(box_destino) if box_destino else 'Lista de Espera'} para evaluación médica.",
        "destino": f"Box {box_destino}" if box_destino else "Sala de espera de Boxes"
    })

    return {
        "ok": True,
        "box_asignado": box_destino,
        "alerta_salto_cola": salto_detectado,
        "saltos_cola": saltos_info,
        "mensaje": (
            f"✓ Paciente {hoja['nombre_completo']} ({hoja['identificador']}) asignado automáticamente al Box {box_destino}."
            if box_destino
            else f"Los 8 Boxes están ocupados. {hoja['nombre_completo']} quedó en la Lista de Espera por orden de llegada."
        ),
        "estado_general": obtener_estado_completo_boxes()
    }


def mover_paciente_box(
    identificador_o_id: str,
    nuevo_box: Optional[int],
    actor: Optional[Dict[str, Any]] = None,
    justificacion: str = ""
) -> Dict[str, Any]:
    """
    Permite al Médico de Turno o Administrador mover un paciente a cualquiera de los 8 boxes
    (intercambiando si estaba ocupado o liberando el box si nuevo_box es None/0).
    Registra auditoría estricta de movimientos, intercambios, desplazamientos y reinicios de reloj de espera.
    """
    inicializar_tablas_boxes()
    inicializar_tabla_auditoria()
    rk = limpiar_rut_clave(identificador_o_id)
    ahora = time.time()
    justif_final = str(justificacion or "").strip()

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        if rk:
            cursor.execute("SELECT * FROM urgencia_flujo_pacientes WHERE rut_clean = ? OR id = ? OR paciente_id = ?", (rk, identificador_o_id, identificador_o_id))
        else:
            cursor.execute("SELECT * FROM urgencia_flujo_pacientes WHERE id = ? OR paciente_id = ?", (identificador_o_id, identificador_o_id))
        fila_pac = cursor.fetchone()
        if not fila_pac:
            raise ValueError("No se encontró el paciente en la lista activa de urgencias.")

        rk_target = fila_pac["rut_clean"]
        box_anterior = fila_pac["box_asignado"]
        estado_anterior = fila_pac["estado_flujo"]
        ts_box_anterior = fila_pac["timestamp_ingreso_box"]
        orden_llegada_pac = int(fila_pac["orden_llegada"] or 0)
        segs_previos = int(max(0, ahora - float(ts_box_anterior))) if ts_box_anterior else None

        if not nuevo_box or int(nuevo_box) <= 0:
            # Enviar de vuelta a sala de espera / liberar box (resetea reloj de Box)
            cursor.execute("""
                UPDATE urgencia_flujo_pacientes
                SET box_asignado = NULL,
                    estado_flujo = 'en_cola_box',
                    timestamp_ingreso_box = NULL
                WHERE rut_clean = ?
            """, (rk_target,))

            hubo_reloj_previo = ts_box_anterior is not None
            mins_prev = (segs_previos // 60) if segs_previos is not None else 0
            secs_rest = (segs_previos % 60) if segs_previos is not None else 0
            tipo_ev = "REINICIO_TIEMPO_BOX" if hubo_reloj_previo else "ENVIO_A_SALA_ESPERA"
            sev_ev = "critica" if (segs_previos is not None and segs_previos >= 60) else "alerta"

            registrar_evento_auditoria(
                actor=actor,
                modulo="medico",
                tipo_evento=tipo_ev,
                severidad=sev_ev,
                alerta_favoritismo=True,
                paciente_id=fila_pac["paciente_id"],
                rut_clean=rk_target,
                identificador=fila_pac["identificador"],
                nombre_paciente=fila_pac["nombre_completo"],
                ticket_origen=orden_llegada_pac or None,
                box_origen=int(box_anterior) if box_anterior else None,
                box_destino=0,
                tiempo_espera_previo_seg=segs_previos,
                resumen=(
                    f"REINICIO DE TIEMPO Y SALIDA DE BOX: {fila_pac['nombre_completo']} salió de Box {box_anterior or '-'} "
                    f"hacia Sala de Espera (llevaba {mins_prev}m {secs_rest:02d}s acumulados; contador reiniciado a NULL)."
                ),
                detalle_antes={
                    "box_asignado": box_anterior,
                    "estado_flujo": estado_anterior,
                    "timestamp_ingreso_box": ts_box_anterior,
                    "tiempo_acumulado_box_seg": segs_previos
                },
                detalle_despues={
                    "box_asignado": None,
                    "estado_flujo": "en_cola_box",
                    "timestamp_ingreso_box": None
                },
                justificacion=justif_final or "Sin justificación registrada al retirar de Box",
                cursor=cursor
            )

            conn.commit()
            return {
                "ok": True,
                "reinicio_tiempo": True,
                "tiempo_previo_seg": segs_previos,
                "mensaje": f"Paciente {fila_pac['nombre_completo']} movido a Sala de Espera (Box {box_anterior} liberado).",
                "estado_general": obtener_estado_completo_boxes()
            }

        box_num = int(nuevo_box)
        if box_num < 1 or box_num > TOTAL_BOXES:
            raise ValueError(f"El número de Box debe estar entre 1 y {TOTAL_BOXES}.")

        # Verificar si el box destino está ocupado por otro paciente
        cursor.execute(
            "SELECT * FROM urgencia_flujo_pacientes WHERE box_asignado = ? AND activo_en_turno = 1 AND rut_clean != ?",
            (box_num, rk_target)
        )
        ocupante = cursor.fetchone()
        if ocupante:
            # Si el paciente origen tenía un box, intercambiarlos; si venía de la cola, el ocupante pasa a la cola
            cursor.execute("""
                UPDATE urgencia_flujo_pacientes
                SET box_asignado = ?,
                    estado_flujo = CASE WHEN ? IS NULL THEN 'en_cola_box' ELSE estado_flujo END
                WHERE rut_clean = ?
            """, (box_anterior, box_anterior, ocupante["rut_clean"]))

        # Detectar si venía desde Sala de Espera saltando a otros pacientes en espera de Box
        pacientes_antes_en_cola = []
        if box_anterior is None and orden_llegada_pac > 0:
            cursor.execute("""
                SELECT rut_clean, identificador, nombre_completo, orden_llegada
                FROM urgencia_flujo_pacientes
                WHERE activo_en_turno = 1 AND box_asignado IS NULL AND estado_flujo = 'en_cola_box'
                  AND rut_clean != ? AND orden_llegada < ?
                ORDER BY orden_llegada ASC
            """, (rk_target, orden_llegada_pac))
            pacientes_antes_en_cola = [dict(r) for r in cursor.fetchall()]

        nuevo_ts = fila_pac["timestamp_ingreso_box"] or ahora
        nuevo_estado = fila_pac["estado_flujo"]
        if nuevo_estado == "en_cola_box":
            nuevo_estado = "en_box_esperando_medico"

        cursor.execute("""
            UPDATE urgencia_flujo_pacientes
            SET box_asignado = ?,
                estado_flujo = ?,
                timestamp_ingreso_box = ?
            WHERE rut_clean = ?
        """, (box_num, nuevo_estado, nuevo_ts, rk_target))

        es_desplazamiento_a_cola = bool(ocupante and box_anterior is None)
        es_intercambio = bool(ocupante and box_anterior is not None)
        hubo_salto_espera_box = len(pacientes_antes_en_cola) > 0
        alerta_fav = es_desplazamiento_a_cola or es_intercambio or hubo_salto_espera_box
        tipo_ev = "INTERCAMBIO_BOX" if ocupante else ("ASIGNACION_BOX" if box_anterior is None else "MOVIMIENTO_BOX")
        sev_ev = "critica" if es_desplazamiento_a_cola else ("alerta" if alerta_fav else "info")

        partes_resumen = [
            f"{fila_pac['nombre_completo']} ({fila_pac['identificador']}) movido de "
            f"{f'Box {box_anterior}' if box_anterior else 'Sala de Espera'} -> Box {box_num}"
        ]
        if es_intercambio:
            partes_resumen.append(f"intercambiado con {ocupante['nombre_completo']} (pasó a Box {box_anterior})")
        elif es_desplazamiento_a_cola:
            partes_resumen.append(f"DESPLAZÓ a {ocupante['nombre_completo']} desde Box {box_num} hacia Sala de Espera")
        if hubo_salto_espera_box:
            nombres_salto = ", ".join(f"#{x['orden_llegada']} {x['nombre_completo']}" for x in pacientes_antes_en_cola[:4])
            partes_resumen.append(f"adelantando a {len(pacientes_antes_en_cola)} paciente(s) previo(s) en Sala de Espera: {nombres_salto}")

        registrar_evento_auditoria(
            actor=actor,
            modulo="medico",
            tipo_evento=tipo_ev,
            severidad=sev_ev,
            alerta_favoritismo=alerta_fav,
            paciente_id=fila_pac["paciente_id"],
            rut_clean=rk_target,
            identificador=fila_pac["identificador"],
            nombre_paciente=fila_pac["nombre_completo"],
            ticket_origen=orden_llegada_pac or None,
            box_origen=int(box_anterior) if box_anterior else 0,
            box_destino=box_num,
            tiempo_espera_previo_seg=segs_previos,
            resumen=" · ".join(partes_resumen),
            detalle_antes={
                "box_asignado": box_anterior,
                "estado_flujo": estado_anterior,
                "ocupante_previo_box_destino": (
                    {
                        "nombre": ocupante["nombre_completo"],
                        "identificador": ocupante["identificador"],
                        "orden_llegada": ocupante["orden_llegada"]
                    } if ocupante else None
                ),
                "esperando_antes_en_cola": pacientes_antes_en_cola
            },
            detalle_despues={
                "box_asignado": box_num,
                "estado_flujo": nuevo_estado,
                "nuevo_box_ocupante_anterior": box_anterior if es_intercambio else ("Sala de Espera" if ocupante else None)
            },
            justificacion=justif_final or ("Movimiento manual en mapa de Boxes" if not alerta_fav else "Sin justificación registrada"),
            cursor=cursor
        )

        conn.commit()

    return {
        "ok": True,
        "mensaje": f"✓ Paciente {fila_pac['nombre_completo']} asignado a Box {box_num}.",
        "estado_general": obtener_estado_completo_boxes()
    }


def _construir_resumen_ficha_atencion(
    ordenes_actuales: List[Dict[str, Any]],
    procs_base: Optional[List[Dict[str, Any]]] = None,
    receta_actual: Optional[List[Dict[str, Any]]] = None,
) -> tuple:
    """Unifica procedimientos/exámenes ejecutados y fármacos administrados vs receta ambulatoria."""
    procs_ficha: List[Dict[str, Any]] = []
    mapa_por_desc: Dict[str, Dict[str, Any]] = {}

    for o in ordenes_actuales or []:
        cat = str(o.get("categoria") or "").lower()
        if cat in ("examen", "toma_muestra", "procedimiento"):
            desc = str(o.get("descripcion") or "").strip()
            item_p = {
                "termino_original": desc,
                "termino_preferido": desc,
                "concept_id": str(o.get("codigo_snomed") or ""),
                "tipo": cat,
                "categoria": cat,
                "estado": o.get("estado") or "pendiente",
                "realizado_por": o.get("realizado_por") or "",
                "hora_realizado": o.get("hora_realizado") or "",
            }
            procs_ficha.append(item_p)
            mapa_por_desc[desc.lower()] = item_p

    for pb in procs_base or []:
        if not isinstance(pb, dict):
            continue
        desc = str(pb.get("termino_preferido") or pb.get("termino_original") or "").strip()
        if desc and desc.lower() not in mapa_por_desc:
            procs_ficha.append(pb)

    meds_ficha: List[Dict[str, Any]] = []
    for o in ordenes_actuales or []:
        cat = str(o.get("categoria") or "").lower()
        if cat in ("farmaco", "suero"):
            meds_ficha.append({
                "farmaco": o.get("descripcion", ""),
                "dosis": o.get("dosis_via", ""),
                "via": cat,
                "tipo_prescripcion": "administrado_box",
                "estado": o.get("estado") or "pendiente",
                "realizado_por": o.get("realizado_por") or "",
                "hora_realizado": o.get("hora_realizado") or "",
            })

    for rec in receta_actual or []:
        if not isinstance(rec, dict):
            continue
        meds_ficha.append({
            "farmaco": rec.get("farmaco", ""),
            "dosis": rec.get("dosis", ""),
            "via": rec.get("via", "Oral (VO)"),
            "frecuencia": rec.get("frecuencia", ""),
            "duracion": rec.get("duracion", ""),
            "indicaciones": rec.get("indicaciones", ""),
            "tipo_prescripcion": "receta_ambulatoria",
            "estado": "recetado",
        })

    return procs_ficha, meds_ficha


def registrar_evaluacion_medica_box(
    datos: Dict[str, Any],
    actor: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Guarda el diagnóstico médico (con SNOMED CT), notas clínicas y las prescripciones
    (sueros, fármacos y procedimientos) indicadas por el Médico de Turno en el Box,
    dejándolas listas para que Enfermería y TENS las visualicen y ejecuten.
    Registra auditoría detallada de diagnósticos, indicaciones y altas médicas.
    """
    inicializar_tablas_boxes()
    inicializar_tabla_auditoria()
    id_ref = str(datos.get("ficha_urgencia_id") or datos.get("paciente_id") or datos.get("identificador") or "").strip()
    box_num = datos.get("box_numero")

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        fila = None
        if id_ref:
            rk = limpiar_rut_clave(id_ref)
            cursor.execute(
                "SELECT * FROM urgencia_flujo_pacientes WHERE id = ? OR paciente_id = ? OR rut_clean = ?",
                (id_ref, id_ref, rk)
            )
            fila = cursor.fetchone()
        if not fila and box_num:
            cursor.execute(
                "SELECT * FROM urgencia_flujo_pacientes WHERE box_asignado = ? AND activo_en_turno = 1",
                (int(box_num),)
            )
            fila = cursor.fetchone()

        if not fila:
            raise ValueError("No se encontró el paciente en el Box seleccionado.")

        rk = fila["rut_clean"]
        hoy_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        medico = str(datos.get("medico_tratante") or (actor or {}).get("nombre_completo") or "Dra. Camila Morales (Médico de Turno)").strip()
        notas_med = str(datos.get("notas_medico") or fila["notas_medico"] or "").strip()
        justif_final = str(datos.get("justificacion") or "").strip()

        try:
            diags_previos = json.loads(fila["diagnosticos_snomed_json"] or "[]")
        except Exception:
            diags_previos = []

        # Diagnósticos y procedimientos SNOMED
        diags = datos.get("diagnosticos")
        if not isinstance(diags, list):
            diags = list(diags_previos)

        procs = datos.get("procedimientos")
        if not isinstance(procs, list):
            try:
                procs = json.loads(fila["procedimientos_snomed_json"] or "[]")
            except Exception:
                procs = []

        # Órdenes / Indicaciones para Enfermería y TENS
        try:
            ordenes_previas = json.loads(fila["indicaciones_enfermeria_json"] or "[]")
        except Exception:
            ordenes_previas = []
        ordenes_actuales = list(ordenes_previas)

        nuevas_ordenes_registradas = []
        nuevas_ordenes = datos.get("nuevas_indicaciones")
        if isinstance(nuevas_ordenes, list):
            for no in nuevas_ordenes:
                if not isinstance(no, dict):
                    continue
                desc = str(no.get("descripcion") or "").strip()
                if not desc:
                    continue
                cat_norm = str(no.get("categoria") or "farmaco").strip().lower()
                if cat_norm not in ("examen", "toma_muestra", "farmaco", "suero", "procedimiento"):
                    cat_norm = "farmaco"
                orden_obj = {
                    "id": f"ORD-{uuid.uuid4().hex[:6].upper()}",
                    "categoria": cat_norm,
                    "descripcion": desc,
                    "dosis_via": str(no.get("dosis_via") or "Según indicación").strip(),
                    "codigo_snomed": str(no.get("codigo_snomed") or "").strip(),
                    "estado": "pendiente",
                    "indicado_por": medico,
                    "hora_indicacion": hoy_str,
                    "realizado_por": "",
                    "hora_realizado": ""
                }
                ordenes_actuales.append(orden_obj)
                nuevas_ordenes_registradas.append(orden_obj)

        # Receta médica ambulatoria (para entregar receta al paciente)
        try:
            receta_previa = json.loads((fila["receta_medica_json"] if "receta_medica_json" in fila.keys() else "[]") or "[]")
        except Exception:
            receta_previa = []
        receta_actual = [] if datos.get("reemplazar_receta") else list(receta_previa)
        nuevas_recetas_reg = []
        recetas_entrada = datos.get("receta_medica") if isinstance(datos.get("receta_medica"), list) else datos.get("nuevas_recetas")
        if isinstance(recetas_entrada, list):
            vistos_rec = {
                (
                    str(r.get("farmaco", "")).strip().lower(),
                    str(r.get("dosis", "")).strip().lower(),
                    str(r.get("frecuencia", "")).strip().lower(),
                    str(r.get("duracion", "")).strip().lower(),
                )
                for r in receta_actual if isinstance(r, dict)
            }
            for rec in recetas_entrada:
                if not isinstance(rec, dict):
                    continue
                farm = str(rec.get("farmaco") or rec.get("descripcion") or "").strip()
                if not farm:
                    continue
                dosis_r = str(rec.get("dosis") or "Según indicación").strip()
                via_r = str(rec.get("via") or "Oral (VO)").strip()
                freq_r = str(rec.get("frecuencia") or "Según indicación").strip()
                dur_r = str(rec.get("duracion") or "Según indicación médica").strip()
                clave_r = (farm.lower(), dosis_r.lower(), freq_r.lower(), dur_r.lower())
                if clave_r in vistos_rec:
                    continue
                vistos_rec.add(clave_r)
                rec_obj = {
                    "id": str(rec.get("id") or f"REC-{uuid.uuid4().hex[:6].upper()}"),
                    "farmaco": farm,
                    "dosis": dosis_r,
                    "via": via_r,
                    "frecuencia": freq_r,
                    "duracion": dur_r,
                    "indicaciones": str(rec.get("indicaciones") or "").strip(),
                    "prescrito_por": str(rec.get("prescrito_por") or medico).strip(),
                    "hora_receta": str(rec.get("hora_receta") or hoy_str).strip(),
                }
                receta_actual.append(rec_obj)
                nuevas_recetas_reg.append(rec_obj)

        # Determinar si hay órdenes pendientes para enfermería
        pendientes = sum(1 for o in ordenes_actuales if o.get("estado") != "realizado")
        nuevo_estado = "en_box_tratamiento_enfermeria" if pendientes > 0 else "atendido_en_box"
        if datos.get("dar_alta"):
            nuevo_estado = "alta_medica"

        box_final = None if nuevo_estado == "alta_medica" else fila["box_asignado"]
        activo_final = 0 if nuevo_estado == "alta_medica" else 1

        cursor.execute("""
            UPDATE urgencia_flujo_pacientes
            SET diagnosticos_snomed_json = ?,
                procedimientos_snomed_json = ?,
                indicaciones_enfermeria_json = ?,
                receta_medica_json = ?,
                notas_medico = ?,
                medico_tratante = ?,
                atendido_por_medico = 1,
                estado_flujo = ?,
                box_asignado = ?,
                activo_en_turno = ?
            WHERE rut_clean = ?
        """, (
            json.dumps(diags, ensure_ascii=False),
            json.dumps(procs, ensure_ascii=False),
            json.dumps(ordenes_actuales, ensure_ascii=False),
            json.dumps(receta_actual, ensure_ascii=False),
            notas_med,
            medico,
            nuevo_estado,
            box_final,
            activo_final,
            rk
        ))

        segs_en_box = int(max(0, time.time() - float(fila["timestamp_ingreso_box"]))) if fila["timestamp_ingreso_box"] else None
        es_alta = bool(datos.get("dar_alta"))
        resumen_diags = ", ".join(d.get("termino_preferido") or d.get("termino_original", "") for d in diags if isinstance(d, dict)) or "Sin diagnósticos"
        resumen_ord = ", ".join(f"{o['categoria']}: {o['descripcion']} ({o['dosis_via']})" for o in nuevas_ordenes_registradas) or "Sin nuevas órdenes"
        resumen_rec = ", ".join(f"{r['farmaco']} {r['dosis']} {r['frecuencia']} {r['duracion']}" for r in nuevas_recetas_reg) or "Sin nueva receta"

        registrar_evento_auditoria(
            actor=actor,
            modulo="medico",
            tipo_evento="ALTA_MEDICA_BOX" if es_alta else "DIAGNOSTICO_Y_ORDENES_MEDICAS",
            severidad="info",
            alerta_favoritismo=False,
            paciente_id=fila["paciente_id"],
            rut_clean=rk,
            identificador=fila["identificador"],
            nombre_paciente=fila["nombre_completo"],
            ticket_origen=int(fila["orden_llegada"]) if fila["orden_llegada"] else None,
            box_origen=int(fila["box_asignado"]) if fila["box_asignado"] else None,
            box_destino=int(box_final) if box_final else (0 if es_alta else None),
            tiempo_espera_previo_seg=segs_en_box,
            resumen=(
                f"{'ALTA MÉDICA' if es_alta else 'Evaluación médica'} en Box {fila['box_asignado'] or '-'}: {fila['nombre_completo']} · "
                f"Dx: [{resumen_diags}] · Órdenes Enf.: [{resumen_ord}] · Receta: [{resumen_rec}]"
            ),
            detalle_antes={
                "estado_flujo": fila["estado_flujo"],
                "diagnosticos": diags_previos,
                "total_ordenes_previas": len(ordenes_previas),
                "total_recetas_previas": len(receta_previa),
                "notas_medico": fila["notas_medico"]
            },
            detalle_despues={
                "estado_flujo": nuevo_estado,
                "diagnosticos": diags,
                "nuevas_indicaciones": nuevas_ordenes_registradas,
                "nuevas_recetas": nuevas_recetas_reg,
                "total_ordenes_final": len(ordenes_actuales),
                "total_recetas_final": len(receta_actual),
                "notas_medico": notas_med,
                "medico_tratante": medico
            },
            justificacion=justif_final or notas_med,
            cursor=cursor
        )

        conn.commit()

    # Sincronizar con la ficha clínica longitudinal en `pacientes_atenciones`
    procs_ficha, meds_ficha = _construir_resumen_ficha_atencion(ordenes_actuales, procs, receta_actual)
    agregar_atencion_paciente(fila["paciente_id"], {
        "fecha_hora": hoy_str,
        "tipo_atencion": f"Atención Médica en Box {fila['box_asignado'] or ''}".strip(),
        "medico_tratante": medico,
        "especialidad": "Medicina de Urgencia",
        "motivo_consulta": fila["motivo_triage"] or "Consulta de Urgencia",
        "anamnesis": f"{fila['anamnesis_triage'] or ''}\nEvolución Médica: {notas_med}".strip(),
        "signos_vitales": json.loads(fila["signos_vitales_json"] or "{}"),
        "diagnosticos": diags,
        "procedimientos": procs_ficha,
        "medicamentos": meds_ficha,
        "receta_medica": receta_actual,
        "indicaciones": notas_med or "En manejo en Box de Urgencias",
        "destino": "Alta médica" if datos.get("dar_alta") else f"Box {fila['box_asignado']} (Enfermería / TENS)"
    })

    return {
        "ok": True,
        "mensaje": (
            f"✓ Alta médica registrada para {fila['nombre_completo']}. Receta y ficha guardadas; Box liberado."
            if datos.get("dar_alta")
            else f"✓ Evaluación aceptada en Box {fila['box_asignado']}: tareas enviadas a Enfermería/TENS y receta guardada en ficha."
        ),
        "estado_general": obtener_estado_completo_boxes()
    }


def ejecutar_orden_enfermeria_box(
    datos: Dict[str, Any],
    actor: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Permite a Enfermeros y TENS (Usuario 4) marcar como realizado/administrado un suero,
    fármaco o procedimiento indicado por el médico, o guardar notas de enfermería.
    Registra auditoría de ejecución o reversión de órdenes.
    """
    inicializar_tablas_boxes()
    inicializar_tabla_auditoria()
    id_ref = str(datos.get("ficha_urgencia_id") or datos.get("paciente_id") or datos.get("identificador") or "").strip()
    orden_id = str(datos.get("orden_id") or "").strip()
    profesional = str(datos.get("profesional") or (actor or {}).get("nombre_completo") or "Enf. Valentina Ríos / TENS").strip()
    notas_enf = datos.get("notas_enfermeria")
    hoy_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        rk = limpiar_rut_clave(id_ref)
        cursor.execute(
            "SELECT * FROM urgencia_flujo_pacientes WHERE id = ? OR paciente_id = ? OR rut_clean = ?",
            (id_ref, id_ref, rk)
        )
        fila = cursor.fetchone()
        if not fila:
            raise ValueError("No se encontró el paciente en Boxes.")

        try:
            ordenes = json.loads(fila["indicaciones_enfermeria_json"] or "[]")
        except Exception:
            ordenes = []

        orden_modificada = None
        estado_orden_previo = None
        if orden_id:
            for o in ordenes:
                if o.get("id") == orden_id:
                    estado_orden_previo = o.get("estado", "pendiente")
                    nuevo_est = "realizado" if estado_orden_previo != "realizado" else "pendiente"
                    o["estado"] = nuevo_est
                    o["realizado_por"] = profesional if nuevo_est == "realizado" else ""
                    o["hora_realizado"] = hoy_str if nuevo_est == "realizado" else ""
                    orden_modificada = o
                    break

        pendientes = sum(1 for o in ordenes if o.get("estado") != "realizado")
        nuevo_estado_flujo = fila["estado_flujo"]
        if ordenes and pendientes == 0 and fila["atendido_por_medico"]:
            nuevo_estado_flujo = "atendido_en_box"
        elif pendientes > 0 and fila["atendido_por_medico"]:
            nuevo_estado_flujo = "en_box_tratamiento_enfermeria"

        notas_previas = fila["notas_enfermeria"] or ""
        notas_final = str(notas_enf).strip() if notas_enf is not None else notas_previas

        cursor.execute("""
            UPDATE urgencia_flujo_pacientes
            SET indicaciones_enfermeria_json = ?,
                notas_enfermeria = ?,
                estado_flujo = ?
            WHERE rut_clean = ?
        """, (
            json.dumps(ordenes, ensure_ascii=False),
            notas_final,
            nuevo_estado_flujo,
            fila["rut_clean"]
        ))

        if orden_modificada:
            fue_reversion = (estado_orden_previo == "realizado" and orden_modificada["estado"] == "pendiente")
            registrar_evento_auditoria(
                actor=actor,
                modulo="enfermeria",
                tipo_evento="EJECUCION_ORDEN_ENFERMERIA",
                severidad="alerta" if fue_reversion else "info",
                alerta_favoritismo=False,
                paciente_id=fila["paciente_id"],
                rut_clean=fila["rut_clean"],
                identificador=fila["identificador"],
                nombre_paciente=fila["nombre_completo"],
                box_origen=int(fila["box_asignado"]) if fila["box_asignado"] else None,
                box_destino=int(fila["box_asignado"]) if fila["box_asignado"] else None,
                resumen=(
                    f"{'↺ Desmarcó' if fue_reversion else 'Ejecutó'} orden en Box {fila['box_asignado'] or '-'}: "
                    f"[{orden_modificada.get('categoria', 'orden')}] {orden_modificada.get('descripcion')} ({orden_modificada.get('dosis_via')}) "
                    f"-> {orden_modificada['estado'].upper()}"
                ),
                detalle_antes={"orden_id": orden_id, "estado": estado_orden_previo},
                detalle_despues={"orden_id": orden_id, "estado": orden_modificada["estado"], "profesional": profesional},
                justificacion=str(datos.get("justificacion") or "").strip(),
                cursor=cursor
            )
        elif notas_enf is not None and notas_final != notas_previas:
            registrar_evento_auditoria(
                actor=actor,
                modulo="enfermeria",
                tipo_evento="NOTA_ENFERMERIA",
                severidad="info",
                alerta_favoritismo=False,
                paciente_id=fila["paciente_id"],
                rut_clean=fila["rut_clean"],
                identificador=fila["identificador"],
                nombre_paciente=fila["nombre_completo"],
                box_origen=int(fila["box_asignado"]) if fila["box_asignado"] else None,
                box_destino=int(fila["box_asignado"]) if fila["box_asignado"] else None,
                resumen=f"Nota de Enfermería/TENS actualizada en Box {fila['box_asignado'] or '-'} para {fila['nombre_completo']}.",
                detalle_antes={"notas_enfermeria": notas_previas},
                detalle_despues={"notas_enfermeria": notas_final},
                cursor=cursor
            )

        conn.commit()

    # Sincronizar estado de procedimientos realizados y fármacos administrados en la atención de hoy
    try:
        procs_row = json.loads(fila["procedimientos_snomed_json"] or "[]")
    except Exception:
        procs_row = []
    try:
        receta_row = json.loads((fila["receta_medica_json"] if "receta_medica_json" in fila.keys() else "[]") or "[]")
    except Exception:
        receta_row = []
    procs_ficha, meds_ficha = _construir_resumen_ficha_atencion(ordenes, procs_row, receta_row)
    sincronizar_ordenes_en_atencion_actual(fila["paciente_id"], procs_ficha, meds_ficha, receta_row)

    return {
        "ok": True,
        "orden": orden_modificada,
        "mensaje": (
            f"✓ Indicación '{orden_modificada['descripcion']}' marcada como {orden_modificada['estado'].upper()} por {profesional}."
            if orden_modificada
            else "✓ Notas de Enfermería / TENS actualizadas."
        ),
        "estado_general": obtener_estado_completo_boxes()
    }


def ajustar_tiempo_box_simulacion(
    box_numero: int,
    minutos_objetivo: int,
    actor: Optional[Dict[str, Any]] = None,
    justificacion: str = ""
) -> Dict[str, Any]:
    """
    Ajusta el timestamp de ingreso al box (solo Admin) y registra auditoría crítica de modificación de reloj.
    """
    inicializar_tablas_boxes()
    inicializar_tabla_auditoria()
    ahora = time.time()
    nuevo_ts = ahora - (max(0, int(minutos_objetivo)) * 60)
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM urgencia_flujo_pacientes WHERE box_asignado = ? AND activo_en_turno = 1 LIMIT 1",
            (int(box_numero),)
        )
        ocupante = cursor.fetchone()
        segs_previos = int(max(0, ahora - float(ocupante["timestamp_ingreso_box"]))) if (ocupante and ocupante["timestamp_ingreso_box"]) else None

        cursor.execute("""
            UPDATE urgencia_flujo_pacientes
            SET timestamp_ingreso_box = ?
            WHERE box_asignado = ? AND activo_en_turno = 1
        """, (nuevo_ts, int(box_numero)))

        registrar_evento_auditoria(
            actor=actor,
            modulo="admin",
            tipo_evento="AJUSTE_RELOJ_BOX",
            severidad="critica",
            alerta_favoritismo=True,
            paciente_id=ocupante["paciente_id"] if ocupante else "",
            rut_clean=ocupante["rut_clean"] if ocupante else "",
            identificador=ocupante["identificador"] if ocupante else "",
            nombre_paciente=ocupante["nombre_completo"] if ocupante else f"Box {box_numero}",
            box_origen=int(box_numero),
            box_destino=int(box_numero),
            tiempo_espera_previo_seg=segs_previos,
            resumen=(
                f"AJUSTE MANUAL DE RELOJ EN BOX {box_numero}: tiempo modificado a {minutos_objetivo} min "
                f"(previo: {segs_previos // 60 if segs_previos is not None else 0} min)"
            ),
            detalle_antes={"minutos_espera_previo": round(segs_previos / 60.0, 1) if segs_previos is not None else None},
            detalle_despues={"minutos_espera_nuevo": int(minutos_objetivo)},
            justificacion=justificacion or "Ajuste administrativo de cronómetro de Box",
            cursor=cursor
        )
        conn.commit()
    return {
        "ok": True,
        "mensaje": f"Reloj del Box {box_numero} ajustado a {minutos_objetivo} minutos de permanencia.",
        "estado_general": obtener_estado_completo_boxes()
    }


def obtener_estado_completo_boxes() -> Dict[str, Any]:
    """
    Retorna el estado completo en tiempo real de:
    - Los 8 Boxes (divididos en Ala Izquierda Boxes 1-4, Pasillo Central y Ala Derecha Boxes 5-8)
    - La lista completa de pacientes ingresados en orden de llegada
    - Contadores de tiempo y alertas (<30m verde, >=30m amarillo, >=60m rojo)
    - Resumen estadístico del turno para Médico, Enfermería/TENS y Administrador.
    """
    inicializar_tablas_boxes()

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM urgencia_flujo_pacientes ORDER BY orden_llegada ASC, timestamp_ingreso_urgencia ASC")
        filas = [dict(r) for r in cursor.fetchall()]

    pacientes_activos: List[Dict[str, Any]] = []
    pacientes_alta: List[Dict[str, Any]] = []
    mapa_box_ocupante: Dict[int, Dict[str, Any]] = {}

    def _normalizar_items_clinicos(items_raw: Any) -> List[str]:
        if items_raw is None:
            return []
        if isinstance(items_raw, str):
            s = items_raw.strip()
            if not s or s.lower() in ("null", "undefined", "[object object]"):
                return []
            items_list = [s]
        elif isinstance(items_raw, dict):
            items_list = [items_raw]
        elif isinstance(items_raw, list):
            items_list = items_raw
        else:
            return []
        out: List[str] = []
        vistos = set()
        for it in items_list:
            txt = ""
            if isinstance(it, str):
                txt = it.strip()
            elif isinstance(it, dict):
                princ = (
                    it.get("sustancia")
                    or it.get("alergeno")
                    or it.get("alergia")
                    or it.get("termino_preferido")
                    or it.get("termino")
                    or it.get("termino_original")
                    or it.get("diagnostico")
                    or it.get("patologia")
                    or it.get("farmaco")
                    or it.get("medicamento")
                    or it.get("nombre")
                    or it.get("descripcion")
                    or it.get("display")
                    or it.get("label")
                    or ""
                )
                txt = str(princ).strip() if isinstance(princ, (str, int, float)) else ""
                extra = it.get("dosis") or it.get("reaccion") or it.get("severidad") or ""
                extra_txt = str(extra).strip() if isinstance(extra, (str, int, float)) else ""
                if txt and extra_txt and extra_txt.lower() not in txt.lower():
                    txt = f"{txt} {extra_txt}" if it.get("dosis") else f"{txt} ({extra_txt})"
            if not txt or txt.lower() in ("null", "undefined", "[object object]"):
                continue
            if txt.lower() not in vistos:
                vistos.add(txt.lower())
                out.append(txt)
        return out

    for f in filas:
        try:
            alergias = _normalizar_items_clinicos(json.loads(f["alergias_json"] or "[]"))
        except Exception:
            alergias = []
        try:
            cronicos = _normalizar_items_clinicos(json.loads(f["patologias_cronicas_json"] or "[]"))
        except Exception:
            cronicos = []
        try:
            meds_hab = _normalizar_items_clinicos(json.loads(f["medicamentos_habituales_json"] or "[]"))
        except Exception:
            meds_hab = []
        try:
            vitales = json.loads(f["signos_vitales_json"] or "{}")
        except Exception:
            vitales = {}
        try:
            diags = json.loads(f["diagnosticos_snomed_json"] or "[]")
        except Exception:
            diags = []
        try:
            procs = json.loads(f["procedimientos_snomed_json"] or "[]")
        except Exception:
            procs = []
        try:
            indicaciones = json.loads(f["indicaciones_enfermeria_json"] or "[]")
        except Exception:
            indicaciones = []
        try:
            receta_medica = json.loads((f.get("receta_medica_json") if isinstance(f, dict) else "[]") or "[]")
        except Exception:
            receta_medica = []

        total_ordenes = len(indicaciones)
        ordenes_realizadas = sum(1 for o in indicaciones if o.get("estado") == "realizado")
        ordenes_pendientes = total_ordenes - ordenes_realizadas

        tiempo_info = _calcular_semaforo_tiempo(f["timestamp_ingreso_box"] or f["timestamp_ingreso_urgencia"])

        pac_obj = {
            "id": f["id"],
            "paciente_id": f["paciente_id"],
            "rut_clean": f["rut_clean"],
            "identificador": f["identificador"],
            "nombre_completo": f["nombre_completo"],
            "edad": f["edad"] or "",
            "sexo": f["sexo"] or "",
            "prevision": f["prevision"] or "FONASA",
            "alergias": alergias,
            "patologias_cronicas": cronicos,
            "medicamentos_habituales": meds_hab,
            "categoria_esi": f["categoria_esi"],
            "motivo_triage": f["motivo_triage"],
            "anamnesis_triage": f["anamnesis_triage"],
            "signos_vitales": vitales,
            "diagnosticos": diags,
            "procedimientos": procs,
            "indicaciones_enfermeria": indicaciones,
            "receta_medica": receta_medica,
            "total_ordenes": total_ordenes,
            "ordenes_realizadas": ordenes_realizadas,
            "ordenes_pendientes": ordenes_pendientes,
            "notas_medico": f["notas_medico"] or "",
            "medico_tratante": f["medico_tratante"] or "Dra. Camila Morales",
            "notas_enfermeria": f["notas_enfermeria"] or "",
            "box_asignado": int(f["box_asignado"]) if f["box_asignado"] else None,
            "atendido_por_medico": bool(f["atendido_por_medico"]),
            "estado_flujo": f["estado_flujo"],
            "orden_llegada": int(f["orden_llegada"] or 1),
            "fecha_hora_ingreso": f["fecha_hora_ingreso"],
            "activo_en_turno": bool(f["activo_en_turno"]),
            "tiempo": tiempo_info
        }

        if f["activo_en_turno"]:
            pacientes_activos.append(pac_obj)
            if pac_obj["box_asignado"]:
                mapa_box_ocupante[pac_obj["box_asignado"]] = pac_obj
        else:
            pacientes_alta.append(pac_obj)

    boxes_lista: List[Dict[str, Any]] = []
    alertas_rojas = 0
    alertas_amarillas = 0

    for num in range(1, TOTAL_BOXES + 1):
        ocupante = mapa_box_ocupante.get(num)
        lado = "izquierdo" if num <= 4 else "derecho"
        if ocupante:
            t_color = ocupante["tiempo"]["color_alerta"]
            if t_color == "rojo":
                alertas_rojas += 1
            elif t_color == "amarillo":
                alertas_amarillas += 1
            boxes_lista.append({
                "box_numero": num,
                "nombre_box": f"Box {num}",
                "lado": lado,
                "ocupado": True,
                "estado_box": ocupante["estado_flujo"],
                "atendido_por_medico": ocupante["atendido_por_medico"],
                "tiempo": ocupante["tiempo"],
                "paciente": ocupante
            })
        else:
            boxes_lista.append({
                "box_numero": num,
                "nombre_box": f"Box {num}",
                "lado": lado,
                "ocupado": False,
                "estado_box": "disponible",
                "atendido_por_medico": False,
                "tiempo": _calcular_semaforo_tiempo(None),
                "paciente": None
            })

    return {
        "status": "ok",
        "total_boxes": TOTAL_BOXES,
        "boxes_ocupados": len(mapa_box_ocupante),
        "boxes_disponibles": TOTAL_BOXES - len(mapa_box_ocupante),
        "alertas_amarillas_30m": alertas_amarillas,
        "alertas_rojas_60m": alertas_rojas,
        "total_pacientes_activos": len(pacientes_activos),
        "total_pacientes_alta": len(pacientes_alta),
        "total_atendidos_turno": len(pacientes_activos) + len(pacientes_alta),
        "boxes": boxes_lista,
        "boxes_izquierda": [b for b in boxes_lista if b["lado"] == "izquierdo"],
        "boxes_derecha": [b for b in boxes_lista if b["lado"] == "derecho"],
        "pacientes_orden_llegada": pacientes_activos,
        "pacientes_alta_turno": pacientes_alta
    }


def asignar_numero_llegada_triage(
    identificador_o_id: str,
    notas_admision: str = "",
    actor: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Asigna un N° de Llegada secuencial en la cola de Triage (Usuario 1 Registro -> Usuario 2 Triage).
    Si el paciente ya estaba en 'esperando_triage', devuelve su ticket vigente sin duplicarlo.
    Si había quedado como 'no_presentado' anteriormente y vuelve por Registro, le asigna un nuevo N° de Llegada.
    """
    inicializar_tablas_boxes()
    inicializar_tabla_auditoria()
    hoja = obtener_hoja_vida_paciente(str(identificador_o_id or "").strip())
    if not hoja:
        raise ValueError(f"No se encontró al paciente '{identificador_o_id}' en la Biblioteca.")

    rk = limpiar_rut_clave(hoja["identificador"])
    ahora = time.time()
    hoy_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM urgencia_cola_triage WHERE rut_clean = ? AND estado = 'esperando_triage' ORDER BY timestamp_llegada DESC LIMIT 1",
            (rk,)
        )
        vigente = cursor.fetchone()
        if vigente:
            ticket_num = int(vigente["numero_llegada"])
            if notas_admision:
                cursor.execute(
                    "UPDATE urgencia_cola_triage SET notas_admision = ? WHERE id = ?",
                    (notas_admision.strip(), vigente["id"])
                )
                conn.commit()
            return {
                "ok": True,
                "ya_estaba_en_cola": True,
                "numero_llegada": ticket_num,
                "paciente": hoja,
                "mensaje": f"El paciente {hoja['nombre_completo']} ya tiene el N° de Llegada #{ticket_num} en espera de Triage.",
                "cola": listar_cola_triage()
            }

        cursor.execute("SELECT COALESCE(MAX(numero_llegada), 0) + 1 AS sig FROM urgencia_cola_triage")
        sig_num = int(cursor.fetchone()["sig"])
        ticket_id = f"TRI-{sig_num:03d}-{rk}-{uuid.uuid4().hex[:4].upper()}"

        cursor.execute("""
            INSERT INTO urgencia_cola_triage (
                id, numero_llegada, paciente_id, rut_clean, identificador, nombre_completo,
                edad, sexo, prevision, alergias_json, patologias_cronicas_json, medicamentos_habituales_json,
                notas_admision, estado, fecha_hora_registro, timestamp_llegada, timestamp_estado
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'esperando_triage', ?, ?, ?)
        """, (
            ticket_id,
            sig_num,
            hoja["id"],
            rk,
            hoja["identificador"],
            hoja["nombre_completo"],
            f"{hoja.get('edad', '')} años" if hoja.get("edad") else "",
            hoja.get("sexo", ""),
            hoja.get("prevision", "FONASA"),
            json.dumps(hoja.get("alergias", []), ensure_ascii=False),
            json.dumps(hoja.get("antecedentes_morbidos", []), ensure_ascii=False),
            json.dumps(hoja.get("medicamentos_habituales", []), ensure_ascii=False),
            (notas_admision or "").strip(),
            hoy_str,
            ahora,
            ahora
        ))

        registrar_evento_auditoria(
            actor=actor,
            modulo="registro",
            tipo_evento="ASIGNACION_NUMERO_LLEGADA",
            severidad="info",
            alerta_favoritismo=False,
            paciente_id=hoja["id"],
            rut_clean=rk,
            identificador=hoja["identificador"],
            nombre_paciente=hoja["nombre_completo"],
            ticket_origen=sig_num,
            resumen=f"Ingreso a cola de Triage: N° de Llegada #{sig_num} asignado a {hoja['nombre_completo']} ({hoja['identificador']}).",
            detalle_despues={"ticket_id": ticket_id, "numero_llegada": sig_num, "notas_admision": (notas_admision or "").strip()},
            justificacion=(notas_admision or "").strip(),
            cursor=cursor
        )

        conn.commit()

    return {
        "ok": True,
        "ya_estaba_en_cola": False,
        "numero_llegada": sig_num,
        "ticket_id": ticket_id,
        "paciente": hoja,
        "mensaje": f"✓ N° de Llegada #{sig_num} asignado a {hoja['nombre_completo']} ({hoja['identificador']}) para Triage.",
        "cola": listar_cola_triage()
    }


def listar_cola_triage() -> Dict[str, Any]:
    """
    Lista la cola activa de pacientes recién ingresados esperando Triage (ordenados por numero_llegada),
    así como el historial reciente de pacientes marcados como 'no_presentado'.
    """
    inicializar_tablas_boxes()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT q.*, p.alergias_json AS bib_alergias, p.antecedentes_morbidos_json AS bib_cronicos,
                   p.medicamentos_habituales_json AS bib_habituales, p.fecha_nacimiento AS bib_fecha_nac,
                   p.sexo AS bib_sexo, p.prevision AS bib_prevision
            FROM urgencia_cola_triage q
            LEFT JOIN pacientes_biblioteca p ON q.paciente_id = p.id
            WHERE q.estado = 'esperando_triage'
            ORDER BY q.numero_llegada ASC, q.timestamp_llegada ASC
        """)
        rows_esp = [dict(r) for r in cursor.fetchall()]

        cursor.execute("""
            SELECT q.*, p.alergias_json AS bib_alergias, p.antecedentes_morbidos_json AS bib_cronicos
            FROM urgencia_cola_triage q
            LEFT JOIN pacientes_biblioteca p ON q.paciente_id = p.id
            WHERE q.estado = 'no_presentado'
            ORDER BY q.timestamp_estado DESC
            LIMIT 25
        """)
        rows_np = [dict(r) for r in cursor.fetchall()]

        cursor.execute("SELECT COUNT(*) as c FROM urgencia_cola_triage WHERE estado = 'completado'")
        total_completados = int(cursor.fetchone()["c"])

    def _mapear_item(r: Dict[str, Any]) -> Dict[str, Any]:
        alerg_raw = r.get("bib_alergias") or r.get("alergias_json") or "[]"
        cron_raw = r.get("bib_cronicos") or r.get("patologias_cronicas_json") or "[]"
        hab_raw = r.get("bib_habituales") or r.get("medicamentos_habituales_json") or "[]"
        try:
            alergias = json.loads(alerg_raw)
        except Exception:
            alergias = []
        try:
            cronicos = json.loads(cron_raw)
        except Exception:
            cronicos = []
        try:
            habituales = json.loads(hab_raw)
        except Exception:
            habituales = []
        edad_txt = r.get("edad") or ""
        fn = (r.get("bib_fecha_nac") or "").strip()
        if fn:
            try:
                nac = datetime.strptime(fn[:10], "%Y-%m-%d").date()
                hoy_d = datetime.now().date()
                anos = hoy_d.year - nac.year - ((hoy_d.month, hoy_d.day) < (nac.month, nac.day))
                if 0 <= anos <= 130:
                    edad_txt = f"{anos} años"
            except Exception:
                pass
        t_info = _calcular_semaforo_tiempo(r.get("timestamp_llegada"))
        return {
            "id": r["id"],
            "numero_llegada": int(r["numero_llegada"]),
            "paciente_id": r["paciente_id"],
            "rut_clean": r["rut_clean"],
            "identificador": r["identificador"],
            "nombre_completo": r["nombre_completo"],
            "edad": edad_txt,
            "sexo": r.get("bib_sexo") or r.get("sexo") or "",
            "prevision": r.get("bib_prevision") or r.get("prevision") or "FONASA",
            "alergias": alergias,
            "patologias_cronicas": cronicos,
            "medicamentos_habituales": habituales,
            "notas_admision": r.get("notas_admision") or "",
            "estado": r["estado"],
            "fecha_hora_registro": r.get("fecha_hora_registro") or "",
            "tiempo_espera": t_info
        }

    esperando = [_mapear_item(r) for r in rows_esp]
    no_presentados = [_mapear_item(r) for r in rows_np]
    return {
        "status": "ok",
        "total_esperando": len(esperando),
        "total_no_presentados": len(no_presentados),
        "total_completados": total_completados,
        "esperando": esperando,
        "no_presentados": no_presentados
    }


def marcar_no_presentado_triage(
    identificador_o_id: str,
    motivo: str = "",
    actor: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Marca a un paciente en la cola de Triage como 'no_presentado' y lo retira de la cola activa.
    Todos sus datos demográficos y antecedentes permanecen intactos en la Biblioteca de Pacientes
    para que si regresa por Registro posteriormente conserve su ficha completa.
    """
    inicializar_tablas_boxes()
    inicializar_tabla_auditoria()
    ref = str(identificador_o_id or "").strip()
    if not ref:
        raise ValueError("Debe indicar el ticket, ID o RUT del paciente.")
    rk = limpiar_rut_clave(ref)
    ahora = time.time()

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM urgencia_cola_triage
            WHERE estado = 'esperando_triage' AND (id = ? OR paciente_id = ? OR rut_clean = ?)
            ORDER BY timestamp_llegada DESC LIMIT 1
        """, (ref, ref, rk))
        fila = cursor.fetchone()
        if not fila:
            raise ValueError("El paciente no figura actualmente en la lista de espera activa de Triage.")

        nota_extra = (motivo or "No responde al llamado en sala de espera de Triage").strip()
        cursor.execute("""
            UPDATE urgencia_cola_triage
            SET estado = 'no_presentado',
                timestamp_estado = ?,
                notas_admision = CASE WHEN notas_admision != '' THEN notas_admision || ' | ' || ? ELSE '' || ? END
            WHERE id = ?
        """, (ahora, nota_extra, nota_extra, fila["id"]))

        registrar_evento_auditoria(
            actor=actor,
            modulo="triage",
            tipo_evento="NO_PRESENTADO_TRIAGE",
            severidad="alerta",
            alerta_favoritismo=False,
            paciente_id=fila["paciente_id"],
            rut_clean=fila["rut_clean"],
            identificador=fila["identificador"],
            nombre_paciente=fila["nombre_completo"],
            ticket_origen=int(fila["numero_llegada"]),
            resumen=f"Ticket #{fila['numero_llegada']} ({fila['nombre_completo']} · {fila['identificador']}) marcado como NO SE PRESENTÓ y retirado de la cola de Triage.",
            detalle_antes={"estado": "esperando_triage", "numero_llegada": fila["numero_llegada"]},
            detalle_despues={"estado": "no_presentado"},
            justificacion=nota_extra,
            cursor=cursor
        )

        conn.commit()

    return {
        "ok": True,
        "mensaje": f"Paciente {fila['nombre_completo']} (Ticket #{fila['numero_llegada']}) marcado como 'No se presentó' y retirado de la cola. Sus datos siguen guardados en la Biblioteca.",
        "cola": listar_cola_triage()
    }


if __name__ == "__main__":
    est = obtener_estado_completo_boxes()
    print(f"Boxes ocupados: {est['boxes_ocupados']}/{est['total_boxes']} | Amarillos (>30m): {est['alertas_amarillas_30m']} | Rojos (>60m): {est['alertas_rojas_60m']}")
    for b in est["boxes"]:
        if b["ocupado"]:
            p = b["paciente"]
            print(f" - Box {b['box_numero']} ({b['lado']}): {p['nombre_completo']} [{p['identificador']}] | {b['tiempo']['etiqueta_alerta']} | Órdenes: {p['ordenes_realizadas']}/{p['total_ordenes']}")
        else:
            print(f" - Box {b['box_numero']} ({b['lado']}): LIBRE")
