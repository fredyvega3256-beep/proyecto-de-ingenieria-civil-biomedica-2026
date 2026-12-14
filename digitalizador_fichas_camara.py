"""
Módulo de Digitalización de Fichas Clínicas mediante Cámara e Inteligencia Artificial Multimodal.

Recibe una fotografía capturada desde la cámara web/móvil (o imagen subida), la preprocesa
con Pillow (orientación EXIF, mejora de nitidez/contraste y compresión optimizada), extrae
todos los campos clínicos estructurados mediante IA Multimodal:
  1. Gemini Multimodal (Interactions API con gemini-4-hydrogen / gemini-3.5-flash-lite, store=False)
  2. Ollama Vision Local (ej. llava:7b, llama3.2-vision, qwen2.5vl, minicpm-v)
Luego normaliza diagnósticos y procedimientos al estándar SNOMED CT en paralelo, rescata
signos vitales/alergias adicionales y entrega una ficha clínica digital editable lista para
guardar en la Biblioteca de Pacientes, Admisión, Triage o Box Médico.
"""

import base64
import io
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import requests
try:
    from PIL import Image, ImageEnhance, ImageOps
    _TIENE_PILLOW = True
except ImportError:
    Image = None
    ImageEnhance = None
    ImageOps = None
    _TIENE_PILLOW = False
from pydantic import BaseModel, Field

from biblioteca_pacientes import (
    extraer_alergias_y_cronicos_de_texto,
    formatear_rut_canonico,
    limpiar_rut_clave,
)
from configuracion import cargar_configuracion, obtener_url_servidor_snomed
from gestor_modelos import (
    OLLAMA_BASE_URL,
    comprobar_ollama_disponible,
    obtener_cliente_gemini,
    obtener_modelos_ollama,
)
from normalizador_snomed import resolver_snomed
from normalizador_voz_clinica import extraer_signos_vitales_de_voz, normalizar_texto_voz_clinica

logger = logging.getLogger("DigitalizadorCamara")

MAX_IMAGEN_BYTES = 12 * 1024 * 1024  # 12 MB
MAX_LADO_PX = 1600

# Modelos actuales recomendados de visión en Gemini (Interactions API):
# Se prioriza gemini-3.5-flash-lite por menor latencia y alta disponibilidad en urgencias,
# con respaldo automático a gemini-4-hydrogen y gemini-4-argon.
MODELOS_GEMINI_VISION = [
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-4-argon",
]

# Patrones de modelos locales con soporte de visión en Ollama
PREFIJOS_OLLAMA_VISION = (
    "qwen2.5vl",
    "qwen2-vl",
    "llama3.2-vision",
    "minicpm-v",
    "llava",
    "gemma3",
    "moondream",
    "bakllava",
)


class SignosVitalesFoto(BaseModel):
    PA: str = Field(default="", description="Presión arterial ej. 120/80")
    FC: str = Field(default="", description="Frecuencia cardíaca ej. 84 lpm")
    FR: str = Field(default="", description="Frecuencia respiratoria ej. 18 rpm")
    T: str = Field(default="", description="Temperatura corporal ej. 37.8 °C")
    SatO2: str = Field(default="", description="Saturación de oxígeno ej. 97%")
    EVA: str = Field(default="", description="Escala visual análoga de dolor ej. 6/10")
    HGT: str = Field(default="", description="Hemoglucotest o glicemia capilar ej. 140 mg/dL")


class MedicamentoFoto(BaseModel):
    farmaco: str = Field(default="", description="Nombre o principio activo del fármaco")
    dosis: str = Field(default="", description="Dosis ej. 500 mg")
    via: str = Field(default="", description="Vía ej. VO, EV, IM")
    frecuencia: str = Field(default="", description="Frecuencia ej. Cada 8 hrs")
    duracion: str = Field(default="", description="Duración ej. Por 5 días")
    es_receta_ambulatoria: bool = Field(
        default=False,
        description="True si es receta ambulatoria para casa; False si se administró en urgencia/box",
    )


class FichaDigitalizadaFoto(BaseModel):
    identificador: str = Field(default="", description="RUN o RUT del paciente si aparece en la ficha")
    nombres: str = Field(default="", description="Nombres del paciente")
    apellidos: str = Field(default="", description="Apellidos del paciente")
    nombre_completo: str = Field(default="", description="Nombre completo del paciente")
    fecha_nacimiento: str = Field(default="", description="Fecha de nacimiento YYYY-MM-DD si aparece")
    edad: str = Field(default="", description="Edad del paciente ej. 45 años")
    sexo: str = Field(default="", description="Femenino, Masculino u Otro")
    prevision: str = Field(default="", description="FONASA A/B/C/D, ISAPRE o Particular")
    telefono: str = Field(default="", description="Teléfono de contacto si figura")
    direccion: str = Field(default="", description="Dirección o comuna si figura")
    grupo_sanguineo: str = Field(default="", description="Grupo sanguíneo ej. O+")
    alergias: List[str] = Field(default_factory=list, description="Lista de alergias conocidas")
    antecedentes_morbidos: List[str] = Field(default_factory=list, description="Enfermedades crónicas / antecedentes mórbidos")
    antecedentes_quirurgicos: List[str] = Field(default_factory=list, description="Cirugías previas")
    medicamentos_habituales: List[str] = Field(default_factory=list, description="Medicamentos de uso crónico")
    fecha_hora: str = Field(default="", description="Fecha y hora de la atención YYYY-MM-DD HH:MM si aparece")
    tipo_atencion: str = Field(default="Urgencia Adulto", description="Tipo de atención clínica")
    medico_tratante: str = Field(default="", description="Nombre del médico o profesional que firma la ficha")
    especialidad: str = Field(default="Medicina de Urgencia", description="Especialidad médica")
    categoria_esi: str = Field(default="", description="Categoría ESI C1..C5 si figura")
    motivo_consulta: str = Field(default="", description="Motivo principal de consulta")
    anamnesis: str = Field(default="", description="Relato clínico, historia actual y examen físico")
    signos_vitales: SignosVitalesFoto = Field(default_factory=SignosVitalesFoto)
    diagnosticos: List[str] = Field(default_factory=list, description="Diagnósticos clínicos o sospechas escritas")
    procedimientos: List[str] = Field(default_factory=list, description="Exámenes, muestras o procedimientos solicitados/realizados")
    medicamentos: List[MedicamentoFoto] = Field(default_factory=list, description="Medicamentos administrados o recetados")
    indicaciones: str = Field(default="", description="Indicaciones médicas, reposo, signos de alarma o plan")
    destino: str = Field(default="", description="Destino del paciente (Alta, Observación, Hospitalización, Derivación)")
    texto_transcrito: str = Field(default="", description="Transcripción textual fiel y limpia del contenido visible en la fotografía")
    confianza_lectura: str = Field(default="media", description="alta, media o baja según nitidez de la foto y caligrafía")
    notas_legibilidad: str = Field(default="", description="Advertencias si alguna zona de la imagen estaba borrosa o ilegible")


SYSTEM_PROMPT_DIGITALIZACION_CAMARA = """Eres un especialista en Informática Médica, OCR Clínico y Digitalización de Fichas Hospitalarias en Chile y Latinoamérica.
Analiza la fotografía de la ficha clínica, hoja de triage, hoja de urgencia, epicrisis, interconsulta, orden de examen o receta médica.

REGLAS ESTRICTAS:
1. Extrae SOLO información realmente visible en la imagen. Si un campo no aparece o es ilegible, déjalo vacío ("") o lista vacía ([]). NUNCA inventes RUT, diagnósticos ni medicamentos.
2. Corrige errores obvios de caligrafía médica cuando el contexto clínico sea inequívoco (ej. "Paracetmol 500mg" -> "Paracetamol 500 mg", "HTA" -> "Hipertensión arterial", "DM2" -> "Diabetes mellitus tipo 2").
3. Rescata todos los signos vitales visibles (PA, FC, FR, T°, SatO2/SpO2, EVA, HGT) con sus unidades estándar.
4. Separa claramente:
   - `alergias` y `antecedentes_morbidos` (crónicos previos)
   - `diagnosticos` (cuadro actual o sospecha)
   - `procedimientos` (exámenes, tomas de muestras, imagenología, procedimientos)
   - `medicamentos` (marcando `es_receta_ambulatoria=true` cuando indique receta para casa / por X días / cada X horas al alta).
5. En `texto_transcrito` entrega una transcripción clínica limpia y continua de toda la ficha legible.
6. Si la imagen NO contiene un documento médico o está demasiado borrosa/oscura, indícalo en `notas_legibilidad` con `confianza_lectura="baja"`.
7. Responde ÚNICAMENTE con JSON válido ajustado al esquema solicitado."""


def preprocesar_imagen_base64(imagen_b64: str) -> Tuple[str, Dict[str, Any]]:
    """
    Decodifica una imagen base64 (con o sin prefijo data:image/...), valida su tamaño,
    corrige orientación EXIF, mejora contraste/nitidez para texto médico y la redimensiona
    a un máximo de 1600 px por lado en JPEG optimizado.
    """
    raw_str = str(imagen_b64 or "").strip()
    if not raw_str:
        raise ValueError("No se recibió ninguna imagen para digitalizar.")

    if "," in raw_str and raw_str.lower().startswith("data:"):
        _, b64_payload = raw_str.split(",", 1)
    else:
        b64_payload = raw_str

    b64_payload = re.sub(r"\s+", "", b64_payload)
    try:
        img_bytes = base64.b64decode(b64_payload, validate=True)
    except Exception:
        try:
            img_bytes = base64.b64decode(b64_payload)
        except Exception as err:
            raise ValueError(f"La imagen enviada no tiene codificación base64 válida: {err}")

    if len(img_bytes) < 100:
        raise ValueError("La imagen capturada está vacía o corrupta.")
    if len(img_bytes) > MAX_IMAGEN_BYTES:
        raise ValueError("La imagen supera el límite máximo permitido de 12 MB.")

    if not _TIENE_PILLOW:
        # Fallback puro Python si Pillow no está instalado en el entorno virtual
        if img_bytes.startswith(b"\xff\xd8\xff"):
            mime_det = "image/jpeg"
        elif img_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            mime_det = "image/png"
        elif len(img_bytes) >= 12 and img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
            mime_det = "image/webp"
        else:
            raise ValueError("No se pudo decodificar el archivo como una imagen válida (JPG, PNG o WEBP).")
        b64_clean = base64.b64encode(img_bytes).decode("ascii")
        meta = {
            "resolucion_original": "auto",
            "resolucion_procesada": "auto",
            "tamano_kb": round(len(img_bytes) / 1024.0, 1),
            "mime_type": mime_det,
        }
        return b64_clean, meta

    try:
        with Image.open(io.BytesIO(img_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            elif img.mode == "L":
                img = img.convert("RGB")

            ancho_orig, alto_orig = img.size
            if ancho_orig < 32 or alto_orig < 32:
                raise ValueError("La resolución de la imagen es demasiado pequeña para leer texto clínico.")

            mayor = max(ancho_orig, alto_orig)
            if mayor > MAX_LADO_PX:
                escala = MAX_LADO_PX / float(mayor)
                nuevo_tam = (max(1, int(ancho_orig * escala)), max(1, int(alto_orig * escala)))
                img = img.resize(nuevo_tam, Image.Resampling.LANCZOS)

            # Mejora suave de legibilidad para hojas en papel / caligrafía médica
            img = ImageOps.autocontrast(img, cutoff=1)
            img = ImageEnhance.Sharpness(img).enhance(1.3)

            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=86, optimize=True)
            jpeg_bytes = buf.getvalue()
            ancho_fin, alto_fin = img.size
    except ValueError:
        raise
    except Exception as err:
        raise ValueError(f"No se pudo decodificar el archivo como una imagen válida: {err}")

    jpeg_b64 = base64.b64encode(jpeg_bytes).decode("ascii")
    meta = {
        "resolucion_original": f"{ancho_orig}x{alto_orig}",
        "resolucion_procesada": f"{ancho_fin}x{alto_fin}",
        "tamano_kb": round(len(jpeg_bytes) / 1024.0, 1),
        "mime_type": "image/jpeg",
    }
    return jpeg_b64, meta


def _extraer_json_de_texto(raw_text: str) -> Dict[str, Any]:
    """Extrae un objeto JSON desde la respuesta del modelo tolerando bloques ```json ... ```."""
    txt = str(raw_text or "").strip()
    if not txt:
        raise ValueError("El modelo de visión devolvió una respuesta vacía.")

    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)

    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    inicio = txt.find("{")
    fin = txt.rfind("}")
    if inicio != -1 and fin != -1 and fin > inicio:
        parsed = json.loads(txt[inicio : fin + 1])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("La respuesta de visión no contiene un JSON estructurado válido.")


def seleccionar_modelo_ollama_vision() -> Optional[str]:
    """Detecta si Ollama local tiene algún modelo multimodal/visión instalado (ej. llava:7b)."""
    if not comprobar_ollama_disponible():
        return None
    modelos = obtener_modelos_ollama()
    if not modelos:
        return None

    for pref in PREFIJOS_OLLAMA_VISION:
        for m in modelos:
            m_low = m.lower()
            if m_low == pref or m_low.startswith(pref + ":") or pref in m_low:
                return m
    return None


def _invocar_gemini_vision(jpeg_b64: str, api_key: Optional[str] = None, mime_type: str = "image/jpeg") -> Tuple[FichaDigitalizadaFoto, str]:
    """
    Invoca Gemini Multimodal usando la API moderna Interactions (`client.interactions.create`)
    con `store=False` para privacidad clínica y `response_format` JSON schema.
    """
    client = obtener_cliente_gemini(api_key=api_key, timeout_ms=45000)
    if not client:
        raise RuntimeError("No hay GEMINI_API_KEY configurada en .env ni entorno.")

    schema = FichaDigitalizadaFoto.model_json_schema()
    prompt_usuario = (
        "Digitaliza completamente esta ficha clínica en formato JSON estructurado según el esquema. "
        "Transcripción fiel en español, extrayendo datos del paciente, signos vitales, motivo de consulta, "
        "anamnesis, diagnósticos, procedimientos/exámenes, fármacos/receta e indicaciones."
    )

    ultimo_error = None
    for modelo in MODELOS_GEMINI_VISION:
        try:
            interaction = client.interactions.create(
                model=modelo,
                system_instruction=SYSTEM_PROMPT_DIGITALIZACION_CAMARA,
                input=[
                    {"type": "text", "text": prompt_usuario},
                    {"type": "image", "data": jpeg_b64, "mime_type": mime_type},
                ],
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": schema,
                },
                store=False,
                timeout=25.0,
            )
            texto_salida = getattr(interaction, "output_text", None) or ""
            datos = _extraer_json_de_texto(texto_salida)
            ficha = FichaDigitalizadaFoto(**datos)
            return ficha, f"Gemini Vision ({modelo})"
        except Exception as err:
            ultimo_error = err
            logger.warning(f"Gemini Vision falló con '{modelo}': {err}")
            continue

    raise RuntimeError(f"Todos los modelos Gemini Vision fallaron: {ultimo_error}")


def _invocar_ollama_vision(jpeg_b64: str, modelo_preferido: Optional[str] = None) -> Tuple[FichaDigitalizadaFoto, str]:
    """
    Invoca el motor de visión local Ollama (ej. llava:7b / llama3.2-vision / qwen2.5vl)
    sin salir de la red local del hospital.
    """
    modelo = modelo_preferido or seleccionar_modelo_ollama_vision()
    if not modelo:
        raise RuntimeError(
            "No se detectó un modelo de visión instalado en Ollama local (ej. llava:7b o qwen2.5vl)."
        )

    prompt_ollama = (
        "Analiza la imagen de esta ficha clínica médica y responde ÚNICAMENTE con un objeto JSON válido "
        "(sin texto fuera del JSON) con estas claves:\n"
        '{"identificador":"","nombres":"","apellidos":"","nombre_completo":"","fecha_nacimiento":"","edad":"",'
        '"sexo":"","prevision":"","telefono":"","direccion":"","grupo_sanguineo":"",'
        '"alergias":[],"antecedentes_morbidos":[],"antecedentes_quirurgicos":[],"medicamentos_habituales":[],'
        '"fecha_hora":"","tipo_atencion":"Urgencia Adulto","medico_tratante":"","especialidad":"Medicina de Urgencia",'
        '"categoria_esi":"","motivo_consulta":"","anamnesis":"",'
        '"signos_vitales":{"PA":"","FC":"","FR":"","T":"","SatO2":"","EVA":"","HGT":""},'
        '"diagnosticos":[],"procedimientos":[],"medicamentos":[{"farmaco":"","dosis":"","via":"","frecuencia":"","duracion":"","es_receta_ambulatoria":false}],'
        '"indicaciones":"","destino":"","texto_transcrito":"","confianza_lectura":"media","notas_legibilidad":""}\n'
        "Regla: transcribe solo lo que se lee realmente en la imagen; deja vacíos los campos ausentes."
    )

    payload = {
        "model": modelo,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT_DIGITALIZACION_CAMARA},
            {"role": "user", "content": prompt_ollama, "images": [jpeg_b64]},
        ],
        "format": "json",
        "stream": False,
        "keep_alive": "15m",
        "options": {"temperature": 0.0, "num_predict": 1200},
    }

    resp = requests.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload, timeout=90)
    resp.raise_for_status()
    data = resp.json()
    contenido = data.get("message", {}).get("content", "")
    parsed = _extraer_json_de_texto(contenido)

    # Normalizar tipos defensivamente ante variaciones de modelos locales pequeños
    for list_field in ("alergias", "antecedentes_morbidos", "antecedentes_quirurgicos", "medicamentos_habituales", "diagnosticos", "procedimientos"):
        val = parsed.get(list_field)
        if isinstance(val, str):
            parsed[list_field] = [x.strip() for x in re.split(r"[,;\n]+", val) if x.strip()]
        elif not isinstance(val, list):
            parsed[list_field] = []

    meds_raw = parsed.get("medicamentos")
    meds_clean: List[Dict[str, Any]] = []
    if isinstance(meds_raw, list):
        for item in meds_raw:
            if isinstance(item, str) and item.strip():
                meds_clean.append({"farmaco": item.strip()})
            elif isinstance(item, dict) and str(item.get("farmaco") or item.get("nombre") or "").strip():
                meds_clean.append({
                    "farmaco": str(item.get("farmaco") or item.get("nombre") or "").strip(),
                    "dosis": str(item.get("dosis") or "").strip(),
                    "via": str(item.get("via") or "").strip(),
                    "frecuencia": str(item.get("frecuencia") or "").strip(),
                    "duracion": str(item.get("duracion") or "").strip(),
                    "es_receta_ambulatoria": bool(item.get("es_receta_ambulatoria", False)),
                })
    parsed["medicamentos"] = meds_clean

    sv = parsed.get("signos_vitales")
    if not isinstance(sv, dict):
        parsed["signos_vitales"] = {}
    else:
        parsed["signos_vitales"] = {k: str(v or "").strip() for k, v in sv.items() if k in ("PA", "FC", "FR", "T", "SatO2", "EVA", "HGT")}

    ficha = FichaDigitalizadaFoto(**parsed)
    return ficha, f"Ollama Vision Local ({modelo})"


def obtener_capacidades_vision_camara() -> Dict[str, Any]:
    """Reporta qué motores de visión IA están disponibles en el servidor para digitalizar fotos."""
    modelo_ollama = seleccionar_modelo_ollama_vision()
    tiene_gemini = obtener_cliente_gemini() is not None
    return {
        "ok": True,
        "gemini_disponible": tiene_gemini,
        "modelos_gemini": MODELOS_GEMINI_VISION,
        "ollama_vision_disponible": bool(modelo_ollama),
        "modelo_ollama_vision": modelo_ollama or "",
        "motor_recomendado": "gemini" if tiene_gemini else ("ollama" if modelo_ollama else "ninguno"),
    }


def _normalizar_lista_snomed(
    terminos: List[str],
    tipo: str,
    url_snowstorm: str,
    usar_ia_nube: bool,
) -> List[Dict[str, Any]]:
    """Normaliza una lista de términos clínicos en paralelo contra SNOMED CT."""
    limpios = []
    vistos = set()
    for t in terminos or []:
        t_clean = str(t or "").strip()
        if t_clean and t_clean.lower() not in vistos:
            vistos.add(t_clean.lower())
            limpios.append(t_clean)
    if not limpios:
        return []

    def _resolver_uno(term: str) -> Dict[str, Any]:
        norm = resolver_snomed(term, tipo=tipo, url_snowstorm=url_snowstorm, usar_ia_nube=usar_ia_nube)
        return {
            "termino_original": term,
            "termino": norm.termino_preferido or term,
            "codigo_snomed": norm.concept_id or "",
            "concept_id": norm.concept_id or "",
            "termino_preferido": norm.termino_preferido or term,
            "fsn": norm.fsn or "",
            "mapeado": bool(norm.mapeado and norm.concept_id),
            "confianza": norm.confianza,
            "fuente_resolucion": norm.fuente_resolucion or "",
        }

    with ThreadPoolExecutor(max_workers=min(8, len(limpios))) as ex:
        return list(ex.map(_resolver_uno, limpios))


def digitalizar_ficha_desde_imagen(
    imagen_b64: str,
    motor_vision: str = "auto",
    contexto: str = "biblioteca",
    url_snowstorm: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Pipeline completo de digitalización de ficha clínica desde fotografía:
    1. Preprocesa la imagen con Pillow (EXIF, nitidez, contraste, max 1600px JPEG).
    2. Ejecuta IA Multimodal (Gemini Vision o Ollama Vision Local, con failover automático en 'auto').
    3. Refuerza el rescate de signos vitales, RUN canónico, alergias y patologías crónicas.
    4. Codifica diagnósticos y procedimientos con SNOMED CT en paralelo.
    """
    t0 = time.perf_counter()
    jpeg_b64, meta_img = preprocesar_imagen_base64(imagen_b64)

    cfg = cargar_configuracion()
    url_snowstorm = url_snowstorm or obtener_url_servidor_snomed(cfg)
    modo = (motor_vision or "auto").strip().lower()

    t_vis = time.perf_counter()
    ficha: Optional[FichaDigitalizadaFoto] = None
    motor_usado = ""
    errores: List[str] = []

    mime_img = meta_img.get("mime_type", "image/jpeg")
    if modo == "ollama":
        ficha, motor_usado = _invocar_ollama_vision(jpeg_b64)
    elif modo == "gemini":
        ficha, motor_usado = _invocar_gemini_vision(jpeg_b64, api_key=api_key, mime_type=mime_img)
    else:
        # Modo 'auto': priorizar Gemini Vision por precisión en manuscrito y caer a Ollama Vision local si falla/offline
        try:
            ficha, motor_usado = _invocar_gemini_vision(jpeg_b64, api_key=api_key, mime_type=mime_img)
        except Exception as err_g:
            errores.append(f"Gemini: {err_g}")
            try:
                ficha, motor_usado = _invocar_ollama_vision(jpeg_b64)
            except Exception as err_o:
                errores.append(f"Ollama Vision: {err_o}")
                raise RuntimeError(
                    "No se pudo procesar la imagen con ningún motor de visión IA. "
                    + " | ".join(errores)
                )

    lat_vision_ms = round((time.perf_counter() - t_vis) * 1000.0, 1)
    assert ficha is not None

    # Refuerzo post-OCR: completar RUN, nombres, signos vitales y antecedentes desde el texto transcrito
    texto_ocr = (ficha.texto_transcrito or "").strip()
    anamnesis_comb = (ficha.anamnesis or "").strip()
    texto_completo = "\n".join([x for x in (texto_ocr, anamnesis_comb, ficha.motivo_consulta) if x]).strip()

    rut_raw = (ficha.identificador or "").strip()
    if not rut_raw and texto_completo:
        m_rut = re.search(r"\b([0-9]{1,2}\.?[0-9]{3}\.?[0-9]{3}-[0-9kK])\b", texto_completo)
        if m_rut:
            rut_raw = m_rut.group(1)
    rut_canonico = formatear_rut_canonico(rut_raw) if limpiar_rut_clave(rut_raw) else rut_raw

    nombres = (ficha.nombres or "").strip()
    apellidos = (ficha.apellidos or "").strip()
    nombre_completo = (ficha.nombre_completo or "").strip()
    if not nombre_completo and (nombres or apellidos):
        nombre_completo = f"{nombres} {apellidos}".strip()
    elif nombre_completo and (not nombres or not apellidos):
        partes_nom = nombre_completo.split()
        if len(partes_nom) >= 3:
            nombres = nombres or " ".join(partes_nom[:-2])
            apellidos = apellidos or " ".join(partes_nom[-2:])
        elif len(partes_nom) == 2:
            nombres = nombres or partes_nom[0]
            apellidos = apellidos or partes_nom[1]
        elif len(partes_nom) == 1:
            nombres = nombres or partes_nom[0]

    # Rescatar signos vitales faltantes desde la transcripción
    sv_dict = {k: str(v or "").strip() for k, v in ficha.signos_vitales.model_dump().items() if str(v or "").strip()}
    sv_extra, esi_extra = extraer_signos_vitales_de_voz(texto_completo)
    for k, v in sv_extra.items():
        if k not in sv_dict or not sv_dict[k]:
            sv_dict[k] = v

    categoria_esi = (ficha.categoria_esi or "").strip() or (esi_extra or "")
    if categoria_esi and re.fullmatch(r"c?\s*[1-5]", categoria_esi, flags=re.IGNORECASE):
        dig = re.sub(r"[^1-5]", "", categoria_esi)
        esi_map = {
            "1": "C1 - Riesgo Vital",
            "2": "C2 - Alta Complejidad",
            "3": "C3 - Urgencia Mediana",
            "4": "C4 - Urgencia Baja",
            "5": "C5 - Consulta General",
        }
        categoria_esi = esi_map.get(dig, categoria_esi)

    # Enriquecer alergias y patologías crónicas desde el texto si no se detectaron por separado
    det_ant = extraer_alergias_y_cronicos_de_texto(texto_completo)
    alergias = list(dict.fromkeys([x.strip() for x in list(ficha.alergias) + det_ant.get("alergias", []) if str(x).strip()]))
    morbidos = list(dict.fromkeys([x.strip() for x in list(ficha.antecedentes_morbidos) + det_ant.get("patologias_cronicas", []) if str(x).strip()]))

    # Normalización SNOMED CT en paralelo de diagnósticos y procedimientos (excluyendo signos vitales medidos)
    t_snomed = time.perf_counter()
    usar_nube_snomed = "gemini" in motor_usado.lower()
    from normalizador_snomed import (
        es_signo_vital_o_medicion_no_codificable,
        es_termino_no_farmaco,
        resolver_farmaco_snomed,
    )
    diags_filtrados = [d for d in ficha.diagnosticos if not es_signo_vital_o_medicion_no_codificable(d, tipo="diagnostico")]
    procs_filtrados = [p for p in ficha.procedimientos if not es_signo_vital_o_medicion_no_codificable(p, tipo="procedimiento")]
    diag_norm = _normalizar_lista_snomed(diags_filtrados, "diagnostico", url_snowstorm, usar_nube_snomed)
    proc_norm = _normalizar_lista_snomed(procs_filtrados, "procedimiento", url_snowstorm, usar_nube_snomed)
    lat_snomed_ms = round((time.perf_counter() - t_snomed) * 1000.0, 1)

    # Separar y verificar medicamentos administrados vs receta ambulatoria contra SNOMED CT
    meds_administrados: List[str] = []
    receta_medica: List[Dict[str, str]] = []
    for m in ficha.medicamentos:
        f_nom = (m.farmaco or "").strip()
        if not f_nom or es_termino_no_farmaco(f_nom):
            continue
        res_med = resolver_farmaco_snomed(f_nom, url_snowstorm=url_snowstorm, usar_ia_nube=usar_nube_snomed)
        if not (res_med and res_med.mapeado and res_med.concept_id):
            continue
        etiqueta = " ".join([p for p in (f_nom, m.dosis, m.via, m.frecuencia, m.duracion) if str(p or "").strip()])
        etiqueta_snomed = f"{etiqueta} [SNOMED: {res_med.concept_id}]"
        if m.es_receta_ambulatoria or m.duracion or m.frecuencia:
            receta_medica.append({
                "farmaco": f_nom,
                "dosis": m.dosis or "Según indicación",
                "via": m.via or "Oral (VO)",
                "frecuencia": m.frecuencia or "Según indicación",
                "duracion": m.duracion or "Según indicación médica",
                "indicaciones": "",
                "concept_id": res_med.concept_id,
                "termino_preferido": res_med.termino_preferido or f_nom,
            })
        if not m.es_receta_ambulatoria:
            meds_administrados.append(etiqueta_snomed)

    # Construir relato estructurado útil para Triage o Box Médico
    bloques_relato = []
    if ficha.motivo_consulta:
        bloques_relato.append(f"Motivo de consulta: {ficha.motivo_consulta.strip()}.")
    if ficha.anamnesis:
        bloques_relato.append(ficha.anamnesis.strip())
    elif texto_ocr:
        bloques_relato.append(texto_ocr)
    if alergias:
        bloques_relato.append(f"Alergias: {', '.join(alergias)}.")
    if morbidos:
        bloques_relato.append(f"Antecedentes mórbidos: {', '.join(morbidos)}.")
    if ficha.diagnosticos:
        bloques_relato.append(f"Diagnósticos / Sospechas: {', '.join(ficha.diagnosticos)}.")
    if ficha.procedimientos:
        bloques_relato.append(f"Exámenes / Procedimientos: {', '.join(ficha.procedimientos)}.")
    if meds_administrados:
        bloques_relato.append(f"Fármacos administrados: {', '.join(meds_administrados)}.")
    if receta_medica:
        rec_txt = "; ".join(
            f"{r['farmaco']} {r['dosis']} {r['via']} {r['frecuencia']} {r['duracion']}".strip()
            for r in receta_medica
        )
        bloques_relato.append(f"Receta ambulatoria: {rec_txt}.")
    if ficha.indicaciones:
        bloques_relato.append(f"Indicaciones: {ficha.indicaciones.strip()}.")

    relato_digitalizado = "\n".join(bloques_relato).strip() or texto_ocr
    total_ent = len(diag_norm) + len(proc_norm)
    mapeadas = sum(1 for x in diag_norm + proc_norm if x["mapeado"])
    lat_total_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    return {
        "ok": True,
        "contexto": contexto,
        "paciente": {
            "identificador": rut_canonico,
            "nombres": nombres,
            "apellidos": apellidos,
            "nombre_completo": nombre_completo,
            "fecha_nacimiento": (ficha.fecha_nacimiento or "").strip(),
            "edad": (ficha.edad or "").strip(),
            "sexo": (ficha.sexo or "").strip(),
            "prevision": (ficha.prevision or "").strip(),
            "telefono": (ficha.telefono or "").strip(),
            "direccion": (ficha.direccion or "").strip(),
            "grupo_sanguineo": (ficha.grupo_sanguineo or "").strip(),
            "alergias": alergias,
            "antecedentes_morbidos": morbidos,
            "antecedentes_quirurgicos": [x.strip() for x in ficha.antecedentes_quirurgicos if str(x).strip()],
            "medicamentos_habituales": [x.strip() for x in ficha.medicamentos_habituales if str(x).strip()],
        },
        "atencion": {
            "fecha_hora": (ficha.fecha_hora or "").strip() or datetime.now().strftime("%Y-%m-%d %H:%M"),
            "tipo_atencion": (ficha.tipo_atencion or "").strip() or "Urgencia Adulto",
            "medico_tratante": (ficha.medico_tratante or "").strip() or "Ficha Digitalizada (Cámara IA)",
            "especialidad": (ficha.especialidad or "").strip() or "Medicina de Urgencia",
            "categoria_esi": categoria_esi,
            "motivo_consulta": (ficha.motivo_consulta or "").strip(),
            "anamnesis": (ficha.anamnesis or "").strip() or texto_ocr,
            "signos_vitales": sv_dict,
            "diagnosticos": diag_norm,
            "procedimientos": proc_norm,
            "medicamentos": meds_administrados,
            "receta_medica": receta_medica,
            "indicaciones": (ficha.indicaciones or "").strip(),
            "destino": (ficha.destino or "").strip() or "Alta médica a domicilio con indicaciones",
            "texto_transcrito": texto_ocr,
            "relato_digitalizado": relato_digitalizado,
        },
        "calidad": {
            "confianza_lectura": (ficha.confianza_lectura or "media").strip().lower(),
            "notas_legibilidad": (ficha.notas_legibilidad or "").strip(),
        },
        "telemetria": {
            "motor_vision_usado": motor_usado,
            "latencia_vision_ms": lat_vision_ms,
            "latencia_snomed_ms": lat_snomed_ms,
            "latencia_total_ms": lat_total_ms,
            "total_entidades": total_ent,
            "entidades_mapeadas": mapeadas,
            "tasa_exito_pct": round((mapeadas / total_ent) * 100.0, 1) if total_ent > 0 else 100.0,
            **meta_img,
        },
    }
