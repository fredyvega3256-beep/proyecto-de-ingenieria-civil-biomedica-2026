import os
import re
import sys
import time
import json
import atexit
import shutil
import logging
import threading
import subprocess
import requests
from typing import List, Dict, Optional, Any
from pathlib import Path
from google import genai
from google.genai import types

logger = logging.getLogger("GestorModelos")

# Cargar automáticamente variables de entorno desde archivo .env si existe
ENV_PATH = Path(__file__).with_name(".env")
if ENV_PATH.is_file():
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))

# -------------------------------------------------------------
# CONFIGURACIÓN OLLAMA (MOTOR LOCAL - RTX 2050 / GPU)
# Usamos 127.0.0.1 en Windows para evitar el retraso de 2000ms de resolución IPv6 (::1)
# -------------------------------------------------------------
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").replace("localhost", "127.0.0.1")

# Modelos clasificados por perfil de capacidad y uso de memoria (RTX 2050 4GB VRAM + 12GB RAM)
MODELOS_OLLAMA_COMPLEJOS = [
    "qwen2.5:7b",
    "llama3.1:8b",
    "mistral:7b",
    "gemma2:9b",
    "qwen2.5:14b"
]

MODELOS_OLLAMA_LIGEROS = [
    "qwen3:4b",
    "qwen2.5:3b",
    "llama3.2:3b",
    "phi3:mini"
]

MODELOS_OLLAMA_PREFERIDOS = MODELOS_OLLAMA_COMPLEJOS + MODELOS_OLLAMA_LIGEROS

# Registro del último modelo y latencia ejecutados para telemetría
ULTIMA_EJECUCION_IA: Dict[str, Any] = {
    "motor": "local",
    "modelo": "ninguno",
    "latencia_ms": 0.0
}


_OLLAMA_SESSION = requests.Session()
_OLLAMA_CACHE = {"ts": 0.0, "ok": False, "modelos": []}
_OLLAMA_LOCK = threading.Lock()
_OLLAMA_AUTOSTART_INTENTADO = False
_OLLAMA_PROC = None


def _tiene_consola_windows() -> bool:
    if os.name != "nt":
        return True
    try:
        import ctypes
        return bool(ctypes.windll.kernel32.GetConsoleWindow())
    except Exception:
        return bool(sys.stdout and hasattr(sys.stdout, "isatty") and sys.stdout.isatty())


def _existe_proceso_ollama_windows() -> bool:
    """Detecta sin abrir subprocesos si `ollama.exe` o `ollama app.exe` ya están en ejecución en Windows."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap in (0, -1, wintypes.HANDLE(-1).value):
            return False
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                exe = (entry.szExeFile or "").strip().lower()
                if exe in ("ollama.exe", "ollama app.exe"):
                    return True
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return False
    return False


def asegurar_ollama_activo(url: str = OLLAMA_BASE_URL, esperar_seg: float = 0.0) -> bool:
    """
    Si Ollama no está escuchando en 127.0.0.1:11434 ni ya en ejecución en Windows pero el binario
    `ollama` está instalado, lanza `ollama serve` en segundo plano heredando la consola actual en
    silencio (sin DETACHED_PROCESS, evitando que sus subprocesos GPU/runner abran ventanas de terminal).
    """
    global _OLLAMA_AUTOSTART_INTENTADO, _OLLAMA_PROC
    if comprobar_ollama_disponible(url):
        return True
    with _OLLAMA_LOCK:
        if comprobar_ollama_disponible(url):
            return True
        ya_corriendo = _existe_proceso_ollama_windows()
        debe_lanzar = (
            (not ya_corriendo)
            and (not _OLLAMA_AUTOSTART_INTENTADO)
            and (_OLLAMA_PROC is None or _OLLAMA_PROC.poll() is not None)
        )
        if debe_lanzar:
            _OLLAMA_AUTOSTART_INTENTADO = True
            binario = shutil.which("ollama")
            if not binario:
                cand = Path.home() / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe"
                if cand.is_file():
                    binario = str(cand)
            if not binario:
                return False
            try:
                kwargs: Dict[str, Any] = {
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL,
                }
                # En Windows: si ya existe consola (terminal de buscar_snomed.py), heredarla con DEVNULL
                # evita que ollama y sus workers CUDA/Vulkan abran ventanas emergentes. Solo usar
                # CREATE_NO_WINDOW + SW_HIDE cuando no existe consola (p. ej. pythonw.exe); NUNCA DETACHED_PROCESS.
                if os.name == "nt" and not _tiene_consola_windows():
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    si.wShowWindow = 0
                    kwargs["startupinfo"] = si
                _OLLAMA_PROC = subprocess.Popen([binario, "serve"], **kwargs)
                print("[IA LOCAL] Iniciando servicio Ollama en segundo plano (127.0.0.1:11434)...")
            except Exception as exc:
                logger.debug(f"No se pudo auto-iniciar Ollama: {exc}")
                return False
    if esperar_seg > 0:
        fin = time.time() + esperar_seg
        while time.time() < fin:
            _OLLAMA_CACHE["ts"] = 0.0
            if comprobar_ollama_disponible(url):
                return True
            time.sleep(0.4)
    return False


def detener_ollama_autoiniciado() -> None:
    """Detiene limpiamente el proceso `ollama serve` si fue iniciado automáticamente por este servidor."""
    global _OLLAMA_PROC
    with _OLLAMA_LOCK:
        proc = _OLLAMA_PROC
        _OLLAMA_PROC = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


atexit.register(detener_ollama_autoiniciado)


def comprobar_ollama_disponible(url: str = OLLAMA_BASE_URL) -> bool:
    """Verifica rápidamente si el servicio de Ollama está activo y respondiendo localmente (con caché de 10s)."""
    ahora = time.time()
    if ahora - _OLLAMA_CACHE["ts"] < 10.0:
        return _OLLAMA_CACHE["ok"]
    try:
        resp = _OLLAMA_SESSION.get(f"{url}/api/tags", timeout=0.5)
        ok = (resp.status_code == 200)
        if ok:
            data = resp.json()
            _OLLAMA_CACHE["modelos"] = [m.get("name") for m in data.get("models", []) if m.get("name")]
    except Exception:
        ok = False
    _OLLAMA_CACHE["ts"] = ahora
    _OLLAMA_CACHE["ok"] = ok
    return ok


def obtener_modelos_ollama(url: str = OLLAMA_BASE_URL) -> List[str]:
    """Retorna la lista de modelos descargados y disponibles en Ollama local (usando caché en memoria)."""
    ahora = time.time()
    if _OLLAMA_CACHE["modelos"] and (ahora - _OLLAMA_CACHE["ts"] < 30.0):
        return _OLLAMA_CACHE["modelos"]
    try:
        resp = _OLLAMA_SESSION.get(f"{url}/api/tags", timeout=0.4)
        if resp.status_code == 200:
            data = resp.json()
            modelos = [m.get("name") for m in data.get("models", []) if m.get("name")]
            _OLLAMA_CACHE["modelos"] = modelos
            _OLLAMA_CACHE["ok"] = True
            _OLLAMA_CACHE["ts"] = ahora
            return modelos
    except Exception as e:
        logger.debug(f"No se pudieron listar modelos de Ollama: {e}")
    return []


def seleccionar_mejor_modelo_ollama(
    modelos_disponibles: Optional[List[str]] = None,
    es_compleja: bool = False
) -> str:
    """
    Selecciona el modelo local óptimo priorizando SIEMPRE los modelos compactos (3B como qwen2.5:3b / llama3.2:3b)
    que caben 100% en los 4GB VRAM de la GPU RTX 2050 para garantizar latencias bajas (< 1.5s - 2.5s),
    evitando el volcado a RAM de CPU que producen los modelos 7B/8B.
    """
    disponibles = modelos_disponibles if modelos_disponibles is not None else obtener_modelos_ollama()
    if not disponibles:
        return "qwen2.5:3b"

    # 1. Priorizar SIEMPRE modelos ligeros (3B) para máxima velocidad en GPU RTX 2050
    for pref in MODELOS_OLLAMA_LIGEROS:
        for disp in disponibles:
            if disp == pref or disp.startswith(pref + ":") or disp.startswith(pref):
                return disp

    # 2. Si solo tiene modelos 7B/8B instalados, usarlos como respaldo
    for pref in MODELOS_OLLAMA_COMPLEJOS:
        for disp in disponibles:
            if disp == pref or disp.startswith(pref + ":") or disp.startswith(pref):
                return disp

    # Prioridad de respaldo: primer modelo que no sea de visión pura
    for disp in disponibles:
        if not any(v in disp.lower() for v in ["llava", "vision", "clip"]):
            return disp

    return disponibles[0]


def precalentar_modelo_ollama(url: str = OLLAMA_BASE_URL, modelo: Optional[str] = None) -> bool:
    """
    Carga en VRAM (RTX 2050) el modelo local ligero prioritario (qwen3:4b) con keep_alive=30m
    para que el primer clic en 'Filtrar ruido' responda en segundos sin espera de carga en frío.
    """
    if not asegurar_ollama_activo(url=url, esperar_seg=12.0):
        return False
    modelos_locales = obtener_modelos_ollama(url)
    if not modelos_locales:
        return False
    mod = modelo if (modelo and modelo in modelos_locales) else seleccionar_mejor_modelo_ollama(modelos_locales, es_compleja=False)
    try:
        payload: Dict[str, Any] = {
            "model": mod,
            "messages": [{"role": "user", "content": "ok"}],
            "stream": False,
            "keep_alive": "30m",
            "options": {"num_ctx": 512, "num_predict": 4},
        }
        if "qwen3" in mod.lower():
            payload["think"] = False
        resp = _OLLAMA_SESSION.post(f"{url}/api/chat", json=payload, timeout=30.0)
        if resp.status_code == 200:
            print(f"[IA LOCAL] Modelo '{mod}' precalentado en GPU VRAM (keep_alive=30m).")
            return True
    except Exception as exc:
        logger.debug(f"Precalentamiento Ollama omitido: {exc}")
    return False


def ejecutar_con_ollama(
    texto_libre: str,
    system_prompt: str,
    schema_dict: Dict[str, Any],
    modelo: Optional[str] = None,
    url: str = OLLAMA_BASE_URL,
    timeout: float = 18.0,
    user_prompt_prefix: str = "Extrae la ficha clínica en JSON:",
    num_ctx: int = 2048,
    num_predict: int = 420
) -> Dict[str, Any]:
    """
    Ejecuta la extracción o filtrado clínico en el motor local Ollama con ventana de contexto optimizada,
    think=False para familia Qwen3 y keep_alive activo para respuesta estable en GPU RTX 2050.
    """
    modelos_locales = obtener_modelos_ollama(url)
    if not modelos_locales:
        raise ConnectionError(f"Ollama no está en ejecución en {url} o no tiene modelos instalados.")

    if modelo and modelo in modelos_locales:
        modelo_a_usar = modelo
    else:
        modelo_a_usar = seleccionar_mejor_modelo_ollama(modelos_locales, es_compleja=False)

    endpoint = f"{url}/api/chat"
    payload: Dict[str, Any] = {
        "model": modelo_a_usar,
        "messages": [
            {
                "role": "system",
                "content": system_prompt
            },
            {
                "role": "user",
                "content": f"{user_prompt_prefix}\n{texto_libre}"
            }
        ],
        "format": schema_dict,
        "stream": False,
        "keep_alive": "30m",
        "options": {
            "temperature": 0.0,
            "num_ctx": num_ctx,
            "num_predict": num_predict
        }
    }
    if "qwen3" in modelo_a_usar.lower():
        payload["think"] = False

    inicio = time.time()
    try:
        resp = _OLLAMA_SESSION.post(endpoint, json=payload, timeout=timeout)
        resp.raise_for_status()
        duracion_ms = round((time.time() - inicio) * 1000, 1)
        duracion = round(duracion_ms / 1000.0, 2)
        data = resp.json()
        contenido_str = data.get("message", {}).get("content", "").strip()
        ULTIMA_EJECUCION_IA["motor"] = "Ollama Local"
        ULTIMA_EJECUCION_IA["modelo"] = modelo_a_usar
        ULTIMA_EJECUCION_IA["latencia_ms"] = duracion_ms
        print(f"[IA LOCAL ACTIVA] Extraccion procesada con '{modelo_a_usar}' en RTX 2050 ({duracion}s / {duracion_ms}ms)")
        return json.loads(contenido_str)
    except Exception as e:
        logger.error(f"Error procesando con Ollama ({modelo_a_usar}): {e}")
        raise e


# -------------------------------------------------------------
# CONFIGURACIÓN GEMINI (GOOGLE AI STUDIO - CLOUD)
# Ordenados por menor latencia real verificada (~800ms - 1.1s) y disponibilidad
# -------------------------------------------------------------
LISTA_MODELOS_PRIORIDAD = [
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
    "gemini-3.5-flash",
    "gemini-flash-latest",
    "gemini-3.8-flash"
]

# Mapeo de alias antiguos o lentos a modelos rápidos activos cuando fallan
ALIAS_MODELOS_RAPIDOS = {
    "gemini-3.5-flash-lite": "gemini-flash-lite-latest",
}

# Diccionario para registrar modelos temporalmente saturados con tiempo de expiración
_cooldowns: Dict[str, float] = {}


def obtener_cliente_gemini(api_key: Optional[str] = None, timeout_ms: int = 12000) -> Optional[genai.Client]:
    """Obtiene cliente de Google GenAI con timeout estricto para evitar bloqueos por 503."""
    key = api_key or os.environ.get("GEMINI_API_KEY")
    if not key:
        env_path = Path(__file__).with_name(".env")
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() == "GEMINI_API_KEY":
                        key = v.strip().strip('"').strip("'")
                        os.environ["GEMINI_API_KEY"] = key
                        break
    if not key:
        return None
    try:
        return genai.Client(api_key=key, http_options=types.HttpOptions(timeout=timeout_ms))
    except Exception:
        return genai.Client(api_key=key)


def obtener_modelos_activos() -> List[str]:
    """Retorna la lista de modelos priorizando los que NO están en cooldown por límite de cuota o 503."""
    ahora = time.time()
    disponibles = []
    en_espera = []

    for mod in LISTA_MODELOS_PRIORIDAD:
        expira = _cooldowns.get(mod, 0)
        if ahora >= expira:
            disponibles.append(mod)
        else:
            en_espera.append((mod, int(expira - ahora)))

    if en_espera:
        logger.debug(f"Modelos en enfriamiento temporal: {en_espera}")

    return disponibles if disponibles else LISTA_MODELOS_PRIORIDAD[:2]


def registrar_error_modelo(modelo: str, error: Exception):
    """Calcula y aplica cooldown según el tipo de error (429 cuota, 503 saturación, timeout, etc.)."""
    error_str = str(error)
    ahora = time.time()

    if "429" in error_str or "RESOURCE_EXHAUSTED" in error_str:
        _cooldowns[modelo] = ahora + 90.0
        print(f"\n[ROTACION IA] Limite de cuota (429) alcanzado en '{modelo}'. Pausando 90s y rotando al modelo rápido...")
    elif "503" in error_str or "UNAVAILABLE" in error_str or "timed out" in error_str.lower() or "timeout" in error_str.lower():
        _cooldowns[modelo] = ahora + 120.0
        print(f"\n[ROTACION IA] Alta demanda o timeout en '{modelo}'. Pausando 120s y rotando al modelo rápido...")
    elif "404" in error_str or "NOT_FOUND" in error_str:
        _cooldowns[modelo] = ahora + 86400.0
        print(f"\n[ROTACION IA] Modelo '{modelo}' retirado (404). Desactivado de la rotacion.")
    else:
        _cooldowns[modelo] = ahora + 30.0
        print(f"\n[ROTACION IA] Error en '{modelo}': {error}. Rotando al siguiente modelo disponible...")


def ejecutar_con_failover(
    client: genai.Client,
    contents: Any,
    config: Optional[types.GenerateContentConfig] = None,
    modelo_preferido: Optional[str] = None
):
    """
    Ejecuta generate_content usando el modelo preferido (si no está en cooldown por 503/404)
    y rotando instantáneamente a los modelos de baja latencia (gemini-flash-lite-latest / gemini-3-flash-preview)
    si ocurre saturación o timeout.
    """
    ahora = time.time()
    modelos = obtener_modelos_activos()

    pref = ALIAS_MODELOS_RAPIDOS.get(modelo_preferido or "", modelo_preferido)
    # Si el modelo preferido fue gemini-3.8-flash (que suele tener alta demanda/latencia >30s)
    # y el usuario no lo forzó explícitamente o está en cooldown, priorizar los modelos rápidos (<1s)
    if pref and ahora >= _cooldowns.get(pref, 0):
        if pref in modelos:
            modelos.remove(pref)
        modelos.insert(0, pref)

    ultimo_error = None
    for modelo_actual in modelos:
        try:
            inicio = time.time()
            respuesta = client.models.generate_content(
                model=modelo_actual,
                contents=contents,
                config=config
            )
            duracion_ms = round((time.time() - inicio) * 1000, 1)
            duracion = round(duracion_ms / 1000.0, 2)
            ULTIMA_EJECUCION_IA["motor"] = "Gemini Cloud"
            ULTIMA_EJECUCION_IA["modelo"] = modelo_actual
            ULTIMA_EJECUCION_IA["latencia_ms"] = duracion_ms
            print(f"[IA NUBE ACTIVA] Respuesta generada exitosamente con '{modelo_actual}' ({duracion}s / {duracion_ms}ms)")
            return respuesta
        except Exception as e:
            registrar_error_modelo(modelo_actual, e)
            ultimo_error = e

    raise RuntimeError(f"Todos los modelos disponibles en la rotación fallaron: {ultimo_error}")


def obtener_estado_ia() -> Dict[str, Any]:
    """Retorna el diagnóstico completo de motores disponibles (Ollama Local vs Gemini Nube)."""
    ollama_activo = comprobar_ollama_disponible()
    modelos_ollama = obtener_modelos_ollama() if ollama_activo else []
    modelo_local_sugerido = seleccionar_mejor_modelo_ollama(modelos_ollama, es_compleja=False) if modelos_ollama else None
    modelo_complejo_sugerido = seleccionar_mejor_modelo_ollama(modelos_ollama, es_compleja=True) if modelos_ollama else None
    tiene_modelo_complejo = any(any(m.startswith(c) for c in MODELOS_OLLAMA_COMPLEJOS) for m in modelos_ollama)

    gemini_key = os.environ.get("GEMINI_API_KEY")
    gemini_activo = bool(gemini_key)
    modelos_gemini = obtener_modelos_activos() if gemini_activo else []

    return {
        "ollama": {
            "activo": ollama_activo,
            "url": OLLAMA_BASE_URL,
            "modelos": modelos_ollama,
            "modelo_activo": modelo_local_sugerido,
            "modelo_complejo_activo": modelo_complejo_sugerido if tiene_modelo_complejo else None,
            "tiene_modelo_7b": tiene_modelo_complejo,
            "aceleracion": "NVIDIA GeForce RTX 2050 (GPU)" if ollama_activo else "Motor NLP Local Activo (Ollama apagado)",
            "enrutamiento_dinamico": True
        },
        "gemini": {
            "activo": gemini_activo,
            "modelos_disponibles": modelos_gemini,
            "modelo_prioridad": modelos_gemini[0] if modelos_gemini else None
        },
        "ultima_ejecucion": ULTIMA_EJECUCION_IA,
        "motor_defecto": "local",
        "descripcion": "Modo estricto: la IA en la nube (Gemini) solo se ejecuta cuando seleccionas 'Solo Nube'."
    }
