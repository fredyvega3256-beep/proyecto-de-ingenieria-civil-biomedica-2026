"""
Gestor de Túnel HTTPS Oficial Verificado (Cloudflare Tunnel) para PC y Móvil.

Comportamiento de ciclo de vida y seguridad:
  1. Reutilización inteligente: si el proceso `cloudflared.exe` guardado en `tools/.tunel_activo.json`
     sigue vivo para el mismo puerto y su DNS sigue vigente en Cloudflare, se reutiliza la MISMA URL
     HTTPS sin cambiarla al reiniciar `buscar_snomed.py`.
  2. Limpieza estricta de huérfanos: al iniciar (tanto al reutilizar como al crear un túnel nuevo),
     se cierran automáticamente todos los procesos `cloudflared.exe` sobrantes/viejos para garantizar
     que SIEMPRE exista a lo sumo UNA sola URL de Cloudflare activa y nunca queden enlaces viejos vivos.
  3. Sin ruptura de pipe: `cloudflared.exe` escribe a `tools/.cloudflared_tunel.log` en lugar de un
     pipe en memoria para mantenerse estable entre reinicios de Python.
"""

from __future__ import annotations

import atexit
import ctypes
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

BASE_DIR = Path(__file__).resolve().parent
DIR_TOOLS = BASE_DIR / "tools"
BINARIO_LOCAL_WIN = DIR_TOOLS / "cloudflared.exe"
BINARIO_LOCAL_UNIX = DIR_TOOLS / "cloudflared"
ARCHIVO_ESTADO_TUNEL = DIR_TOOLS / ".tunel_activo.json"
ARCHIVO_LOG_TUNEL = DIR_TOOLS / ".cloudflared_tunel.log"
URL_DESCARGA_WIN_AMD64 = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
)
REGEX_URL_TRYCLOUDFLARE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


# ---------------------------------------------------------------------------
# Utilidades nativas de inspección y limpieza de procesos cloudflared (Windows/POSIX)
# ---------------------------------------------------------------------------
def _listar_procesos_cloudflared_win() -> List[Tuple[int, str]]:
    """Lista `(pid, ruta_exe)` de todos los procesos `cloudflared.exe` activos usando kernel32."""
    if os.name != "nt":
        return []
    resultado: List[Tuple[int, str]] = []
    try:
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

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
            return []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                exe_name = (entry.szExeFile or "").strip().lower()
                if exe_name == "cloudflared.exe":
                    pid = int(entry.th32ProcessID)
                    ruta_completa = ""
                    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                    if hproc:
                        try:
                            buf = ctypes.create_unicode_buffer(1024)
                            sz = wintypes.DWORD(len(buf))
                            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
                                ruta_completa = buf.value
                        finally:
                            kernel32.CloseHandle(hproc)
                    resultado.append((pid, ruta_completa))
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return []
    return resultado


def _terminar_pid(pid: int) -> bool:
    """Termina de forma segura un proceso por PID en Windows o POSIX."""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            PROCESS_TERMINATE = 0x0001
            kernel32 = ctypes.windll.kernel32
            hproc = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
            if not hproc:
                return False
            try:
                ok = bool(kernel32.TerminateProcess(hproc, 1))
                if ok:
                    kernel32.WaitForSingleObject(hproc, 1500)
                return ok
            finally:
                kernel32.CloseHandle(hproc)
        except Exception:
            return False
    try:
        os.kill(int(pid), 15)
        return True
    except Exception:
        return False


def _es_proceso_cloudflared_vivo(pid: int) -> bool:
    """Verifica si un PID corresponde actualmente a un proceso `cloudflared` activo."""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not hproc:
                return False
            try:
                exit_code = wintypes.DWORD(0)
                if not kernel32.GetExitCodeProcess(hproc, ctypes.byref(exit_code)):
                    return False
                if exit_code.value != STILL_ACTIVE:
                    return False
                buf = ctypes.create_unicode_buffer(1024)
                sz = wintypes.DWORD(len(buf))
                if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
                    return Path(buf.value).name.lower() == "cloudflared.exe"
                return True
            finally:
                kernel32.CloseHandle(hproc)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def _limpiar_tuneles_huerfanos(excluir_pid: Optional[int] = None) -> int:
    """
    Cierra todos los procesos `cloudflared.exe` antiguos/huérfanos en Windows (excepto `excluir_pid`)
    para que nunca queden URLs viejas respondiendo hacia el servidor local.
    """
    if os.name != "nt":
        return 0
    eliminados = 0
    ruta_esperada = str(BINARIO_LOCAL_WIN.resolve()).lower()
    for pid, ruta in _listar_procesos_cloudflared_win():
        if excluir_pid and pid == int(excluir_pid):
            continue
        # Terminar procesos lanzados desde nuestro tools/cloudflared.exe o cualquier cloudflared.exe huérfano
        ruta_low = (ruta or "").lower()
        if not ruta_low or ruta_low == ruta_esperada or Path(ruta_low).name == "cloudflared.exe":
            if _terminar_pid(pid):
                eliminados += 1
    return eliminados


class GestorTunelHTTPS:
    """Administra el ciclo de vida del proceso `cloudflared` y garantiza una sola URL HTTPS activa."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proceso: Optional[subprocess.Popen] = None
        self._pid_activo: int = 0
        self._url_base: str = ""
        self._hostname: str = ""
        self._puerto_local: int = 8000
        self._ultimo_error: str = ""
        self._protocolo_usado: str = "http2"
        self._iniciando: bool = False
        self._es_tunel_fijo: bool = False
        self._reutilizado: bool = False
        atexit.register(lambda: self.detener(forzar=False))

    def _leer_estado_persistido(self) -> Optional[Dict[str, Any]]:
        try:
            if not ARCHIVO_ESTADO_TUNEL.is_file():
                return None
            data = json.loads(ARCHIVO_ESTADO_TUNEL.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("pid") and data.get("url_base"):
                return data
        except Exception:
            pass
        return None

    def _guardar_estado_persistido(self) -> None:
        with self._lock:
            payload = {
                "pid": self._pid_activo,
                "url_base": self._url_base,
                "hostname": self._hostname,
                "puerto_local": self._puerto_local,
                "protocolo": self._protocolo_usado,
                "es_tunel_fijo": self._es_tunel_fijo,
                "actualizado_en": time.time(),
            }
        if not payload["pid"] or not payload["url_base"]:
            return
        try:
            DIR_TOOLS.mkdir(parents=True, exist_ok=True)
            ARCHIVO_ESTADO_TUNEL.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _borrar_estado_persistido(self) -> None:
        try:
            ARCHIVO_ESTADO_TUNEL.unlink(missing_ok=True)
        except Exception:
            pass

    def _tunel_esta_vivo_nolock(self) -> bool:
        if self._proceso is not None:
            if self._proceso.poll() is None:
                return True
            self._proceso = None
        if self._pid_activo > 0:
            if _es_proceso_cloudflared_vivo(self._pid_activo):
                return True
            self._pid_activo = 0
        return False

    def localizar_binario(self, auto_descargar: bool = True) -> Optional[Path]:
        """Busca `cloudflared` en `tools/`, en el PATH del sistema o lo descarga automáticamente en Windows."""
        candidato_local = BINARIO_LOCAL_WIN if os.name == "nt" else BINARIO_LOCAL_UNIX
        if candidato_local.is_file() and candidato_local.stat().st_size > 1_000_000:
            return candidato_local

        en_path = shutil.which("cloudflared")
        if en_path:
            return Path(en_path)

        if auto_descargar and os.name == "nt":
            try:
                DIR_TOOLS.mkdir(parents=True, exist_ok=True)
                tmp_path = BINARIO_LOCAL_WIN.with_suffix(".exe.tmp")
                resp = requests.get(URL_DESCARGA_WIN_AMD64, stream=True, timeout=30)
                resp.raise_for_status()
                with open(tmp_path, "wb") as f_out:
                    for chunk in resp.iter_content(chunk_size=262_144):
                        if chunk:
                            f_out.write(chunk)
                if tmp_path.stat().st_size > 1_000_000:
                    tmp_path.replace(BINARIO_LOCAL_WIN)
                    return BINARIO_LOCAL_WIN
                tmp_path.unlink(missing_ok=True)
            except Exception as exc:
                self._ultimo_error = f"No se pudo descargar cloudflared automáticamente: {exc}"
        return None

    def _verificar_dns_resuelve_rapido(self, host: str, timeout: float = 2.5) -> bool:
        """Comprueba vía DoH (1.1.1.1) si el subdominio Cloudflare todavía resuelve activamente."""
        if not host:
            return False
        try:
            r = requests.get(
                "https://1.1.1.1/dns-query",
                params={"name": host, "type": "A"},
                headers={"Accept": "application/dns-json"},
                timeout=timeout,
            )
            if r.status_code == 200:
                data = r.json()
                return bool(data.get("Status") == 0 and data.get("Answer"))
        except Exception:
            pass
        return False

    def _esperar_propagacion_dns(self, host: str, max_espera: float = 8.0) -> None:
        """
        Consulta DNS-over-HTTPS (1.1.1.1) sin contaminar la caché DNS negativa local de Windows,
        asegurando que el subdominio *.trycloudflare.com ya resuelva antes de mostrar la URL al usuario.
        """
        if not host:
            return
        fin = time.monotonic() + max_espera
        while time.monotonic() < fin:
            if self._verificar_dns_resuelve_rapido(host, timeout=2.5):
                time.sleep(1.0)
                return
            time.sleep(0.8)

    def _intentar_reutilizar_tunel_guardado(self, puerto_local: int) -> bool:
        """
        Si existe un proceso `cloudflared.exe` previo vivo para el mismo puerto y su DNS sigue activo,
        lo adopta para conservar exactamente la misma URL de Cloudflare y mata cualquier otro huérfano.
        """
        reset_forzado = str(os.environ.get("CLOUDFLARE_RESET_TUNNEL", "") or "").strip().lower() in ("1", "true", "si")
        if reset_forzado:
            return False

        prev = self._leer_estado_persistido()
        if not prev:
            return False

        try:
            pid_prev = int(prev.get("pid") or 0)
            puerto_prev = int(prev.get("puerto_local") or 0)
        except (TypeError, ValueError):
            return False

        url_prev = str(prev.get("url_base") or "").strip().rstrip("/")
        host_prev = (urlparse(url_prev).hostname or "").strip().lower()
        es_fijo_prev = bool(prev.get("es_tunel_fijo"))

        if puerto_prev != int(puerto_local) or not url_prev.startswith("https://") or not host_prev:
            return False

        if not _es_proceso_cloudflared_vivo(pid_prev):
            self._borrar_estado_persistido()
            return False

        # Comprobar que Cloudflare todavía mantiene activo este subdominio (si no, desechar y crear uno limpio)
        if host_prev.endswith(".trycloudflare.com") and not self._verificar_dns_resuelve_rapido(host_prev, timeout=2.5):
            _terminar_pid(pid_prev)
            self._borrar_estado_persistido()
            return False

        # Eliminar cualquier OTRO proceso cloudflared.exe huérfano para garantizar 1 sola URL activa
        _limpiar_tuneles_huerfanos(excluir_pid=pid_prev)

        with self._lock:
            self._proceso = None
            self._pid_activo = pid_prev
            self._url_base = url_prev
            self._hostname = host_prev
            self._puerto_local = int(puerto_local)
            self._protocolo_usado = str(prev.get("protocolo") or "http2")
            self._es_tunel_fijo = es_fijo_prev
            self._reutilizado = True
            self._ultimo_error = ""
        return True

    def _lanzar_proceso(self, binario: Path, puerto_local: int, protocolo: str, timeout_segundos: float) -> bool:
        # Antes de abrir un túnel nuevo, cerrar TODOS los procesos cloudflared viejos para borrar URLs antiguas
        self.detener(forzar=True)
        _limpiar_tuneles_huerfanos(excluir_pid=None)

        with self._lock:
            self._url_base = ""
            self._hostname = ""
            self._puerto_local = int(puerto_local)
            self._protocolo_usado = protocolo
            self._es_tunel_fijo = False
            self._reutilizado = False
            self._ultimo_error = ""

        DIR_TOOLS.mkdir(parents=True, exist_ok=True)
        try:
            log_file = open(ARCHIVO_LOG_TUNEL, "w", encoding="utf-8", errors="replace")
        except OSError as exc:
            with self._lock:
                self._ultimo_error = f"No se pudo abrir archivo de log para cloudflared: {exc}"
            return False

        cmd = [
            str(binario),
            "tunnel",
            "--url",
            f"http://127.0.0.1:{int(puerto_local)}",
            "--no-autoupdate",
            "--protocol",
            protocolo,
        ]
        kwargs: Dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": log_file,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            kwargs["start_new_session"] = True

        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except OSError as exc:
            log_file.close()
            with self._lock:
                self._ultimo_error = f"Error ejecutando cloudflared: {exc}"
            return False
        finally:
            # El hijo heredó el descriptor; cerrar la copia en Python para evitar bloqueos de archivo
            try:
                log_file.close()
            except Exception:
                pass

        with self._lock:
            self._proceso = proc
            self._pid_activo = int(proc.pid)

        # Leer progresivamente el archivo de log hasta capturar URL + conexión registrada
        inicio = time.monotonic()
        url_encontrada = ""
        registrado = False
        while (time.monotonic() - inicio) < timeout_segundos:
            try:
                contenido = ARCHIVO_LOG_TUNEL.read_text(encoding="utf-8", errors="replace")
            except OSError:
                contenido = ""
            if not url_encontrada:
                m = REGEX_URL_TRYCLOUDFLARE.search(contenido)
                if m:
                    url_encontrada = m.group(0).rstrip("/")
            if "Registered tunnel connection" in contenido or "Connection registered" in contenido:
                registrado = True
            if url_encontrada and registrado:
                break
            if proc.poll() is not None:
                break
            time.sleep(0.2)

        if url_encontrada and proc.poll() is None:
            host = (urlparse(url_encontrada).hostname or "").lower()
            with self._lock:
                self._url_base = url_encontrada
                self._hostname = host
                self._ultimo_error = ""
            self._esperar_propagacion_dns(host, max_espera=8.0)
            self._guardar_estado_persistido()
            return True

        with self._lock:
            self._ultimo_error = (
                f"cloudflared ({protocolo}) no obtuvo URL HTTPS dentro de {int(timeout_segundos)}s."
            )
        self.detener(forzar=True)
        return False

    def iniciar(
        self,
        puerto_local: int = 8000,
        timeout_segundos: float = 16.0,
        auto_descargar: bool = True,
    ) -> Dict[str, Any]:
        """
        Inicia o reutiliza el túnel HTTPS oficial:
          1. Si ya hay un túnel vivo guardado para este puerto y su DNS sigue activo, conserva la MISMA URL
             y elimina cualquier otro `cloudflared.exe` sobrante.
          2. Si no existe o expiró, elimina todos los procesos `cloudflared.exe` viejos y crea uno solo nuevo.
        """
        estado_actual = self.estado()
        if estado_actual["activo"] and estado_actual["puerto_local"] == int(puerto_local):
            return estado_actual

        with self._lock:
            self._iniciando = True

        try:
            # 1. Intentar mantener exactamente la misma URL de Cloudflare si sigue viva y vigente
            if self._intentar_reutilizar_tunel_guardado(puerto_local):
                return self.estado()

            binario = self.localizar_binario(auto_descargar=auto_descargar)
            if not binario:
                with self._lock:
                    if not self._ultimo_error:
                        self._ultimo_error = (
                            "No se encontró 'cloudflared' en tools/cloudflared.exe ni en PATH."
                        )
                return self.estado()

            # 2. Soporte opcional para Cloudflare Named Tunnel con dominio permanente propio
            token_fijo = str(os.environ.get("CLOUDFLARE_TUNNEL_TOKEN", "") or "").strip()
            url_publica_fija = str(os.environ.get("CLOUDFLARE_PUBLIC_URL", "") or "").strip().rstrip("/")
            if token_fijo and url_publica_fija.startswith("https://"):
                ok_fijo = self._lanzar_tunel_nombrado(binario, puerto_local, token_fijo, url_publica_fija)
                if ok_fijo:
                    return self.estado()

            # 3. Quick Tunnel HTTP/2 (TCP 443): atraviesa firewalls hospitalarios/móviles sin bloqueos UDP
            ok = self._lanzar_proceso(binario, puerto_local, "http2", timeout_segundos)
            if not ok:
                ok = self._lanzar_proceso(binario, puerto_local, "auto", min(timeout_segundos, 12.0))
        finally:
            with self._lock:
                self._iniciando = False
        return self.estado()

    def _lanzar_tunel_nombrado(
        self,
        binario: Path,
        puerto_local: int,
        token: str,
        url_publica_fija: str,
    ) -> bool:
        self.detener(forzar=True)
        _limpiar_tuneles_huerfanos(excluir_pid=None)
        DIR_TOOLS.mkdir(parents=True, exist_ok=True)
        try:
            log_file = open(ARCHIVO_LOG_TUNEL, "w", encoding="utf-8", errors="replace")
        except OSError as exc:
            with self._lock:
                self._ultimo_error = f"No se pudo abrir archivo de log para cloudflared: {exc}"
            return False

        cmd = [str(binario), "tunnel", "--no-autoupdate", "--protocol", "http2", "run", "--token", token]
        kwargs: Dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": log_file,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except OSError as exc:
            log_file.close()
            with self._lock:
                self._ultimo_error = f"Error iniciando túnel nombrado cloudflared: {exc}"
                self._es_tunel_fijo = False
            return False
        finally:
            try:
                log_file.close()
            except Exception:
                pass

        with self._lock:
            self._proceso = proc
            self._pid_activo = int(proc.pid)
            self._url_base = url_publica_fija
            self._hostname = (urlparse(url_publica_fija).hostname or "").lower()
            self._puerto_local = int(puerto_local)
            self._protocolo_usado = "http2"
            self._es_tunel_fijo = True
            self._reutilizado = False
            self._ultimo_error = ""

        fin = time.monotonic() + 8.0
        while time.monotonic() < fin and proc.poll() is None:
            try:
                txt = ARCHIVO_LOG_TUNEL.read_text(encoding="utf-8", errors="replace")
                if "Registered tunnel connection" in txt or "Connection registered" in txt:
                    break
            except OSError:
                pass
            time.sleep(0.2)

        if proc.poll() is None:
            self._guardar_estado_persistido()
            return True
        self.detener(forzar=True)
        return False

    def detener(self, forzar: bool = False) -> None:
        """
        Detiene el túnel HTTPS.
        - Con `forzar=False` (por defecto al reiniciar Python): mantiene vivo el proceso `cloudflared`
          si `CLOUDFLARE_KILL_ON_EXIT` no está activo para conservar la MISMA URL HTTPS al volver a iniciar.
        - Con `forzar=True` (o `CLOUDFLARE_KILL_ON_EXIT=1`): mata el proceso y borra `tools/.tunel_activo.json`.
        """
        kill_env = str(os.environ.get("CLOUDFLARE_KILL_ON_EXIT", "") or "").strip().lower() in ("1", "true", "si")
        debe_matar = bool(forzar or kill_env)

        with self._lock:
            proc = self._proceso
            pid = self._pid_activo
            if debe_matar:
                self._proceso = None
                self._pid_activo = 0
                self._url_base = ""
                self._hostname = ""
                self._es_tunel_fijo = False
                self._reutilizado = False

        if not debe_matar:
            return

        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            except Exception:
                pass
        if pid > 0:
            _terminar_pid(pid)
        self._borrar_estado_persistido()

    def estado(self) -> Dict[str, Any]:
        with self._lock:
            vivo = self._tunel_esta_vivo_nolock()
            url_base = self._url_base if vivo else ""
            hostname = self._hostname if vivo else ""
            error = "" if (vivo and url_base) else self._ultimo_error
            puerto = self._puerto_local
            proto = self._protocolo_usado
            iniciando = self._iniciando
            es_fijo = bool(vivo and self._es_tunel_fijo)
            reutilizado = bool(vivo and self._reutilizado)

        return {
            "activo": bool(vivo and url_base),
            "iniciando": bool(iniciando),
            "es_tunel_fijo": es_fijo,
            "reutilizado": reutilizado,
            "url_base": url_base,
            "url_app": f"{url_base}/snomed" if url_base else "",
            "hostname": hostname,
            "puerto_local": puerto,
            "protocolo": proto,
            "error": error,
        }


_GESTOR_TUNEL_GLOBAL = GestorTunelHTTPS()


def iniciar_tunel_https(
    puerto_local: int = 8000,
    timeout_segundos: float = 16.0,
    auto_descargar: bool = True,
) -> Dict[str, Any]:
    return _GESTOR_TUNEL_GLOBAL.iniciar(
        puerto_local=puerto_local,
        timeout_segundos=timeout_segundos,
        auto_descargar=auto_descargar,
    )


def detener_tunel_https(forzar: bool = False) -> None:
    _GESTOR_TUNEL_GLOBAL.detener(forzar=forzar)


def obtener_estado_tunel_https() -> Dict[str, Any]:
    return _GESTOR_TUNEL_GLOBAL.estado()
