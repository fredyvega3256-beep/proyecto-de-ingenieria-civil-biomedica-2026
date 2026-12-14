"""
Módulo de Auditoría Inmutable y Trazabilidad Completa de Turno (Exclusivo Administrador General).
Registra cada movimiento de pacientes, cambios de Box, reinicios o modificaciones de tiempo de espera,
saltos en el orden de llegada de Triage, diagnósticos médicos, prescripciones de fármacos/sueros,
ejecuciones de enfermería/TENS, cambios de antecedentes y correcciones de códigos SNOMED CT.
"""

import json
import os
import sqlite3
import time
import unicodedata
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "retroalimentacion.db")
_AUDITORIA_INICIALIZADA = False


def obtener_conexion() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def inicializar_tabla_auditoria(forzar: bool = False):
    global _AUDITORIA_INICIALIZADA
    if _AUDITORIA_INICIALIZADA and not forzar:
        return
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS auditoria_eventos_turno (
                id TEXT PRIMARY KEY,
                timestamp REAL NOT NULL,
                fecha TEXT NOT NULL,
                hora TEXT NOT NULL,
                fecha_hora TEXT NOT NULL,
                usuario_username TEXT NOT NULL,
                usuario_nombre TEXT NOT NULL,
                usuario_rol TEXT NOT NULL,
                modulo TEXT NOT NULL,
                tipo_evento TEXT NOT NULL,
                severidad TEXT NOT NULL DEFAULT 'info',
                alerta_favoritismo INTEGER NOT NULL DEFAULT 0,
                paciente_id TEXT DEFAULT '',
                rut_clean TEXT DEFAULT '',
                identificador TEXT DEFAULT '',
                nombre_paciente TEXT DEFAULT '',
                ticket_origen INTEGER,
                box_origen INTEGER,
                box_destino INTEGER,
                tiempo_espera_previo_seg INTEGER,
                resumen TEXT NOT NULL,
                detalle_antes_json TEXT DEFAULT '{}',
                detalle_despues_json TEXT DEFAULT '{}',
                justificacion TEXT DEFAULT '',
                ip_origen TEXT DEFAULT ''
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_auditoria_fecha_ts ON auditoria_eventos_turno(fecha, timestamp DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_auditoria_alertas ON auditoria_eventos_turno(alerta_favoritismo, timestamp DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_auditoria_rut ON auditoria_eventos_turno(rut_clean, timestamp DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_auditoria_rol ON auditoria_eventos_turno(usuario_rol, timestamp DESC)"
        )
        conn.commit()
    _AUDITORIA_INICIALIZADA = True


def verificar_saltos_cola_triage(
    cursor: sqlite3.Cursor,
    numero_llegada_actual: Optional[int],
    rut_clean_actual: str
) -> Dict[str, Any]:
    """
    Detecta si al atender o pasar a Box a un paciente quedaron tickets de llegada anteriores
    aún esperando en la cola de Triage ('esperando_triage').
    """
    cursor.execute("""
        SELECT id, numero_llegada, paciente_id, rut_clean, identificador, nombre_completo, fecha_hora_registro
        FROM urgencia_cola_triage
        WHERE estado = 'esperando_triage' AND rut_clean != ?
        ORDER BY numero_llegada ASC
    """, (rut_clean_actual or "",))
    pendientes = [dict(r) for r in cursor.fetchall()]

    if numero_llegada_actual is not None:
        saltados = [
            p for p in pendientes
            if int(p.get("numero_llegada") or 0) < int(numero_llegada_actual)
        ]
    else:
        saltados = pendientes

    return {
        "salto_detectado": len(saltados) > 0,
        "cantidad_saltados": len(saltados),
        "tickets_saltados": [
            {
                "ticket_id": p["id"],
                "numero_llegada": p["numero_llegada"],
                "identificador": p["identificador"],
                "nombre_completo": p["nombre_completo"],
                "fecha_hora_registro": p["fecha_hora_registro"]
            }
            for p in saltados
        ],
        "resumen_saltados": ", ".join(
            f"#{p['numero_llegada']} {p['nombre_completo']} ({p['identificador']})"
            for p in saltados[:6]
        )
    }


def _normalizar_actor(actor: Optional[Dict[str, Any]]) -> Dict[str, str]:
    if not isinstance(actor, dict):
        return {
            "username": "sistema",
            "nombre_completo": "Sistema Clínico Automático",
            "rol": "sistema",
            "ip_origen": ""
        }
    return {
        "username": str(actor.get("username") or actor.get("rol") or "sistema").strip(),
        "nombre_completo": str(actor.get("nombre_completo") or actor.get("username") or "Usuario del Sistema").strip(),
        "rol": str(actor.get("rol") or "sistema").strip().lower(),
        "ip_origen": str(actor.get("ip_origen") or "").strip()
    }


def registrar_evento_auditoria(
    *,
    actor: Optional[Dict[str, Any]] = None,
    modulo: str,
    tipo_evento: str,
    resumen: str,
    severidad: str = "info",
    alerta_favoritismo: bool = False,
    paciente_id: str = "",
    rut_clean: str = "",
    identificador: str = "",
    nombre_paciente: str = "",
    ticket_origen: Optional[int] = None,
    box_origen: Optional[int] = None,
    box_destino: Optional[int] = None,
    tiempo_espera_previo_seg: Optional[int] = None,
    detalle_antes: Any = None,
    detalle_despues: Any = None,
    justificacion: str = "",
    ip_origen: str = "",
    cursor: Optional[sqlite3.Cursor] = None
) -> str:
    """
    Inserta un evento inmutable en el registro de auditoría del turno.
    Si se entrega un cursor activo, inserta dentro de la misma transacción; en caso contrario abre su conexión.
    """
    inicializar_tabla_auditoria()
    actor_norm = _normalizar_actor(actor)
    ahora = time.time()
    dt = datetime.fromtimestamp(ahora)
    fecha = dt.strftime("%Y-%m-%d")
    hora = dt.strftime("%H:%M:%S")
    fecha_hora = dt.strftime("%Y-%m-%d %H:%M:%S")
    evento_id = f"AUD-{dt.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8].upper()}"

    antes_str = json.dumps(detalle_antes if detalle_antes is not None else {}, ensure_ascii=False)
    despues_str = json.dumps(detalle_despues if detalle_despues is not None else {}, ensure_ascii=False)
    ip_final = (ip_origen or actor_norm["ip_origen"] or "").strip()
    sev_final = severidad if severidad in ("info", "alerta", "critica") else "info"

    params = (
        evento_id,
        ahora,
        fecha,
        hora,
        fecha_hora,
        actor_norm["username"],
        actor_norm["nombre_completo"],
        actor_norm["rol"],
        str(modulo or "general").strip().lower(),
        str(tipo_evento or "EVENTO").strip().upper(),
        sev_final,
        1 if alerta_favoritismo else 0,
        str(paciente_id or "").strip(),
        str(rut_clean or "").strip(),
        str(identificador or "").strip(),
        str(nombre_paciente or "").strip(),
        int(ticket_origen) if ticket_origen is not None else None,
        int(box_origen) if box_origen is not None else None,
        int(box_destino) if box_destino is not None else None,
        int(tiempo_espera_previo_seg) if tiempo_espera_previo_seg is not None else None,
        str(resumen or "").strip(),
        antes_str,
        despues_str,
        str(justificacion or "").strip(),
        ip_final
    )

    sql_insert = """
        INSERT INTO auditoria_eventos_turno (
            id, timestamp, fecha, hora, fecha_hora,
            usuario_username, usuario_nombre, usuario_rol, modulo,
            tipo_evento, severidad, alerta_favoritismo,
            paciente_id, rut_clean, identificador, nombre_paciente,
            ticket_origen, box_origen, box_destino, tiempo_espera_previo_seg,
            resumen, detalle_antes_json, detalle_despues_json, justificacion, ip_origen
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    if cursor is not None:
        cursor.execute(sql_insert, params)
    else:
        with obtener_conexion() as conn:
            c = conn.cursor()
            c.execute(sql_insert, params)
            conn.commit()

    return evento_id


def _parse_json_seguro(txt: Optional[str]) -> Any:
    if not txt:
        return {}
    try:
        return json.loads(txt)
    except Exception:
        return {"raw": txt}


def _normalizar_busqueda(texto: Any) -> str:
    txt = str(texto or "").lower()
    return "".join(
        c for c in unicodedata.normalize("NFKD", txt)
        if not unicodedata.combining(c)
    )


def listar_eventos_auditoria(
    modo: str = "turno_hoy",
    fecha_filtro: Optional[str] = None,
    usuario_rol: Optional[str] = None,
    tipo_evento: Optional[str] = None,
    solo_alertas: bool = False,
    busqueda: Optional[str] = None,
    limite: int = 500
) -> Dict[str, Any]:
    """
    Devuelve la línea de tiempo completa e inmutable de auditoría del turno para el Administrador General.
    """
    inicializar_tabla_auditoria()
    hoy_fecha = datetime.now().strftime("%Y-%m-%d")
    modo_clean = (modo or "turno_hoy").strip().lower()
    limite_val = max(1, min(int(limite or 500), 2000))

    with obtener_conexion() as conn:
        cursor = conn.cursor()

        cursor.execute("SELECT DISTINCT fecha FROM auditoria_eventos_turno ORDER BY fecha DESC")
        fechas_disponibles = [r["fecha"] for r in cursor.fetchall() if r["fecha"]]
        if hoy_fecha not in fechas_disponibles:
            fechas_disponibles.insert(0, hoy_fecha)

        clausulas: List[str] = []
        params: List[Any] = []

        if modo_clean == "turno_hoy":
            clausulas.append("fecha = ?")
            params.append(hoy_fecha)
        elif modo_clean == "fecha" and fecha_filtro:
            clausulas.append("fecha = ?")
            params.append(fecha_filtro.strip())

        if usuario_rol and usuario_rol.strip().lower() not in ("todos", ""):
            clausulas.append("usuario_rol = ?")
            params.append(usuario_rol.strip().lower())

        if tipo_evento and tipo_evento.strip().upper() not in ("TODOS", ""):
            clausulas.append("tipo_evento = ?")
            params.append(tipo_evento.strip().upper())

        if solo_alertas:
            clausulas.append("alerta_favoritismo = 1")

        busqueda_norm = _normalizar_busqueda(busqueda).strip() if (busqueda and busqueda.strip()) else ""
        where_sql = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""

        if busqueda_norm:
            cursor.execute(f"""
                SELECT * FROM auditoria_eventos_turno
                {where_sql}
                ORDER BY timestamp DESC
                LIMIT 2000
            """, tuple(params))
            filas = [
                r for r in cursor.fetchall()
                if busqueda_norm in _normalizar_busqueda(
                    f"{r['nombre_paciente']} {r['identificador']} {r['rut_clean']} "
                    f"{r['usuario_username']} {r['usuario_nombre']} {r['resumen']} "
                    f"{r['justificacion']} {r['tipo_evento']} {r['detalle_antes_json']} {r['detalle_despues_json']}"
                )
            ][:limite_val]
        else:
            cursor.execute(f"""
                SELECT * FROM auditoria_eventos_turno
                {where_sql}
                ORDER BY timestamp DESC
                LIMIT ?
            """, (*params, limite_val))
            filas = cursor.fetchall()

        # KPIs sobre el filtro temporal base (sin filtrar por solo_alertas/tipo para dar contexto completo)
        base_clausulas: List[str] = []
        base_params: List[Any] = []
        if modo_clean == "turno_hoy":
            base_clausulas.append("fecha = ?")
            base_params.append(hoy_fecha)
        elif modo_clean == "fecha" and fecha_filtro:
            base_clausulas.append("fecha = ?")
            base_params.append(fecha_filtro.strip())
        base_where = f"WHERE {' AND '.join(base_clausulas)}" if base_clausulas else ""

        cursor.execute(f"""
            SELECT
                COUNT(*) AS total_eventos,
                SUM(CASE WHEN alerta_favoritismo = 1 THEN 1 ELSE 0 END) AS total_alertas,
                SUM(CASE WHEN tipo_evento = 'ATENCION_TRIAGE_SALTANDO_FILA' THEN 1 ELSE 0 END) AS total_saltos_triage,
                SUM(CASE WHEN tipo_evento IN ('REINICIO_TIEMPO_BOX', 'AJUSTE_RELOJ_BOX', 'ENVIO_A_SALA_ESPERA') THEN 1 ELSE 0 END) AS total_reinicios_tiempo,
                SUM(CASE WHEN tipo_evento IN ('ASIGNACION_BOX', 'MOVIMIENTO_BOX', 'INTERCAMBIO_BOX', 'ENVIO_A_SALA_ESPERA', 'REINICIO_TIEMPO_BOX') THEN 1 ELSE 0 END) AS total_movimientos_box,
                SUM(CASE WHEN tipo_evento IN ('DIAGNOSTICO_Y_ORDENES_MEDICAS', 'EJECUCION_ORDEN_ENFERMERIA', 'NOTA_ENFERMERIA', 'ALTA_MEDICA_BOX', 'CORRECCION_SNOMED_FICHA') THEN 1 ELSE 0 END) AS total_cambios_clinicos
            FROM auditoria_eventos_turno
            {base_where}
        """, base_params)
        kpi_row = cursor.fetchone()

    eventos = []
    for r in filas:
        eventos.append({
            "id": r["id"],
            "timestamp": r["timestamp"],
            "fecha": r["fecha"],
            "hora": r["hora"],
            "fecha_hora": r["fecha_hora"],
            "usuario_username": r["usuario_username"],
            "usuario_nombre": r["usuario_nombre"],
            "usuario_rol": r["usuario_rol"],
            "modulo": r["modulo"],
            "tipo_evento": r["tipo_evento"],
            "severidad": r["severidad"],
            "alerta_favoritismo": bool(r["alerta_favoritismo"]),
            "paciente_id": r["paciente_id"],
            "rut_clean": r["rut_clean"],
            "identificador": r["identificador"],
            "nombre_paciente": r["nombre_paciente"],
            "ticket_origen": r["ticket_origen"],
            "box_origen": r["box_origen"],
            "box_destino": r["box_destino"],
            "tiempo_espera_previo_seg": r["tiempo_espera_previo_seg"],
            "resumen": r["resumen"],
            "detalle_antes": _parse_json_seguro(r["detalle_antes_json"]),
            "detalle_despues": _parse_json_seguro(r["detalle_despues_json"]),
            "justificacion": r["justificacion"] or "",
            "ip_origen": r["ip_origen"] or ""
        })

    return {
        "status": "ok",
        "modo": modo_clean,
        "fecha_consultada": hoy_fecha if modo_clean == "turno_hoy" else (fecha_filtro or "Histórico"),
        "fechas_disponibles": fechas_disponibles,
        "resumen": {
            "total_eventos": int(kpi_row["total_eventos"] or 0),
            "total_alertas_favoritismo": int(kpi_row["total_alertas"] or 0),
            "total_saltos_triage": int(kpi_row["total_saltos_triage"] or 0),
            "total_reinicios_tiempo": int(kpi_row["total_reinicios_tiempo"] or 0),
            "total_movimientos_box": int(kpi_row["total_movimientos_box"] or 0),
            "total_cambios_clinicos": int(kpi_row["total_cambios_clinicos"] or 0),
        },
        "total_mostrados": len(eventos),
        "eventos": eventos
    }
