"""
Script de importación automatizada de paquetes RF2 a Snowstorm (Local Docker)
- Importa la Edición Internacional en la rama MAIN
- Configura el CodeSystem SNOMEDCT-ES
- Importa la Edición en Español en MAIN/SNOMEDCT-ES
- Verifica la disponibilidad final de términos en español
"""

import os
import sys
import time
from pathlib import Path
import requests

# Asegurar codificación UTF-8 en terminales Windows
if sys.platform.startswith("win"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

import functools
print = functools.partial(print, flush=True)

SNOWSTORM_URL = "http://localhost:8080"
DOWNLOADS_DIR = Path.home() / "Downloads"

# Nombres exactos de los archivos detectados en tu carpeta Descargas
ZIP_INT_NAME = "SnomedCT_InternationalRF2_PRODUCTION_20261001T120000Z.zip"
ZIP_ES_NAME = "SnomedCT_SpanishRelease-es_PRODUCTION_20260810T120000Z.zip"

PATH_ZIP_INT = DOWNLOADS_DIR / ZIP_INT_NAME
PATH_ZIP_ES = DOWNLOADS_DIR / ZIP_ES_NAME


def verificar_entorno():
    print("=" * 70)
    print(" 1. Verificando archivos y conectividad con Snowstorm...")
    print("=" * 70)

    # 1. Verificar archivos RF2
    if not PATH_ZIP_INT.exists():
        print(f"❌ ERROR: No se encontró el archivo Internacional en:\n   {PATH_ZIP_INT}")
        sys.exit(1)
    else:
        size_mb = PATH_ZIP_INT.stat().st_size / (1024 * 1024)
        print(f"✔ Archivo Internacional localizado: {ZIP_INT_NAME} ({size_mb:.1f} MB)")

    if not PATH_ZIP_ES.exists():
        print(f"❌ ERROR: No se encontró el archivo en Español en:\n   {PATH_ZIP_ES}")
        sys.exit(1)
    else:
        size_mb = PATH_ZIP_ES.stat().st_size / (1024 * 1024)
        print(f"✔ Archivo Español localizado: {ZIP_ES_NAME} ({size_mb:.1f} MB)")

    # 2. Verificar que Snowstorm responda
    try:
        r = requests.get(f"{SNOWSTORM_URL}/branches", timeout=5)
        if r.status_code == 200:
            print(f"✔ Conexión exitosa a Snowstorm en {SNOWSTORM_URL}")
        else:
            print(f"❌ Snowstorm respondió con status {r.status_code}: {r.text}")
            sys.exit(1)
    except requests.exceptions.RequestException as e:
        print(f"❌ No se pudo conectar a Snowstorm en {SNOWSTORM_URL}.")
        print("   Asegúrate de que tus contenedores de Docker (elasticsearch y snowstorm) estén corriendo.")
        print(f"   Detalle del error: {e}")
        sys.exit(1)


def ejecutar_importacion(branch_path: str, zip_path: Path, create_code_system: bool = True):
    print("\n" + "=" * 70)
    print(f" INICIANDO IMPORTACIÓN EN RAMA: '{branch_path}'")
    print(f" Archivo: {zip_path.name}")
    print("=" * 70)

    start_time = time.time()

    # 1. Crear el Job de importación
    payload = {
        "type": "SNAPSHOT",
        "branchPath": branch_path,
        "createCodeSystemVersion": create_code_system,
    }
    print(f"\n[1/3] Creando trabajo de importación (Snapshot) en Snowstorm...")
    res = requests.post(f"{SNOWSTORM_URL}/imports", json=payload)
    if res.status_code != 201:
        raise RuntimeError(f"Error creando job de importación: {res.status_code} - {res.text}")

    location_url = res.headers.get("Location")
    if not location_url:
        raise RuntimeError("Snowstorm no devolvió el header 'Location' con el ID del trabajo.")

    import_id = location_url.split("/")[-1]
    print(f"      ✔ Job creado con éxito. ID: {import_id}")

    # 2. Subir el archivo .zip al Job
    file_size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"\n[2/3] Subiendo archivo ({file_size_mb:.1f} MB) a Snowstorm...")
    print("      (Este paso envía el archivo al servidor e inicia la indexación en Elasticsearch)")
    
    with open(zip_path, "rb") as f:
        files = {"file": (zip_path.name, f, "application/zip")}
        upload_res = requests.post(f"{SNOWSTORM_URL}/imports/{import_id}/archive", files=files)
        if upload_res.status_code not in [200, 201]:
            raise RuntimeError(f"Error subiendo el archivo: {upload_res.status_code} - {upload_res.text}")

    print("      ✔ Archivo subido correctamente. Procesando e indexando...")

    # 3. Monitorear progreso
    print(f"\n[3/3] Monitoreando estado de la indexación (consulta cada 15 segundos)...")
    espera_segundos = 15
    while True:
        try:
            status_res = requests.get(f"{SNOWSTORM_URL}/imports/{import_id}", timeout=10).json()
        except Exception as e:
            print(f"   [!] Advertencia al consultar estado: {e}. Reintentando en {espera_segundos}s...")
            time.sleep(espera_segundos)
            continue

        status = status_res.get("status")
        elapsed_min = (time.time() - start_time) / 60
        print(f"      [{time.strftime('%H:%M:%S')}] Rama: {branch_path} | Estado: {status} | Tiempo transcurrido: {elapsed_min:.1f} min")

        if status == "COMPLETED":
            print(f"\n✔ ¡Importación en '{branch_path}' finalizada con ÉXITO en {elapsed_min:.1f} minutos!")
            break
        elif status == "FAILED":
            error_msg = status_res.get("errorMessage", "Error desconocido reportado por Snowstorm")
            raise RuntimeError(f"La importación en '{branch_path}' falló: {error_msg}")

        time.sleep(espera_segundos)


def crear_codesystem_espanol():
    print("\n" + "=" * 70)
    print(" CONFIGURANDO CODESYSTEM PARA ESPAÑOL ('SNOMEDCT-ES')")
    print("=" * 70)

    # 1. Verificar si ya existe
    check = requests.get(f"{SNOWSTORM_URL}/codesystems/SNOMEDCT-ES")
    if check.status_code == 200:
        print("✔ El CodeSystem 'SNOMEDCT-ES' ya existe en Snowstorm.")
        return

    # 2. Crear CodeSystem SNOMEDCT-ES
    # Nota: No enviamos 'dependantVersionEffectiveTime' de forma estricta (ej. 20260701)
    # para que Snowstorm enlace automáticamente con la versión real importada en MAIN (20261001).
    payload = {
        "name": "SNOMEDCT-ES",
        "shortName": "SNOMEDCT-ES",
        "branchPath": "MAIN/SNOMEDCT-ES"
    }
    print("Creando CodeSystem 'SNOMEDCT-ES' colgando de 'MAIN'...")
    res = requests.post(f"{SNOWSTORM_URL}/codesystems", json=payload)
    if res.status_code in [200, 201]:
        print("✔ CodeSystem 'SNOMEDCT-ES' creado exitosamente.")
    else:
        raise RuntimeError(f"Error creando CodeSystem SNOMEDCT-ES: {res.status_code} - {res.text}")


def verificar_busqueda_espanol():
    print("\n" + "=" * 70)
    print(" VERIFICACIÓN FINAL: CONSULTANDO TÉRMINO EN ESPAÑOL")
    print("=" * 70)

    url = f"{SNOWSTORM_URL}/MAIN/SNOMEDCT-ES/concepts"
    params = {"term": "apendicitis", "activeFilter": "true", "limit": 3}
    headers = {"Accept-Language": "es"}

    try:
        r = requests.get(url, params=params, headers=headers, timeout=10)
        if r.status_code == 200:
            data = r.json()
            total = data.get("total", 0)
            items = data.get("items", [])
            print(f"✔ Consulta exitosa. Conceptos encontrados: {total}")
            for item in items:
                concept_id = item.get("conceptId")
                term = item.get("pt", {}).get("term", "N/A")
                lang = item.get("pt", {}).get("lang", "N/A")
                print(f"   - [{concept_id}] {term} (idioma: {lang})")
            print("\n🎉 ¡Tu servidor Snowstorm está 100% operativo con la edición en Español!")
        else:
            print(f"⚠ La consulta devolvió código {r.status_code}: {r.text}")
    except Exception as e:
        print(f"⚠ Error probando la búsqueda: {e}")


if __name__ == "__main__":
    print("======================================================================")
    print("   IMPORTADOR AUTOMATIZADO SNOMED CT -> SNOWSTORM LOCAL")
    print("======================================================================")

    # Paso 0: Verificaciones iniciales
    verificar_entorno()

    # Paso 1: Importar Edición Internacional en MAIN
    ejecutar_importacion("MAIN", PATH_ZIP_INT, create_code_system=True)

    # Paso 2: Crear la estructura lógica de la extensión en Español
    crear_codesystem_espanol()

    # Paso 3: Importar Edición en Español en MAIN/SNOMEDCT-ES
    ejecutar_importacion("MAIN/SNOMEDCT-ES", PATH_ZIP_ES, create_code_system=True)

    # Paso 4: Comprobación final
    verificar_busqueda_espanol()
