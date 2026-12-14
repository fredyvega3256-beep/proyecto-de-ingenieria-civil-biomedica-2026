"""
Motor Estándar HL7 FHIR R4 — International Patient Summary (IPS · STU 2 / v2.0.1).
Generación, validación estructural/semántica, desglose de recursos e importación
de documentos FHIR R4 `Bundle` (type="document") basados en `Composition-uv-ips`
con compatibilidad de identificador nacional chileno (RUN · HL7 Chile Core).

Referencia oficial: https://hl7.org/fhir/uv/ips/en/
"""

from __future__ import annotations

import html
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

FHIR_VERSION = "4.0.1"
IPS_IG_VERSION = "2.0.1"

# Perfiles canónicos HL7 FHIR IPS (STU 2) y Chile Core
PROFILE_BUNDLE_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Bundle-uv-ips"
PROFILE_COMPOSITION_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Composition-uv-ips"
PROFILE_PATIENT_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Patient-uv-ips"
PROFILE_PRACTITIONER_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Practitioner-uv-ips"
PROFILE_ORGANIZATION_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Organization-uv-ips"
PROFILE_CONDITION_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Condition-uv-ips"
PROFILE_ALLERGY_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/AllergyIntolerance-uv-ips"
PROFILE_MED_STATEMENT_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/MedicationStatement-uv-ips"
PROFILE_MED_REQUEST_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/MedicationRequest-uv-ips"
PROFILE_IMMUNIZATION_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Immunization-uv-ips"
PROFILE_RESULTS_OBS_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Observation-results-uv-ips"
PROFILE_PROCEDURE_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Procedure-uv-ips"
PROFILE_DEVICE_USE_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/DeviceUseStatement-uv-ips"
PROFILE_DEVICE_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Device-uv-ips"
PROFILE_FLAG_ALERT_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Flag-alert-uv-ips"
PROFILE_TOBACCO_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Observation-tobaccouse-uv-ips"
PROFILE_ALCOHOL_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Observation-alcoholuse-uv-ips"
PROFILE_PREGNANCY_STATUS_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Observation-pregnancy-status-uv-ips"
PROFILE_PREGNANCY_EDD_IPS = "http://hl7.org/fhir/uv/ips/StructureDefinition/Observation-pregnancy-edd-uv-ips"
PROFILE_VITALS_PANEL = "http://hl7.org/fhir/StructureDefinition/vitalsigns"
PROFILE_BP_VITALS = "http://hl7.org/fhir/StructureDefinition/bp"

# Sistemas de codificación estándar
SYSTEM_SNOMED = "http://snomed.info/sct"
SYSTEM_LOINC = "http://loinc.org"
SYSTEM_UCUM = "http://unitsofmeasure.org"
SYSTEM_LIST_EMPTY_REASON = "http://terminology.hl7.org/CodeSystem/list-empty-reason"
SYSTEM_CONDITION_CLINICAL = "http://terminology.hl7.org/CodeSystem/condition-clinical"
SYSTEM_CONDITION_VER = "http://terminology.hl7.org/CodeSystem/condition-ver-status"
SYSTEM_CONDITION_CATEGORY = "http://terminology.hl7.org/CodeSystem/condition-category"
SYSTEM_ALLERGY_CLINICAL = "http://terminology.hl7.org/CodeSystem/allergyintolerance-clinical"
SYSTEM_ALLERGY_VER = "http://terminology.hl7.org/CodeSystem/allergyintolerance-verification"
SYSTEM_OBS_CATEGORY = "http://terminology.hl7.org/CodeSystem/observation-category"
SYSTEM_FLAG_CATEGORY = "http://terminology.hl7.org/CodeSystem/flag-category"
SYSTEM_CONSENT_SCOPE = "http://terminology.hl7.org/CodeSystem/consentscope"
SYSTEM_CONSENT_CATEGORY = "http://loinc.org"
SYSTEM_V2_0203 = "http://terminology.hl7.org/CodeSystem/v2-0203"
SYSTEM_RUN_CHILE_OID = "urn:oid:2.16.152.1.2.1.1"
SYSTEM_CLCORE_ID = "https://hl7chile.cl/fhir/ig/clcore/CodeSystem/CSIdentificador"

LOINC_IPS_DOC = "60591-5"
LOINC_IPS_DOC_DISPLAY = "Patient summary Document"

# Catálogo oficial de secciones IPS (STU 2 / v2.0.1)
IPS_SECTIONS_SPEC: Dict[str, Dict[str, str]] = {
    "problems": {
        "code": "11450-4",
        "display": "Problem list - Reported",
        "titulo": "Problemas Activos (Problems)",
        "tier": "required",
    },
    "allergies": {
        "code": "48765-2",
        "display": "Allergies and adverse reactions Document",
        "titulo": "Alergias e Intolerancias (Allergies & Intolerances)",
        "tier": "required",
    },
    "medications": {
        "code": "10160-0",
        "display": "History of Medication use Narrative",
        "titulo": "Resumen de Medicación (Medication Summary)",
        "tier": "required",
    },
    "immunizations": {
        "code": "11369-6",
        "display": "History of Immunization narrative",
        "titulo": "Inmunizaciones (Immunizations)",
        "tier": "recommended",
    },
    "results": {
        "code": "30954-2",
        "display": "Relevant diagnostic tests/laboratory data narrative",
        "titulo": "Resultados Lab e Imágenes (Results)",
        "tier": "recommended",
    },
    "procedures": {
        "code": "47519-4",
        "display": "History of Procedures Document",
        "titulo": "Historial de Procedimientos (History of Procedures)",
        "tier": "recommended",
    },
    "devices": {
        "code": "46264-8",
        "display": "History of medical device use",
        "titulo": "Dispositivos Médicos (Medical Devices)",
        "tier": "recommended",
    },
    "vital_signs": {
        "code": "8716-3",
        "display": "Vital signs",
        "titulo": "Signos Vitales (Vital Signs)",
        "tier": "optional",
    },
    "plan_of_care": {
        "code": "18776-5",
        "display": "Plan of care note",
        "titulo": "Plan de Cuidados (Plan of Care)",
        "tier": "optional",
    },
    "alerts": {
        "code": "104605-1",
        "display": "Alert",
        "titulo": "Alertas Clínicas (Alerts)",
        "tier": "optional",
    },
    "past_problems": {
        "code": "11348-0",
        "display": "History of Past illness note",
        "titulo": "Problemas Pasados (History of Past Problems)",
        "tier": "optional",
    },
    "social_history": {
        "code": "29762-2",
        "display": "Social history note",
        "titulo": "Historia Social (Social History)",
        "tier": "optional",
    },
    "pregnancy": {
        "code": "10162-6",
        "display": "History of pregnancies Narrative",
        "titulo": "Antecedentes de Embarazo (History of Pregnancy)",
        "tier": "optional",
    },
    "functional_status": {
        "code": "47420-5",
        "display": "Functional status assessment note",
        "titulo": "Estado Funcional (Functional Status)",
        "tier": "optional",
    },
    "advance_directives": {
        "code": "42348-3",
        "display": "Advance healthcare directives",
        "titulo": "Voluntades Anticipadas (Advance Directives)",
        "tier": "optional",
    },
    "patient_story": {
        "code": "81338-6",
        "display": "Patient goals, preferences, and priorities",
        "titulo": "Relato y Preferencias del Paciente (Patient Story)",
        "tier": "optional",
    },
}

IPS_SECCIONES_EXTRA_VACIAS: Dict[str, Any] = {
    "inmunizaciones": [],
    "resultados": [],
    "dispositivos_medicos": [],
    "alertas": [],
    "problemas_pasados": [],
    "embarazo": {},
    "estado_funcional": [],
    "voluntades_anticipadas": [],
    "plan_cuidado": [],
    "relato_paciente": "",
}

_LOINC_A_CLAVE = {spec["code"]: key for key, spec in IPS_SECTIONS_SPEC.items()}
_CLAVES_REQUERIDAS = ("problems", "allergies", "medications")
_LOINC_REQUERIDOS = {IPS_SECTIONS_SPEC[k]["code"] for k in _CLAVES_REQUERIDAS}


def normalizar_ips_secciones_extra(raw: Any) -> Dict[str, Any]:
    """Garantiza estructura uniforme para las secciones IPS recomendadas/opcionales."""
    base = {
        "inmunizaciones": [],
        "resultados": [],
        "dispositivos_medicos": [],
        "alertas": [],
        "problemas_pasados": [],
        "embarazo": {},
        "estado_funcional": [],
        "voluntades_anticipadas": [],
        "plan_cuidado": [],
        "relato_paciente": "",
    }
    if not isinstance(raw, dict):
        return base
    for k in (
        "inmunizaciones", "resultados", "dispositivos_medicos", "alertas",
        "problemas_pasados", "estado_funcional", "voluntades_anticipadas", "plan_cuidado",
    ):
        val = raw.get(k)
        if isinstance(val, list):
            base[k] = [item for item in val if item]
    emb = raw.get("embarazo")
    if isinstance(emb, dict):
        base["embarazo"] = {k: v for k, v in emb.items() if v is not None and str(v).strip() != ""}
    rel = raw.get("relato_paciente")
    if isinstance(rel, str):
        base["relato_paciente"] = rel.strip()
    return base


def _iso_utc_ahora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalizar_fecha_fhir(fecha_raw: Any) -> Optional[str]:
    txt = str(fecha_raw or "").strip()
    if not txt:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2})?", txt):
        if len(txt) == 16:
            return txt + ":00Z"
        if not txt.endswith("Z") and not re.search(r"[+-]\d{2}:\d{2}$", txt):
            return txt + "Z"
        return txt
    m_dt = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})(?::(\d{2}))?", txt)
    if m_dt:
        sec = m_dt.group(3) or "00"
        return f"{m_dt.group(1)}T{m_dt.group(2)}:{sec}Z"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", txt):
        return txt
    if re.fullmatch(r"\d{4}-\d{2}", txt):
        return txt
    if re.fullmatch(r"\d{4}", txt):
        return txt
    m_yr = re.search(r"\b(19\d{2}|20\d{2})\b", txt)
    if m_yr:
        return m_yr.group(1)
    return None


def _es_texto_negado_o_vacio(texto: Any) -> bool:
    t = str(texto or "").strip().lower()
    if not t:
        return True
    return any(
        t == p or t.startswith(p)
        for p in (
            "sin alergia", "no refiere alergia", "ninguna", "ninguno",
            "sin antecedente", "no refiere", "no aplica", "sin datos",
            "no toma", "sin medicamentos", "desconocido", "-", "n/a",
        )
    )


def _div_xhtml(titulo: str, items: List[str]) -> Dict[str, str]:
    esc_title = html.escape(titulo)
    if not items:
        body = f"<p>Sin registros conocidos en {esc_title}.</p>"
    else:
        lis = "".join(f"<li>{html.escape(str(it))}</li>" for it in items)
        body = f"<ul>{lis}</ul>"
    return {
        "status": "generated",
        "div": f'<div xmlns="http://www.w3.org/1999/xhtml"><p><strong>{esc_title}</strong></p>{body}</div>',
    }


def _mapear_sexo_fhir(sexo: Any) -> str:
    s = str(sexo or "").strip().lower()
    if s.startswith("f") or "mujer" in s:
        return "female"
    if s.startswith("m") or "hombre" in s or "var" in s:
        return "male"
    if s.startswith("o") or "inter" in s or "no bin" in s:
        return "other"
    return "unknown"


def _mapear_sexo_desde_fhir(gender: Any) -> str:
    g = str(gender or "").strip().lower()
    if g == "female":
        return "Femenino"
    if g == "male":
        return "Masculino"
    if g == "other":
        return "Otro"
    return "No especificado"


def _extraer_concept_id(raw_id: Any, texto_respaldo: str = "") -> str:
    cid = re.sub(r"[^0-9]", "", str(raw_id or ""))
    if len(cid) >= 5:
        return cid
    m = re.search(r"SNOMED\s*[:#]?\s*(\d{5,18})", str(texto_respaldo or ""), re.IGNORECASE)
    return m.group(1) if m else ""


def _limpiar_etiqueta_snomed(texto: Any) -> str:
    s = str(texto or "").strip()
    s = re.sub(r"\s*\(\s*SNOMED\s*[:#]?\s*\d+\s*\)", "", s, flags=re.IGNORECASE).strip()
    return s


def _codeable_concept(texto: str, concept_id: str = "", system: str = SYSTEM_SNOMED) -> Dict[str, Any]:
    clean_txt = _limpiar_etiqueta_snomed(texto) or "No especificado"
    cc: Dict[str, Any] = {"text": clean_txt}
    cid = _extraer_concept_id(concept_id, texto) if system == SYSTEM_SNOMED else str(concept_id or "").strip()
    if cid:
        cc["coding"] = [{"system": system, "code": cid, "display": clean_txt}]
    return cc


def _extraer_numero_flotante(valor: Any) -> Optional[float]:
    m = re.search(r"(\d+(?:[.,]\d+)?)", str(valor or ""))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def _extraer_pa_sistolica_diastolica(valor: Any) -> Optional[Tuple[int, int]]:
    m = re.search(r"(\d{2,3})\s*[/\-]\s*(\d{2,3})", str(valor or ""))
    if not m:
        return None
    sis, dia = int(m.group(1)), int(m.group(2))
    if 40 <= sis <= 300 and 20 <= dia <= 200 and sis > dia:
        return sis, dia
    return None


def _mapear_criticidad_alergia(severidad: Any) -> str:
    s = str(severidad or "").lower()
    if any(k in s for k in ("grave", "sever", "anafilax", "alta", "crític", "critic", "high")):
        return "high"
    if any(k in s for k in ("leve", "moder", "baja", "low")):
        return "low"
    return "unable-to-assess"


def _nuevo_recurso_entry(resource: Dict[str, Any], rid: Optional[str] = None) -> Tuple[str, Dict[str, Any]]:
    uid = rid or str(uuid.uuid4())
    resource["id"] = uid
    full_url = f"urn:uuid:{uid}"
    return full_url, {"fullUrl": full_url, "resource": resource}


def _crear_seccion_ips(
    clave: str,
    entries: List[Tuple[str, str]],
    narrativa_items: List[str],
    vacio_razon: str = "nilknown",
    vacio_texto: str = "",
) -> Dict[str, Any]:
    spec = IPS_SECTIONS_SPEC[clave]
    section: Dict[str, Any] = {
        "title": spec["titulo"],
        "code": {
            "coding": [{
                "system": SYSTEM_LOINC,
                "code": spec["code"],
                "display": spec["display"],
            }]
        },
        "text": _div_xhtml(spec["titulo"], narrativa_items if entries else ([vacio_texto] if vacio_texto else [])),
    }
    if entries:
        section["entry"] = [{"reference": ref, "display": disp} for ref, disp in entries]
    else:
        display_map = {
            "nilknown": "Nil Known",
            "unavailable": "Unavailable",
            "notasked": "Not Asked",
            "withheld": "Information Withheld",
        }
        section["emptyReason"] = {
            "coding": [{
                "system": SYSTEM_LIST_EMPTY_REASON,
                "code": vacio_razon,
                "display": display_map.get(vacio_razon, "Nil Known"),
            }],
            "text": vacio_texto or f"Sin registros conocidos ({vacio_razon})",
        }
    return section


def construir_bundle_ips_r4(
    hoja_vida: Dict[str, Any],
    autor: Optional[Dict[str, Any]] = None,
    attester: Optional[Dict[str, Any]] = None,
    custodio: Optional[Dict[str, Any]] = None,
    bundle_uuid: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Construye un documento HL7 FHIR R4 `Bundle` (type="document", perfil `Bundle-uv-ips`)
    completo a partir de la hoja de vida del paciente de la Biblioteca.
    """
    if not isinstance(hoja_vida, dict):
        raise ValueError("Se requiere la hoja de vida del paciente para construir el IPS.")

    ahora_iso = _iso_utc_ahora()
    b_uuid = bundle_uuid or str(uuid.uuid4())
    entries: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------
    # 1. Recursos de Document Information: Patient, Custodian, Author, Attester
    # ------------------------------------------------------------------
    rut = str(hoja_vida.get("identificador") or "").strip()
    nombres = str(hoja_vida.get("nombres") or "").strip()
    apellidos = str(hoja_vida.get("apellidos") or "").strip()
    nombre_completo = str(hoja_vida.get("nombre_completo") or f"{nombres} {apellidos}").strip() or "Paciente"
    fnac = _normalizar_fecha_fhir(hoja_vida.get("fecha_nacimiento"))

    patient_identifiers: List[Dict[str, Any]] = []
    if rut:
        patient_identifiers.append({
            "use": "official",
            "type": {
                "coding": [
                    {"system": SYSTEM_CLCORE_ID, "code": "01", "display": "RUN"},
                    {"system": SYSTEM_V2_0203, "code": "NNCHL", "display": "National Person Identifier (Chile)"},
                ],
                "text": "RUN",
            },
            "system": SYSTEM_RUN_CHILE_OID,
            "value": rut,
        })
    if hoja_vida.get("id"):
        patient_identifiers.append({
            "use": "secondary",
            "system": "urn:his:hospital:paciente-id",
            "value": str(hoja_vida["id"]),
        })

    telecom: List[Dict[str, Any]] = []
    if hoja_vida.get("telefono"):
        telecom.append({"system": "phone", "value": str(hoja_vida["telefono"]).strip(), "use": "mobile"})
    if hoja_vida.get("email"):
        telecom.append({"system": "email", "value": str(hoja_vida["email"]).strip(), "use": "home"})

    patient_res: Dict[str, Any] = {
        "resourceType": "Patient",
        "meta": {"profile": [PROFILE_PATIENT_IPS]},
        "identifier": patient_identifiers,
        "active": True,
        "name": [{
            "use": "official",
            "text": nombre_completo,
            "family": apellidos or (nombre_completo.split()[-1] if nombre_completo.split() else "No registrado"),
            "given": [p for p in nombres.split() if p] or [nombre_completo.split()[0]],
        }],
        "gender": _mapear_sexo_fhir(hoja_vida.get("sexo")),
    }
    if fnac and len(fnac) >= 4:
        patient_res["birthDate"] = fnac[:10]
    if telecom:
        patient_res["telecom"] = telecom
    if hoja_vida.get("direccion"):
        patient_res["address"] = [{"use": "home", "text": str(hoja_vida["direccion"]).strip(), "country": "CL"}]
    if hoja_vida.get("contacto_emergencia_nombre"):
        cont_obj: Dict[str, Any] = {
            "relationship": [{
                "coding": [{"system": "http://terminology.hl7.org/CodeSystem/v2-0131", "code": "C", "display": "Emergency Contact"}],
                "text": str(hoja_vida.get("contacto_emergencia_parentesco") or "Familiar"),
            }],
            "name": {"text": str(hoja_vida["contacto_emergencia_nombre"]).strip()},
        }
        if hoja_vida.get("contacto_emergencia_telefono"):
            cont_obj["telecom"] = [{"system": "phone", "value": str(hoja_vida["contacto_emergencia_telefono"]).strip()}]
        patient_res["contact"] = [cont_obj]
    if hoja_vida.get("prevision") or hoja_vida.get("grupo_sanguineo"):
        patient_res["extension"] = []
        if hoja_vida.get("prevision"):
            patient_res["extension"].append({
                "url": "https://his.local/fhir/StructureDefinition/prevision-salud",
                "valueString": str(hoja_vida["prevision"]).strip(),
            })
        if hoja_vida.get("grupo_sanguineo"):
            patient_res["extension"].append({
                "url": "https://his.local/fhir/StructureDefinition/grupo-sanguineo",
                "valueString": str(hoja_vida["grupo_sanguineo"]).strip(),
            })

    patient_ref, patient_entry = _nuevo_recurso_entry(patient_res)
    subject_ref_obj = {"reference": patient_ref, "display": nombre_completo}

    # Custodian (Organization-uv-ips)
    cust_nombre = str(
        (custodio or {}).get("nombre")
        or (hoja_vida.get("ips_metadata") or {}).get("custodio_nombre")
        or "Hospital Clínico · Servicio de Urgencia (Chile)"
    ).strip()
    cust_oid = str(
        (custodio or {}).get("oid")
        or (hoja_vida.get("ips_metadata") or {}).get("custodio_oid")
        or "urn:oid:2.16.152.1.10.1"
    ).strip()
    org_res: Dict[str, Any] = {
        "resourceType": "Organization",
        "meta": {"profile": [PROFILE_ORGANIZATION_IPS]},
        "identifier": [{"system": "urn:ietf:rfc:3986", "value": cust_oid}],
        "active": True,
        "name": cust_nombre,
        "address": [{"country": "CL"}],
    }
    org_ref, org_entry = _nuevo_recurso_entry(org_res)

    # Author (Practitioner-uv-ips)
    atenciones = hoja_vida.get("atenciones") if isinstance(hoja_vida.get("atenciones"), list) else []
    ultima_atn = atenciones[0] if atenciones else None
    autor_nombre = str(
        (autor or {}).get("nombre_completo")
        or (autor or {}).get("nombre")
        or (ultima_atn.get("medico_tratante") if isinstance(ultima_atn, dict) else "")
        or "Sistema Clínico HIS · Urgencias"
    ).strip()
    autor_rol = str((autor or {}).get("rol") or "profesional_clinico").strip()
    author_res: Dict[str, Any] = {
        "resourceType": "Practitioner",
        "meta": {"profile": [PROFILE_PRACTITIONER_IPS]},
        "active": True,
        "name": [{"text": autor_nombre}],
        "qualification": [{"code": {"text": autor_rol}}],
    }
    author_ref, author_entry = _nuevo_recurso_entry(author_res)

    # Attester opcional (médico tratante si es distinto del autor o explícito)
    attester_entry = None
    attester_ref = None
    att_nombre = str(
        (attester or {}).get("nombre_completo")
        or (attester or {}).get("nombre")
        or (ultima_atn.get("medico_tratante") if isinstance(ultima_atn, dict) else "")
    ).strip()
    if att_nombre:
        if att_nombre.lower() == autor_nombre.lower():
            attester_ref = author_ref
        else:
            att_res: Dict[str, Any] = {
                "resourceType": "Practitioner",
                "meta": {"profile": [PROFILE_PRACTITIONER_IPS]},
                "active": True,
                "name": [{"text": att_nombre}],
            }
            attester_ref, attester_entry = _nuevo_recurso_entry(att_res)

    # Guardar recursos base después del Composition (que irá primero al final)
    base_entries = [patient_entry, author_entry, org_entry]
    if attester_entry is not None:
        base_entries.append(attester_entry)

    extra = normalizar_ips_secciones_extra(hoja_vida.get("ips_secciones_extra"))
    secciones: List[Dict[str, Any]] = []
    clinical_entries: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------
    # 2. SECCIÓN OBLIGATORIA 1: Problems (LOINC 11450-4 · Condition-uv-ips)
    # ------------------------------------------------------------------
    prob_refs: List[Tuple[str, str]] = []
    prob_narr: List[str] = []
    vistos_prob = set()

    def _agregar_problema_activo(termino: str, concept_id: str = "", estado: str = "", fecha_onset: str = ""):
        txt = _limpiar_etiqueta_snomed(termino)
        if _es_texto_negado_o_vacio(txt):
            return
        clave_p = txt.lower()
        if clave_p in vistos_prob:
            return
        vistos_prob.add(clave_p)
        cid = _extraer_concept_id(concept_id, termino)
        cond: Dict[str, Any] = {
            "resourceType": "Condition",
            "meta": {"profile": [PROFILE_CONDITION_IPS]},
            "clinicalStatus": {
                "coding": [{"system": SYSTEM_CONDITION_CLINICAL, "code": "active", "display": "Active"}]
            },
            "verificationStatus": {
                "coding": [{"system": SYSTEM_CONDITION_VER, "code": "confirmed", "display": "Confirmed"}]
            },
            "category": [{
                "coding": [{"system": SYSTEM_CONDITION_CATEGORY, "code": "problem-list-item", "display": "Problem List Item"}]
            }],
            "code": _codeable_concept(txt, cid, SYSTEM_SNOMED),
            "subject": subject_ref_obj,
        }
        onset_norm = _normalizar_fecha_fhir(fecha_onset)
        if onset_norm:
            cond["onsetDateTime"] = onset_norm
        if estado:
            cond["note"] = [{"text": str(estado).strip()}]
        ref, entry = _nuevo_recurso_entry(cond)
        clinical_entries.append(entry)
        prob_refs.append((ref, txt))
        prob_narr.append(f"{txt}{f' (SNOMED {cid})' if cid else ''}{f' · {estado}' if estado else ''}")

    for m in (hoja_vida.get("antecedentes_morbidos") or []):
        if isinstance(m, dict):
            _agregar_problema_activo(
                m.get("termino_preferido") or m.get("termino") or m.get("termino_original") or "",
                m.get("concept_id") or "",
                m.get("estado") or "Crónico en control",
                m.get("ano_diagnostico") or m.get("año_diagnostico") or "",
            )
        else:
            _agregar_problema_activo(str(m))

    # Diagnósticos activos de la atención más reciente (si tiene diagnósticos codificados)
    if isinstance(ultima_atn, dict):
        fecha_atn = ultima_atn.get("fecha_hora") or ""
        for d in (ultima_atn.get("diagnosticos") or []):
            if isinstance(d, dict):
                tipo_d = str(d.get("tipo") or "diagnostico").lower()
                if tipo_d in ("diagnostico", "diagnóstico", "antecedente", "sospecha", ""):
                    _agregar_problema_activo(
                        d.get("termino_preferido") or d.get("termino_original") or d.get("termino") or "",
                        d.get("concept_id") or "",
                        f"Episodio {str(fecha_atn)[:10]}".strip(),
                        fecha_atn,
                    )
            else:
                _agregar_problema_activo(str(d), "", "", fecha_atn)

    secciones.append(
        _crear_seccion_ips(
            "problems",
            prob_refs,
            prob_narr,
            vacio_razon="nilknown",
            vacio_texto="Sin problemas clínicos activos conocidos.",
        )
    )

    # ------------------------------------------------------------------
    # 3. SECCIÓN OBLIGATORIA 2: Allergies & Intolerances (LOINC 48765-2)
    # ------------------------------------------------------------------
    alerg_refs: List[Tuple[str, str]] = []
    alerg_narr: List[str] = []
    vistos_alerg = set()
    for a in (hoja_vida.get("alergias") or []):
        if isinstance(a, dict):
            sust = _limpiar_etiqueta_snomed(a.get("sustancia") or a.get("alergeno") or a.get("termino") or "")
            cid = _extraer_concept_id(a.get("concept_id"), sust)
            tipo_a = str(a.get("tipo") or "Alergia/Intolerancia").strip()
            sev = str(a.get("severidad") or "Moderada").strip()
        else:
            sust = _limpiar_etiqueta_snomed(str(a))
            cid = _extraer_concept_id("", str(a))
            tipo_a = "Alergia/Intolerancia"
            sev = "Moderada"
        if _es_texto_negado_o_vacio(sust) or sust.lower() in vistos_alerg:
            continue
        vistos_alerg.add(sust.lower())
        ai_type = "intolerance" if "intoleran" in tipo_a.lower() and "alerg" not in tipo_a.lower() else "allergy"
        ai_cat = "food" if any(w in sust.lower() for w in ("maní", "mani", "marisco", "leche", "huevo", "gluten", "nuez", "frut")) else (
            "environment" if any(w in sust.lower() for w in ("látex", "latex", "polen", "ácaro", "acaro", "polvo")) else "medication"
        )
        allergy_res: Dict[str, Any] = {
            "resourceType": "AllergyIntolerance",
            "meta": {"profile": [PROFILE_ALLERGY_IPS]},
            "clinicalStatus": {
                "coding": [{"system": SYSTEM_ALLERGY_CLINICAL, "code": "active", "display": "Active"}]
            },
            "verificationStatus": {
                "coding": [{"system": SYSTEM_ALLERGY_VER, "code": "confirmed", "display": "Confirmed"}]
            },
            "type": ai_type,
            "category": [ai_cat],
            "criticality": _mapear_criticidad_alergia(sev),
            "code": _codeable_concept(sust, cid, SYSTEM_SNOMED),
            "patient": subject_ref_obj,
        }
        if sev:
            allergy_res["reaction"] = [{"manifestation": [{"text": f"{tipo_a} · {sev}"}]}]
        ref, entry = _nuevo_recurso_entry(allergy_res)
        clinical_entries.append(entry)
        alerg_refs.append((ref, sust))
        alerg_narr.append(f"{sust}{f' (SNOMED {cid})' if cid else ''} — {tipo_a} ({sev})")

    secciones.append(
        _crear_seccion_ips(
            "allergies",
            alerg_refs,
            alerg_narr,
            vacio_razon="nilknown",
            vacio_texto="Sin alergias ni intolerancias conocidas.",
        )
    )

    # ------------------------------------------------------------------
    # 4. SECCIÓN OBLIGATORIA 3: Medication Summary (LOINC 10160-0)
    # ------------------------------------------------------------------
    med_refs: List[Tuple[str, str]] = []
    med_narr: List[str] = []
    vistos_med = set()

    for med in (hoja_vida.get("medicamentos_habituales") or []):
        if isinstance(med, dict):
            farm = _limpiar_etiqueta_snomed(med.get("farmaco") or med.get("nombre") or med.get("texto") or "")
            dosis = str(med.get("dosis") or "").strip()
            via = str(med.get("via") or "").strip()
            texto_m = str(med.get("texto") or f"{farm} {dosis} {via}").strip()
            cid = _extraer_concept_id(med.get("concept_id"), texto_m)
        else:
            texto_m = str(med).strip()
            farm = texto_m
            dosis = ""
            via = ""
            cid = _extraer_concept_id("", texto_m)
        if _es_texto_negado_o_vacio(farm) or texto_m.lower() in vistos_med:
            continue
        vistos_med.add(texto_m.lower())
        ms_res: Dict[str, Any] = {
            "resourceType": "MedicationStatement",
            "meta": {"profile": [PROFILE_MED_STATEMENT_IPS]},
            "status": "active",
            "medicationCodeableConcept": _codeable_concept(farm, cid, SYSTEM_SNOMED),
            "subject": subject_ref_obj,
            "dosage": [{"text": texto_m}],
        }
        if via:
            ms_res["dosage"][0]["route"] = {"text": via}
        ref, entry = _nuevo_recurso_entry(ms_res)
        clinical_entries.append(entry)
        med_refs.append((ref, texto_m))
        med_narr.append(f"Habitual: {texto_m}{f' (SNOMED {cid})' if cid else ''}")

    # Recetas / fármacos de la última atención (MedicationRequest-uv-ips)
    if isinstance(ultima_atn, dict):
        fecha_rec = _normalizar_fecha_fhir(ultima_atn.get("fecha_hora")) or ahora_iso
        recetas_atn = ultima_atn.get("receta_medica") or ultima_atn.get("medicamentos") or []
        for rm in recetas_atn:
            if not isinstance(rm, dict):
                continue
            farm = _limpiar_etiqueta_snomed(rm.get("farmaco") or rm.get("nombre") or "")
            if _es_texto_negado_o_vacio(farm):
                continue
            dosis = str(rm.get("dosis") or "").strip()
            via = str(rm.get("via") or "").strip()
            frec = str(rm.get("frecuencia") or "").strip()
            dur = str(rm.get("duracion") or "").strip()
            posologia = " · ".join(p for p in [dosis, via, frec, dur] if p) or "Según indicación médica"
            etiqueta_m = f"{farm} ({posologia})"
            if etiqueta_m.lower() in vistos_med:
                continue
            vistos_med.add(etiqueta_m.lower())
            cid = _extraer_concept_id(rm.get("concept_id"), farm)
            mr_res: Dict[str, Any] = {
                "resourceType": "MedicationRequest",
                "meta": {"profile": [PROFILE_MED_REQUEST_IPS]},
                "status": "active",
                "intent": "order",
                "medicationCodeableConcept": _codeable_concept(farm, cid, SYSTEM_SNOMED),
                "subject": subject_ref_obj,
                "authoredOn": fecha_rec,
                "requester": {"reference": author_ref, "display": autor_nombre},
                "dosageInstruction": [{"text": posologia}],
            }
            ref, entry = _nuevo_recurso_entry(mr_res)
            clinical_entries.append(entry)
            med_refs.append((ref, etiqueta_m))
            med_narr.append(f"Prescripción: {etiqueta_m}")

    secciones.append(
        _crear_seccion_ips(
            "medications",
            med_refs,
            med_narr,
            vacio_razon="nilknown",
            vacio_texto="Sin medicación habitual ni prescripciones activas conocidas.",
        )
    )

    # ------------------------------------------------------------------
    # 5. SECCIONES RECOMENDADAS (se incluyen cuando hay datos registrados)
    # ------------------------------------------------------------------

    # 5.1 Immunizations (LOINC 11369-6)
    imm_refs: List[Tuple[str, str]] = []
    imm_narr: List[str] = []
    for inm in extra.get("inmunizaciones", []):
        if isinstance(inm, dict):
            vac = str(inm.get("vacuna") or inm.get("nombre") or inm.get("termino") or "").strip()
            fecha_v = _normalizar_fecha_fhir(inm.get("fecha"))
            cid = _extraer_concept_id(inm.get("concept_id"), vac)
            dosis_v = str(inm.get("dosis") or "").strip()
        else:
            vac, fecha_v, cid, dosis_v = str(inm).strip(), None, "", ""
        if _es_texto_negado_o_vacio(vac):
            continue
        imm_res: Dict[str, Any] = {
            "resourceType": "Immunization",
            "meta": {"profile": [PROFILE_IMMUNIZATION_IPS]},
            "status": "completed",
            "vaccineCode": _codeable_concept(vac, cid, SYSTEM_SNOMED),
            "patient": subject_ref_obj,
        }
        if fecha_v:
            imm_res["occurrenceDateTime"] = fecha_v
        else:
            imm_res["occurrenceString"] = "Fecha histórica no especificada"
        if dosis_v:
            imm_res["note"] = [{"text": f"Dosis: {dosis_v}"}]
        ref, entry = _nuevo_recurso_entry(imm_res)
        clinical_entries.append(entry)
        imm_refs.append((ref, vac))
        imm_narr.append(f"{vac}{f' ({fecha_v})' if fecha_v else ''}{f' · {dosis_v}' if dosis_v else ''}")
    if imm_refs:
        secciones.append(_crear_seccion_ips("immunizations", imm_refs, imm_narr))

    # 5.2 Results: Lab / Patología / Radiología (LOINC 30954-2)
    res_refs: List[Tuple[str, str]] = []
    res_narr: List[str] = []
    for r_item in extra.get("resultados", []):
        if isinstance(r_item, dict):
            ex = str(r_item.get("examen") or r_item.get("nombre") or "").strip()
            val = str(r_item.get("valor") or r_item.get("resultado") or "").strip()
            uni = str(r_item.get("unidad") or "").strip()
            fecha_r = _normalizar_fecha_fhir(r_item.get("fecha")) or ahora_iso
            loinc_r = str(r_item.get("loinc") or r_item.get("codigo") or "").strip()
            cat_r = str(r_item.get("categoria") or "laboratory").strip().lower()
        else:
            ex, val, uni, fecha_r, loinc_r, cat_r = str(r_item).strip(), "Registrado", "", ahora_iso, "", "laboratory"
        if _es_texto_negado_o_vacio(ex):
            continue
        obs_cat = "imaging" if any(k in cat_r for k in ("imag", "radio", "eco", "tac", "rx")) else "laboratory"
        obs_res: Dict[str, Any] = {
            "resourceType": "Observation",
            "meta": {"profile": [PROFILE_RESULTS_OBS_IPS]},
            "status": "final",
            "category": [{"coding": [{"system": SYSTEM_OBS_CATEGORY, "code": obs_cat, "display": obs_cat.title()}]}],
            "code": _codeable_concept(ex, loinc_r, SYSTEM_LOINC if loinc_r else SYSTEM_SNOMED),
            "subject": subject_ref_obj,
            "effectiveDateTime": fecha_r,
        }
        num_v = _extraer_numero_flotante(val)
        if num_v is not None and uni:
            obs_res["valueQuantity"] = {"value": num_v, "unit": uni, "system": SYSTEM_UCUM, "code": uni}
        else:
            obs_res["valueString"] = f"{val} {uni}".strip() or "Sin valor"
        ref, entry = _nuevo_recurso_entry(obs_res)
        clinical_entries.append(entry)
        etq_r = f"{ex}: {val} {uni}".strip()
        res_refs.append((ref, etq_r))
        res_narr.append(f"{etq_r} ({str(fecha_r)[:10]})")
    if res_refs:
        secciones.append(_crear_seccion_ips("results", res_refs, res_narr))

    # 5.3 History of Procedures (LOINC 47519-4)
    proc_refs: List[Tuple[str, str]] = []
    proc_narr: List[str] = []
    vistos_proc = set()

    def _agregar_procedimiento(nombre: str, concept_id: str = "", fecha_p: str = "", nota: str = ""):
        txt = _limpiar_etiqueta_snomed(nombre)
        if _es_texto_negado_o_vacio(txt):
            return
        clave_pr = f"{txt.lower()}::{str(fecha_p)[:10]}"
        if clave_pr in vistos_proc:
            return
        vistos_proc.add(clave_pr)
        cid = _extraer_concept_id(concept_id, nombre)
        pr_res: Dict[str, Any] = {
            "resourceType": "Procedure",
            "meta": {"profile": [PROFILE_PROCEDURE_IPS]},
            "status": "completed",
            "code": _codeable_concept(txt, cid, SYSTEM_SNOMED),
            "subject": subject_ref_obj,
        }
        fp_norm = _normalizar_fecha_fhir(fecha_p)
        if fp_norm:
            pr_res["performedDateTime"] = fp_norm
        if nota:
            pr_res["note"] = [{"text": nota}]
        ref, entry = _nuevo_recurso_entry(pr_res)
        clinical_entries.append(entry)
        proc_refs.append((ref, txt))
        proc_narr.append(f"{txt}{f' (SNOMED {cid})' if cid else ''}{f' · {fp_norm}' if fp_norm else ''}")

    for s in (hoja_vida.get("antecedentes_quirurgicos") or []):
        if isinstance(s, dict):
            _agregar_procedimiento(
                s.get("procedimiento") or s.get("termino") or "",
                s.get("concept_id") or "",
                s.get("ano") or s.get("año") or s.get("fecha") or "",
                "Antecedente quirúrgico",
            )
        else:
            _agregar_procedimiento(str(s), "", "", "Antecedente quirúrgico")

    for atn in atenciones[:5]:
        if not isinstance(atn, dict):
            continue
        f_atn = atn.get("fecha_hora") or ""
        for pr in (atn.get("procedimientos") or []):
            if isinstance(pr, dict):
                _agregar_procedimiento(
                    pr.get("termino_preferido") or pr.get("termino_original") or pr.get("termino") or "",
                    pr.get("concept_id") or "",
                    f_atn,
                    pr.get("estado") or "Procedimiento clínico",
                )
            else:
                _agregar_procedimiento(str(pr), "", f_atn)
    if proc_refs:
        secciones.append(_crear_seccion_ips("procedures", proc_refs, proc_narr))

    # 5.4 Medical Devices (LOINC 46264-8)
    dev_refs: List[Tuple[str, str]] = []
    dev_narr: List[str] = []
    for dev in extra.get("dispositivos_medicos", []):
        if isinstance(dev, dict):
            nom_d = str(dev.get("dispositivo") or dev.get("nombre") or "").strip()
            cid = _extraer_concept_id(dev.get("concept_id"), nom_d)
            fecha_d = _normalizar_fecha_fhir(dev.get("fecha"))
            estado_d = str(dev.get("estado") or "active").strip().lower()
        else:
            nom_d, cid, fecha_d, estado_d = str(dev).strip(), "", None, "active"
        if _es_texto_negado_o_vacio(nom_d):
            continue
        device_res: Dict[str, Any] = {
            "resourceType": "Device",
            "meta": {"profile": [PROFILE_DEVICE_IPS]},
            "type": _codeable_concept(nom_d, cid, SYSTEM_SNOMED),
            "patient": subject_ref_obj,
        }
        dev_ref, dev_entry = _nuevo_recurso_entry(device_res)
        clinical_entries.append(dev_entry)
        dus_res: Dict[str, Any] = {
            "resourceType": "DeviceUseStatement",
            "meta": {"profile": [PROFILE_DEVICE_USE_IPS]},
            "status": estado_d if estado_d in ("active", "completed", "stopped", "on-hold") else "active",
            "subject": subject_ref_obj,
            "device": {"reference": dev_ref, "display": nom_d},
        }
        if fecha_d:
            dus_res["recordedOn"] = fecha_d
        dus_ref, dus_entry = _nuevo_recurso_entry(dus_res)
        clinical_entries.append(dus_entry)
        dev_refs.append((dus_ref, nom_d))
        dev_narr.append(f"{nom_d}{f' ({fecha_d})' if fecha_d else ''}")
    if dev_refs:
        secciones.append(_crear_seccion_ips("devices", dev_refs, dev_narr))

    # ------------------------------------------------------------------
    # 6. SECCIONES OPCIONALES (se incluyen cuando hay datos registrados)
    # ------------------------------------------------------------------

    # 6.1 Vital Signs (LOINC 8716-3) — signos vitales de la atención más reciente
    vs_refs: List[Tuple[str, str]] = []
    vs_narr: List[str] = []
    if isinstance(ultima_atn, dict) and isinstance(ultima_atn.get("signos_vitales"), dict):
        sv = ultima_atn["signos_vitales"]
        f_vs = _normalizar_fecha_fhir(ultima_atn.get("fecha_hora")) or ahora_iso
        pa_pair = _extraer_pa_sistolica_diastolica(sv.get("pa") or sv.get("PA"))
        if pa_pair:
            sis, dia = pa_pair
            bp_obs: Dict[str, Any] = {
                "resourceType": "Observation",
                "meta": {"profile": [PROFILE_BP_VITALS]},
                "status": "final",
                "category": [{"coding": [{"system": SYSTEM_OBS_CATEGORY, "code": "vital-signs", "display": "Vital Signs"}]}],
                "code": {"coding": [{"system": SYSTEM_LOINC, "code": "85354-9", "display": "Blood pressure panel with all children optional"}], "text": "Presión arterial"},
                "subject": subject_ref_obj,
                "effectiveDateTime": f_vs,
                "component": [
                    {
                        "code": {"coding": [{"system": SYSTEM_LOINC, "code": "8480-6", "display": "Systolic blood pressure"}]},
                        "valueQuantity": {"value": sis, "unit": "mmHg", "system": SYSTEM_UCUM, "code": "mm[Hg]"},
                    },
                    {
                        "code": {"coding": [{"system": SYSTEM_LOINC, "code": "8462-4", "display": "Diastolic blood pressure"}]},
                        "valueQuantity": {"value": dia, "unit": "mmHg", "system": SYSTEM_UCUM, "code": "mm[Hg]"},
                    },
                ],
            }
            ref, entry = _nuevo_recurso_entry(bp_obs)
            clinical_entries.append(entry)
            vs_refs.append((ref, f"PA {sis}/{dia} mmHg"))
            vs_narr.append(f"Presión arterial: {sis}/{dia} mmHg (LOINC 85354-9)")

        mapa_vs = [
            (("fc", "FC"), "8867-4", "Heart rate", "Frecuencia cardíaca", "/min", "lpm"),
            (("fr", "FR"), "9279-1", "Respiratory rate", "Frecuencia respiratoria", "/min", "rpm"),
            (("temp", "T", "Temp"), "8310-5", "Body temperature", "Temperatura corporal", "Cel", "°C"),
            (("sato2", "SatO2", "sat"), "2708-6", "Oxygen saturation in Arterial blood", "Saturación de oxígeno", "%", "%"),
            (("eva", "EVA"), "72514-3", "Pain severity - 0-10 verbal numeric rating [Score] - Reported", "Dolor EVA", "{score}", "/10"),
            (("hgt", "HGT"), "2339-0", "Glucose [Mass/volume] in Blood", "Hemoglucotest (HGT)", "mg/dL", "mg/dL"),
        ]
        for claves_k, loinc_c, loinc_disp, titulo_es, ucum_code, unit_disp in mapa_vs:
            raw_v = next((sv.get(ck) for ck in claves_k if sv.get(ck)), "")
            num_v = _extraer_numero_flotante(raw_v)
            if num_v is None:
                continue
            val_fmt = int(num_v) if num_v.is_integer() and loinc_c != "8310-5" else round(num_v, 1)
            obs_vs: Dict[str, Any] = {
                "resourceType": "Observation",
                "meta": {"profile": [PROFILE_VITALS_PANEL]},
                "status": "final",
                "category": [{"coding": [{"system": SYSTEM_OBS_CATEGORY, "code": "vital-signs", "display": "Vital Signs"}]}],
                "code": {"coding": [{"system": SYSTEM_LOINC, "code": loinc_c, "display": loinc_disp}], "text": titulo_es},
                "subject": subject_ref_obj,
                "effectiveDateTime": f_vs,
                "valueQuantity": {"value": val_fmt, "unit": unit_disp, "system": SYSTEM_UCUM, "code": ucum_code},
            }
            ref, entry = _nuevo_recurso_entry(obs_vs)
            clinical_entries.append(entry)
            etq = f"{titulo_es}: {val_fmt} {unit_disp}"
            vs_refs.append((ref, etq))
            vs_narr.append(f"{etq} (LOINC {loinc_c})")
    if vs_refs:
        secciones.append(_crear_seccion_ips("vital_signs", vs_refs, vs_narr))

    # 6.2 Plan of Care (LOINC 18776-5)
    plan_refs: List[Tuple[str, str]] = []
    plan_narr: List[str] = []
    planes_textos: List[Tuple[str, str]] = []
    if isinstance(ultima_atn, dict) and (ultima_atn.get("indicaciones") or ultima_atn.get("destino")):
        desc_atn = " · ".join(
            p for p in [str(ultima_atn.get("destino") or "").strip(), str(ultima_atn.get("indicaciones") or "").strip()] if p
        )
        if desc_atn:
            planes_textos.append((desc_atn, str(ultima_atn.get("fecha_hora") or "")))
    for pl in extra.get("plan_cuidado", []):
        if isinstance(pl, dict):
            dt = str(pl.get("descripcion") or pl.get("indicacion") or pl.get("titulo") or "").strip()
            if dt:
                planes_textos.append((dt, str(pl.get("fecha") or "")))
        elif str(pl).strip():
            planes_textos.append((str(pl).strip(), ""))
    for desc_p, fecha_p in planes_textos:
        cp_res: Dict[str, Any] = {
            "resourceType": "CarePlan",
            "status": "active",
            "intent": "plan",
            "title": "Plan de cuidados clínicos",
            "description": desc_p,
            "subject": subject_ref_obj,
        }
        fp_norm = _normalizar_fecha_fhir(fecha_p)
        if fp_norm:
            cp_res["created"] = fp_norm
        ref, entry = _nuevo_recurso_entry(cp_res)
        clinical_entries.append(entry)
        plan_refs.append((ref, desc_p[:80]))
        plan_narr.append(desc_p)
    if plan_refs:
        secciones.append(_crear_seccion_ips("plan_of_care", plan_refs, plan_narr))

    # 6.3 Alerts (LOINC 104605-1 · Flag-alert-uv-ips)
    alert_refs: List[Tuple[str, str]] = []
    alert_narr: List[str] = []
    for al in extra.get("alertas", []):
        if isinstance(al, dict):
            msg_a = str(al.get("alerta") or al.get("descripcion") or al.get("texto") or "").strip()
            cat_a = str(al.get("categoria") or "clinical").strip().lower()
            cid = _extraer_concept_id(al.get("concept_id"), msg_a)
        else:
            msg_a, cat_a, cid = str(al).strip(), "clinical", ""
        if _es_texto_negado_o_vacio(msg_a):
            continue
        flag_res: Dict[str, Any] = {
            "resourceType": "Flag",
            "meta": {"profile": [PROFILE_FLAG_ALERT_IPS]},
            "status": "active",
            "category": [{"coding": [{"system": SYSTEM_FLAG_CATEGORY, "code": cat_a if cat_a in ("clinical", "safety", "drug", "admin") else "clinical"}]}],
            "code": _codeable_concept(msg_a, cid, SYSTEM_SNOMED),
            "subject": subject_ref_obj,
            "author": {"reference": author_ref, "display": autor_nombre},
        }
        ref, entry = _nuevo_recurso_entry(flag_res)
        clinical_entries.append(entry)
        alert_refs.append((ref, msg_a))
        alert_narr.append(msg_a)
    if alert_refs:
        secciones.append(_crear_seccion_ips("alerts", alert_refs, alert_narr))

    # 6.4 History of Past Problems (LOINC 11348-0 · Condition resolved)
    past_refs: List[Tuple[str, str]] = []
    past_narr: List[str] = []
    for pp in extra.get("problemas_pasados", []):
        if isinstance(pp, dict):
            nom_pp = _limpiar_etiqueta_snomed(pp.get("termino") or pp.get("diagnostico") or "")
            cid = _extraer_concept_id(pp.get("concept_id"), nom_pp)
            fecha_pp = _normalizar_fecha_fhir(pp.get("fecha") or pp.get("ano") or pp.get("año"))
        else:
            nom_pp, cid, fecha_pp = _limpiar_etiqueta_snomed(str(pp)), "", None
        if _es_texto_negado_o_vacio(nom_pp):
            continue
        past_res: Dict[str, Any] = {
            "resourceType": "Condition",
            "meta": {"profile": [PROFILE_CONDITION_IPS]},
            "clinicalStatus": {"coding": [{"system": SYSTEM_CONDITION_CLINICAL, "code": "resolved", "display": "Resolved"}]},
            "verificationStatus": {"coding": [{"system": SYSTEM_CONDITION_VER, "code": "confirmed", "display": "Confirmed"}]},
            "code": _codeable_concept(nom_pp, cid, SYSTEM_SNOMED),
            "subject": subject_ref_obj,
        }
        if fecha_pp:
            past_res["abatementDateTime"] = fecha_pp
        ref, entry = _nuevo_recurso_entry(past_res)
        clinical_entries.append(entry)
        past_refs.append((ref, nom_pp))
        past_narr.append(f"{nom_pp}{f' (Resuelto {fecha_pp})' if fecha_pp else ' (Resuelto)'}")
    if past_refs:
        secciones.append(_crear_seccion_ips("past_problems", past_refs, past_narr))

    # 6.5 Social History (LOINC 29762-2 · Tabaco + Alcohol)
    soc_refs: List[Tuple[str, str]] = []
    soc_narr: List[str] = []
    habitos = hoja_vida.get("habitos") if isinstance(hoja_vida.get("habitos"), dict) else {}
    if habitos.get("tabaco"):
        val_tab = str(habitos["tabaco"]).strip()
        obs_tab: Dict[str, Any] = {
            "resourceType": "Observation",
            "meta": {"profile": [PROFILE_TOBACCO_IPS]},
            "status": "final",
            "category": [{"coding": [{"system": SYSTEM_OBS_CATEGORY, "code": "social-history", "display": "Social History"}]}],
            "code": {"coding": [{"system": SYSTEM_LOINC, "code": "72166-2", "display": "Tobacco smoking status"}], "text": "Consumo de tabaco"},
            "subject": subject_ref_obj,
            "effectiveDateTime": ahora_iso,
            "valueCodeableConcept": {"text": val_tab},
        }
        ref, entry = _nuevo_recurso_entry(obs_tab)
        clinical_entries.append(entry)
        soc_refs.append((ref, f"Tabaco: {val_tab}"))
        soc_narr.append(f"Tabaco: {val_tab} (LOINC 72166-2)")
    if habitos.get("alcohol"):
        val_alc = str(habitos["alcohol"]).strip()
        obs_alc: Dict[str, Any] = {
            "resourceType": "Observation",
            "meta": {"profile": [PROFILE_ALCOHOL_IPS]},
            "status": "final",
            "category": [{"coding": [{"system": SYSTEM_OBS_CATEGORY, "code": "social-history", "display": "Social History"}]}],
            "code": {"coding": [{"system": SYSTEM_LOINC, "code": "74013-4", "display": "Alcoholic drinks per day"}], "text": "Consumo de alcohol"},
            "subject": subject_ref_obj,
            "effectiveDateTime": ahora_iso,
            "valueString": val_alc,
        }
        ref, entry = _nuevo_recurso_entry(obs_alc)
        clinical_entries.append(entry)
        soc_refs.append((ref, f"Alcohol: {val_alc}"))
        soc_narr.append(f"Alcohol: {val_alc} (LOINC 74013-4)")
    if soc_refs:
        secciones.append(_crear_seccion_ips("social_history", soc_refs, soc_narr))

    # 6.6 History of Pregnancy (LOINC 10162-6)
    preg_refs: List[Tuple[str, str]] = []
    preg_narr: List[str] = []
    emb = extra.get("embarazo") or {}
    if isinstance(emb, dict) and emb.get("estado"):
        est_emb = str(emb["estado"]).strip()
        obs_preg: Dict[str, Any] = {
            "resourceType": "Observation",
            "meta": {"profile": [PROFILE_PREGNANCY_STATUS_IPS]},
            "status": "final",
            "code": {"coding": [{"system": SYSTEM_LOINC, "code": "82810-3", "display": "Pregnancy status"}], "text": "Estado de embarazo"},
            "subject": subject_ref_obj,
            "effectiveDateTime": ahora_iso,
            "valueCodeableConcept": {"text": est_emb},
        }
        ref, entry = _nuevo_recurso_entry(obs_preg)
        clinical_entries.append(entry)
        preg_refs.append((ref, f"Embarazo: {est_emb}"))
        preg_narr.append(f"Estado gestacional: {est_emb}")
        fpp = _normalizar_fecha_fhir(emb.get("fecha_probable_parto") or emb.get("fpp"))
        if fpp:
            obs_edd: Dict[str, Any] = {
                "resourceType": "Observation",
                "meta": {"profile": [PROFILE_PREGNANCY_EDD_IPS]},
                "status": "final",
                "code": {"coding": [{"system": SYSTEM_LOINC, "code": "11778-8", "display": "Delivery date Estimated"}], "text": "Fecha probable de parto"},
                "subject": subject_ref_obj,
                "effectiveDateTime": ahora_iso,
                "valueDateTime": fpp,
            }
            ref2, entry2 = _nuevo_recurso_entry(obs_edd)
            clinical_entries.append(entry2)
            preg_refs.append((ref2, f"FPP: {fpp}"))
            preg_narr.append(f"Fecha probable de parto: {fpp}")
    if preg_refs:
        secciones.append(_crear_seccion_ips("pregnancy", preg_refs, preg_narr))

    # 6.7 Functional Status (LOINC 47420-5)
    func_refs: List[Tuple[str, str]] = []
    func_narr: List[str] = []
    for fs in extra.get("estado_funcional", []):
        txt_fs = str(fs.get("descripcion") or fs.get("estado") or "").strip() if isinstance(fs, dict) else str(fs).strip()
        if _es_texto_negado_o_vacio(txt_fs):
            continue
        obs_fs: Dict[str, Any] = {
            "resourceType": "Observation",
            "status": "final",
            "code": {"coding": [{"system": SYSTEM_LOINC, "code": "47420-5", "display": "Functional status assessment note"}], "text": "Estado funcional"},
            "subject": subject_ref_obj,
            "effectiveDateTime": ahora_iso,
            "valueString": txt_fs,
        }
        ref, entry = _nuevo_recurso_entry(obs_fs)
        clinical_entries.append(entry)
        func_refs.append((ref, txt_fs))
        func_narr.append(txt_fs)
    if func_refs:
        secciones.append(_crear_seccion_ips("functional_status", func_refs, func_narr))

    # 6.8 Advance Directives (LOINC 42348-3 · Consent)
    adv_refs: List[Tuple[str, str]] = []
    adv_narr: List[str] = []
    for ad in extra.get("voluntades_anticipadas", []):
        txt_ad = str(ad.get("directriz") or ad.get("descripcion") or "").strip() if isinstance(ad, dict) else str(ad).strip()
        if _es_texto_negado_o_vacio(txt_ad):
            continue
        cons_res: Dict[str, Any] = {
            "resourceType": "Consent",
            "status": "active",
            "scope": {"coding": [{"system": SYSTEM_CONSENT_SCOPE, "code": "adr", "display": "Advanced Care Directive"}]},
            "category": [{"coding": [{"system": SYSTEM_CONSENT_CATEGORY, "code": "42348-3", "display": "Advance healthcare directives"}], "text": txt_ad}],
            "patient": subject_ref_obj,
            "dateTime": ahora_iso,
        }
        ref, entry = _nuevo_recurso_entry(cons_res)
        clinical_entries.append(entry)
        adv_refs.append((ref, txt_ad))
        adv_narr.append(txt_ad)
    if adv_refs:
        secciones.append(_crear_seccion_ips("advance_directives", adv_refs, adv_narr))

    # 6.9 Patient Story (LOINC 81338-6)
    relato = str(extra.get("relato_paciente") or "").strip()
    if relato:
        obs_story: Dict[str, Any] = {
            "resourceType": "Observation",
            "status": "final",
            "code": {"coding": [{"system": SYSTEM_LOINC, "code": "81338-6", "display": "Patient goals, preferences, and priorities"}], "text": "Relato y preferencias del paciente"},
            "subject": subject_ref_obj,
            "effectiveDateTime": ahora_iso,
            "valueString": relato,
        }
        ref, entry = _nuevo_recurso_entry(obs_story)
        clinical_entries.append(entry)
        secciones.append(_crear_seccion_ips("patient_story", [(ref, relato[:80])], [relato]))

    # ------------------------------------------------------------------
    # 7. Ensamblar Composition-uv-ips (SIEMPRE entry[0]) + Bundle-uv-ips
    # ------------------------------------------------------------------
    composition: Dict[str, Any] = {
        "resourceType": "Composition",
        "meta": {"profile": [PROFILE_COMPOSITION_IPS]},
        "status": "final",
        "type": {
            "coding": [{
                "system": SYSTEM_LOINC,
                "code": LOINC_IPS_DOC,
                "display": LOINC_IPS_DOC_DISPLAY,
            }]
        },
        "subject": subject_ref_obj,
        "date": ahora_iso,
        "author": [{"reference": author_ref, "display": autor_nombre}],
        "title": f"Resumen Internacional de Paciente (IPS) — {nombre_completo}",
        "custodian": {"reference": org_ref, "display": cust_nombre},
        "text": _div_xhtml(
            f"International Patient Summary — {nombre_completo}",
            [f"RUN: {rut or 'No registrado'}", f"Custodio: {cust_nombre}", f"Secciones incluidas: {len(secciones)}"],
        ),
        "section": secciones,
    }
    if attester_ref:
        composition["attester"] = [{
            "mode": "professional",
            "time": ahora_iso,
            "party": {"reference": attester_ref, "display": att_nombre},
        }]

    _, comp_entry = _nuevo_recurso_entry(composition)
    entries = [comp_entry] + base_entries + clinical_entries

    bundle: Dict[str, Any] = {
        "resourceType": "Bundle",
        "id": b_uuid,
        "meta": {
            "lastUpdated": ahora_iso,
            "profile": [PROFILE_BUNDLE_IPS],
        },
        "identifier": {
            "system": "urn:ietf:rfc:3986",
            "value": f"urn:uuid:{b_uuid}",
        },
        "type": "document",
        "timestamp": ahora_iso,
        "entry": entries,
    }
    return bundle


def validar_bundle_ips_r4(bundle: Any) -> Dict[str, Any]:
    """
    Valida conformidad estructural y semántica de un documento HL7 FHIR R4 IPS (STU 2 / v2.0.1).
    Verifica:
      - Bundle type="document", identifier y timestamp
      - entry[0] es Composition con LOINC 60591-5, subject (Patient) y author
      - Presencia obligatoria de las 3 secciones Required (11450-4, 48765-2, 10160-0)
      - Invariante ips-comp-1 / cmp-2 (no mezclar entry y emptyReason en la misma sección)
      - Integridad referencial 100% de todas las referencias internas dentro del Bundle
      - Cobertura terminológica SNOMED CT / LOINC / UCUM
    """
    errores: List[str] = []
    advertencias: List[str] = []
    cobertura_secciones: Dict[str, Dict[str, Any]] = {}

    if not isinstance(bundle, dict):
        return {"valido": False, "errores": ["El documento IPS debe ser un objeto JSON válido."], "advertencias": [], "cobertura_secciones": {}}

    if bundle.get("resourceType") != "Bundle":
        errores.append("resourceType debe ser 'Bundle'.")
    if bundle.get("type") != "document":
        errores.append("Bundle.type debe ser 'document' para cumplir Bundle-uv-ips.")
    if not bundle.get("identifier"):
        errores.append("Bundle.identifier es obligatorio en Bundle-uv-ips.")
    if not bundle.get("timestamp"):
        errores.append("Bundle.timestamp es obligatorio en Bundle-uv-ips.")

    raw_entries = bundle.get("entry")
    if not isinstance(raw_entries, list) or len(raw_entries) == 0:
        errores.append("Bundle.entry no puede estar vacío.")
        return {"valido": False, "errores": errores, "advertencias": advertencias, "cobertura_secciones": {}}

    mapa_recursos: Dict[str, Dict[str, Any]] = {}
    conteo_tipos: Dict[str, int] = {}
    total_snomed = 0
    total_loinc = 0

    for idx, ent in enumerate(raw_entries):
        if not isinstance(ent, dict) or not isinstance(ent.get("resource"), dict):
            errores.append(f"Bundle.entry[{idx}] no contiene un recurso FHIR válido.")
            continue
        res = ent["resource"]
        rtype = res.get("resourceType")
        rid = res.get("id")
        full_url = str(ent.get("fullUrl") or "").strip()
        if full_url:
            mapa_recursos[full_url] = res
        if rtype and rid:
            mapa_recursos[f"{rtype}/{rid}"] = res
        if rtype:
            conteo_tipos[rtype] = conteo_tipos.get(rtype, 0) + 1

        # Contar codificaciones SNOMED / LOINC presentes en el recurso
        def _contar_codings(node: Any):
            nonlocal total_snomed, total_loinc
            if isinstance(node, dict):
                if node.get("system") == SYSTEM_SNOMED and node.get("code"):
                    total_snomed += 1
                elif node.get("system") == SYSTEM_LOINC and node.get("code"):
                    total_loinc += 1
                for v in node.values():
                    _contar_codings(v)
            elif isinstance(node, list):
                for v in node:
                    _contar_codings(v)

        _contar_codings(res)

    primero = raw_entries[0].get("resource") if isinstance(raw_entries[0], dict) else None
    if not isinstance(primero, dict) or primero.get("resourceType") != "Composition":
        errores.append("Bundle.entry[0] debe ser obligatoriamente el recurso Composition (Composition-uv-ips).")
        return {"valido": False, "errores": errores, "advertencias": advertencias, "cobertura_secciones": {}}

    # Validar Composition.type == LOINC 60591-5
    comp_codings = (primero.get("type") or {}).get("coding") or []
    tiene_60591 = any(c.get("system") == SYSTEM_LOINC and c.get("code") == LOINC_IPS_DOC for c in comp_codings if isinstance(c, dict))
    if not tiene_60591:
        errores.append("Composition.type debe incluir el código LOINC 60591-5 (Patient summary Document).")

    # Validar subject -> Patient
    subj_ref = str((primero.get("subject") or {}).get("reference") or "").strip()
    if not subj_ref or subj_ref not in mapa_recursos or mapa_recursos[subj_ref].get("resourceType") != "Patient":
        errores.append("Composition.subject debe referenciar a un recurso Patient presente en el Bundle.")

    # Validar author
    authors = primero.get("author") or []
    if not isinstance(authors, list) or len(authors) == 0:
        errores.append("Composition.author es obligatorio en Composition-uv-ips.")
    else:
        for au in authors:
            aref = str((au or {}).get("reference") or "").strip()
            if aref and aref not in mapa_recursos:
                errores.append(f"Referencia rota en Composition.author: '{aref}'.")

    # Validar custodian si existe
    cust_ref = str((primero.get("custodian") or {}).get("reference") or "").strip()
    if cust_ref and cust_ref not in mapa_recursos:
        errores.append(f"Referencia rota en Composition.custodian: '{cust_ref}'.")

    # Validar secciones
    secciones = primero.get("section") or []
    loincs_vistos = set()
    for s_idx, sec in enumerate(secciones):
        if not isinstance(sec, dict):
            errores.append(f"Composition.section[{s_idx}] inválida.")
            continue
        s_codings = (sec.get("code") or {}).get("coding") or []
        loinc_sec = next((c.get("code") for c in s_codings if isinstance(c, dict) and c.get("system") == SYSTEM_LOINC), "")
        if not loinc_sec:
            errores.append(f"Composition.section[{s_idx}] carece de código LOINC.")
            continue
        loincs_vistos.add(loinc_sec)
        sec_entries = sec.get("entry") or []
        has_entries = isinstance(sec_entries, list) and len(sec_entries) > 0
        has_empty = bool(sec.get("emptyReason"))
        if has_entries and has_empty:
            errores.append(f"Sección {loinc_sec} viola invariante ips-comp-1/cmp-2: no puede tener 'entry' y 'emptyReason' a la vez.")
        if not has_entries and not has_empty:
            errores.append(f"Sección {loinc_sec} está vacía sin 'emptyReason'.")
        if not (sec.get("text") or {}).get("div"):
            advertencias.append(f"Sección {loinc_sec} no incluye narrativa XHTML en text.div.")

        for ref_obj in sec_entries:
            r_str = str((ref_obj or {}).get("reference") or "").strip()
            if not r_str or r_str not in mapa_recursos:
                errores.append(f"Referencia rota en sección {loinc_sec}: '{r_str}'.")

        clave_sec = _LOINC_A_CLAVE.get(loinc_sec, loinc_sec)
        cobertura_secciones[clave_sec] = {
            "loinc": loinc_sec,
            "titulo": sec.get("title") or clave_sec,
            "tier": IPS_SECTIONS_SPEC.get(clave_sec, {}).get("tier", "optional"),
            "cantidad_entradas": len(sec_entries),
            "empty_reason": ((sec.get("emptyReason") or {}).get("coding") or [{}])[0].get("code", "") if has_empty else "",
        }

    for req_code in _LOINC_REQUERIDOS:
        if req_code not in loincs_vistos:
            clave_falt = _LOINC_A_CLAVE.get(req_code, req_code)
            errores.append(f"Falta la sección obligatoria IPS '{clave_falt}' (LOINC {req_code}).")

    if total_snomed == 0:
        advertencias.append("El documento no contiene códigos SNOMED CT explícitos (recomendado por IPS).")

    return {
        "valido": len(errores) == 0,
        "fhir_version": FHIR_VERSION,
        "ips_ig_version": IPS_IG_VERSION,
        "errores": errores,
        "advertencias": advertencias,
        "total_recursos": len(raw_entries),
        "conteo_tipos": conteo_tipos,
        "total_codigos_snomed": total_snomed,
        "total_codigos_loinc": total_loinc,
        "cobertura_secciones": cobertura_secciones,
    }


def extraer_recursos_indice_ips(bundle: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extrae la lista plana de recursos del Bundle para indexación rápida en SQLite."""
    out: List[Dict[str, Any]] = []
    for ent in (bundle.get("entry") or []):
        res = ent.get("resource") if isinstance(ent, dict) else None
        if not isinstance(res, dict):
            continue
        rtype = str(res.get("resourceType") or "")
        rid = str(res.get("id") or ent.get("fullUrl") or uuid.uuid4())
        code_obj = res.get("code") or res.get("vaccineCode") or res.get("medicationCodeableConcept") or res.get("type") or {}
        codings = code_obj.get("coding") if isinstance(code_obj, dict) else []
        first_c = codings[0] if isinstance(codings, list) and codings and isinstance(codings[0], dict) else {}
        code_sys = str(first_c.get("system") or "")
        code_val = str(first_c.get("code") or "")
        code_disp = str(first_c.get("display") or (code_obj.get("text") if isinstance(code_obj, dict) else "") or rtype)
        out.append({
            "resource_id": rid,
            "full_url": str(ent.get("fullUrl") or ""),
            "resource_type": rtype,
            "code_system": code_sys,
            "code_value": code_val,
            "code_display": code_disp,
            "resource": res,
        })
    return out


def importar_bundle_ips_r4(bundle: Any) -> Dict[str, Any]:
    """
    Parsea y valida un documento HL7 FHIR R4 IPS externo (`Bundle` type="document")
    y lo transforma al formato estructurado listo para guardar/fusionar en `biblioteca_pacientes.py`.
    """
    validacion = validar_bundle_ips_r4(bundle)
    if not validacion["valido"]:
        raise ValueError("Documento HL7 FHIR IPS inválido: " + "; ".join(validacion["errores"][:5]))

    mapa_res: Dict[str, Dict[str, Any]] = {}
    for ent in (bundle.get("entry") or []):
        if isinstance(ent, dict) and isinstance(ent.get("resource"), dict):
            res = ent["resource"]
            if ent.get("fullUrl"):
                mapa_res[str(ent["fullUrl"])] = res
            if res.get("resourceType") and res.get("id"):
                mapa_res[f"{res['resourceType']}/{res['id']}"] = res

    comp = bundle["entry"][0]["resource"]
    patient = mapa_res.get(str((comp.get("subject") or {}).get("reference") or ""), {})

    # 1. Demográficos del paciente
    identificador = ""
    for ident in (patient.get("identifier") or []):
        if not isinstance(ident, dict):
            continue
        val_i = str(ident.get("value") or "").strip()
        if not val_i:
            continue
        sys_i = str(ident.get("system") or "").lower()
        if "2.16.152" in sys_i or "run" in str(ident.get("type") or "").lower() or ident.get("use") == "official":
            identificador = val_i
            break
        if not identificador:
            identificador = val_i
    if not identificador:
        identificador = f"IPS-{str(patient.get('id') or uuid.uuid4().hex[:8]).upper()}"

    name0 = (patient.get("name") or [{}])[0]
    given = " ".join(name0.get("given") or []).strip() if isinstance(name0, dict) else ""
    family = str(name0.get("family") or "").strip() if isinstance(name0, dict) else ""
    full_name = str(name0.get("text") or f"{given} {family}").strip() if isinstance(name0, dict) else "Paciente IPS"
    if not given and full_name:
        partes_n = full_name.split()
        given = " ".join(partes_n[:-1]) if len(partes_n) >= 2 else full_name
        family = family or (partes_n[-1] if len(partes_n) >= 2 else "No registrado")

    telefono = ""
    email = ""
    for tel in (patient.get("telecom") or []):
        if isinstance(tel, dict):
            if tel.get("system") == "phone" and not telefono:
                telefono = str(tel.get("value") or "").strip()
            elif tel.get("system") == "email" and not email:
                email = str(tel.get("value") or "").strip()

    direccion = ""
    if isinstance(patient.get("address"), list) and patient["address"]:
        a0 = patient["address"][0]
        if isinstance(a0, dict):
            direccion = str(a0.get("text") or " ".join(a0.get("line") or [])).strip()

    cont_nom, cont_tel, cont_par = "", "", ""
    if isinstance(patient.get("contact"), list) and patient["contact"]:
        c0 = patient["contact"][0]
        if isinstance(c0, dict):
            cont_nom = str((c0.get("name") or {}).get("text") or "").strip()
            if isinstance(c0.get("telecom"), list) and c0["telecom"]:
                cont_tel = str(c0["telecom"][0].get("value") or "").strip()
            if isinstance(c0.get("relationship"), list) and c0["relationship"]:
                cont_par = str(c0["relationship"][0].get("text") or "Familiar").strip()

    prevision = "FONASA B"
    grupo_sanguineo = "Desconocido"
    for ext in (patient.get("extension") or []):
        if not isinstance(ext, dict):
            continue
        u = str(ext.get("url") or "")
        if "prevision" in u and ext.get("valueString"):
            prevision = str(ext["valueString"]).strip()
        elif "grupo-sanguineo" in u and ext.get("valueString"):
            grupo_sanguineo = str(ext["valueString"]).strip()

    alergias: List[Dict[str, Any]] = []
    morbidos: List[Dict[str, Any]] = []
    quirurgicos: List[Dict[str, Any]] = []
    meds_habituales: List[Dict[str, Any]] = []
    habitos: Dict[str, str] = {}
    signos_vitales: Dict[str, str] = {}
    extra = normalizar_ips_secciones_extra({})

    def _code_info(cc: Any) -> Tuple[str, str]:
        if not isinstance(cc, dict):
            return "", ""
        cods = cc.get("coding") or []
        c0 = cods[0] if isinstance(cods, list) and cods and isinstance(cods[0], dict) else {}
        txt = str(cc.get("text") or c0.get("display") or "").strip()
        code = str(c0.get("code") or "").strip()
        return txt, code

    for sec in (comp.get("section") or []):
        if not isinstance(sec, dict):
            continue
        s_cods = (sec.get("code") or {}).get("coding") or []
        loinc_s = next((c.get("code") for c in s_cods if isinstance(c, dict) and c.get("system") == SYSTEM_LOINC), "")
        clave = _LOINC_A_CLAVE.get(loinc_s, "")
        for ref_obj in (sec.get("entry") or []):
            r = mapa_res.get(str((ref_obj or {}).get("reference") or ""))
            if not isinstance(r, dict):
                continue
            rt = r.get("resourceType")
            if clave == "problems" and rt == "Condition":
                txt, cid = _code_info(r.get("code"))
                if txt:
                    morbidos.append({
                        "termino": txt,
                        "termino_preferido": txt,
                        "termino_original": txt,
                        "concept_id": cid,
                        "estado": ((r.get("note") or [{}])[0].get("text") if isinstance(r.get("note"), list) and r.get("note") else "Activo (IPS)"),
                        "ano_diagnostico": str(r.get("onsetDateTime") or "")[:4],
                    })
            elif clave == "past_problems" and rt == "Condition":
                txt, cid = _code_info(r.get("code"))
                if txt:
                    extra["problemas_pasados"].append({
                        "termino": txt,
                        "concept_id": cid,
                        "fecha": str(r.get("abatementDateTime") or "")[:10],
                    })
            elif clave == "allergies" and rt == "AllergyIntolerance":
                txt, cid = _code_info(r.get("code"))
                if txt:
                    crit = str(r.get("criticality") or "")
                    sev = "Grave" if crit == "high" else ("Moderada" if crit == "low" else "No especificada")
                    alergias.append({
                        "sustancia": txt,
                        "alergeno": txt,
                        "concept_id": cid,
                        "tipo": "Intolerancia" if r.get("type") == "intolerance" else "Alergia",
                        "severidad": sev,
                    })
            elif clave == "medications" and rt in ("MedicationStatement", "MedicationRequest"):
                txt, cid = _code_info(r.get("medicationCodeableConcept"))
                dos_list = r.get("dosage") or r.get("dosageInstruction") or []
                dos_txt = str((dos_list[0] or {}).get("text") or txt) if isinstance(dos_list, list) and dos_list else txt
                if txt or dos_txt:
                    meds_habituales.append({
                        "farmaco": txt or dos_txt,
                        "dosis": "",
                        "via": "",
                        "concept_id": cid,
                        "texto": dos_txt or txt,
                    })
            elif clave == "immunizations" and rt == "Immunization":
                txt, cid = _code_info(r.get("vaccineCode"))
                if txt:
                    extra["inmunizaciones"].append({
                        "vacuna": txt,
                        "concept_id": cid,
                        "fecha": str(r.get("occurrenceDateTime") or r.get("occurrenceString") or "")[:10],
                    })
            elif clave == "results" and rt == "Observation":
                txt, code_r = _code_info(r.get("code"))
                vq = r.get("valueQuantity") if isinstance(r.get("valueQuantity"), dict) else None
                val_s = str(vq.get("value")) if vq and vq.get("value") is not None else str(r.get("valueString") or "")
                uni_s = str(vq.get("unit") or "") if vq else ""
                if txt:
                    extra["resultados"].append({
                        "examen": txt,
                        "valor": val_s,
                        "unidad": uni_s,
                        "loinc": code_r,
                        "fecha": str(r.get("effectiveDateTime") or "")[:10],
                    })
            elif clave == "procedures" and rt == "Procedure":
                txt, cid = _code_info(r.get("code"))
                if txt:
                    quirurgicos.append({
                        "procedimiento": txt,
                        "termino": txt,
                        "concept_id": cid,
                        "ano": str(r.get("performedDateTime") or "")[:4],
                        "año": str(r.get("performedDateTime") or "")[:4],
                    })
            elif clave == "devices" and rt == "DeviceUseStatement":
                dev_obj = mapa_res.get(str((r.get("device") or {}).get("reference") or ""), {})
                txt, cid = _code_info(dev_obj.get("type"))
                if not txt:
                    txt = str((r.get("device") or {}).get("display") or "").strip()
                if txt:
                    extra["dispositivos_medicos"].append({
                        "dispositivo": txt,
                        "concept_id": cid,
                        "estado": str(r.get("status") or "active"),
                        "fecha": str(r.get("recordedOn") or "")[:10],
                    })
            elif clave == "vital_signs" and rt == "Observation":
                _, code_v = _code_info(r.get("code"))
                if code_v == "85354-9" and isinstance(r.get("component"), list):
                    sis, dia = None, None
                    for c_bp in r["component"]:
                        _, c_bp_code = _code_info(c_bp.get("code"))
                        v_bp = (c_bp.get("valueQuantity") or {}).get("value")
                        if c_bp_code == "8480-6":
                            sis = v_bp
                        elif c_bp_code == "8462-4":
                            dia = v_bp
                    if sis is not None and dia is not None:
                        signos_vitales["PA"] = f"{int(sis)}/{int(dia)}"
                elif isinstance(r.get("valueQuantity"), dict):
                    val_v = r["valueQuantity"].get("value")
                    if code_v == "8867-4":
                        signos_vitales["FC"] = f"{val_v} lpm"
                    elif code_v == "9279-1":
                        signos_vitales["FR"] = f"{val_v} rpm"
                    elif code_v == "8310-5":
                        signos_vitales["T"] = f"{val_v} °C"
                    elif code_v in ("2708-6", "59408-5"):
                        signos_vitales["SatO2"] = f"{val_v}%"
                    elif code_v == "72514-3":
                        signos_vitales["EVA"] = f"{val_v}/10"
                    elif code_v == "2339-0":
                        signos_vitales["HGT"] = f"{val_v} mg/dL"
            elif clave == "plan_of_care" and rt == "CarePlan":
                desc_cp = str(r.get("description") or r.get("title") or "").strip()
                if desc_cp:
                    extra["plan_cuidado"].append({"descripcion": desc_cp, "fecha": str(r.get("created") or "")[:10]})
            elif clave == "alerts" and rt == "Flag":
                txt, cid = _code_info(r.get("code"))
                if txt:
                    extra["alertas"].append({"alerta": txt, "concept_id": cid})
            elif clave == "social_history" and rt == "Observation":
                _, code_sh = _code_info(r.get("code"))
                val_sh = str((r.get("valueCodeableConcept") or {}).get("text") or r.get("valueString") or "").strip()
                if code_sh == "72166-2" and val_sh:
                    habitos["tabaco"] = val_sh
                elif code_sh == "74013-4" and val_sh:
                    habitos["alcohol"] = val_sh
            elif clave == "pregnancy" and rt == "Observation":
                _, code_pr = _code_info(r.get("code"))
                if code_pr == "82810-3":
                    extra["embarazo"]["estado"] = str((r.get("valueCodeableConcept") or {}).get("text") or r.get("valueString") or "").strip()
                elif code_pr == "11778-8":
                    extra["embarazo"]["fecha_probable_parto"] = str(r.get("valueDateTime") or "")[:10]
            elif clave == "functional_status" and rt == "Observation":
                val_fs = str(r.get("valueString") or "").strip()
                if val_fs:
                    extra["estado_funcional"].append({"descripcion": val_fs})
            elif clave == "advance_directives" and rt == "Consent":
                cats = r.get("category") or []
                txt_ad = str((cats[0] or {}).get("text") or "").strip() if isinstance(cats, list) and cats else ""
                if txt_ad:
                    extra["voluntades_anticipadas"].append({"directriz": txt_ad})
            elif clave == "patient_story" and rt == "Observation":
                val_st = str(r.get("valueString") or "").strip()
                if val_st:
                    extra["relato_paciente"] = val_st

    cust_res = mapa_res.get(str((comp.get("custodian") or {}).get("reference") or ""), {})
    author_ref0 = str(((comp.get("author") or [{}])[0]).get("reference") or "")
    author_res = mapa_res.get(author_ref0, {})
    author_name = str(((author_res.get("name") or [{}])[0]).get("text") or ((comp.get("author") or [{}])[0]).get("display") or "Importación FHIR IPS").strip()

    return {
        "validacion": validacion,
        "paciente": {
            "identificador": identificador,
            "nombres": given or full_name,
            "apellidos": family or "No registrado",
            "nombre_completo": full_name,
            "fecha_nacimiento": str(patient.get("birthDate") or "1990-01-01")[:10],
            "sexo": _mapear_sexo_desde_fhir(patient.get("gender")),
            "grupo_sanguineo": grupo_sanguineo,
            "prevision": prevision,
            "telefono": telefono,
            "email": email,
            "direccion": direccion,
            "contacto_emergencia_nombre": cont_nom,
            "contacto_emergencia_telefono": cont_tel,
            "contacto_emergencia_parentesco": cont_par,
            "alergias": alergias,
            "antecedentes_morbidos": morbidos,
            "antecedentes_quirurgicos": quirurgicos,
            "medicamentos_habituales": meds_habituales,
            "habitos": habitos,
            "ips_secciones_extra": extra,
        },
        "signos_vitales_importados": signos_vitales,
        "metadata_documento": {
            "bundle_uuid": str(bundle.get("id") or uuid.uuid4()),
            "fecha_documento": str(comp.get("date") or bundle.get("timestamp") or _iso_utc_ahora()),
            "autor_nombre": author_name,
            "custodio_nombre": str(cust_res.get("name") or (comp.get("custodian") or {}).get("display") or "Institución Externa (IPS)"),
        },
    }


def construir_resumen_ui_ips(bundle: Dict[str, Any], validacion: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Construye una vista estructurada por categorías del estándar IPS
    (document_info, required, recommended, optional) lista para la interfaz web.
    """
    val = validacion or validar_bundle_ips_r4(bundle)
    entries = bundle.get("entry") or []
    comp = entries[0].get("resource", {}) if entries and isinstance(entries[0], dict) else {}

    mapa_res: Dict[str, Dict[str, Any]] = {}
    for ent in entries:
        if isinstance(ent, dict) and isinstance(ent.get("resource"), dict):
            if ent.get("fullUrl"):
                mapa_res[str(ent["fullUrl"])] = ent["resource"]

    subj = mapa_res.get(str((comp.get("subject") or {}).get("reference") or ""), {})
    cust = mapa_res.get(str((comp.get("custodian") or {}).get("reference") or ""), {})
    au0 = (comp.get("author") or [{}])[0] if isinstance(comp.get("author"), list) and comp.get("author") else {}
    att0 = (comp.get("attester") or [{}])[0] if isinstance(comp.get("attester"), list) and comp.get("attester") else {}

    secciones_por_tier: Dict[str, List[Dict[str, Any]]] = {"required": [], "recommended": [], "optional": []}
    secciones_presentes: Dict[str, Dict[str, Any]] = {}
    for sec in (comp.get("section") or []):
        if not isinstance(sec, dict):
            continue
        cods = (sec.get("code") or {}).get("coding") or []
        loinc_c = next((c.get("code") for c in cods if isinstance(c, dict) and c.get("system") == SYSTEM_LOINC), "")
        clave = _LOINC_A_CLAVE.get(loinc_c, loinc_c)
        items_vis = []
        for ref_obj in (sec.get("entry") or []):
            r_url = str((ref_obj or {}).get("reference") or "")
            res = mapa_res.get(r_url, {})
            code_obj = res.get("code") or res.get("vaccineCode") or res.get("medicationCodeableConcept") or {}
            c_list = code_obj.get("coding") if isinstance(code_obj, dict) else []
            first_c = c_list[0] if isinstance(c_list, list) and c_list and isinstance(c_list[0], dict) else {}
            items_vis.append({
                "resourceType": res.get("resourceType") or "",
                "display": str((ref_obj or {}).get("display") or first_c.get("display") or ""),
                "system": str(first_c.get("system") or ""),
                "code": str(first_c.get("code") or ""),
                "status": str(
                    (res.get("clinicalStatus") or {}).get("coding", [{}])[0].get("code")
                    if isinstance(res.get("clinicalStatus"), dict)
                    else res.get("status") or ""
                ),
            })
        emp_code = ((sec.get("emptyReason") or {}).get("coding") or [{}])[0].get("code", "") if sec.get("emptyReason") else ""
        emp_text = str((sec.get("emptyReason") or {}).get("text") or "") if sec.get("emptyReason") else ""
        secciones_presentes[clave] = {
            "clave": clave,
            "loinc": loinc_c,
            "titulo": sec.get("title") or IPS_SECTIONS_SPEC.get(clave, {}).get("titulo", clave),
            "presente": True,
            "cantidad": len(items_vis),
            "empty_reason": emp_code,
            "empty_text": emp_text,
            "items": items_vis,
        }

    for clave, spec in IPS_SECTIONS_SPEC.items():
        tier = spec["tier"]
        if clave in secciones_presentes:
            secciones_por_tier[tier].append(secciones_presentes[clave])
        else:
            secciones_por_tier[tier].append({
                "clave": clave,
                "loinc": spec["code"],
                "titulo": spec["titulo"],
                "presente": False,
                "cantidad": 0,
                "empty_reason": "",
                "empty_text": "",
                "items": [],
            })

    return {
        "document_info": {
            "bundle_id": bundle.get("id") or "",
            "fhir_version": FHIR_VERSION,
            "ips_ig_version": IPS_IG_VERSION,
            "loinc_document": LOINC_IPS_DOC,
            "titulo": comp.get("title") or "",
            "fecha": comp.get("date") or bundle.get("timestamp") or "",
            "patient": (comp.get("subject") or {}).get("display") or "",
            "patient_run": ((subj.get("identifier") or [{}])[0]).get("value", ""),
            "author": au0.get("display") or "",
            "attester": (att0.get("party") or {}).get("display") or "",
            "custodian": cust.get("name") or (comp.get("custodian") or {}).get("display") or "",
        },
        "required": secciones_por_tier["required"],
        "recommended": secciones_por_tier["recommended"],
        "optional": secciones_por_tier["optional"],
        "validacion": val,
    }
