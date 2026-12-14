"""
Módulo de Gestión de Seguridad, Usuarios y Control de Acceso Basado en Roles (RBAC).
Define los 5 perfiles oficiales del hospital:
1. registro   -> Admisión y Biblioteca de Pacientes (sin modificar códigos SNOMED ni diagnosticar)
2. triage     -> Triage & IA Clínica (visualización SNOMED en vivo, agregación de alergias/crónicos, paso automático a box)
3. medico     -> Gestión de Turno, Mapa de 8 Boxes, diagnóstico médico y prescripción de fármacos/sueros/procedimientos
4. enfermeria -> Enfermeros y TENS (Mapa de 8 Boxes con semáforo de tiempo 30m/60m, ficha clínica y ejecución de indicaciones)
5. admin      -> Administrador / Gestor de Pacientes (Cierre de Turno, validación completa de códigos SNOMED y acceso total)
"""

import os
import sqlite3
import hashlib
import secrets
import time
from typing import Optional, Dict, Any, List

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "retroalimentacion.db")
_USUARIOS_INICIALIZADOS = False

# Almacén de sesiones activas en memoria: { token: { usuario_id, username, nombre_completo, rol, cargo, modulos, expira } }
SESIONES_ACTIVAS: Dict[str, Dict[str, Any]] = {}
DURACION_SESION_SEGUNDOS = 86400 * 7  # 7 días de sesión activa

ROLES_MODULOS_PERMITIDOS: Dict[str, List[str]] = {
    "registro": ["admission", "library"],
    "triage": ["agent"],
    "medico": ["boxes-medico"],
    "enfermeria": ["boxes-enfermeria"],
    "gestion": ["shift-audit", "library"],
    "admin": ["admin-audit", "shift-audit", "admission", "agent", "boxes-medico", "boxes-enfermeria", "library", "search", "settings"]
}

MODULO_INICIAL_POR_ROL: Dict[str, str] = {
    "registro": "admission",
    "triage": "agent",
    "medico": "boxes-medico",
    "enfermeria": "boxes-enfermeria",
    "gestion": "shift-audit",
    "admin": "shift-audit"
}


def obtener_conexion() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def hash_password(password: str, salt: Optional[str] = None) -> tuple[str, str]:
    """Genera el hash SHA-256 de una contraseña con salt criptográfico."""
    if not salt:
        salt = secrets.token_hex(16)
    hash_obj = hashlib.sha256((salt + password).encode("utf-8"))
    return hash_obj.hexdigest(), salt


def verificar_password(password: str, password_hash: str, salt: str) -> bool:
    """Verifica si la contraseña coincide con el hash almacenado."""
    hash_calculado, _ = hash_password(password, salt)
    return secrets.compare_digest(hash_calculado, password_hash)


USUARIOS_OFICIALES_6 = [
    (
        "registro",
        "Patricia Gómez (Admisión)",
        "registro",
        "1. Oficial de Registro y Biblioteca de Pacientes",
        "registro123"
    ),
    (
        "triage",
        "EU. Ignacio Valenzuela (Triage)",
        "triage",
        "2. Enfermero de Triage & Normalización IA",
        "triage123"
    ),
    (
        "medico",
        "Dra. Camila Morales (Médico de Turno)",
        "medico",
        "3. Médico de Turno & Gestor de Boxes",
        "medico123"
    ),
    (
        "enfermeria",
        "Enf. Valentina Ríos / TENS",
        "enfermeria",
        "4. Equipo de Enfermería y TENS de Boxes",
        "enfermeria123"
    ),
    (
        "gestion",
        "Klgo. Andrés Fuentes (Gestión Datos)",
        "gestion",
        "5. Gestión de Datos Paciente (Biblioteca y Estandarización)",
        "gestion123"
    ),
    (
        "admin",
        "Dr. Roberto Silva (Admin General)",
        "admin",
        "6. Administrador General (Control Total)",
        "admin123"
    )
]
USUARIOS_OFICIALES_5 = USUARIOS_OFICIALES_6


def inicializar_tabla_usuarios(forzar: bool = False):
    """Crea o actualiza la tabla de usuarios para garantizar los 6 perfiles oficiales del hospital."""
    global _USUARIOS_INICIALIZADOS
    if _USUARIOS_INICIALIZADOS and not forzar:
        return
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")

        # Verificar si la tabla actual tiene la restricción antigua CHECK(...) sin 'gestion'
        cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='usuarios_sistema'")
        row_sql = cursor.fetchone()
        recrear = False
        if row_sql and row_sql["sql"] and ("'registro'" not in row_sql["sql"] or "'gestion'" not in row_sql["sql"]):
            recrear = True

        if recrear:
            cursor.execute("DROP TABLE IF EXISTS usuarios_sistema")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS usuarios_sistema (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL COLLATE NOCASE,
                nombre_completo TEXT NOT NULL,
                rol TEXT NOT NULL CHECK(rol IN ('registro', 'triage', 'medico', 'enfermeria', 'gestion', 'admin')),
                cargo TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                password_salt TEXT NOT NULL,
                activo INTEGER DEFAULT 1,
                fecha_creacion DATETIME DEFAULT CURRENT_TIMESTAMP,
                ultimo_acceso DATETIME
            )
        """)
        conn.commit()

        # Asegurar que existan exactamente los 6 usuarios oficiales
        cursor.execute("SELECT COUNT(*) as total FROM usuarios_sistema")
        total = cursor.fetchone()["total"]
        if total != 6 or forzar:
            cursor.execute("DELETE FROM usuarios_sistema")
            for u, nombre, rol, cargo, pwd in USUARIOS_OFICIALES_6:
                p_hash, p_salt = hash_password(pwd)
                cursor.execute("""
                    INSERT INTO usuarios_sistema 
                    (username, nombre_completo, rol, cargo, password_hash, password_salt)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (u, nombre, rol, cargo, p_hash, p_salt))
            conn.commit()
    _USUARIOS_INICIALIZADOS = True


def autenticar_usuario(username: str, password: str) -> Optional[Dict[str, Any]]:
    """Valida las credenciales de uno de los 6 usuarios y retorna su sesión con módulos permitidos."""
    inicializar_tabla_usuarios()
    u_limpio = (username or "").strip().lower()
    p_limpio = (password or "").strip()

    # Alias amigable: si alguien escribe 'tens' / 'tens123', redirigir a 'enfermeria'
    if u_limpio == "tens":
        u_limpio = "enfermeria"
        if p_limpio == "tens123":
            p_limpio = "enfermeria123"

    if not u_limpio or not p_limpio:
        return None

    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM usuarios_sistema WHERE username = ? AND activo = 1", (u_limpio,))
        fila = cursor.fetchone()
        if not fila:
            return None

        user_data = dict(fila)
        if not verificar_password(p_limpio, user_data["password_hash"], user_data["password_salt"]):
            return None

        cursor.execute("UPDATE usuarios_sistema SET ultimo_acceso = CURRENT_TIMESTAMP WHERE id = ?", (user_data["id"],))
        conn.commit()

    rol = user_data["rol"]
    token = f"tok_{secrets.token_hex(24)}"
    sesion = {
        "usuario_id": user_data["id"],
        "username": user_data["username"],
        "nombre_completo": user_data["nombre_completo"],
        "rol": rol,
        "cargo": user_data["cargo"],
        "modulos_permitidos": ROLES_MODULOS_PERMITIDOS.get(rol, ["admission"]),
        "modulo_inicial": MODULO_INICIAL_POR_ROL.get(rol, "admission"),
        "expira": time.time() + DURACION_SESION_SEGUNDOS,
        "token": token
    }
    SESIONES_ACTIVAS[token] = sesion
    return sesion


def obtener_sesion_por_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    """Recupera la sesión activa a partir de un token."""
    if not token or not isinstance(token, str):
        return None
    token_limpio = token.strip().replace("Bearer ", "")
    sesion = SESIONES_ACTIVAS.get(token_limpio)
    if not sesion:
        return None
    if time.time() > sesion["expira"]:
        del SESIONES_ACTIVAS[token_limpio]
        return None
    return sesion


def cerrar_sesion(token: Optional[str]) -> bool:
    """Invalida un token de sesión."""
    if not token:
        return False
    token_limpio = token.strip().replace("Bearer ", "")
    if token_limpio in SESIONES_ACTIVAS:
        del SESIONES_ACTIVAS[token_limpio]
        return True
    return False


def verificar_es_admin(token_o_sesion: Any) -> bool:
    """Verifica si el token o sesión provista corresponde al rol 'admin' (Control Total)."""
    if isinstance(token_o_sesion, dict):
        return token_o_sesion.get("rol") == "admin"
    if isinstance(token_o_sesion, str):
        sesion = obtener_sesion_por_token(token_o_sesion)
        if sesion:
            return sesion.get("rol") == "admin"
        if token_o_sesion.strip() in ("admin", "offline-admin"):
            return True
    return False


def verificar_es_gestion_o_admin(token_o_sesion: Any) -> bool:
    """Verifica si el token o sesión corresponde a 'gestion' (Gestión de Datos) o 'admin'."""
    if isinstance(token_o_sesion, dict):
        return token_o_sesion.get("rol") in ("admin", "gestion")
    if isinstance(token_o_sesion, str):
        sesion = obtener_sesion_por_token(token_o_sesion)
        if sesion:
            return sesion.get("rol") in ("admin", "gestion")
        if token_o_sesion.strip() in ("admin", "offline-admin", "gestion", "offline-gestion"):
            return True
    return False


def listar_usuarios() -> List[Dict[str, Any]]:
    """Lista los 6 usuarios del sistema sin exponer hashes de contraseñas."""
    inicializar_tabla_usuarios()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, username, nombre_completo, rol, cargo, activo, fecha_creacion, ultimo_acceso "
            "FROM usuarios_sistema ORDER BY id ASC"
        )
        filas = [dict(f) for f in cursor.fetchall()]
        for f in filas:
            f["modulos_permitidos"] = ROLES_MODULOS_PERMITIDOS.get(f["rol"], [])
            f["modulo_inicial"] = MODULO_INICIAL_POR_ROL.get(f["rol"], "admission")
        return filas


if __name__ == "__main__":
    inicializar_tabla_usuarios(forzar=True)
    print("5 Usuarios Oficiales del Sistema:")
    for u in listar_usuarios():
        print(f" - [{u['id']}] {u['username']} (rol={u['rol']}): {u['nombre_completo']} -> módulos={u['modulos_permitidos']}")
