"""
Módulo de Gestión de Copias de Seguridad (Backups) del Sistema Hospitalario y Servidor Terminológico.
Permite respaldar, listar, descargar y restaurar snapshots de la base de datos retroalimentacion.db
de manera segura e inmediata.
"""

import os
import shutil
import sqlite3
from datetime import datetime
from typing import List, Dict, Any, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "retroalimentacion.db")
BACKUP_DIR = os.path.join(BASE_DIR, "backups")


def asegurar_directorio_backups():
    """Crea la carpeta de respaldos si no existe."""
    if not os.path.exists(BACKUP_DIR):
        os.makedirs(BACKUP_DIR, exist_ok=True)


def crear_copia_seguridad(comentario: str = "manual") -> Dict[str, Any]:
    """
    Realiza una copia de seguridad segura de la base de datos SQLite utilizando
    la API nativa de respaldo en caliente (hot backup).
    """
    asegurar_directorio_backups()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    comentario_seguro = "".join(c for c in comentario if c.isalnum() or c in ("-", "_")).lower()
    nombre_archivo = f"backup_hospital_{timestamp}_{comentario_seguro}.db"
    ruta_destino = os.path.join(BACKUP_DIR, nombre_archivo)

    # Respaldo seguro con sqlite3.backup()
    try:
        origen = sqlite3.connect(DB_PATH)
        destino = sqlite3.connect(ruta_destino)
        with destino:
            origen.backup(destino, pages=250)
        destino.close()
        origen.close()
    except Exception as e:
        # Fallback a copia de archivo si la conexión en caliente falla
        shutil.copy2(DB_PATH, ruta_destino)

    tamano_bytes = os.path.getsize(ruta_destino)
    tamano_kb = round(tamano_bytes / 1024, 1)

    return {
        "status": "ok",
        "archivo": nombre_archivo,
        "ruta": ruta_destino,
        "tamano_kb": tamano_kb,
        "tamano_formateado": f"{tamano_kb} KB" if tamano_kb < 1024 else f"{round(tamano_kb/1024, 2)} MB",
        "fecha": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "comentario": comentario
    }


def listar_copias_seguridad() -> List[Dict[str, Any]]:
    """Lista todos los archivos de respaldo disponibles ordenados por los más recientes primero."""
    asegurar_directorio_backups()
    archivos = []
    
    for f in os.listdir(BACKUP_DIR):
        if f.endswith(".db") or f.endswith(".sqlite") or f.endswith(".bak"):
            ruta_completa = os.path.join(BACKUP_DIR, f)
            try:
                stats = os.stat(ruta_completa)
                tamano_kb = round(stats.st_size / 1024, 1)
                fecha_mod = datetime.fromtimestamp(stats.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                archivos.append({
                    "archivo": f,
                    "tamano_kb": tamano_kb,
                    "tamano_formateado": f"{tamano_kb} KB" if tamano_kb < 1024 else f"{round(tamano_kb/1024, 2)} MB",
                    "fecha": fecha_mod,
                    "mtime": stats.st_mtime
                })
            except OSError:
                continue

    # Ordenar por fecha de modificación descendente
    archivos.sort(key=lambda x: x["mtime"], reverse=True)
    return archivos


def restaurar_copia_seguridad(nombre_archivo: str) -> Dict[str, Any]:
    """
    Restaura una copia de seguridad seleccionada sobre retroalimentacion.db.
    Antes de restaurar, genera automáticamente un snapshot de emergencia del estado previo.
    """
    asegurar_directorio_backups()
    # Sanitizar nombre de archivo para evitar Path Traversal
    archivo_limpio = os.path.basename(nombre_archivo)
    ruta_origen = os.path.join(BACKUP_DIR, archivo_limpio)

    if not os.path.isfile(ruta_origen):
        raise FileNotFoundError(f"El archivo de respaldo '{archivo_limpio}' no existe en el directorio de backups.")

    # 1. Crear respaldo de emergencia previo a la restauración
    crear_copia_seguridad(comentario="pre_restauracion")

    # 2. Restaurar usando SQLite backup para consistencia atómica
    try:
        origen = sqlite3.connect(ruta_origen)
        destino = sqlite3.connect(DB_PATH)
        with destino:
            origen.backup(destino, pages=250)
        destino.close()
        origen.close()
    except Exception:
        # Fallback de copia directa
        shutil.copy2(ruta_origen, DB_PATH)

    return {
        "status": "ok",
        "mensaje": f"Base de datos restaurada exitosamente desde '{archivo_limpio}'.",
        "archivo_restaurado": archivo_limpio,
        "fecha": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }


def obtener_ruta_backup(nombre_archivo: str) -> Optional[str]:
    """Retorna la ruta absoluta segura a un archivo de respaldo específico."""
    asegurar_directorio_backups()
    archivo_limpio = os.path.basename(nombre_archivo)
    ruta = os.path.join(BACKUP_DIR, archivo_limpio)
    return ruta if os.path.isfile(ruta) else None


def obtener_ruta_bd_actual() -> str:
    """Retorna la ruta del archivo de base de datos en producción."""
    return DB_PATH


if __name__ == "__main__":
    print("Probando módulo de backups...")
    resultado = crear_copia_seguridad(comentario="test_inicial")
    print("Backup creado:", resultado)
    print("\nBackups disponibles:")
    for b in listar_copias_seguridad():
        print(f" - {b['archivo']} ({b['tamano_formateado']}) del {b['fecha']}")

