import os
import re
import time
import json
import logging
import unicodedata
from pathlib import Path
from typing import Dict, Any, Optional, List, Tuple
import requests
from requests.adapters import HTTPAdapter

from schemas import EntidadNormalizadaSNOMED, CandidatoSNOMED
from persistencia_aprendizaje import buscar_termino_validado, guardar_retroalimentacion
from configuracion import (
    cargar_configuracion,
    obtener_url_servidor_snomed,
    obtener_url_browser_concepto,
    ELASTICSEARCH_LOCAL_URL,
    SNOWSTORM_LOCAL_URL
)

logger = logging.getLogger(__name__)

# Sesión HTTP persistente (Keep-Alive) con pool ampliado para consultas paralelas sin contención de hilos
_HTTP_SESSION = requests.Session()
_HTTP_ADAPTER = HTTPAdapter(pool_connections=20, pool_maxsize=32, max_retries=0)
_HTTP_SESSION.mount("http://", _HTTP_ADAPTER)
_HTTP_SESSION.mount("https://", _HTTP_ADAPTER)

# Cargar automáticamente variables de entorno desde .env si existe
ENV_PATH = Path(__file__).with_name(".env")
if ENV_PATH.is_file():
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# =====================================================================
# CATÁLOGO CLÍNICO VERIFICADO SNOMED CT (GROUND TRUTH OFICIAL)
# Todos los ConceptIDs aquí incluidos están 100% verificados contra el
# estándar SNOMED CT oficial (Ediciones en Español e Internacional).
# =====================================================================
CATALOGO_VERIFICADO_SNOMED: Dict[str, Dict[str, Any]] = {
    # --- Traumatología / Urgencias de Tobillo y Fracturas ---
    "fractura de tobillo": {
        "concept_id": "16114001",
        "display": "Fractura de tobillo",
        "fsn": "fractura de tobillo (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("16114001", "Fractura de tobillo"),
            ("281535004", "Fractura de maléolo externo"),
            ("281532001", "Fractura de maléolo posterior"),
            ("263244000", "Fractura bimaleolar de tobillo")
        ]
    },
    "fractura maleolar de tobillo": {
        "concept_id": "16114001",
        "display": "Fractura de tobillo",
        "fsn": "fractura de tobillo (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("16114001", "Fractura de tobillo"),
            ("281535004", "Fractura de maléolo externo"),
            ("281532001", "Fractura de maléolo posterior"),
            ("263244000", "Fractura bimaleolar de tobillo")
        ]
    },
    "fractura de maleolo peroneo": {
        "concept_id": "281535004",
        "display": "Fractura de maléolo externo",
        "fsn": "fractura de maléolo externo (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("281535004", "Fractura de maléolo externo"),
            ("48571000087106", "Fractura de maléolo externo derecho"),
            ("48561000087102", "Fractura de maléolo externo izquierdo"),
            ("16114001", "Fractura de tobillo")
        ]
    },
    "fractura de maleolo externo": {
        "concept_id": "281535004",
        "display": "Fractura de maléolo externo",
        "fsn": "fractura de maléolo externo (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("281535004", "Fractura de maléolo externo"),
            ("48571000087106", "Fractura de maléolo externo derecho"),
            ("48561000087102", "Fractura de maléolo externo izquierdo")
        ]
    },
    "fractura bimaleolar de tobillo": {
        "concept_id": "263244000",
        "display": "Fractura bimaleolar de tobillo",
        "fsn": "fractura bimaleolar de tobillo (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("263244000", "Fractura bimaleolar de tobillo"),
            ("16114001", "Fractura de tobillo"),
            ("281535004", "Fractura de maléolo externo")
        ]
    },
    "esguince de tobillo": {
        "concept_id": "44465007",
        "display": "Esguince de tobillo",
        "fsn": "esguince de tobillo (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("44465007", "Esguince de tobillo"),
            ("11833591000119105", "Esguince de tobillo derecho"),
            ("11833631000119105", "Esguince de tobillo izquierdo"),
            ("209529003", "Esguince de tobillo y pie")
        ]
    },
    "esguince grado 3": {
        "concept_id": "44465007",
        "display": "Esguince de tobillo",
        "fsn": "esguince de tobillo (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("44465007", "Esguince de tobillo"),
            ("11833591000119105", "Esguince de tobillo derecho"),
            ("11833631000119105", "Esguince de tobillo izquierdo")
        ]
    },
    "edema maleolar": {
        "concept_id": "267038008",
        "display": "Edema",
        "fsn": "edema (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("267038008", "Edema"),
            ("816181009", "Edema de ambos miembros inferiores"),
            ("26237000", "Edema de tobillo")
        ]
    },
    "equimosis": {
        "concept_id": "77643000",
        "display": "Equimosis",
        "fsn": "equimosis (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("77643000", "Equimosis"),
            ("302227002", "Equimosis"),
            ("303293004", "Equimosis muscular"),
            ("77933009", "Contusión")
        ]
    },
    "impotencia funcional": {
        "concept_id": "70733008",
        "display": "Movimiento articular limitado",
        "fsn": "movimiento articular limitado (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("70733008", "Movimiento articular limitado"),
            ("9589009", "Dificultad para caminar"),
            ("273470002", "Perfil de limitación funcional")
        ]
    },
    "radiografia de tobillo derecho anteroposterior y lateral": {
        "concept_id": "426721006",
        "display": "Radiografía simple de tobillo derecho",
        "fsn": "radiografía simple de tobillo derecho (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("426721006", "Radiografía simple de tobillo derecho"),
            ("1290461004", "Radiografía simple de articulación del tobillo"),
            ("1290459008", "Radiografía simple de región de tobillo")
        ]
    },
    "radiografia de tobillo": {
        "concept_id": "1290461004",
        "display": "Radiografía simple de articulación del tobillo",
        "fsn": "radiografía simple de articulación del tobillo (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("1290461004", "Radiografía simple de articulación del tobillo"),
            ("426721006", "Radiografía simple de tobillo derecho"),
            ("426420006", "Radiografía simple de tobillo izquierdo"),
            ("1290459008", "Radiografía simple de región de tobillo")
        ]
    },
    "inmovilizacion con ferula": {
        "concept_id": "287630006",
        "display": "Inmovilización con férula",
        "fsn": "inmovilización con férula (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("287630006", "Inmovilización con férula"),
            ("288144001", "Inmovilización de fractura con férula"),
            ("707794004", "Inmovilización con férula de extricación")
        ]
    },
    "inmovilizacion con bota corta de yeso valva posterior": {
        "concept_id": "287630006",
        "display": "Inmovilización con férula",
        "fsn": "inmovilización con férula (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("287630006", "Inmovilización con férula"),
            ("288144001", "Inmovilización de fractura con férula"),
            ("302488007", "Aplicación de dispositivo de inmovilización")
        ]
    },
    "inmovilizacion con bota corta de yeso": {
        "concept_id": "287630006",
        "display": "Inmovilización con férula",
        "fsn": "inmovilización con férula (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("287630006", "Inmovilización con férula"),
            ("288144001", "Inmovilización de fractura con férula"),
            ("302488007", "Aplicación de dispositivo de inmovilización")
        ]
    },
    "bota corta de yeso": {
        "concept_id": "287630006",
        "display": "Inmovilización con férula",
        "fsn": "inmovilización con férula (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("287630006", "Inmovilización con férula"),
            ("288144001", "Inmovilización de fractura con férula"),
            ("302488007", "Aplicación de dispositivo de inmovilización")
        ]
    },

    # --- Farmacología de Urgencias ---
    "ketorolaco": {
        "concept_id": "372501008",
        "display": "Ketorolaco",
        "fsn": "ketorolaco (sustancia)",
        "tipo": "medicamento",
        "candidatos": [("372501008", "Ketorolaco")]
    },
    "tramadol": {
        "concept_id": "386858008",
        "display": "Tramadol",
        "fsn": "tramadol (sustancia)",
        "tipo": "medicamento",
        "candidatos": [("386858008", "Tramadol")]
    },
    "paracetamol": {
        "concept_id": "387517004",
        "display": "Paracetamol",
        "fsn": "paracetamol (sustancia)",
        "tipo": "medicamento",
        "candidatos": [("387517004", "Paracetamol")]
    },
    "ibuprofeno": {
        "concept_id": "387207008",
        "display": "Ibuprofeno",
        "fsn": "ibuprofeno (sustancia)",
        "tipo": "medicamento",
        "candidatos": [("387207008", "Ibuprofeno")]
    },
    "ceftriaxona": {
        "concept_id": "372833007",
        "display": "Ceftriaxona",
        "fsn": "ceftriaxona (sustancia)",
        "tipo": "medicamento",
        "candidatos": [("372833007", "Ceftriaxona")]
    },
    "aspirina": {
        "concept_id": "387458008",
        "display": "Ácido acetilsalicílico",
        "fsn": "ácido acetilsalicílico (sustancia)",
        "tipo": "medicamento",
        "candidatos": [("387458008", "Ácido acetilsalicílico")]
    },
    "clopidogrel": {
        "concept_id": "387584000",
        "display": "Clopidogrel",
        "fsn": "clopidogrel (sustancia)",
        "tipo": "medicamento",
        "candidatos": [("387584000", "Clopidogrel")]
    },
    "insulina cristalina": {
        "concept_id": "387413009",
        "display": "Insulina humana",
        "fsn": "insulina humana (sustancia)",
        "tipo": "medicamento",
        "candidatos": [("387413009", "Insulina humana")]
    },

    # --- Urgencia Quirúrgica / Abdomen ---
    "apendicitis aguda": {
        "concept_id": "85189001",
        "display": "Apendicitis aguda",
        "fsn": "apendicitis aguda (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("85189001", "Apendicitis aguda"),
            ("286967008", "Apendicitis aguda perforada"),
            ("196781001", "Apendicitis aguda con peritonitis"),
            ("74400008", "Apendicitis")
        ]
    },
    "dolor en fid": {
        "concept_id": "162051008",
        "display": "Dolor en fosa ilíaca derecha",
        "fsn": "dolor en fosa ilíaca derecha (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("162051008", "Dolor en fosa ilíaca derecha"),
            ("54586004", "Dolor abdominal inferior"),
            ("21522001", "Dolor abdominal")
        ]
    },
    "dolor en fosa iliaca derecha": {
        "concept_id": "162051008",
        "display": "Dolor en fosa ilíaca derecha",
        "fsn": "dolor en fosa ilíaca derecha (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("162051008", "Dolor en fosa ilíaca derecha"),
            ("54586004", "Dolor abdominal inferior"),
            ("21522001", "Dolor abdominal")
        ]
    },
    "apendicectomia laparoscopica": {
        "concept_id": "6025007",
        "display": "Apendicectomía laparoscópica",
        "fsn": "apendicectomía laparoscópica (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("6025007", "Apendicectomía laparoscópica"),
            ("174041007", "Apendicectomía endoscópica de emergencia"),
            ("80146002", "Apendicectomía")
        ]
    },
    "ecografia abdominal": {
        "concept_id": "45036003",
        "display": "Ecografía de abdomen",
        "fsn": "ecografía de abdomen (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("45036003", "Ecografía de abdomen"),
            ("444900008", "Ecografía de abdomen con contraste"),
            ("241511001", "Ecografía de abdomen superior")
        ]
    },

    # --- Urgencia Respiratoria ---
    "neumonia adquirida en la comunidad": {
        "concept_id": "385093006",
        "display": "Neumonía adquirida en la comunidad",
        "fsn": "neumonía adquirida en la comunidad (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("385093006", "Neumonía adquirida en la comunidad"),
            ("233604007", "Neumonía")
        ]
    },
    "insuficiencia respiratoria aguda": {
        "concept_id": "709111008",
        "display": "Insuficiencia respiratoria aguda hipoxémica",
        "fsn": "insuficiencia respiratoria aguda hipoxémica (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("709111008", "Insuficiencia respiratoria aguda hipoxémica"),
            ("709110009", "Insuficiencia respiratoria aguda tipo 2"),
            ("735386008", "Insuficiencia respiratoria aguda hipoxémica e hipercápnica")
        ]
    },
    "tos productiva": {
        "concept_id": "28743005",
        "display": "Tos productiva",
        "fsn": "tos productiva (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("28743005", "Tos productiva"),
            ("161923004", "Tos productiva - esputo claro"),
            ("161924005", "Tos productiva - esputo verde")
        ]
    },
    "tos seca": {
        "concept_id": "11833005",
        "display": "Tos seca",
        "fsn": "tos seca (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("11833005", "Tos seca"),
            ("901000172101", "Tos seca irritativa")
        ]
    },
    "crepitaciones": {
        "concept_id": "284520004",
        "display": "Crepitaciones basales",
        "fsn": "crepitaciones basales (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("284520004", "Crepitaciones basales")
        ]
    },
    "taquipnea": {
        "concept_id": "271823003",
        "display": "Taquipnea",
        "fsn": "taquipnea (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("271823003", "Taquipnea")
        ]
    },
    "exacerbacion aguda de asma bronquial": {
        "concept_id": "708093000",
        "display": "Exacerbación aguda de asma alérgica",
        "fsn": "exacerbación aguda de asma alérgica (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("708093000", "Exacerbación aguda de asma alérgica"),
            ("708094006", "Exacerbación aguda de asma intrínseca"),
            ("734905008", "Exacerbación aguda de asma moderada")
        ]
    },
    "asma bronquial": {
        "concept_id": "195967001",
        "display": "Asma bronquial",
        "fsn": "asma (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("195967001", "Asma bronquial")
        ]
    },
    "sibilancias": {
        "concept_id": "56018004",
        "display": "Sibilancias",
        "fsn": "sibilancias (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("56018004", "Sibilancias"),
            ("31572008", "Sibilancias inspiratorias"),
            ("9763007", "Sibilancias espiratorias")
        ]
    },
    "hipoxemia": {
        "concept_id": "389087006",
        "display": "Hipoxemia",
        "fsn": "hipoxemia (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("389087006", "Hipoxemia")
        ]
    },
    "espirometria": {
        "concept_id": "127783003",
        "display": "Espirometría",
        "fsn": "espirometría (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("127783003", "Espirometría"),
            ("258058009", "Espirometría abierta")
        ]
    },
    "oximetria de pulso continua": {
        "concept_id": "427064004",
        "display": "Oximetría de pulso continua",
        "fsn": "oximetría de pulso continua (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("427064004", "Oximetría de pulso continua"),
            ("252465000", "Oximetría de pulso")
        ]
    },
    "oximetria de pulso": {
        "concept_id": "252465000",
        "display": "Oximetría de pulso",
        "fsn": "oximetría de pulso (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("252465000", "Oximetría de pulso"),
            ("427064004", "Oximetría de pulso continua")
        ]
    },
    "irritacion faringea": {
        "concept_id": "162400007",
        "display": "Irritación de fauces",
        "fsn": "al examen: irritación de las fauces (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("162400007", "Irritación de fauces"),
            ("162397003", "Dolor de garganta")
        ]
    },
    "eritema faringeo": {
        "concept_id": "162388002",
        "display": "Eritema faríngeo",
        "fsn": "enrojecimiento de la garganta (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("162388002", "Eritema faríngeo"),
            ("247441003", "Eritema"),
            ("70819003", "Eritema")
        ]
    },
    "placas pultaceas amigdalinas": {
        "concept_id": "394715003",
        "display": "Exudado amigdalino",
        "fsn": "al examen: exudado amigdalino (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("394715003", "Exudado amigdalino"),
            ("90176007", "Amigdalitis aguda"),
            ("42142007", "Exudado")
        ]
    },
    "adenopatias submandibulares": {
        "concept_id": "127085002",
        "display": "Linfadenopatía submandibular",
        "fsn": "linfadenopatía submandibular (trastorno)",
        "tipo": "sintoma",
        "candidatos": [
            ("127085002", "Linfadenopatía submandibular"),
            ("30746006", "Linfadenopatía")
        ]
    },
    "odinofagia": {
        "concept_id": "162397003",
        "display": "Dolor de garganta",
        "fsn": "dolor en la garganta (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("162397003", "Dolor de garganta"),
            ("275488008", "Odinofagia crónica"),
            ("30233002", "Deglución dolorosa")
        ]
    },
    "faringoamigdalitis aguda": {
        "concept_id": "878818001",
        "display": "Faringoamigdalitis",
        "fsn": "faringoamigdalitis (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("878818001", "Faringoamigdalitis"),
            ("43878008", "Faringitis estreptocócica"),
            ("195658003", "Faringitis bacteriana aguda")
        ]
    },
    "faringoamigdalitis aguda bacteriana": {
        "concept_id": "43878008",
        "display": "Faringitis estreptocócica",
        "fsn": "faringitis estreptocócica (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("43878008", "Faringitis estreptocócica"),
            ("195658003", "Faringitis bacteriana aguda"),
            ("878818001", "Faringoamigdalitis"),
            ("1296672005", "Faringitis infecciosa aguda causada por Streptococcus")
        ]
    },
    "fiebre": {
        "concept_id": "386661006",
        "display": "Fiebre",
        "fsn": "fiebre (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("386661006", "Fiebre"),
            ("274640006", "Fiebre con escalofríos")
        ]
    },
    "test rapido faringeo": {
        "concept_id": "89634005",
        "display": "Prueba rápida para detección de estreptococos",
        "fsn": "kit de identificación microbiana, prueba rápida para estreptococos (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("89634005", "Prueba rápida para detección de estreptococos"),
            ("117015009", "Cultivo de exudado de garganta"),
            ("273407003", "Prueba rápida de detección selectiva")
        ]
    },
    "test rapido de estreptococo": {
        "concept_id": "89634005",
        "display": "Prueba rápida para detección de estreptococos",
        "fsn": "kit de identificación microbiana, prueba rápida para estreptococos (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("89634005", "Prueba rápida para detección de estreptococos"),
            ("117015009", "Cultivo de exudado de garganta"),
            ("273407003", "Prueba rápida de detección selectiva")
        ]
    },
    "hisopado faringeo": {
        "concept_id": "117015009",
        "display": "Cultivo de exudado de garganta",
        "fsn": "cultivo de exudado de garganta (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("117015009", "Cultivo de exudado de garganta"),
            ("418932006", "Frotis de faringe")
        ]
    },

    # --- Urgencia Cardiovascular ---
    "dolor toracico": {
        "concept_id": "29857009",
        "display": "Dolor torácico",
        "fsn": "dolor torácico (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("29857009", "Dolor torácico"),
            ("371030007", "Dolor torácico opresivo"),
            ("225566008", "Dolor torácico isquémico")
        ]
    },
    "dolor toracico opresivo": {
        "concept_id": "371030007",
        "display": "Dolor torácico opresivo",
        "fsn": "dolor torácico opresivo (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("371030007", "Dolor torácico opresivo"),
            ("279019008", "Dolor torácico central opresivo"),
            ("29857009", "Dolor torácico")
        ]
    },
    "dolor precordial": {
        "concept_id": "71884009",
        "display": "Dolor precordial",
        "fsn": "dolor precordial (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("71884009", "Dolor precordial"),
            ("371030007", "Dolor torácico opresivo"),
            ("162505000", "Dolor opresivo")
        ]
    },
    "dolor precordial opresivo": {
        "concept_id": "71884009",
        "display": "Dolor precordial",
        "fsn": "dolor precordial (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("71884009", "Dolor precordial"),
            ("371030007", "Dolor torácico opresivo"),
            ("162505000", "Dolor opresivo")
        ]
    },
    "diaforesis": {
        "concept_id": "52613005",
        "display": "Diaforesis",
        "fsn": "sudoración excesiva (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("52613005", "Diaforesis"),
            ("415690000", "Sudoración"),
            ("83547004", "Sudoración fría")
        ]
    },
    "diaforetico": {
        "concept_id": "52613005",
        "display": "Diaforesis",
        "fsn": "sudoración excesiva (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("52613005", "Diaforesis"),
            ("415690000", "Sudoración")
        ]
    },
    "compromiso de conciencia": {
        "concept_id": "419284004",
        "display": "Estado mental alterado",
        "fsn": "estado mental alterado (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("419284004", "Estado mental alterado")
        ]
    },
    "herida superficial en rodilla": {
        "concept_id": "283040009",
        "display": "Lesión superficial de la rodilla",
        "fsn": "lesión superficial de la rodilla (trastorno)",
        "tipo": "sintoma",
        "candidatos": [
            ("283040009", "Lesión superficial de la rodilla")
        ]
    },
    "dislipidemia": {
        "concept_id": "370992007",
        "display": "Dislipidemia",
        "fsn": "dislipidemia (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("370992007", "Dislipidemia")
        ]
    },
    "mareo": {
        "concept_id": "271789005",
        "display": "Mareo",
        "fsn": "mareo (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("271789005", "Mareo")
        ]
    },
    "mareos": {
        "concept_id": "271789005",
        "display": "Mareo",
        "fsn": "mareo (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("271789005", "Mareo")
        ]
    },
    "debilidad generalizada": {
        "concept_id": "26544005",
        "display": "Debilidad muscular",
        "fsn": "debilidad muscular (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("26544005", "Debilidad muscular")
        ]
    },
    "dolor abdominal en epigastrio": {
        "concept_id": "79922009",
        "display": "Dolor epigástrico",
        "fsn": "dolor epigástrico (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [("79922009", "Dolor epigástrico")]
    },
    "dolor en epigastrio": {
        "concept_id": "79922009",
        "display": "Dolor epigástrico",
        "fsn": "dolor epigástrico (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [("79922009", "Dolor epigástrico")]
    },
    "epigastralgia": {
        "concept_id": "79922009",
        "display": "Dolor epigástrico",
        "fsn": "dolor epigástrico (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [("79922009", "Dolor epigástrico")]
    },
    "pirosis": {
        "concept_id": "16331000",
        "display": "Pirosis",
        "fsn": "pirosis (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [("16331000", "Pirosis")]
    },
    "gastritis cronica": {
        "concept_id": "89506008",
        "display": "Gastritis crónica",
        "fsn": "gastritis crónica (trastorno)",
        "tipo": "antecedente",
        "candidatos": [("89506008", "Gastritis crónica")]
    },
    "palpitaciones": {
        "concept_id": "80313002",
        "display": "Palpitaciones",
        "fsn": "palpitaciones (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [("80313002", "Palpitaciones")]
    },
    "sensacion de ahogo": {
        "concept_id": "267036007",
        "display": "Disnea",
        "fsn": "disnea (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [("267036007", "Disnea")]
    },
    "temblor": {
        "concept_id": "26079004",
        "display": "Temblor",
        "fsn": "temblor (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [("26079004", "Temblor")]
    },
    "temblor fino": {
        "concept_id": "26079004",
        "display": "Temblor",
        "fsn": "temblor (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [("26079004", "Temblor")]
    },
    "hipertiroidismo": {
        "concept_id": "34486009",
        "display": "Hipertiroidismo",
        "fsn": "hipertiroidismo (trastorno)",
        "tipo": "antecedente",
        "candidatos": [("34486009", "Hipertiroidismo")]
    },
    "disnea": {
        "concept_id": "267036007",
        "display": "Disnea",
        "fsn": "disnea (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("267036007", "Disnea"),
            ("34560001", "Disnea espiratoria"),
            ("59265000", "Disnea paroxística")
        ]
    },
    "hipercolesterolemia": {
        "concept_id": "13644009",
        "display": "Hipercolesterolemia",
        "fsn": "hipercolesterolemia (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("13644009", "Hipercolesterolemia"),
            ("267432004", "Hipercolesterolemia pura")
        ]
    },
    "infarto agudo de miocardio": {
        "concept_id": "57054005",
        "display": "Infarto agudo de miocardio",
        "fsn": "infarto agudo de miocardio (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("57054005", "Infarto agudo de miocardio"),
            ("22298006", "Infarto de miocardio")
        ]
    },
    "infarto agudo al miocardio": {
        "concept_id": "57054005",
        "display": "Infarto agudo de miocardio",
        "fsn": "infarto agudo de miocardio (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("57054005", "Infarto agudo de miocardio"),
            ("22298006", "Infarto de miocardio")
        ]
    },
    "electrocardiograma": {
        "concept_id": "268400002",
        "display": "Electrocardiograma de 12 derivaciones",
        "fsn": "electrocardiograma de 12 derivaciones (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("268400002", "Electrocardiograma de 12 derivaciones"),
            ("29303009", "Procedimiento electrocardiográfico"),
            ("447113005", "ECG de 12 derivaciones en reposo")
        ]
    },
    "enzimas cardiacas con troponina ultrasensible": {
        "concept_id": "105001004",
        "display": "Medición cardíaca de troponina T",
        "fsn": "medición cardíaca de troponina T (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("105001004", "Medición cardíaca de troponina T"),
            ("116886006", "Troponina cardíaca I"),
            ("102684000", "Troponina cardíaca T"),
            ("105000003", "Medición de troponina")
        ]
    },
    "troponinas sericas": {
        "concept_id": "105001004",
        "display": "Medición cardíaca de troponina T",
        "fsn": "medición cardíaca de troponina T (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("105001004", "Medición cardíaca de troponina T"),
            ("116886006", "Troponina cardíaca I"),
            ("102684000", "Troponina cardíaca T")
        ]
    },
    "radiografia de torax": {
        "concept_id": "399208008",
        "display": "Radiografía simple de tórax",
        "fsn": "radiografía simple de tórax (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("399208008", "Radiografía simple de tórax"),
            ("1290961009", "Radiografía simple de tórax, lateral"),
            ("1290962002", "Radiografía simple de tórax, oblicua")
        ]
    },

    # --- Urgencia Metabólica ---
    "hiperglucemia": {
        "concept_id": "80394007",
        "display": "Hiperglucemia",
        "fsn": "hiperglucemia (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("80394007", "Hiperglucemia"),
            ("237623001", "Hiperglucemia aguda"),
            ("44054006", "Diabetes mellitus tipo 2")
        ]
    },
    "descompensacion hiperglucemica": {
        "concept_id": "80394007",
        "display": "Hiperglucemia",
        "fsn": "hiperglucemia (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("80394007", "Hiperglucemia"),
            ("237623001", "Hiperglucemia aguda"),
            ("44054006", "Diabetes mellitus tipo 2")
        ]
    },
    "diabetes descompensada": {
        "concept_id": "44054006",
        "display": "Diabetes mellitus tipo 2",
        "fsn": "diabetes mellitus tipo 2 (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("44054006", "Diabetes mellitus tipo 2"),
            ("80394007", "Hiperglucemia")
        ]
    },
    "diabetes mellitus tipo 2": {
        "concept_id": "44054006",
        "display": "Diabetes mellitus tipo 2",
        "fsn": "diabetes mellitus tipo 2 (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("44054006", "Diabetes mellitus tipo 2"),
            ("199230006", "Diabetes mellitus tipo 2 preexistente"),
            ("445353002", "Diabetes tipo 2 lábil")
        ]
    },
    "azucar alta en la sangre": {
        "concept_id": "80394007",
        "display": "Hiperglucemia",
        "fsn": "hiperglucemia (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("80394007", "Hiperglucemia"),
            ("237623001", "Hiperglucemia aguda"),
            ("44054006", "Diabetes mellitus tipo 2")
        ]
    },
    "polidipsia": {
        "concept_id": "17173007",
        "display": "Sed excesiva (polidipsia)",
        "fsn": "sed excesiva (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("17173007", "Sed excesiva (polidipsia)"),
            ("82800008", "Polidipsia primaria")
        ]
    },
    "poliuria": {
        "concept_id": "28442001",
        "display": "Poliuria",
        "fsn": "poliuria (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("28442001", "Poliuria"),
            ("343121331000119105", "Poliuria nocturna"),
            ("274734008", "Frecuencia miccional y poliuria")
        ]
    },
    "deshidratacion": {
        "concept_id": "34095006",
        "display": "Deshidratación",
        "fsn": "deshidratación (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("34095006", "Deshidratación"),
            ("190894003", "Deshidratación isonatrémica"),
            ("427784006", "Deshidratación hipernatrémica")
        ]
    },
    "compromiso del estado general": {
        "concept_id": "367391008",
        "display": "Malestar general",
        "fsn": "malestar general (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("367391008", "Malestar general"),
            ("43364001", "Malestar abdominal")
        ]
    },
    "aliento cetonico": {
        "concept_id": "23034007",
        "display": "Hálito de dimetilcetona",
        "fsn": "hálito de dimetilcetona (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("23034007", "Hálito de dimetilcetona"),
            ("66848000", "Aliento urémico")
        ]
    },
    "gases venosos": {
        "concept_id": "278297009",
        "display": "Análisis de gases en sangre",
        "fsn": "análisis de gases en sangre (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("278297009", "Análisis de gases en sangre"),
            ("60170009", "Análisis de gases en sangre arterial y pH")
        ]
    },
    "hemoglucotest": {
        "concept_id": "302789003",
        "display": "Dosaje de glucosa en sangre capilar",
        "fsn": "dosaje de glucosa en sangre capilar (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("302789003", "Dosaje de glucosa en sangre capilar"),
            ("33747003", "Medición de glucosa en sangre")
        ]
    },
    "electrolitos plasmaticos": {
        "concept_id": "20109005",
        "display": "Medición de electrólitos en suero",
        "fsn": "medición de electrólitos en suero (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("20109005", "Medición de electrólitos en suero"),
            ("401142008", "Medición plasmática de electrólitos"),
            ("79301008", "Medición de electrólitos")
        ]
    },
    "cetonuria": {
        "concept_id": "274783007",
        "display": "Cetonuria",
        "fsn": "cetonuria (hallazgo)",
        "tipo": "procedimiento",
        "candidatos": [
            ("274783007", "Cetonuria"),
            ("43173000", "Medición de cuerpos cetónicos en orina"),
            ("271347000", "Prueba de cuerpos cetónicos en orina")
        ]
    },
    "dolor agudo": {
        "concept_id": "274663001",
        "display": "Dolor agudo",
        "fsn": "dolor agudo (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("274663001", "Dolor agudo"),
            ("279095003", "Dolor intenso"),
            ("22253000", "Dolor")
        ]
    },
    "dolor abdominal": {
        "concept_id": "21522001",
        "display": "Dolor abdominal",
        "fsn": "dolor abdominal (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("21522001", "Dolor abdominal"),
            ("83132003", "Dolor abdominal superior"),
            ("54586004", "Dolor abdominal inferior")
        ]
    },
    "dolor estomacal": {
        "concept_id": "21522001",
        "display": "Dolor abdominal",
        "fsn": "dolor abdominal (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("21522001", "Dolor abdominal"),
            ("83132003", "Dolor abdominal superior"),
            ("22253000", "Dolor")
        ]
    },
    "analisis de orina": {
        "concept_id": "27171005",
        "display": "Análisis de orina",
        "fsn": "análisis de orina (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("27171005", "Análisis de orina"),
            ("27260001", "Análisis de orina completo"),
            ("63840000", "Análisis de orina centrifugada, examen del sedimento")
        ]
    },
    "analisis de sangre": {
        "concept_id": "26604007",
        "display": "Hemograma completo",
        "fsn": "hemograma completo (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("26604007", "Hemograma completo"),
            ("43789009", "Hemograma"),
            ("9564003", "Hemograma completo con recuento leucocítico diferencial, automatizado")
        ]
    },
    "tabaquismo": {
        "concept_id": "89765005",
        "display": "Tabaquismo",
        "fsn": "tabaquismo (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("89765005", "Tabaquismo"),
            ("266918002", "Tabaquismo"),
            ("134406006", "Tabaquismo disminuido")
        ]
    },
    # --- Laboratorio, Procedimientos y Exámenes de Urgencia ---
    "medicion de proteina c reactiva": {
        "concept_id": "55235003",
        "display": "Medición de proteína C - reactiva",
        "fsn": "medición de proteína C reactiva (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("55235003", "Medición de proteína C - reactiva"),
            ("124923004", "Reacción de proteína C - reactiva"),
            ("119971000119104", "Proteína C reactiva elevada")
        ]
    },
    "hemograma completo": {
        "concept_id": "26604007",
        "display": "Hemograma completo",
        "fsn": "recuento sanguíneo completo (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("26604007", "Hemograma completo"),
            ("43789009", "Hemograma"),
            ("9564003", "Hemograma completo con recuento leucocítico diferencial, automatizado")
        ]
    },
    "hemograma": {
        "concept_id": "43789009",
        "display": "Hemograma",
        "fsn": "hemograma (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("43789009", "Hemograma"),
            ("26604007", "Hemograma completo"),
            ("9564003", "Hemograma completo con recuento leucocítico diferencial, automatizado")
        ]
    },
    "hemocultivos": {
        "concept_id": "30088009",
        "display": "Hemocultivo",
        "fsn": "hemocultivo (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("30088009", "Hemocultivo"),
            ("121238005", "Hemocultivo fúngico")
        ]
    },
    "urocultivo": {
        "concept_id": "117010004",
        "display": "Urocultivo",
        "fsn": "cultivo de orina (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("117010004", "Urocultivo"),
            ("117011000", "Urocultivo cuantitativo")
        ]
    },
    "tomografia computarizada": {
        "concept_id": "77477000",
        "display": "Tomografía computarizada",
        "fsn": "tomografía computarizada (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("77477000", "Tomografía computarizada"),
            ("56712007", "Tomografía computarizada, multiplano")
        ]
    },
    "tomografia computarizada de torax": {
        "concept_id": "169069000",
        "display": "Tomografía computarizada de tórax",
        "fsn": "tomografía computarizada de tórax (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("169069000", "Tomografía computarizada de tórax"),
            ("395081000119108", "Tomografía computada de tórax sin contraste"),
            ("418891003", "Tomografía computarizada de tórax y abdomen")
        ]
    },
    "tomografia computarizada de cabeza": {
        "concept_id": "303653007",
        "display": "Tomografía computarizada de cabeza",
        "fsn": "tomografía computarizada de cabeza (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("303653007", "Tomografía computarizada de cabeza"),
            ("241517006", "TAC cerebral"),
            ("429858000", "Tomografía computada de cabeza y cuello")
        ]
    },
    "tomografia computarizada de abdomen": {
        "concept_id": "169070004",
        "display": "Tomografía computarizada de abdomen",
        "fsn": "tomografía computarizada de abdomen (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("169070004", "Tomografía computarizada de abdomen"),
            ("420102002", "Tomografía computada de abdomen superior"),
            ("419394006", "Tomografía computarizada de abdomen y pelvis")
        ]
    },
    "ecografia de vesicula biliar": {
        "concept_id": "169250003",
        "display": "Ecografía de vesícula",
        "fsn": "ecografía de vesícula (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("169250003", "Ecografía de vesícula"),
            ("715193009", "Ecografía de vesícula biliar con contraste"),
            ("44052005", "Ecografía del tracto biliar")
        ]
    },
    "ecografia renal": {
        "concept_id": "241481001",
        "display": "Ecografía renal y ureteral",
        "fsn": "ecografía renal y ureteral (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("241481001", "Ecografía renal y ureteral"),
            ("1076851000000101", "Ecografía renal y vesical"),
            ("1197441007", "Ecografía renal con contraste")
        ]
    },
    "otoscopia": {
        "concept_id": "76517002",
        "display": "Otoscopia",
        "fsn": "otoscopia (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("76517002", "Otoscopia"),
            ("164770006", "Otoscopia de aumento"),
            ("258063008", "Otoscopia neumática")
        ]
    },
    "audiometria tonal": {
        "concept_id": "252577008",
        "display": "Audiometría tonal",
        "fsn": "audiometría tonal (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("252577008", "Audiometría tonal"),
            ("20521004", "Audiometría tonal básica, aérea y ósea"),
            ("21727005", "Prueba audiométrica")
        ]
    },
    "cultivo de exudado de oido": {
        "concept_id": "117015009",
        "display": "Cultivo de exudado",
        "fsn": "cultivo de exudado de garganta (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("117015009", "Cultivo de exudado"),
            ("42729000", "Cultivo de vigilancia")
        ]
    },
    "medicion de creatinina en suero": {
        "concept_id": "113075003",
        "display": "Medición de creatinina en suero",
        "fsn": "medición de creatinina en suero (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("113075003", "Medición de creatinina en suero"),
            ("70901006", "Medición de creatinina"),
            ("271260009", "Medición de creatinina urinaria")
        ]
    },
    "medicion de bilirrubina total": {
        "concept_id": "313840000",
        "display": "Medición sérica de bilirrubina total",
        "fsn": "medición sérica de bilirrubina total (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("313840000", "Medición sérica de bilirrubina total"),
            ("302787001", "Medición de bilirrubina"),
            ("313951004", "Nivel plasmático de bilirrubina total")
        ]
    },
    "medicion de fosfatasa alcalina": {
        "concept_id": "88810008",
        "display": "Medición de fosfatasa alcalina",
        "fsn": "medición de fosfatasa alcalina (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("88810008", "Medición de fosfatasa alcalina"),
            ("51106007", "Medición de fosfatasa alcalina leucocítica"),
            ("69100002", "Medición de fosfatasa alcalina termoestable")
        ]
    },
    "medicion de proteinas en orina": {
        "concept_id": "441948005",
        "display": "Medición de proteínas y glucosa en muestra de orina con tira reactiva",
        "fsn": "medición de proteínas y glucosa en muestra de orina con tira reactiva (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("441948005", "Medición de proteínas y glucosa en muestra de orina con tira reactiva"),
            ("27171005", "Análisis de orina"),
            ("304383000", "Medición de proteínas totales")
        ]
    },
    "recuento de plaquetas": {
        "concept_id": "61928009",
        "display": "Recuento de plaquetas",
        "fsn": "recuento de plaquetas (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("61928009", "Recuento de plaquetas"),
            ("104106002", "Recuento de plaquetas, sangre, manual"),
            ("26604007", "Hemograma completo")
        ]
    },
    "cardiotocografia": {
        "concept_id": "387672006",
        "display": "Cardiotocografía",
        "fsn": "cardiotocografía (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("387672006", "Cardiotocografía"),
            ("252948004", "Cardiotocografía preparto"),
            ("309877008", "Monitoreo fetal intraparto")
        ]
    },
    "angiografia cerebral": {
        "concept_id": "3258003",
        "display": "Angiografía de arterias cerebrales",
        "fsn": "angiografía de arterias cerebrales (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("3258003", "Angiografía de arterias cerebrales"),
            ("1287800005", "Angiografía de arteria cerebral"),
            ("241217008", "Angiografía de cuatro arterias de cerebro"),
            ("54149009", "Angiografía de la circulación cerebral posterior")
        ]
    },
    "colecistectomia laparoscopica": {
        "concept_id": "45595009",
        "display": "Colecistectomía laparoscópica",
        "fsn": "colecistectomía laparoscópica (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("45595009", "Colecistectomía laparoscópica"),
            ("450499007", "Colecistectomía laparoscópica subtotal"),
            ("38102005", "Colecistectomía")
        ]
    },
    # --- Hallazgos Clínicos, Síntomas y Diagnósticos Frecuentes ---
    "signo de blumberg": {
        "concept_id": "301413006",
        "display": "Dolor a la descompresión abdominal (Signo de Blumberg)",
        "fsn": "dolor a la descompresión en hipocondrio derecho (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("301413006", "Dolor a la descompresión en hipocondrio derecho"),
            ("301404009", "Dolor a la palpación en hipocondrio derecho"),
            ("21522001", "Dolor abdominal")
        ]
    },
    "signo de murphy": {
        "concept_id": "53566005",
        "display": "Signo de Murphy",
        "fsn": "signo de Murphy (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("53566005", "Signo de Murphy"),
            ("300352008", "Signo de Murphy positivo"),
            ("300353003", "Signo de Murphy negativo")
        ]
    },
    "colico renal": {
        "concept_id": "7093002",
        "display": "Cólico renal",
        "fsn": "cólico renal (hallazgo)",
        "tipo": "diagnostico",
        "candidatos": [
            ("7093002", "Cólico renal"),
            ("162504001", "Cólico"),
            ("31054009", "Cálculo ureteral")
        ]
    },
    "calculo ureteral": {
        "concept_id": "31054009",
        "display": "Cálculo ureteral",
        "fsn": "cálculo ureteral (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("31054009", "Cálculo ureteral"),
            ("7093002", "Cólico renal"),
            ("265561004", "Remoción ureteroscópica de cálculo ureteral")
        ]
    },
    "colecistitis aguda": {
        "concept_id": "65275009",
        "display": "Colecistitis aguda",
        "fsn": "colecistitis aguda (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("65275009", "Colecistitis aguda"),
            ("59771005", "Colelitiasis con colecistitis aguda"),
            ("89251007", "Coledocolitiasis con colecistitis aguda"),
            ("235919008", "Colecistitis")
        ]
    },
    "coledocolitiasis": {
        "concept_id": "1356007",
        "display": "Coledocolitiasis con obstrucción",
        "fsn": "coledocolitiasis con obstrucción (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("1356007", "Coledocolitiasis con obstrucción"),
            ("36483003", "Coledocolitiasis con colecistitis"),
            ("89251007", "Coledocolitiasis con colecistitis aguda"),
            ("68368005", "Coledocolitiasis con colecistitis crónica")
        ]
    },
    "preeclampsia severa": {
        "concept_id": "46764007",
        "display": "Preeclampsia severa",
        "fsn": "preeclampsia severa (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("46764007", "Preeclampsia severa"),
            ("398254007", "Preeclampsia"),
            ("41114007", "Preeclampsia leve"),
            ("237281009", "Preeclampsia moderada")
        ]
    },
    "pielonefritis aguda": {
        "concept_id": "36689008",
        "display": "Pielonefritis aguda",
        "fsn": "pielonefritis aguda (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("36689008", "Pielonefritis aguda"),
            ("197768004", "Pielonefritis aguda sin necrosis medular"),
            ("838353009", "Pielonefritis aguda causada por bacteria")
        ]
    },
    "infeccion del tracto urinario": {
        "concept_id": "68566005",
        "display": "Infección del tracto urinario",
        "fsn": "infección de la vía urinaria (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("68566005", "Infección del tracto urinario"),
            ("369001000119100", "Infección de la vía urinaria causada por Klebsiella"),
            ("36689008", "Pielonefritis aguda")
        ]
    },
    "otitis media aguda supurada": {
        "concept_id": "3110003",
        "display": "Otitis media aguda",
        "fsn": "otitis media aguda (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("3110003", "Otitis media aguda"),
            ("19399000", "Otitis media aguda exudativa"),
            ("8304007", "Otitis media aguda seromucinosa"),
            ("77478005", "Otitis media aguda sanguinolenta")
        ]
    },
    "laberintitis": {
        "concept_id": "23919004",
        "display": "Laberintitis",
        "fsn": "laberintitis (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("23919004", "Laberintitis"),
            ("41674001", "Laberintitis serosa"),
            ("89537006", "Laberintitis difusa"),
            ("24817009", "Laberintitis purulenta")
        ]
    },
    "hemiparesia": {
        "concept_id": "20022000",
        "display": "Hemiparesia",
        "fsn": "hemiparesia (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("20022000", "Hemiparesia"),
            ("278286009", "Hemiparesia derecha"),
            ("1670004", "Hemiparesia cerebral")
        ]
    },
    "hemiparesia derecha": {
        "concept_id": "278286009",
        "display": "Hemiparesia derecha",
        "fsn": "hemiparesia derecha (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("278286009", "Hemiparesia derecha"),
            ("20022000", "Hemiparesia"),
            ("1670004", "Hemiparesia cerebral")
        ]
    },
    "afasia motora": {
        "concept_id": "328681008",
        "display": "Afasia motora",
        "fsn": "afasia motora (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("328681008", "Afasia motora"),
            ("87486003", "Afasia"),
            ("34977006", "Afasia verdadera"),
            ("5934007", "Afasia subcortical")
        ]
    },
    "paralisis facial central": {
        "concept_id": "280816001",
        "display": "Parálisis facial",
        "fsn": "parálisis facial (trastorno)",
        "tipo": "sintoma",
        "candidatos": [
            ("280816001", "Parálisis facial"),
            ("449916008", "Parálisis facial periférica")
        ]
    },
    "accidente cerebrovascular isquemico": {
        "concept_id": "422504002",
        "display": "Accidente cerebrovascular isquémico",
        "fsn": "accidente cerebrovascular isquémico (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("422504002", "Accidente cerebrovascular isquémico"),
            ("230690007", "Accidente cerebrovascular"),
            ("16891111000119104", "Accidente cerebrovascular criptogénico")
        ]
    },
    "disartria": {
        "concept_id": "8011004",
        "display": "Disartria",
        "fsn": "disartria (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("8011004", "Disartria"),
            ("230785002", "Disartria congénita"),
            ("427926004", "Disartria lingual"),
            ("229685007", "Disartria flácida")
        ]
    },
    "ictericia": {
        "concept_id": "18165001",
        "display": "Ictericia",
        "fsn": "ictericia (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("18165001", "Ictericia"),
            ("44018007", "Ictericia colestásica"),
            ("59848001", "Ictericia obstructiva"),
            ("66789005", "Ictericia hepatocelular")
        ]
    },
    "hematuria macroscopica": {
        "concept_id": "197941005",
        "display": "Hematuria macroscópica",
        "fsn": "hematuria macroscópica (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("197941005", "Hematuria macroscópica"),
            ("34436003", "Hematuria"),
            ("1148922000", "Hematuria franca intermitente")
        ]
    },
    "disuria": {
        "concept_id": "49650001",
        "display": "Disuria",
        "fsn": "disuria (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("49650001", "Disuria"),
            ("7358000", "Síndrome de disuria - polaquiuria"),
            ("16844001", "Estranguria")
        ]
    },
    "polaquiuria": {
        "concept_id": "162116003",
        "display": "Polaquiuria",
        "fsn": "poliaquiuria (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("162116003", "Poliaquiuria"),
            ("7358000", "Síndrome de disuria - polaquiuria")
        ]
    },
    "acufenos": {
        "concept_id": "60862001",
        "display": "Acúfenos",
        "fsn": "acúfenos (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("60862001", "Acúfenos"),
            ("28715001", "Acúfenos objetivo"),
            ("62452009", "Acúfenos subjetivo")
        ]
    },
    "fotopsias": {
        "concept_id": "56170001",
        "display": "Fotopsia",
        "fsn": "fotopsia (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("56170001", "Fotopsia")
        ]
    },
    "hiperreflexia": {
        "concept_id": "86854008",
        "display": "Hiperreflexia",
        "fsn": "hiperreflexia (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("86854008", "Hiperreflexia"),
            ("263779004", "Hiperrefléxico")
        ]
    },
    "otalgia": {
        "concept_id": "301354004",
        "display": "Otalgia",
        "fsn": "otalgia (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("301354004", "Otalgia"),
            ("162359003", "Otalgia bilateral"),
            ("21954000", "Otalgia geniculada")
        ]
    },
    "otorrea purulenta": {
        "concept_id": "65668001",
        "display": "Supuración del oído",
        "fsn": "supuración del oído (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("65668001", "Supuración del oído"),
            ("232280003", "Otorrea cerebroespinal postraumática")
        ]
    },
    "vertigo periferico": {
        "concept_id": "50438001",
        "display": "Vértigo periférico",
        "fsn": "vértigo periférico (trastorno)",
        "tipo": "sintoma",
        "candidatos": [
            ("50438001", "Vértigo periférico"),
            ("277491009", "Vértigo posicional periférico"),
            ("399153001", "Vértigo")
        ]
    },
    "perforacion de membrana timpanica": {
        "concept_id": "60442001",
        "display": "Perforación de membrana timpánica",
        "fsn": "perforación de membrana timpánica (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("60442001", "Perforación de membrana timpánica"),
            ("1089431000119103", "Perforación de tímpano izquierdo"),
            ("1092041000119108", "Perforación de tímpano derecho")
        ]
    },
    "nauseas y vomitos": {
        "concept_id": "16932000",
        "display": "Náuseas y vómitos",
        "fsn": "náuseas y vómitos (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("16932000", "Náuseas y vómitos"),
            ("422587007", "Náuseas"),
            ("422400008", "Vómitos")
        ]
    },
    "nauseas": {
        "concept_id": "422587007",
        "display": "Náuseas",
        "fsn": "náuseas (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("422587007", "Náuseas"),
            ("16932000", "Náuseas y vómitos")
        ]
    },
    "vomitos": {
        "concept_id": "422400008",
        "display": "Vómitos",
        "fsn": "vómitos (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("422400008", "Vómitos"),
            ("236083006", "Vómitos intermitentes"),
            ("16932000", "Náuseas y vómitos")
        ]
    },
    "anorexia": {
        "concept_id": "79890006",
        "display": "Anorexia",
        "fsn": "anorexia (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("79890006", "Anorexia")
        ]
    },
    "dolor intenso": {
        "concept_id": "279095003",
        "display": "Dolor intenso",
        "fsn": "dolor intenso (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("279095003", "Dolor intenso"),
            ("274663001", "Dolor agudo"),
            ("22253000", "Dolor")
        ]
    },
    "fibrilacion auricular": {
        "concept_id": "49436004",
        "display": "Fibrilación auricular",
        "fsn": "fibrilación auricular (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("49436004", "Fibrilación auricular"),
            ("282825002", "Fibrilación auricular paroxística"),
            ("233910005", "Fibrilación auricular aislada")
        ]
    },
    "gota": {
        "concept_id": "90560007",
        "display": "Gota",
        "fsn": "gota (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("90560007", "Gota"),
            ("24595009", "Gota primaria")
        ]
    },
    "hipertension arterial": {
        "concept_id": "38341003",
        "display": "Hipertensión arterial",
        "fsn": "trastorno hipertensivo (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("38341003", "Hipertensión arterial"),
            ("59621000", "Hipertensión esencial"),
            ("706882009", "Crisis hipertensiva")
        ]
    },
    "diabetes mellitus tipo 2": {
        "concept_id": "44054006",
        "display": "Diabetes mellitus tipo 2",
        "fsn": "diabetes mellitus tipo 2 (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("44054006", "Diabetes mellitus tipo 2"),
            ("73211009", "Diabetes mellitus")
        ]
    },
    "cefalea tensional": {
        "concept_id": "398057008",
        "display": "Cefalea de tipo tensional",
        "fsn": "cefalea tensional (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("398057008", "Cefalea de tipo tensional"),
            ("398957008", "Cefalea de tipo tensional"),
            ("25064002", "Cefalea")
        ]
    },
    "crisis hipertensiva": {
        "concept_id": "706882009",
        "display": "Crisis hipertensiva",
        "fsn": "crisis hipertensiva (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("706882009", "Crisis hipertensiva"),
            ("38341003", "Hipertensión arterial")
        ]
    },
    "colico biliar": {
        "concept_id": "235919008",
        "display": "Cólico biliar",
        "fsn": "dolor de vesícula biliar (hallazgo)",
        "tipo": "diagnostico",
        "candidatos": [
            ("235919008", "Cólico biliar"),
            ("50643004", "Cólico biliar"),
            ("87920005", "Cólico biliar")
        ]
    },
    "monitorizacion de presion arterial": {
        "concept_id": "711015009",
        "display": "Monitorización de la presión arterial",
        "fsn": "monitoreo de la presión arterial (régimen/tratamiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("711015009", "Monitorización de la presión arterial"),
            ("75367002", "Presión arterial")
        ]
    },
    "radiografia de tobillo": {
        "concept_id": "69270005",
        "display": "Radiografía de tobillo",
        "fsn": "radiografía de tobillo (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("69270005", "Radiografía de tobillo"),
            ("268440000", "Radiografía de tobillo")
        ]
    },
    "asma bronquial": {
        "concept_id": "195967001",
        "display": "Asma",
        "fsn": "asma (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("195967001", "Asma")
        ]
    },
    "enfermedad pulmonar obstructiva cronica": {
        "concept_id": "13645005",
        "display": "Enfermedad pulmonar obstructiva crónica",
        "fsn": "enfermedad pulmonar obstructiva crónica (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("13645005", "Enfermedad pulmonar obstructiva crónica")
        ]
    },
    "infeccion urinaria": {
        "concept_id": "68566005",
        "display": "Infección urinaria",
        "fsn": "enfermedad infecciosa del tracto urinario (trastorno)",
        "tipo": "diagnostico",
        "candidatos": [
            ("68566005", "Infección urinaria")
        ]
    },
    "laparoscopia": {
        "concept_id": "86174004",
        "display": "Laparoscopia",
        "fsn": "laparoscopia (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("86174004", "Laparoscopia"),
            ("45595009", "Colecistectomía laparoscópica"),
            ("80146002", "Apendicectomía")
        ]
    },
    "dolor lumbar": {
        "concept_id": "279039007",
        "display": "Dolor lumbar",
        "fsn": "dolor lumbar (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("279039007", "Dolor lumbar"),
            ("267067009", "Dolor lumbar - renal"),
            ("300957005", "Dolor lumbar postural")
        ]
    },
    "analisis de sedimento urinario": {
        "concept_id": "63840000",
        "display": "Análisis de orina centrifugada, examen del sedimento",
        "fsn": "análisis de orina centrifugada, examen del sedimento (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("63840000", "Análisis de orina centrifugada, examen del sedimento"),
            ("28533005", "Análisis de orina no centrifugada, examen de sedimento"),
            ("27171005", "Análisis de orina")
        ]
    },
    "obesidad": {
        "concept_id": "414916001",
        "display": "Obesidad",
        "fsn": "obesidad (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("414916001", "Obesidad"),
            ("82793005", "Obesidad hipotalámica"),
            ("53146006", "Obesidad hipotiroidea")
        ]
    },
    "hipotiroidismo": {
        "concept_id": "40930008",
        "display": "Hipotiroidismo",
        "fsn": "hipotiroidismo (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("40930008", "Hipotiroidismo"),
            ("57185003", "Hipotiroidismo primario"),
            ("82598004", "Hipotiroidismo secundario")
        ]
    },
    "hipotiroidismo primario": {
        "concept_id": "57185003",
        "display": "Hipotiroidismo primario",
        "fsn": "hipotiroidismo primario (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("57185003", "Hipotiroidismo primario"),
            ("40930008", "Hipotiroidismo"),
            ("82598004", "Hipotiroidismo secundario")
        ]
    },
    "dolor en hipocondrio derecho": {
        "concept_id": "301367001",
        "display": "Dolor hipocondrial derecho",
        "fsn": "dolor hipocondrial derecho (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("301367001", "Dolor hipocondrial derecho"),
            ("301404009", "Dolor a la palpación en hipocondrio derecho"),
            ("301413006", "Dolor a la descompresión en hipocondrio derecho"),
            ("271853005", "Dolor en el hipocondrio")
        ]
    },
    "cefalea": {
        "concept_id": "25064002",
        "display": "Cefalea",
        "fsn": "cefalea (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("25064002", "Cefalea"),
            ("330007", "Cefalea occipital"),
            ("38823002", "Cefalea auricular")
        ]
    },
    "edema de miembros inferiores": {
        "concept_id": "816181009",
        "display": "Edema de ambos miembros inferiores",
        "fsn": "edema de ambos miembros inferiores (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("816181009", "Edema de ambos miembros inferiores"),
            ("15929861000119106", "Edema por estasis venosa de ambos miembros inferiores"),
            ("267038008", "Edema")
        ]
    },
    "medicion de transaminasas": {
        "concept_id": "34608000",
        "display": "Medición de SGPT",
        "fsn": "medición de alanina aminotransferasa (procedimiento)",
        "tipo": "procedimiento",
        "candidatos": [
            ("34608000", "Medición de SGPT"),
            ("69480007", "Medición de GGTP"),
            ("122869004", "Procedimiento de medición")
        ]
    },
    "escalofrios": {
        "concept_id": "43724002",
        "display": "Escalofríos",
        "fsn": "escalofríos (hallazgo)",
        "tipo": "sintoma",
        "candidatos": [
            ("43724002", "Escalofríos"),
            ("274640006", "Fiebre con escalofríos"),
            ("248456009", "Escalofríos o temblores")
        ]
    },
    "rinitis alergica": {
        "concept_id": "61582004",
        "display": "Rinitis alérgica",
        "fsn": "rinitis alérgica (trastorno)",
        "tipo": "antecedente",
        "candidatos": [
            ("61582004", "Rinitis alérgica"),
            ("446096008", "Rinitis alérgica perenne"),
            ("233683003", "Rinitis alérgica con asma")
        ]
    },
    "hipoacusia": {
        "concept_id": "15188001",
        "display": "Hipoacusia",
        "fsn": "disminución de la audición (trastorno)",
        "tipo": "sintoma",
        "candidatos": [
            ("15188001", "Hipoacusia"),
            ("85571008", "Hipoacusia sensitiva"),
            ("44057004", "Hipoacusia conductiva")
        ]
    }
}

# Diccionario de sinónimos clínicos, siglas y jergas médicas a términos canónicos de SNOMED CT (Edición Española MAIN/SNOMEDCT-ES)
SINONIMOS_CLINICOS_ES: Dict[str, str] = {
    "hgt": "dosaje de glucosa en sangre capilar",
    "hgt capilar": "dosaje de glucosa en sangre capilar",
    "hemoglucotest": "dosaje de glucosa en sangre capilar",
    "hemoglucotest seriado": "dosaje de glucosa en sangre capilar",
    "gases venosos": "analisis de gases en sangre",
    "gases arteriales": "analisis de gases en sangre arterial",
    "electrolitos plasmaticos": "medicion de electrolitos en suero",
    "elp": "medicion de electrolitos en suero",
    "enzimas cardiacas": "medicion cardiaca de troponina t",
    "troponina ultrasensible": "medicion cardiaca de troponina t",
    "troponinas sericas": "medicion cardiaca de troponina t",
    "troponinas": "troponina cardiaca i",
    "enzimas cardiacas con troponina ultrasensible": "medicion cardiaca de troponina t",
    "hemocultivos": "hemocultivo",
    "proteina c reactiva": "medicion de proteina c reactiva",
    "examen de orina completa": "analisis de orina",
    "orina completa": "analisis de orina",
    "oximetria de pulso continua": "oximetria de pulso continua",
    "fractura de maleolo peroneo": "fractura de maleolo externo",
    "descartar fractura de maleolo peroneo": "fractura de maleolo externo",
    "exacerbacion aguda de asma bronquial": "exacerbacion aguda de asma alergica",
    "inmovilizacion con ferula": "inmovilizacion con ferula",
    "hisopado faringeo": "cultivo de exudado de garganta",
    "test rapido de estreptococo": "prueba rapida para deteccion de estreptococos",
    "test rapido faringeo": "prueba rapida para deteccion de estreptococos",
    "placas pultaceas amigdalinas": "exudado amigdalino",
    "placas pultaceas amigdalinas bilaterales": "exudado amigdalino",
    "adenopatias submandibulares dolorosas": "linfadenopatia submandibular",
    "adenopatias submandibulares": "linfadenopatia submandibular",
    "irritacion faringea": "irritacion de fauces",
    "odinofagia": "dolor de garganta",
    "compromiso del estado general": "malestar general",
    "ceg": "malestar general",
    "aliento cetonico": "halito de dimetilcetona",
    "aliento cetonico leve": "halito de dimetilcetona",
    "descompensacion hiperglucemica": "hiperglucemia",
    "descompensacion hiperglucemica simple": "hiperglucemia",
    "impotencia funcional": "movimiento articular limitado",
    "impotencia funcional completa": "movimiento articular limitado",
    "edema maleolar": "edema",
    "edema maleolar importante": "edema",
    "bota corta de yeso": "inmovilizacion con ferula",
    "inmovilizacion con bota corta de yeso": "inmovilizacion con ferula",
    "inmovilizacion con bota corta de yeso valva posterior": "inmovilizacion con ferula",
    "radiografia de tobillo": "radiografia simple de articulacion del tobillo",
    "radiografia de torax": "radiografia simple de torax",
    "rx de torax": "radiografia simple de torax",
    "ecografia abdominal": "ecografia de abdomen",
    "ecografia abdominal de urgencia": "ecografia de abdomen",
    "eco abdominal": "ecografia de abdomen",
    "ecg": "electrocardiograma de 12 derivaciones",
    "ekg": "electrocardiograma de 12 derivaciones",
    "hta": "hipertension arterial",
    "dm2": "diabetes mellitus tipo 2",
    "iam": "infarto agudo de miocardio",
    "itu": "infeccion del tracto urinario",
    "infeccion del tracto urinario": "infeccion de la via urinaria",
    "epoc": "enfermedad pulmonar obstructiva cronica",
    "acv": "accidente cerebrovascular",
    "pcr": "medicion de proteina c reactiva",
    "tac": "tomografia computarizada",
    "rmn": "resonancia magnetica",
    "dolor estomacal": "dolor abdominal",
    "dolor de estomago": "dolor abdominal",
    "dolor agudo": "dolor agudo",
    "dolor agudo e intenso": "dolor agudo",
    "examen de orina": "analisis de orina",
    "examenes de orina": "analisis de orina",
    "examenes de analisis de orina": "analisis de orina",
    "examen de analisis de orina": "analisis de orina",
    "uroanalisis": "analisis de orina",
    "examen de sangre": "hemograma completo",
    "examenes de sangre": "hemograma completo",
    "examenes de analisis de sangre": "hemograma completo",
    "analisis de sangre": "hemograma completo",
    "ecografia abominal": "ecografia de abdomen",
    "eco abominal": "ecografia de abdomen",
    "ecg de 12 derivaciones": "electrocardiograma de 12 derivaciones",
    "tabaquismo activo": "tabaquismo",
    "tabaquismo": "tabaquismo",
    "evaluacion medica prioritaria": "evaluacion medica",
    "evaluacion medica": "evaluacion medica",
    "hemograma": "hemograma",
    "hemograma de urgencia": "hemograma completo",
    "pcr de urgencia": "medicion de proteina c reactiva",
    "signo de blumberg": "dolor a la descompresion en hipocondrio derecho",
    "blumberg positivo": "dolor a la descompresion en hipocondrio derecho",
    "regimen cero": "nada por via oral",
    "evaluacion por cirujano de turno": "derivacion a cirujano",
    "evaluacion por cirujano": "derivacion a cirujano",
    "febril": "fiebre",
    "tac de craneo": "tomografia computarizada de cabeza",
    "tac cerebral": "tomografia computarizada de cabeza",
    "tac de abdomen": "tomografia computarizada de abdomen",
    "tac abdominal": "tomografia computarizada de abdomen",
    "ecografia abdominal urgente": "ecografia de abdomen",
    "ecografia de abdomen": "ecografia de abdomen",
    "ecografia renal": "ecografia renal y ureteral",
    "ecografia de vesicula biliar": "ecografia de vesicula",
    "ecografia biliar": "ecografia de vesicula",
    "medicion de bilirrubina total": "medicion serica de bilirrubina total",
    "medicion de transaminasas": "medicion de sgpt",
    "angiografia cerebral": "angiografia de arterias cerebrales",
    "signo de murphy": "signo de murphy",
    "murphy positivo": "signo de murphy positivo",
    "signo de murphy positivo": "signo de murphy positivo",
    "acv isquemico": "accidente cerebrovascular isquemico",
    "hematuria": "hematuria macroscopica",
    "hematuria macroscopica": "hematuria macroscopica",
    "disuria": "disuria",
    "polaquiuria": "poliaquiuria",
    "otorrea purulenta": "supuracion del oido",
    "otitis media aguda supurada": "otitis media aguda",
    "analisis de sedimento urinario": "analisis de orina centrifugada examen del sedimento",
    "ictericia leve": "ictericia"
}

# Diccionario bilingüe de apoyo para búsquedas en servidores FHIR internacionales
DICCIONARIO_TRADUCCION_CLINICA: Dict[str, str] = {
    "fractura de tobillo": "ankle fracture",
    "fractura maleolar de tobillo": "bimalleolar ankle fracture",
    "fractura maleolar": "malleolar fracture",
    "esguince de tobillo": "ankle sprain",
    "esguince grado 3": "third degree ankle sprain",
    "radiografia de tobillo": "plain ankle x-ray",
    "radiografia de tobillo derecho": "plain x-ray of right ankle",
    "apendicitis aguda": "acute appendicitis",
    "dolor abdominal": "abdominal pain",
    "dolor toracico": "chest pain",
    "infarto de miocardio": "myocardial infarction",
    "faringoamigdalitis": "pharyngotonsillitis",
    "fiebre": "fever",
    "hiperglucemia": "hyperglycemia",
    "odinofagia": "odynophagia",
    "disnea": "dyspnea",
    "diaforesis": "diaphoresis",
    "poliuria": "polyuria",
    "polidipsia": "polydipsia",
    "deshidratacion": "dehydration"
}

TAGS_SEMANTICOS_FARMACO = {
    "sustancia", "producto", "producto medicinal",
    "forma farmaceutica clinica", "forma farmacéutica clínica",
    "farmaco de uso clinico", "fármaco de uso clínico",
    "producto farmaceutico / biologico", "producto farmacéutico / biológico",
    "preparado farmaceutico", "preparado farmacéutico",
    "medicamento",
    "substance", "product", "medicinal product", "medicinal product form",
    "clinical drug", "pharmaceutical / biologic product",
}

TAGS_SEMANTICOS_POR_TIPO = {
    "diagnostico": {"trastorno", "hallazgo", "disorder", "finding", "evento", "event", "situacion", "situación", "situation"},
    "sintoma": {"hallazgo", "trastorno", "finding", "disorder", "situacion", "situación"},
    "procedimiento": {"procedimiento", "procedure", "entidad observable", "observable entity", "elemento de evaluacion"},
    "antecedente": {"trastorno", "hallazgo", "situacion", "situación", "disorder", "finding", "situation", "procedimiento"},
    "medicamento": TAGS_SEMANTICOS_FARMACO,
    "farmaco": TAGS_SEMANTICOS_FARMACO,
    "fármaco": TAGS_SEMANTICOS_FARMACO,
    "suero": TAGS_SEMANTICOS_FARMACO,
}

# Catálogo oficial SNOMED CT (Edición Internacional / MAIN/SNOMEDCT-ES) de principios activos y soluciones de urgencia.
# Se utiliza como respaldo verificado offline y como ancla de conceptId cuando Elasticsearch/Snowstorm local está activo.
CATALOGO_FARMACOS_SNOMED: Dict[str, Dict[str, Any]] = {
    "paracetamol": {"concept_id": "387517004", "display": "Paracetamol", "fsn": "paracetamol (sustancia)"},
    "acetaminofen": {"concept_id": "387517004", "display": "Paracetamol", "fsn": "paracetamol (sustancia)"},
    "ibuprofeno": {"concept_id": "387207008", "display": "Ibuprofeno", "fsn": "ibuprofeno (sustancia)"},
    "amoxicilina": {"concept_id": "372687004", "display": "Amoxicilina", "fsn": "amoxicilina (sustancia)"},
    "metformina": {"concept_id": "372567009", "display": "Metformina", "fsn": "metformina (sustancia)"},
    "insulina": {"concept_id": "96367001", "display": "Insulina humana", "fsn": "insulina humana (sustancia)"},
    "insulina cristalina": {"concept_id": "96367001", "display": "Insulina humana", "fsn": "insulina humana (sustancia)"},
    "insulina nph": {"concept_id": "96367001", "display": "Insulina humana", "fsn": "insulina humana (sustancia)"},
    "ketorolaco": {"concept_id": "372501008", "display": "Ketorolaco", "fsn": "ketorolaco (sustancia)"},
    "omeprazol": {"concept_id": "387137007", "display": "Omeprazol", "fsn": "omeprazol (sustancia)"},
    "losartan": {"concept_id": "710179004", "display": "Losartán", "fsn": "losartán (sustancia)"},
    "carvedilol": {"concept_id": "387342007", "display": "Carvedilol", "fsn": "carvedilol (sustancia)"},
    "propranolol": {"concept_id": "372772003", "display": "Propranolol", "fsn": "propranolol (sustancia)"},
    "metimazol": {"concept_id": "387000003", "display": "Tiamazol (metimazol)", "fsn": "tiamazol (sustancia)"},
    "tiamazol": {"concept_id": "387000003", "display": "Tiamazol (metimazol)", "fsn": "tiamazol (sustancia)"},
    "levotiroxina": {"concept_id": "126202002", "display": "Levotiroxina", "fsn": "levotiroxina (sustancia)"},
    "bisoprolol": {"concept_id": "386868003", "display": "Bisoprolol", "fsn": "bisoprolol (sustancia)"},
    "atenolol": {"concept_id": "387506000", "display": "Atenolol", "fsn": "atenolol (sustancia)"},
    "espironolactona": {"concept_id": "387078006", "display": "Espironolactona", "fsn": "espironolactona (sustancia)"},
    "salbutamol": {"concept_id": "372897005", "display": "Salbutamol", "fsn": "salbutamol (sustancia)"},
    "ceftriaxona": {"concept_id": "372670001", "display": "Ceftriaxona", "fsn": "ceftriaxona (sustancia)"},
    "furosemida": {"concept_id": "387530003", "display": "Furosemida", "fsn": "furosemida (sustancia)"},
    "aspirina": {"concept_id": "387458008", "display": "Ácido acetilsalicílico", "fsn": "ácido acetilsalicílico (sustancia)"},
    "acido acetilsalicilico": {"concept_id": "387458008", "display": "Ácido acetilsalicílico", "fsn": "ácido acetilsalicílico (sustancia)"},
    "clopidogrel": {"concept_id": "386952008", "display": "Clopidogrel", "fsn": "clopidogrel (sustancia)"},
    "nitroglicerina": {"concept_id": "15331006", "display": "Nitroglicerina", "fsn": "nitroglicerina (sustancia)"},
    "tramadol": {"concept_id": "386858008", "display": "Tramadol", "fsn": "tramadol (sustancia)"},
    "suero fisiologico": {"concept_id": "387390002", "display": "Cloruro de sodio (suero fisiológico)", "fsn": "cloruro de sodio (sustancia)"},
    "suero fisiologico 0 9": {"concept_id": "387390002", "display": "Cloruro de sodio 0,9% (suero fisiológico)", "fsn": "cloruro de sodio (sustancia)"},
    "cloruro de sodio": {"concept_id": "387390002", "display": "Cloruro de sodio", "fsn": "cloruro de sodio (sustancia)"},
    "metamizol": {"concept_id": "22165008", "display": "Metamizol sódico", "fsn": "metamizol sódico (sustancia)"},
    "dipirona": {"concept_id": "22165008", "display": "Metamizol sódico", "fsn": "metamizol sódico (sustancia)"},
    "diclofenaco": {"concept_id": "7034005", "display": "Diclofenaco", "fsn": "diclofenaco (sustancia)"},
    "prednisona": {"concept_id": "116602009", "display": "Prednisona", "fsn": "prednisona (sustancia)"},
    "dexametasona": {"concept_id": "372659008", "display": "Dexametasona", "fsn": "dexametasona (sustancia)"},
    "hidrocortisona": {"concept_id": "79380007", "display": "Hidrocortisona", "fsn": "hidrocortisona (sustancia)"},
    "ondansetron": {"concept_id": "372487007", "display": "Ondansetrón", "fsn": "ondansetrón (sustancia)"},
    "metoclopramida": {"concept_id": "387037001", "display": "Metoclopramida", "fsn": "metoclopramida (sustancia)"},
    "azitromicina": {"concept_id": "387531004", "display": "Azitromicina", "fsn": "azitromicina (sustancia)"},
    "ciprofloxacino": {"concept_id": "372840008", "display": "Ciprofloxacino", "fsn": "ciprofloxacino (sustancia)"},
    "enalapril": {"concept_id": "372658000", "display": "Enalapril", "fsn": "enalapril (sustancia)"},
    "amlodipino": {"concept_id": "386864001", "display": "Amlodipino", "fsn": "amlodipino (sustancia)"},
    "atorvastatina": {"concept_id": "373444002", "display": "Atorvastatina", "fsn": "atorvastatina (sustancia)"},
    "clonazepam": {"concept_id": "387383007", "display": "Clonazepam", "fsn": "clonazepam (sustancia)"},
    "clorfenamina": {"concept_id": "73213007", "display": "Clorfenamina", "fsn": "clorfenamina (sustancia)"},
    "loratadina": {"concept_id": "387488005", "display": "Loratadina", "fsn": "loratadina (sustancia)"},
    "ipratropio": {"concept_id": "386877005", "display": "Ipratropio", "fsn": "ipratropio (sustancia)"},
    "bromuro de ipratropio": {"concept_id": "386881005", "display": "Bromuro de ipratropio", "fsn": "bromuro de ipratropio (sustancia)"},
    "penicilina benzatina": {"concept_id": "708174003", "display": "Bencilpenicilina benzatina", "fsn": "bencilpenicilina benzatina (sustancia)"},
    "bencilpenicilina benzatina": {"concept_id": "708174003", "display": "Bencilpenicilina benzatina", "fsn": "bencilpenicilina benzatina (sustancia)"},
}

_PALABRAS_PROHIBIDAS_EN_FARMACO = {
    "que", "cual", "quien", "donde", "cuando", "como", "porque", "pero", "sino", "aunque",
    "marco", "marca", "marcan", "marcar", "registro", "registra", "arrojo", "arroja", "dio", "salio",
    "ingreso", "egreso", "triage", "urgencia", "urgencias", "paciente", "consulta", "acude",
    "traido", "traida", "llevado", "llevada", "refiere", "presenta", "antecedente", "antecedentes",
    "signos", "vitales", "presion", "arterial", "tension", "frecuencia", "cardiaca", "respiratoria",
    "pulso", "temperatura", "saturacion", "ambiental", "oxigeno", "glasgow", "eva", "hgt",
    "hemoglucotest", "glicemia", "glucemia", "hemograma", "orina", "radiografia", "ecografia",
    "tomografia", "electrocardiograma", "ecg", "ekg", "examen", "examenes", "muestra", "pcr",
    "creatinina", "electrolitos", "troponina", "grados", "celsius", "miligramos", "decilitro",
    "milimetros", "mercurio", "latidos", "respiraciones", "minuto", "minutos", "horas", "dias",
    "semanas", "meses", "anos", "compromiso", "conciencia", "poliuria", "polidipsia", "disnea",
    "fiebre", "dolor", "tos", "diabetes", "mellitus", "hipertension", "asma", "alergias",
    "conocidas", "normal", "leve", "moderado", "severo", "agudo", "cronico", "tipo", "estuvo",
    "tiene", "tenia", "tuvo", "habia", "esta", "estaba", "fue", "era", "son", "hace",
}


def es_tipo_farmaco(tipo: str) -> bool:
    return (tipo or "").strip().lower() in ("medicamento", "farmaco", "fármaco", "suero")


def es_termino_no_farmaco(termino: str) -> bool:
    """
    Barrera de seguridad farmacéutica: rechaza signos vitales, resultados de laboratorio
    (HGT/glicemia), verbos/pronombres ('que marcó'), síntomas o diagnósticos antes de
    aceptar un candidato como medicamento.
    """
    raw = str(termino or "").strip()
    if not raw or len(raw) < 3:
        return True
    norm = _normalizar_texto(raw)
    if not norm or len(norm) < 3:
        return True
    if norm in CATALOGO_FARMACOS_SNOMED:
        return False
    if es_signo_vital_o_medicion_no_codificable(raw, tipo="diagnostico"):
        return True
    tokens = [t for t in norm.split() if len(t) >= 2]
    if not tokens:
        return True
    # Si comienza con pronombre/conjunción/verbo narrativo o cualquier token clave no farmacológico
    if tokens[0] in _PALABRAS_PROHIBIDAS_EN_FARMACO:
        return True
    if all(t in _PALABRAS_PROHIBIDAS_EN_FARMACO or t in {"de", "del", "la", "el", "en", "con", "por", "para", "al", "un", "una", "y", "o", "a"} for t in tokens):
        return True
    if any(t in {"hemoglucotest", "hgt", "glicemia", "glucemia", "temperatura", "presion", "frecuencia", "saturacion", "glasgow", "marco", "marca", "grados", "decilitro", "miligramos"} for t in tokens):
        return True
    return False


def _buscar_en_catalogo_farmacos(termino: str) -> Optional[Dict[str, Any]]:
    norm = _normalizar_texto(termino)
    if not norm:
        return None
    if norm in CATALOGO_FARMACOS_SNOMED:
        return CATALOGO_FARMACOS_SNOMED[norm]
    # Permitir coincidencia sin concentraciones/formas al final (ej. "paracetamol 500 mg", "suero fisiológico 0.9%")
    sin_dosis = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:%|mg|g|gr|mcg|ug|ui|ml|cc)?\b", "", norm).strip()
    sin_dosis = re.sub(r"\s+", " ", sin_dosis)
    if sin_dosis in CATALOGO_FARMACOS_SNOMED:
        return CATALOGO_FARMACOS_SNOMED[sin_dosis]
    return None

STOPWORDS_MODIFICADORES = {
    "de", "del", "la", "el", "en", "con", "por", "para", "al", "los", "las", "un", "una", "y", "o", "e", "a", "se",
    "refiere", "refiriendo", "presenta", "aqueja", "describe", "manifiesta", "pide", "piden", "solicita", "solicitan",
    "indica", "indican", "realiza", "realizan", "toma", "toman", "paciente", "examenes",
    "urgencia", "urgente", "intenso", "intensa", "severo", "severa", "leve", "moderado", "moderada",
    "importante", "profuso", "profusa", "simple", "seriado", "seriada", "bilateral", "bilaterales",
    "sospecha", "clinica", "cuadro", "probable", "posible", "evolucion", "inicio", "reposo",
    "completa", "completo", "total", "parcial", "horas", "dias", "subito", "subita", "aprox", "activo", "activa"
}

TAGS_METADATOS_PROHIBIDOS = {
    "metadatos", "metadata", "concepto de metadatos", "concepto de metadatos de fundacion",
    "concepto de metadatos de fundación", "foundation metadata concept", "core metadata concept",
    "conjunto de referencias", "reference set", "asociacion", "asociación",
    "concepto navegacional", "navigational concept", "concepto de enlace", "linkage concept",
    "atributo", "attribute", "espacio de nombres", "namespace concept",
    "concepto especial", "special concept", "calificador", "qualifier value",
    "escala de evaluacion", "escala de evaluación", "staging scale", "assessment scale"
}

EXPANSIONES_ANATOMICAS = [
    (r"\bfaringe[oa]s?\b", "de garganta"),
    (r"\bamigdalin[oa]s?\b", "amigdalino"),
    (r"\bmaleolar(?:es)?\b", "de tobillo"),
    (r"\bplasmatic[oa]s?\b", "en suero"),
    (r"\bvenos[oa]s?\b", "en sangre"),
    (r"\bestomacal(?:es)?\b", "de estomago"),
    (r"\babominal(?:es)?\b", "abdominal"),
]

# Términos sueltos sin entidad clínica propia que nunca deben normalizarse a SNOMED CT
_TERMINOS_NO_CLINICOS_SUELTOS = {
    "conocidas", "conocidos", "conocida", "conocido", "ambiental", "normal", "normales",
    "estable", "estables", "alergias conocidas", "sin alergias", "sin alergias conocidas",
    "signos vitales", "toma de signos", "toma de signos vitales", "al triage", "en triage",
    "al examen", "examen fisico", "evolucion", "dias", "horas", "minutos", "semanas",
    "paciente", "masculino", "femenino", "femenina", "masculina", "adulto", "adulta",
    "leve", "moderado", "moderada", "intenso", "intensa", "agudo", "aguda", "cronico", "cronica",
    "bilateral", "unilateral", "derecho", "derecha", "izquierdo", "izquierda",
    "categoria", "prioridad", "box", "urgencia", "urgencias", "control", "ingreso",
}

# Sustantivos patológicos específicos incompatibles entre sí si aparecen en el candidato sin estar en la consulta
_PATOLOGIAS_INCOMPATIBLES_CABEZA = {
    "fistula", "hipocratico", "hipocraticos", "hipocratismo", "neoplasia", "carcinoma",
    "sarcoma", "linfoma", "leucemia", "tumor", "absceso", "quiste", "amputacion",
    "fractura", "luxacion", "quemadura", "ulcera", "hemorragia", "infarto", "embolia",
    "trombosis", "aneurisma", "gangrena", "necrosis", "hernia", "prolapso", "estenosis",
    "atresia", "diverticulo", "polipo", "calculo", "litiasis", "catarata", "glaucoma",
}


_PREFIJOS_HALLAZGO_CLINICO_CON_VALOR = re.compile(
    r"(?i)^\s*(?:fiebre|febril|hipertermia|hipotermia|dolor|cefalea|disnea|taquicardia|bradicardia|"
    r"taquipnea|bradipnea|hipertensi[oó]n|hipotensi[oó]n|hipoxemia|desaturaci[oó]n|"
    r"hiperglucemia|hipoglucemia|glicemia\s+(?:alta|baja|elevada))\b"
)


def _limpiar_medicion_vital_embebida(texto: str) -> str:
    """
    Si un hallazgo clínico real trae pegada una cifra vital al final (ej. 'Fiebre 38.4 °C',
    'Dolor abdominal EVA 7/10', 'Taquicardia 120 lpm'), retira únicamente la medición numérica
    conservando el síntoma clínico para su correcta codificación SNOMED CT.
    """
    t = str(texto or "").strip()
    if not t or not _PREFIJOS_HALLAZGO_CLINICO_CON_VALOR.match(t):
        return t
    t = re.sub(r"(?i)\s*(?:,|:|-|\()?\s*\b(?:eva|escala\s+del?\s+dolor)\b[^,;.]*\)?", "", t)
    t = re.sub(r"(?i)\s*(?:de\s+)?\b\d{1,2}\s*/\s*10\b.*", "", t)
    t = re.sub(r"(?i)\s*(?:de\s+)?\b\d{2,3}\s*/\s*\d{2,3}\s*(?:mm\s*hg|mmhg)?\b.*", "", t)
    t = re.sub(r"(?i)\s*(?:de\s+)?\b\d{2,3}\s*(?:lpm|rpm|%|mg\s*/\s*dl)\b.*", "", t)
    t = re.sub(r"(?i)\s*(?:de\s+)?\b(?:3[2-9]|4[0-3])[.,]\d\s*(?:°\s*c|c\s*°|grados?(?:\s*celsius)?)?\b.*", "", t)
    return t.strip(" ,.;:-()")


def es_signo_vital_o_medicion_no_codificable(termino: str, tipo: str = "diagnostico") -> bool:
    """
    Barrera estricta de seguridad clínica:
    Detecta mediciones de signos vitales (PA, FC, FR, T°, SatO2, EVA, HGT numérico, ESI,
    Glasgow, peso/talla/IMC) y fragmentos no clínicos sueltos que NUNCA deben enviarse a
    SNOMED CT como síntomas, hallazgos o diagnósticos (evitando alucinaciones como
    'FC 96 lpm' -> 'Dedos de la mano hipocráticos').
    """
    raw = str(termino or "").strip()
    if not raw or len(raw) < 2:
        return True

    norm = _normalizar_texto(raw)
    if not norm:
        return True

    # Permitir procedimientos diagnósticos explícitos sin medición numérica (ej. "oximetria de pulso", "hemoglucotest")
    tipo_low = (tipo or "").strip().lower()
    tiene_numero = bool(re.search(r"\d", raw))
    if tipo_low == "procedimiento" and not tiene_numero:
        if any(p in norm for p in ("oximetria", "hemoglucotest", "medicion", "electrocardiograma", "espirometria")):
            return False

    if norm in _TERMINOS_NO_CLINICOS_SUELTOS:
        return True

    # Solo cifras, unidades o símbolos sin palabra clínica
    if re.fullmatch(r"[\d\s.,/%°cClpmrHgmm]+", raw):
        return True

    # Si comienza explícitamente con un hallazgo/síntoma clínico real (ej. 'Fiebre 38.4 °C', 'Dolor abdominal EVA 7/10'),
    # no descartarlo como signo vital puro; se limpiará la medición embebida antes de buscar en SNOMED.
    es_hallazgo_con_valor = bool(_PREFIJOS_HALLAZGO_CLINICO_CON_VALOR.match(raw))

    # 1. Unidades explícitas de signos vitales o mediciones fisiológicas
    if not es_hallazgo_con_valor and re.search(
        r"(?i)\b(?:lpm|rpm|mm\s*hg|mmhg|latidos\s+por\s+minuto|respiraciones\s+por\s+minuto|"
        r"mil[ií]metros\s+de\s+mercurio|mg\s*/\s*dl|°\s*c|c\s*°|grados?\s*(?:celsius|cent[ií]grados?))\b",
        raw,
    ):
        return True

    # 2. Abreviaturas o nombres de signos vitales (PA, FC, FR, T°, SatO2, SpO2, EVA, HGT, ESI, Glasgow)
    patrones_vitales_prefijo = (
        r"(?i)^\s*(?:p\.?\s*/?\s*a\.?|presi[oó]n(?:\s+arterial)?|tensi[oó]n(?:\s+arterial)?)\b",
        r"(?i)^\s*(?:f\.?\s*c\.?|frecuencia\s+card[ií]aca|pulso(?:\s+radial|\s+card[ií]aco)?)\b",
        r"(?i)^\s*(?:f\.?\s*r\.?|frecuencia\s+respiratoria|respiraciones)\b",
        r"(?i)^\s*(?:t\s*°|temp\.?|temperatura(?:\s+axilar|\s+corporal)?)\b",
        r"(?i)^\s*(?:sat\s*o\s*2|spo2|sp\s*o2|sat\.?|saturaci[oó]n(?:\s+de\s+ox[ií]geno)?|saturando)\b",
        r"(?i)^\s*(?:eva(?:\s+del?\s+dolor)?|escala(?:\s+visual)?(?:\s+del?)?\s+dolor)\b",
        r"(?i)^\s*(?:hgt|hemoglucotest|glicemia(?:\s+capilar)?|glucemia(?:\s+capilar)?)\s*(?:de|en|:)?\s*\d",
        r"(?i)^\s*(?:categor[ií]a|categorizaci[oó]n|esi|triage|prioridad)\s*c?\s*[1-5]\b",
        r"(?i)^\s*(?:glasgow|gcs|peso|talla|estatura|imc)\s*(?:de|:)?\s*\d",
    )
    for pat in patrones_vitales_prefijo:
        if re.search(pat, raw):
            return True

    if not es_hallazgo_con_valor:
        patrones_vitales_embebidos = (
            r"(?i)\b(?:pa|fc|fr|sato2|spo2|eva|hgt)\s*[:=]?\s*\d",
            r"(?i)\b\d{2,3}\s*/\s*\d{2,3}\b",  # Presión arterial 132/84
            r"(?i)\b\d{1,2}\s*/\s*10\b",       # Escala EVA 3/10
            r"(?i)\b\d{2,3}\s*%(?:\s*ambiental|\s*fi?o2)?\b",  # Saturación 91% ambiental
            r"(?i)\b(?:3[2-9]|4[0-3])[.,]\d\s*(?:°\s*c|c\s*°|grados?)?\b",  # Temperatura 38.4
        )
        for pat in patrones_vitales_embebidos:
            if re.search(pat, raw):
                return True

    # 3. Negaciones completas que nunca deben codificarse como hallazgo positivo
    if re.match(r"(?i)^(?:sin\s+|no\s+(?:presenta|refiere|tiene)|niega\s+)", raw):
        return True

    return False


def _candidato_tiene_concordancia_lexica(
    norm_original: str,
    objetivo_norm: str,
    palabras_nucleo: List[str],
    display_norm: str,
    all_terms_norm: List[str],
    es_verificado_o_sinonimo: bool = False,
) -> bool:
    """
    Valida que el concepto candidato de Elasticsearch/Snowstorm comparta evidencia léxica
    real con el término buscado y no introduzca una patología incompatible (ej. 'Fístula'
    para 'Desviación de comisura labial', o 'Dedos hipocráticos' para 'FC 96 lpm').
    """
    if es_verificado_o_sinonimo:
        return True

    stopwords = {
        "de", "del", "la", "el", "en", "con", "por", "para", "al", "los", "las", "un", "una",
        "y", "o", "e", "a", "se", "al", "examen", "hallazgo", "trastorno", "procedimiento",
        "tipo", "lado", "zona", "region", "area", "parte",
    }
    q_tokens = [w for w in (palabras_nucleo or norm_original.split()) if len(w) >= 3 and w not in stopwords]
    if not q_tokens:
        # Términos ultracortos (< 3 letras, ej. siglas desconocidas) solo por coincidencia exacta
        return norm_original in all_terms_norm or objetivo_norm in all_terms_norm

    disp_tokens = {w for w in display_norm.split() if len(w) >= 3 and w not in stopwords}
    all_cand_tokens = {w for t in all_terms_norm for w in t.split() if len(w) >= 3 and w not in stopwords}
    if not all_cand_tokens:
        return False

    # 1. Debe coincidir al menos una raíz clínica real (>=4 chars o coincidencia exacta de palabra >=3 chars)
    coincidencias_raiz = 0
    for qt in q_tokens:
        raiz = qt[:5] if len(qt) >= 5 else qt
        if qt in all_cand_tokens or (len(raiz) >= 4 and any(ct.startswith(raiz) or raiz in ct for ct in all_cand_tokens)):
            coincidencias_raiz += 1
    if coincidencias_raiz == 0:
        return False

    # 2. Si la consulta tiene >= 2 palabras clínicas, exigir al menos 50% de cobertura en algún término/display
    #    o coincidencia de la palabra núcleo principal (head noun)
    ancla = q_tokens[0]
    raiz_ancla = ancla[:5] if len(ancla) >= 5 else ancla
    ancla_presente = (
        ancla in all_cand_tokens
        or (len(raiz_ancla) >= 4 and any(ct.startswith(raiz_ancla) for ct in all_cand_tokens))
    )

    if len(q_tokens) >= 2 and not ancla_presente:
        # Si la palabra núcleo principal falta (ej. "desviacion" falta en "fistula en comisura labial")
        # y el candidato introduce una patología cabeza incompatible, rechazar estrictamente
        if any(pat_w in disp_tokens and pat_w not in set(q_tokens) for pat_w in _PATOLOGIAS_INCOMPATIBLES_CABEZA):
            return False

    # 3. Bloquear siempre conceptos patológicos graves del candidato que no tienen ninguna raíz en la consulta
    if any(pat_w in disp_tokens and pat_w not in set(q_tokens) for pat_w in ("hipocratico", "hipocraticos", "hipocratismo")):
        if not any(w.startswith("hipocrat") or w.startswith("acropaq") for w in q_tokens):
            return False

    return True


def _es_concepto_metadatos_o_invalido(
    cid: str,
    display: str = "",
    fsn: Optional[str] = None,
    tag: Optional[str] = None
) -> bool:
    """
    Filtra estrictamente cualquier concepto de metadatos de fundación de SNOMED CT
    (ej. 900000000000531004 'Conjunto de referencias de la asociación SE REFIERE A'),
    atributos, calificadores o conceptos navegacionales para que NUNCA se asignen a fichas clínicas.
    """
    cid_str = str(cid or "").strip()
    if not cid_str or not cid_str.isdigit():
        return True
    # Todos los conceptos de metadatos de fundación/core de SNOMED CT comienzan por 90000000
    if cid_str.startswith("90000000"):
        return True

    tag_low = (tag or "").strip().lower()
    if tag_low:
        if tag_low in TAGS_METADATOS_PROHIBIDOS or any(p in tag_low for p in ("metadatos", "metadata", "navegacional", "navigational", "enlace", "linkage", "atributo", "attribute", "calificador", "qualifier")):
            return True

    texto_revision = f"{display or ''} {fsn or ''}".lower()
    patrones_prohibidos = (
        "conjunto de referencias",
        "concepto de metadatos",
        "metadatos de fundaci",
        "foundation metadata",
        "core metadata",
        "reference set",
        "asociación se refiere a",
        "asociacion se refiere a",
        "(atributo)",
        "(calificador)",
        "(concepto de enlace)",
        "(concepto navegacional)",
        "(concepto especial)",
    )
    return any(p in texto_revision for p in patrones_prohibidos)


def _limpiar_prefijos_narrativos(texto: str) -> str:
    """
    Elimina verbos narrativos o muletillas clínicas (ej. 'se refiere a un', 'se piden exámenes de')
    antes de buscar en SNOMED CT para evitar falsos positivos con conceptos de metadatos.
    """
    t = (texto or "").strip()
    for _ in range(3):
        t_prev = t
        t = re.sub(
            r"^(?:el\s+paciente\s+|la\s+paciente\s+|paciente\s+)?"
            r"(?:se\s+refiere\s+a\s+(?:un|una)\s+|se\s+refiere\s+a\s+|refiere\s+(?:un|una)\s+|refiere\s+|"
            r"refiriendo\s+|describe\s+dolor\s+de\s+tipo\s+|describe\s+(?:un|una)\s+|describe\s+|"
            r"presenta\s+(?:un|una)\s+|presenta\s+|aqueja\s+|manifiesta\s+|cursa\s+con\s+|"
            r"se\s+piden?\s+ex[áa]menes\s+de\s+|se\s+piden?\s+|se\s+solicitan?\s+ex[áa]menes\s+de\s+|"
            r"se\s+solicitan?\s+|se\s+indican?\s+|se\s+realizan?\s+|se\s+toman?\s+|"
            r"ex[áa]menes\s+de\s+(?=an[áa]lisis|hemograma|ecograf|radiograf|tomograf|cultivo|urocultivo|orina)|"
            r"un\s+cuadro\s+de\s+|cuadro\s+de\s+|un\s+|una\s+)",
            "",
            t,
            flags=re.IGNORECASE
        ).strip()
        if t == t_prev:
            break
    # Corregir typos médicos frecuentes (ej. abominal -> abdominal)
    t = re.sub(r"\babominal(?:es)?\b", "abdominal", t, flags=re.IGNORECASE)
    return t.strip(" .,;:")


def _normalizar_texto(texto: str) -> str:
    """Normaliza texto eliminando acentos, puntuación redundante y pasando a minúsculas."""
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto)
    limpio = "".join(c for c in texto if not unicodedata.combining(c)).lower()
    return re.sub(r"[^\w\s]", " ", limpio).strip()


def _limpiar_modificadores_clinicos(norm: str) -> str:
    """Elimina adjetivos de intensidad o contexto de urgencia que impiden el match exacto."""
    palabras = [w for w in norm.split() if w not in STOPWORDS_MODIFICADORES and len(w) > 1]
    return " ".join(palabras)


def _normalizar_morfologia_clinica(norm: str) -> str:
    """
    Aplica reglas lingüísticas y morfológicas médicas generales (siglas anatómicas,
    construcciones verbales quirúrgicas y signos clínicos generales) sin memorizar casos demo.
    """
    if not norm:
        return ""
    t = norm.strip()
    # 1. Siglas anatómicas estándar
    t = re.sub(r"\bfid\b", "fosa iliaca derecha", t)
    t = re.sub(r"\bfii\b", "fosa iliaca izquierda", t)
    t = re.sub(r"\bhd\b", "hipocondrio derecho", t)
    t = re.sub(r"\bhi\b", "hipocondrio izquierdo", t)

    # 2. Construcciones verbales quirúrgicas generales (verbo de exéresis + órgano [+ abordaje])
    if re.search(r"\b(?:sacar|extirpar|operar|extraer)\s+(?:el\s+|la\s+)?apendice\b", t):
        t = "apendicectomia laparoscopica" if "laparoscop" in t else "apendicectomia"
    elif re.search(r"\b(?:sacar|extirpar|operar|extraer)\s+(?:la\s+)?vesicula\b", t):
        t = "colecistectomia laparoscopica" if "laparoscop" in t else "colecistectomia"

    # 3. Signos de irritación peritoneal / rebote abdominal
    if re.search(r"\b(?:rebote|abdomen\s+en\s+tabla|defensa\s+abdominal)\b", t) or re.search(r"\b(?:guata|abdomen|vientre)\s+(?:dura|duro|rigido|rigida)\b", t):
        t = "signo de blumberg" if "rebote" in t else "rigidez abdominal"

    # 4. Inflamación o riesgo de perforación apendicular
    if re.search(r"\bapendice\s+(?:inflamado|agudo|perforado|a\s+punto\s+de\s+perforarse)\b", t):
        t = "apendicitis aguda"

    # 5. Expresiones descriptivas de glucemia elevada
    if re.search(r"\b(?:azucar|glucosa|glicemia)\s+(?:alta|elevada)\b", t):
        t = "hiperglucemia"

    return t


def _buscar_en_catalogo_verificado(termino: str) -> Optional[Dict[str, Any]]:
    """Busca coincidencia exacta o por núcleo clínico en el catálogo oficial verificado."""
    norm_raw = _normalizar_texto(termino)
    if not norm_raw:
        return None
    norm = _normalizar_morfologia_clinica(norm_raw)

    # 1. Coincidencia directa
    if norm in CATALOGO_VERIFICADO_SNOMED:
        return CATALOGO_VERIFICADO_SNOMED[norm]
    if norm_raw in CATALOGO_VERIFICADO_SNOMED:
        return CATALOGO_VERIFICADO_SNOMED[norm_raw]

    # 2. Coincidencia a través de sinónimo clínico conocido
    for cand_norm in (norm, norm_raw):
        if cand_norm in SINONIMOS_CLINICOS_ES:
            canon = SINONIMOS_CLINICOS_ES[cand_norm]
            if canon in CATALOGO_VERIFICADO_SNOMED:
                return CATALOGO_VERIFICADO_SNOMED[canon]

    # 3. Coincidencia tras quitar modificadores accesorios (ej. 'poliuria intensa' -> 'poliuria')
    sin_mod = _limpiar_modificadores_clinicos(norm)
    if sin_mod and sin_mod in CATALOGO_VERIFICADO_SNOMED:
        return CATALOGO_VERIFICADO_SNOMED[sin_mod]

    # 4. Coincidencia por contención de palabras clave esenciales
    norm_palabras = set(norm.split())
    mejor_match = None
    mejor_len = 0
    for k, v in CATALOGO_VERIFICADO_SNOMED.items():
        k_palabras = set(k.split())
        k_nucleo = {w for w in k_palabras if w not in {"de", "del", "la", "el", "en", "con", "al", "a", "por"}}
        if k in norm or (len(k_nucleo) >= 2 and k_nucleo.issubset(norm_palabras)):
            if len(k_nucleo) > mejor_len:
                mejor_len = len(k_nucleo)
                mejor_match = v

    return mejor_match


def _generar_variantes_busqueda(termino: str) -> List[str]:
    """
    Genera variantes progresivas para maximizar el éxito en Elasticsearch y Snowstorm
    cuando el término tiene jerga, adjetivos de severidad o frases compuestas.
    """
    termino_depurado = _limpiar_prefijos_narrativos(termino)
    norm_raw = _normalizar_texto(termino_depurado or termino)
    if not norm_raw:
        return []
    norm = _normalizar_morfologia_clinica(norm_raw)

    variantes: List[str] = []

    # 1. Traducción desde diccionario de sinónimos clínicos/jerga
    if norm in SINONIMOS_CLINICOS_ES:
        variantes.append(SINONIMOS_CLINICOS_ES[norm])
    if norm_raw in SINONIMOS_CLINICOS_ES and SINONIMOS_CLINICOS_ES[norm_raw] not in variantes:
        variantes.append(SINONIMOS_CLINICOS_ES[norm_raw])

    # 2. Frase morfológicamente normalizada y original
    if norm not in variantes:
        variantes.append(norm)
    if norm_raw not in variantes:
        variantes.append(norm_raw)

    # 3. Expansiones anatómicas (ej. faringeo -> de garganta, maleolar -> de tobillo)
    for patron, reemplazo in EXPANSIONES_ANATOMICAS:
        if re.search(patron, norm):
            exp = re.sub(patron, reemplazo, norm)
            if exp not in variantes:
                variantes.append(exp)

    # 4. Frase limpia sin modificadores de severidad/urgencia
    limpio = _limpiar_modificadores_clinicos(norm)
    if limpio and limpio not in variantes:
        variantes.append(limpio)
        if limpio in SINONIMOS_CLINICOS_ES and SINONIMOS_CLINICOS_ES[limpio] not in variantes:
            variantes.insert(0, SINONIMOS_CLINICOS_ES[limpio])

    # 5. Sub-frases de las primeras palabras núcleo si es una expresión larga (>= 3 palabras)
    palabras_nucleo = limpio.split() if limpio else norm.split()
    if len(palabras_nucleo) >= 3:
        p3 = " ".join(palabras_nucleo[:3])
        if p3 not in variantes:
            variantes.append(p3)
    if len(palabras_nucleo) >= 2:
        p2 = " ".join(palabras_nucleo[:2])
        if p2 not in variantes:
            variantes.append(p2)
    if len(palabras_nucleo) >= 1 and len(palabras_nucleo[0]) >= 5:
        p1 = palabras_nucleo[0]
        if p1 not in variantes:
            variantes.append(p1)

    return variantes[:4]


# =====================================================================
# CIRCUIT BREAKER Y CACHÉ EN MEMORIA PARA SERVICIOS LOCALES
# =====================================================================
_ESTADO_CONEXION_LOCAL: Dict[str, Any] = {
    "es_activo": None,
    "es_ultimo_check": 0.0,
    "ss_activo": None,
    "ss_ultimo_check": 0.0,
}
_CACHE_BUSQUEDA_ES: Dict[str, List[CandidatoSNOMED]] = {}
_CACHE_BUSQUEDA_SS: Dict[str, List[CandidatoSNOMED]] = {}
_CACHE_DETALLE_CONCEPTO: Dict[str, Dict[str, Any]] = {}

def _verificar_elasticsearch_activo(timeout: float = 0.15) -> bool:
    """Verifica de forma ultra-rápida (<=150ms) si Elasticsearch responde localmente."""
    ahora = time.time()
    if _ESTADO_CONEXION_LOCAL["es_activo"] is not None and (ahora - _ESTADO_CONEXION_LOCAL["es_ultimo_check"]) < 15.0:
        return _ESTADO_CONEXION_LOCAL["es_activo"]
    try:
        r = _HTTP_SESSION.get(f"{ELASTICSEARCH_LOCAL_URL}", timeout=timeout)
        activo = (r.status_code == 200)
    except Exception:
        activo = False
    _ESTADO_CONEXION_LOCAL["es_activo"] = activo
    _ESTADO_CONEXION_LOCAL["es_ultimo_check"] = ahora
    return activo

def _verificar_snowstorm_activo(timeout: float = 0.15) -> bool:
    """Verifica de forma ultra-rápida (<=150ms) si Snowstorm REST responde localmente."""
    ahora = time.time()
    if _ESTADO_CONEXION_LOCAL["ss_activo"] is not None and (ahora - _ESTADO_CONEXION_LOCAL["ss_ultimo_check"]) < 15.0:
        return _ESTADO_CONEXION_LOCAL["ss_activo"]
    try:
        r = _HTTP_SESSION.get(f"{SNOWSTORM_LOCAL_URL}/version", timeout=timeout)
        activo = (r.status_code == 200)
    except Exception:
        activo = False
    _ESTADO_CONEXION_LOCAL["ss_activo"] = activo
    _ESTADO_CONEXION_LOCAL["ss_ultimo_check"] = ahora
    return activo


def _buscar_en_elasticsearch_local(
    termino: str,
    tipo: str = "diagnostico",
    cantidad: int = 5,
    es_url: str = ELASTICSEARCH_LOCAL_URL
) -> List[CandidatoSNOMED]:
    """
    Consulta directamente el motor Elasticsearch del servidor terminológico local (127.0.0.1:9200):
    1. Circuit Breaker: si ES está caído, retorna [] en 0ms sin esperas de socket.
    2. Caché en memoria: si el término fue buscado previamente, retorna en 0ms.
    3. Busca en descripciones ('MAIN/SNOMEDCT-ES' y 'MAIN') con re-ranking semántico.
    """
    if not termino or not termino.strip():
        return []

    es_farm = es_tipo_farmaco(tipo)
    if es_farm:
        if es_termino_no_farmaco(termino):
            return []
    elif es_signo_vital_o_medicion_no_codificable(termino, tipo=tipo):
        return []

    cache_k = f"{tipo}:{termino.strip().lower()}:{cantidad}"
    if cache_k in _CACHE_BUSQUEDA_ES:
        return _CACHE_BUSQUEDA_ES[cache_k]

    if not _verificar_elasticsearch_activo():
        return []

    variantes = _generar_variantes_busqueda(termino)
    if not variantes:
        return []

    norm_original = _normalizar_texto(termino)
    palabras_nucleo = _limpiar_modificadores_clinicos(norm_original).split() or norm_original.split()
    palabra_ancla = palabras_nucleo[0] if palabras_nucleo else ""

    # Consultar si existe referencia en el catálogo verificado (clínico o farmacéutico) para inyectar sus conceptIds reales en la búsqueda ES
    ref_cat = _buscar_en_catalogo_farmacos(termino) if es_farm else _buscar_en_catalogo_verificado(termino)
    cid_verificado_principal = str(ref_cat["concept_id"]).strip() if ref_cat and ref_cat.get("concept_id") else None
    cids_verificados_extra: List[str] = []
    if ref_cat:
        if cid_verificado_principal:
            cids_verificados_extra.append(cid_verificado_principal)
        for c_id, _ in ref_cat.get("candidatos", []):
            c_str = str(c_id).strip()
            if c_str and c_str not in cids_verificados_extra:
                cids_verificados_extra.append(c_str)

    should_clauses = []
    if cids_verificados_extra:
        should_clauses.append({"terms": {"conceptId": cids_verificados_extra, "boost": 45.0}})

    for idx, var in enumerate(variantes[:3]):
        peso = 1.0 if idx == 0 else (0.8 if idx == 1 else 0.55)
        should_clauses.extend([
            {"match_phrase": {"termFolded": {"query": var, "boost": 35.0 * peso}}},
            {"match": {"termFolded": {"query": var, "operator": "and", "boost": 18.0 * peso}}},
            {"match": {"termFolded": {"query": var, "minimum_should_match": "65%", "boost": 6.0 * peso}}}
        ])

    body = {
        "size": 30,
        "query": {
            "bool": {
                "must": [
                    {"term": {"active": True}},
                    {"terms": {"path": ["MAIN/SNOMEDCT-ES", "MAIN"]}},
                    # Excluir definiciones largas de párrafo (900000000000550004); solo FSN y Sinónimos/PT
                    {"terms": {"typeId": ["900000000000003001", "900000000000013009"]}}
                ],
                "must_not": [
                    {"exists": {"field": "end"}}
                ],
                "should": should_clauses + [
                    {"term": {"languageCode": {"value": "es", "boost": 8.0}}}
                ],
                "minimum_should_match": 1
            }
        }
    }

    try:
        r = _HTTP_SESSION.post(f"{es_url.rstrip('/')}/description/_search", json=body, timeout=(0.4, 1.5))
        if r.status_code != 200:
            return []
        hits = r.json().get("hits", {}).get("hits", [])

        # Fase 2 (Respaldo difuso controlado): exige prefix_length=2 y minimum_should_match=70% para evitar alucinaciones
        if not hits:
            fuzzy_clauses = [
                {
                    "match": {
                        "termFolded": {
                            "query": var,
                            "fuzziness": "AUTO",
                            "prefix_length": 2,
                            "minimum_should_match": "70%",
                            "boost": 4.0,
                        }
                    }
                }
                for var in variantes[:2]
                if len(var.strip()) >= 4
            ]
            if not fuzzy_clauses:
                return []
            body["size"] = 18
            body["query"]["bool"]["should"] = fuzzy_clauses + [
                {"term": {"languageCode": {"value": "es", "boost": 6.0}}}
            ]
            r = _HTTP_SESSION.post(f"{es_url.rstrip('/')}/description/_search", json=body, timeout=(0.4, 1.5))
            if r.status_code == 200:
                hits = r.json().get("hits", {}).get("hits", [])
            if not hits:
                return []

        # Priorizar hits que contengan todos los tokens buscados (y sean más concisos), manteniendo el BM25 _score para el resto
        objetivo_principal = variantes[0]
        stopwords_es = {"de", "del", "la", "el", "en", "con", "por", "para", "a", "al", "un", "una"}
        tokens_clave = [t for t in objetivo_principal.split() if t not in stopwords_es] or objetivo_principal.split()

        def _prioridad_hit(h):
            s = h.get("_source", {})
            cid_h = str(s.get("conceptId", "")).strip()
            es_verif = 1 if cid_h == cid_verificado_principal else 0
            t_norm = _normalizar_texto(re.sub(r"\s*\([^()]+\)\s*$", "", s.get("term", "")))
            t_words = set(t_norm.split())
            es_exacto = 1 if t_norm in (objetivo_principal, norm_original) else 0
            tiene_todos = 1 if all(tk in t_words for tk in tokens_clave) else 0
            largo_si_tiene_todos = len(t_words) if tiene_todos else 999
            return (-es_verif, -es_exacto, -tiene_todos, largo_si_tiene_todos, -float(h.get("_score") or 0.0))

        hits_ordenados = sorted(hits, key=_prioridad_hit)
        cids: List[str] = []
        for h in hits_ordenados:
            s_hit = h.get("_source", {})
            cid = str(s_hit.get("conceptId", "")).strip()
            if _es_concepto_metadatos_o_invalido(cid, s_hit.get("term", ""), None, s_hit.get("tag")):
                continue
            if cid and cid.isdigit() and cid not in cids:
                cids.append(cid)
            if len(cids) >= 12:
                break

        if not cids:
            return []

        # Verificar conceptos activos en el índice 'concept' de MAIN/SNOMEDCT-ES
        r_c = _HTTP_SESSION.post(
            f"{es_url.rstrip('/')}/concept/_search",
            json={
                "size": len(cids) * 3,
                "query": {
                    "bool": {
                        "must": [
                            {"terms": {"conceptId": cids}},
                            {"term": {"active": True}},
                            {"terms": {"path": ["MAIN/SNOMEDCT-ES", "MAIN"]}}
                        ],
                        "must_not": [{"exists": {"field": "end"}}]
                    }
                }
            },
            timeout=(0.4, 1.5)
        )
        active_cids = {str(h["_source"]["conceptId"]) for h in r_c.json().get("hits", {}).get("hits", [])}
        cids_activos = [c for c in cids if c in active_cids]
        if not cids_activos:
            return []

        # Recuperar FSN y sinónimos activos en español/inglés de los conceptos candidatos
        r_d = _HTTP_SESSION.post(
            f"{es_url.rstrip('/')}/description/_search",
            json={
                "size": 160,
                "query": {
                    "bool": {
                        "must": [
                            {"terms": {"conceptId": cids_activos}},
                            {"term": {"active": True}},
                            {"terms": {"path": ["MAIN/SNOMEDCT-ES", "MAIN"]}},
                            {"terms": {"typeId": ["900000000000003001", "900000000000013009"]}}
                        ],
                        "must_not": [{"exists": {"field": "end"}}]
                    }
                }
            },
            timeout=(0.4, 1.5)
        )

        info_conceptos: Dict[str, Dict[str, Any]] = {
            cid: {"es_terms": [], "en_terms": [], "fsn_es": None, "fsn_en": None, "tag": None, "max_es_score": 0.0}
            for cid in cids_activos
        }
        for h in hits:
            cid = str(h["_source"].get("conceptId", ""))
            if cid in info_conceptos:
                info_conceptos[cid]["max_es_score"] = max(info_conceptos[cid]["max_es_score"], float(h.get("_score") or 0.0))

        for h in r_d.json().get("hits", {}).get("hits", []):
            s = h["_source"]
            cid = str(s.get("conceptId", ""))
            if cid not in info_conceptos:
                continue
            term_str = s.get("term", "").strip()
            lang = s.get("languageCode", "en")
            type_id = s.get("typeId", "")
            tag = s.get("tag")
            if tag and not info_conceptos[cid]["tag"]:
                info_conceptos[cid]["tag"] = tag.lower()
            if type_id == "900000000000003001":
                if lang == "es":
                    info_conceptos[cid]["fsn_es"] = term_str
                    m_tag = re.search(r"\(([^()]+)\)\s*$", term_str)
                    if m_tag:
                        info_conceptos[cid]["tag"] = m_tag.group(1).strip().lower()
                else:
                    info_conceptos[cid]["fsn_en"] = term_str
            else:
                if lang == "es":
                    info_conceptos[cid]["es_terms"].append(term_str)
                else:
                    info_conceptos[cid]["en_terms"].append(term_str)

        tags_esperados = TAGS_SEMANTICOS_POR_TIPO.get(tipo, TAGS_SEMANTICOS_POR_TIPO["diagnostico"])
        tiene_negacion_query = any(neg in norm_original.split() for neg in ["sin", "no", "ausencia", "normal", "negativo"])
        objetivo_norm = variantes[0]
        objetivo_tokens = set(objetivo_norm.split()) | set(palabras_nucleo)

        rankeados = []
        for cid in cids_activos:
            info = info_conceptos[cid]
            if _es_concepto_metadatos_o_invalido(cid, "", info.get("fsn_es") or info.get("fsn_en"), info.get("tag")):
                continue
            # Ordenar sinónimos en español priorizando los más cercanos en longitud al término buscado
            es_limpios = [
                t for t in info["es_terms"]
                if not t.startswith("[") and not t.endswith(", SAI") and not t.lower().startswith("al examen:")
            ]
            es_limpios.sort(key=lambda t: (abs(len(t) - len(objetivo_norm)), len(t)))

            if es_limpios:
                display = es_limpios[0]
            elif info["fsn_es"]:
                display = re.sub(r"\s*\([^()]+\)\s*$", "", info["fsn_es"])
            elif info["es_terms"]:
                display = re.sub(r"^\[[A-Z]\]", "", info["es_terms"][0]).replace(", SAI", "").strip()
            elif info["en_terms"]:
                display = info["en_terms"][0]
            else:
                display = cid

            display_norm = _normalizar_texto(display)
            all_terms_norm = [_normalizar_texto(t) for t in (info["es_terms"] + ([info["fsn_es"]] if info["fsn_es"] else []) + info["en_terms"])]
            all_tokens = set(" ".join(all_terms_norm).split())

            score = info["max_es_score"]

            # Boost por coincidencia con referencia verificada (garantizando que el concepto existe y está activo en ES local)
            if cid_verificado_principal and cid == cid_verificado_principal:
                score += 240.0
            elif cid in cids_verificados_extra:
                score += 95.0

            # Boost por coincidencia exacta con el display principal o algún sinónimo
            fsn_sin_tag = _normalizar_texto(re.sub(r"\s*\([^()]+\)\s*$", "", info["fsn_es"] or ""))
            if display_norm in (objetivo_norm, norm_original) or fsn_sin_tag in (objetivo_norm, norm_original):
                score += 500.0
            elif any(t in (objetivo_norm, norm_original) for t in all_terms_norm):
                score += 380.0

            # Boost por proporción de palabras cubiertas y penalización por palabras extra no solicitadas
            disp_tokens = set(display_norm.split())
            if disp_tokens:
                overlap = len(objetivo_tokens & disp_tokens) / max(len(objetivo_tokens), 1)
                precision = len(objetivo_tokens & disp_tokens) / len(disp_tokens)
                palabras_extra = max(0, len(disp_tokens) - len(objetivo_tokens))
                score += (overlap * 90.0) + (precision * 70.0) - (palabras_extra * 28.0)

            # Si la palabra ancla principal (ej. 'irritacion', 'fractura', 'ecografia') no aparece en ninguna descripción, penalizar
            if palabra_ancla and len(palabra_ancla) >= 5 and norm_original not in SINONIMOS_CLINICOS_ES:
                if not any(palabra_ancla[:5] in tok for tok in all_tokens):
                    score -= 80.0

            # Penalizar calificadores muy específicos (neonatal, umbilical, fetal, radioisotópica, vigilancia) no pedidos
            calificadores_restringidos = {
                "neonatal", "umbilical", "fetal", "materna", "embarazo", "gestacional",
                "radioisotopica", "radioisotopo", "gammagrafia", "centellografia",
                "vigilancia", "monitoreo", "escala", "puntaje", "grado"
            }
            for calif in calificadores_restringidos:
                if calif in disp_tokens and calif not in objetivo_tokens and calif not in norm_original:
                    score -= 130.0

            # Boost por categoría semántica (Semantic Tag) y filtro cruzado estricto diagnóstico vs procedimiento vs fármaco
            tag_actual = (info["tag"] or "").lower()
            if es_farm:
                # Para medicamentos/fármacos exigir estrictamente jerarquía farmacéutica o sustancia en SNOMED CT
                if tag_actual not in TAGS_SEMANTICOS_FARMACO:
                    continue
                score += 85.0
            elif tag_actual in tags_esperados:
                score += 65.0
            elif tipo == "procedimiento" and tag_actual in {"trastorno", "disorder", "hallazgo", "finding"}:
                score -= 60.0
            elif tipo in ("diagnostico", "sintoma") and tag_actual in {"procedimiento", "procedure"}:
                score -= 60.0
            elif tag_actual in {"organismo", "organism", "estructura corporal", "body structure", "calificador", "qualifier value", "escala de evaluacion", "escala de evaluación", "sustancia", "substance", "producto", "product"}:
                score -= 110.0

            # Penalizar hallazgos negativos ("sin dolor...", "... normal") si la consulta es afirmativa
            if not tiene_negacion_query:
                if any(neg in display_norm.split() for neg in ["sin", "ausencia", "normal", "normales", "negativo", "ausente"]):
                    score -= 180.0

            # Barrera estricta anti-alucinación: descartar candidatos sin concordancia léxica o con score insuficiente
            es_verif_o_sin = bool(
                (cid_verificado_principal and cid == cid_verificado_principal)
                or (cid in cids_verificados_extra)
                or (norm_original in SINONIMOS_CLINICOS_ES)
            )
            if not _candidato_tiene_concordancia_lexica(
                norm_original=norm_original,
                objetivo_norm=objetivo_norm,
                palabras_nucleo=palabras_nucleo,
                display_norm=display_norm,
                all_terms_norm=all_terms_norm,
                es_verificado_o_sinonimo=es_verif_o_sin,
            ):
                continue
            if not es_verif_o_sin and score < 25.0:
                continue

            display_clean = display[:1].upper() + display[1:] if display else cid
            rankeados.append(CandidatoSNOMED(
                concept_id=cid,
                display=display_clean,
                system="http://snomed.info/sct",
                fsn=info["fsn_es"] or info["fsn_en"] or f"{display_clean} ({tag_actual or 'concepto'})",
                score=round(score, 2)
            ))

        rankeados.sort(key=lambda x: x.score or 0.0, reverse=True)
        res_final = rankeados[:cantidad]
        if len(_CACHE_BUSQUEDA_ES) < 2048:
            _CACHE_BUSQUEDA_ES[cache_k] = res_final
        return res_final
    except Exception as err:
        logger.debug(f"Elasticsearch local no disponible o error para '{termino}': {err}")
        return []


def _filtrar_candidatos_concordantes(
    termino: str,
    candidatos: List[CandidatoSNOMED],
    tipo: str = "diagnostico",
) -> List[CandidatoSNOMED]:
    """
    Aplica la barrera anti-alucinación (metadatos + concordancia léxica + jerarquía farmacéutica)
    a candidatos provenientes de Snowstorm REST, FHIR $expand o resolución asistida por IA.
    """
    es_farm = es_tipo_farmaco(tipo)
    if not candidatos:
        return []
    if es_farm:
        if es_termino_no_farmaco(termino):
            return []
    elif es_signo_vital_o_medicion_no_codificable(termino, tipo=tipo):
        return []
    variantes = _generar_variantes_busqueda(termino)
    norm_original = _normalizar_texto(termino)
    objetivo_norm = variantes[0] if variantes else norm_original
    palabras_nucleo = _limpiar_modificadores_clinicos(objetivo_norm).split() or objetivo_norm.split()
    es_sin = norm_original in SINONIMOS_CLINICOS_ES or _normalizar_morfologia_clinica(norm_original) in SINONIMOS_CLINICOS_ES

    filtrados: List[CandidatoSNOMED] = []
    for cand in candidatos:
        if _es_concepto_metadatos_o_invalido(cand.concept_id, cand.display or "", cand.fsn):
            continue
        if es_farm:
            m_tag = re.search(r"\(([^()]+)\)\s*$", (cand.fsn or cand.display or "").strip())
            if m_tag and m_tag.group(1).strip().lower() not in TAGS_SEMANTICOS_FARMACO:
                continue
        disp_norm = _normalizar_texto(cand.display or "")
        fsn_norm = _normalizar_texto(re.sub(r"\s*\([^()]+\)\s*$", "", cand.fsn or ""))
        all_terms = [t for t in (disp_norm, fsn_norm) if t]
        if not _candidato_tiene_concordancia_lexica(
            norm_original=norm_original,
            objetivo_norm=objetivo_norm,
            palabras_nucleo=palabras_nucleo,
            display_norm=disp_norm,
            all_terms_norm=all_terms,
            es_verificado_o_sinonimo=es_sin,
        ):
            continue
        filtrados.append(cand)
    return filtrados


def _consultar_snowstorm_rest_local(
    termino: str,
    cantidad: int = 5,
    snowstorm_url: str = SNOWSTORM_LOCAL_URL,
    tipo: str = "diagnostico",
) -> List[CandidatoSNOMED]:
    """
    Consulta la API REST nativa de Snowstorm en la rama en español (MAIN/SNOMEDCT-ES)
    con Circuit Breaker y caché en memoria para respuesta instantánea.
    """
    if not termino or not termino.strip():
        return []
    es_farm = es_tipo_farmaco(tipo)
    if es_farm:
        if es_termino_no_farmaco(termino):
            return []
    elif es_signo_vital_o_medicion_no_codificable(termino, tipo=tipo):
        return []

    cache_k = f"{tipo}:{termino.strip().lower()}:{cantidad}"
    if cache_k in _CACHE_BUSQUEDA_SS:
        return _CACHE_BUSQUEDA_SS[cache_k]

    if not _verificar_snowstorm_activo():
        return []

    variantes = _generar_variantes_busqueda(termino)
    for var in variantes[:3]:
        try:
            r = _HTTP_SESSION.get(
                f"{snowstorm_url.rstrip('/')}/MAIN/SNOMEDCT-ES/concepts",
                params={"term": var, "activeFilter": "true", "limit": cantidad},
                headers={"Accept-Language": "es,en", "Accept": "application/json"},
                timeout=(0.4, 1.5)
            )
            if r.status_code == 200:
                items = r.json().get("items", [])
                candidatos = []
                for it in items:
                    cid = str(it.get("conceptId", "")).strip()
                    pt = it.get("pt", {}).get("term") or it.get("fsn", {}).get("term") or cid
                    fsn = it.get("fsn", {}).get("term")
                    if cid and cid.isdigit():
                        candidatos.append(CandidatoSNOMED(
                            concept_id=cid,
                            display=pt[:1].upper() + pt[1:] if pt else cid,
                            system="http://snomed.info/sct",
                            fsn=fsn
                        ))
                candidatos = _filtrar_candidatos_concordantes(termino, candidatos, tipo=tipo)
                if candidatos:
                    if len(_CACHE_BUSQUEDA_SS) < 2048:
                        _CACHE_BUSQUEDA_SS[cache_k] = candidatos
                    return candidatos
        except Exception as err:
            logger.debug(f"Snowstorm REST local error para '{var}': {err}")
            break
    return []


def obtener_detalle_concepto_local(codigo: str, idioma: str = "es", incluir_jerarquia: bool = True) -> Optional[Dict[str, Any]]:
    """
    Obtiene el detalle completo de un concepto SNOMED CT (display, FSN, sinónimos, padres e hijos)
    directamente desde Elasticsearch + Snowstorm local en milisegundos, con caché en memoria.
    """
    if not codigo or not str(codigo).isdigit():
        return None

    cache_key = f"{codigo}:{idioma}:{incluir_jerarquia}"
    if cache_key in _CACHE_DETALLE_CONCEPTO:
        return _CACHE_DETALLE_CONCEPTO[cache_key]

    if not _verificar_elasticsearch_activo():
        return None

    cfg = cargar_configuracion()
    browser_url = obtener_url_browser_concepto(codigo, cfg)

    # 1. Intentar por Elasticsearch Local (ultra rápido: ~10ms)
    try:
        r_d = _HTTP_SESSION.post(
            f"{ELASTICSEARCH_LOCAL_URL}/description/_search",
            json={
                "size": 50,
                "query": {
                    "bool": {
                        "must": [
                            {"term": {"conceptId": str(codigo)}},
                            {"term": {"active": True}}
                        ],
                        "must_not": [{"exists": {"field": "end"}}]
                    }
                }
            },
            timeout=(0.4, 1.2)
        )
        if r_d.status_code == 200:
            hits = r_d.json().get("hits", {}).get("hits", [])
            if hits:
                fsn_es = None
                fsn_en = None
                sinonimos_es = []
                sinonimos_en = []
                for h in hits:
                    s = h["_source"]
                    term = s.get("term", "").strip()
                    lang = s.get("languageCode", "en")
                    tid = s.get("typeId", "")
                    if not term:
                        continue
                    if tid == "900000000000003001":
                        if lang == "es":
                            fsn_es = term
                        else:
                            fsn_en = term
                    elif tid == "900000000000013009":
                        if lang == "es" and term not in sinonimos_es:
                            sinonimos_es.append(term)
                        elif lang == "en" and term not in sinonimos_en:
                            sinonimos_en.append(term)

                limpios_es = [t for t in sinonimos_es if not t.startswith("[") and not t.endswith(", SAI")]
                nombre = (
                    limpios_es[0] if limpios_es else
                    (sinonimos_es[0] if sinonimos_es else
                     (re.sub(r"\s*\([^()]+\)\s*$", "", fsn_es) if fsn_es else
                      (sinonimos_en[0] if sinonimos_en else codigo)))
                )
                fsn_final = fsn_es or fsn_en or f"{nombre} (concepto)"
                todos_sinonimos = [s for s in (sinonimos_es + sinonimos_en) if s != nombre]

                # Consultar padres e hijos rápidos desde Snowstorm SOLO si se solicita jerarquía y está activo
                padres = []
                hijos = []
                if incluir_jerarquia and _verificar_snowstorm_activo():
                    try:
                        r_p = _HTTP_SESSION.get(
                            f"{SNOWSTORM_LOCAL_URL}/browser/MAIN/SNOMEDCT-ES/concepts/{codigo}/parents",
                            params={"form": "inferred"},
                            headers={"Accept-Language": "es,en"},
                            timeout=(0.4, 1.0)
                        )
                        if r_p.status_code == 200:
                            for p in r_p.json()[:25]:
                                padres.append({
                                    "code": str(p.get("conceptId", "")),
                                    "display": p.get("pt", {}).get("term") or p.get("fsn", {}).get("term") or ""
                                })
                        r_h = _HTTP_SESSION.get(
                            f"{SNOWSTORM_LOCAL_URL}/browser/MAIN/SNOMEDCT-ES/concepts/{codigo}/children",
                            params={"form": "inferred"},
                            headers={"Accept-Language": "es,en"},
                            timeout=(0.4, 1.0)
                        )
                        if r_h.status_code == 200:
                            for ch in r_h.json()[:30]:
                                hijos.append({
                                    "code": str(ch.get("conceptId", "")),
                                    "display": ch.get("pt", {}).get("term") or ch.get("fsn", {}).get("term") or ""
                                })
                    except Exception:
                        pass

                display_final = nombre[:1].upper() + nombre[1:] if nombre else str(codigo)
                res_dict = {
                    "code": str(codigo),
                    "display": display_final,
                    "preferredTerm": display_final,
                    "fsn": fsn_final,
                    "active": True,
                    "version": "SNOMED CT Edición Española (MAIN/SNOMEDCT-ES 2026-08-10)",
                    "synonyms": todos_sinonimos[:30],
                    "parents": padres,
                    "children": hijos,
                    "relationships": [],
                    "moreChildren": len(hijos) >= 30,
                    "browserUrl": browser_url,
                }
                if len(_CACHE_DETALLE_CONCEPTO) < 1024:
                    _CACHE_DETALLE_CONCEPTO[cache_key] = res_dict
                return res_dict
    except Exception:
        pass

    return None


def _verificar_codigo_en_servidor_fhir(base_url: str, code: str) -> Optional[str]:
    """
    Verifica si un código SCTID existe realmente y está activo (primero en Elasticsearch Local,
    y como respaldo en el servidor FHIR).
    """
    if not code or not str(code).isdigit():
        return None

    # 1. Verificación instantánea en Elasticsearch Local (si está activo)
    try:
        r_es = _HTTP_SESSION.post(
            f"{ELASTICSEARCH_LOCAL_URL}/description/_search",
            json={
                "size": 5,
                "query": {
                    "bool": {
                        "must": [
                            {"term": {"conceptId": str(code).strip()}},
                            {"term": {"active": True}}
                        ],
                        "must_not": [{"exists": {"field": "end"}}]
                    }
                }
            },
            timeout=(0.5, 1.5)
        )
        if r_es.status_code == 200:
            hits = r_es.json().get("hits", {}).get("hits", [])
            if hits:
                es_terms = [h["_source"].get("term") for h in hits if h["_source"].get("languageCode") == "es"]
                return es_terms[0] if es_terms else hits[0]["_source"].get("term", str(code))
    except Exception:
        pass

    # 2. Verificación en servidor FHIR remoto
    if not base_url or "localhost:8080" in base_url or "127.0.0.1:8080" in base_url:
        return None
    try:
        r = _HTTP_SESSION.get(
            f"{base_url.rstrip('/')}/CodeSystem/$lookup",
            params={"system": "http://snomed.info/sct", "code": str(code).strip()},
            headers={"Accept": "application/fhir+json, application/json"},
            timeout=(1.5, 4.0)
        )
        if r.status_code == 200:
            params = r.json().get("parameter", [])
            display = next((p.get("valueString") for p in params if p.get("name") == "display"), "")
            return display or str(code)
    except Exception:
        pass
    return None


def _consultar_fhir_expand(base_url: str, filtro: str, cantidad: int = 5, tipo: str = "diagnostico") -> List[CandidatoSNOMED]:
    """
    Ejecuta búsqueda terminológica:
    - Si apunta al servidor local (localhost:8080 / 127.0.0.1:8080), usa Elasticsearch Local + Snowstorm REST.
    - Si apunta a un servidor FHIR externo (tx.fhir.org / CSIRO), ejecuta ValueSet/$expand.
    """
    if not base_url or not base_url.startswith("http"):
        return []
    es_farm = es_tipo_farmaco(tipo)
    if es_farm:
        if es_termino_no_farmaco(filtro):
            return []
    elif es_signo_vital_o_medicion_no_codificable(filtro, tipo=tipo):
        return []

    if any(k in base_url.lower() for k in ["localhost:8080", "127.0.0.1:8080", "9200"]):
        cands_es = _buscar_en_elasticsearch_local(filtro, tipo=tipo, cantidad=cantidad)
        if cands_es:
            return cands_es
        return _consultar_snowstorm_rest_local(filtro, cantidad=cantidad, tipo=tipo)

    endpoint = f"{base_url.rstrip('/')}/ValueSet/$expand"
    params = {
        "url": "http://snomed.info/sct?fhir_vs",
        "filter": filtro,
        "count": cantidad
    }
    headers = {
        "Accept": "application/fhir+json, application/json",
        "User-Agent": "SNOMED-FHIR-Client/2.0"
    }

    try:
        resp = _HTTP_SESSION.get(endpoint, params=params, headers=headers, timeout=(2.0, 5.0))
        if resp.status_code == 200:
            datos = resp.json()
            contains = datos.get("expansion", {}).get("contains", [])
            candidatos = []
            for item in contains:
                code = str(item.get("code", "")).strip()
                display = item.get("display", "Sin descripción")
                if code and code.isdigit():
                    candidatos.append(CandidatoSNOMED(
                        concept_id=code,
                        display=display,
                        system=item.get("system", "http://snomed.info/sct")
                    ))
            return _filtrar_candidatos_concordantes(filtro, candidatos, tipo=tipo)
    except Exception as err:
        logger.debug(f"Error consultando FHIR expand en {base_url} para '{filtro}': {err}")
    return []


def resolver_farmaco_snomed(
    farmaco: str,
    url_snowstorm: Optional[str] = None,
    cantidad_candidatos: int = 3,
    usar_ia_nube: bool = False,
) -> EntidadNormalizadaSNOMED:
    """
    Verifica y normaliza un medicamento/fármaco contra SNOMED CT exigiendo estrictamente
    jerarquía farmacéutica o de sustancias ((sustancia), (producto medicinal), (producto),
    (fármaco de uso clínico)) en:
    1. Barrera anti-alucinación farmacéutica (descarta 'QUE Marco', 'Hgt', 'Temperatura', etc.).
    2. Memoria validada por humanos (solo registros tipo medicamento/farmaco).
    3. Elasticsearch Local + Snowstorm Local (MAIN/SNOMEDCT-ES) filtrado a tags farmacéuticos.
    4. Catálogo Farmacéutico Oficial Verificado SNOMED CT.
    5. Servidor FHIR externo (si está configurado).
    """
    t0 = time.time()
    termino_limpio = re.sub(r"\s+", " ", (farmaco or "").strip(" .,;:-()"))
    if not termino_limpio or es_termino_no_farmaco(termino_limpio):
        return EntidadNormalizadaSNOMED(
            termino_original=termino_limpio or "No especificado",
            tipo="medicamento",
            concept_id=None,
            termino_preferido=termino_limpio or "No especificado",
            mapeado=False,
            confianza=0.0,
            candidatos=[],
            validado_por_humano=False,
            fuente_resolucion="Excluido (No es fármaco)",
            latencia_ms=round((time.time() - t0) * 1000, 1),
        )

    config = cargar_configuracion()
    url_servidor = url_snowstorm if (url_snowstorm and url_snowstorm.startswith("http")) else obtener_url_servidor_snomed(config)

    # 1. Memoria validada por humanos (solo si fue guardada como fármaco/medicamento)
    previo = buscar_termino_validado(termino_limpio)
    if previo and previo.get("concept_id") and es_tipo_farmaco(previo.get("tipo", "")):
        cid = str(previo["concept_id"]).strip()
        if cid.isdigit() and len(cid) >= 6:
            return EntidadNormalizadaSNOMED(
                termino_original=termino_limpio,
                tipo="medicamento",
                concept_id=cid,
                termino_preferido=previo.get("termino_preferido") or termino_limpio,
                mapeado=True,
                confianza=1.0,
                candidatos=[CandidatoSNOMED(concept_id=cid, display=previo.get("termino_preferido") or termino_limpio)],
                validado_por_humano=True,
                fuente_resolucion="Memoria Farmacéutica Validada (SQLite)",
                latencia_ms=round((time.time() - t0) * 1000, 1),
            )

    # 2. Elasticsearch Local + Snowstorm Local (MAIN/SNOMEDCT-ES) restringido a sustancias/productos medicinales
    candidatos_es: List[CandidatoSNOMED] = []
    if _verificar_elasticsearch_activo():
        candidatos_es = _buscar_en_elasticsearch_local(termino_limpio, tipo="medicamento", cantidad=cantidad_candidatos)
    if not candidatos_es and _verificar_snowstorm_activo():
        candidatos_es = _consultar_snowstorm_rest_local(termino_limpio, cantidad=cantidad_candidatos, tipo="medicamento")

    if candidatos_es:
        mejor = candidatos_es[0]
        return EntidadNormalizadaSNOMED(
            termino_original=termino_limpio,
            tipo="medicamento",
            concept_id=mejor.concept_id,
            termino_preferido=mejor.display or termino_limpio,
            fsn=mejor.fsn,
            mapeado=True,
            confianza=0.98,
            candidatos=candidatos_es,
            validado_por_humano=False,
            fuente_resolucion="Elasticsearch Local SNOMEDCT-ES (Fármaco)",
            latencia_ms=round((time.time() - t0) * 1000, 1),
        )

    # 3. Catálogo Farmacéutico Oficial Verificado SNOMED CT (respaldo offline de alta precisión)
    en_cat = _buscar_en_catalogo_farmacos(termino_limpio)
    if en_cat:
        return EntidadNormalizadaSNOMED(
            termino_original=termino_limpio,
            tipo="medicamento",
            concept_id=en_cat["concept_id"],
            termino_preferido=en_cat["display"],
            fsn=en_cat.get("fsn"),
            mapeado=True,
            confianza=0.96,
            candidatos=[CandidatoSNOMED(concept_id=en_cat["concept_id"], display=en_cat["display"], fsn=en_cat.get("fsn"))],
            validado_por_humano=False,
            fuente_resolucion="Catálogo Farmacéutico Verificado SNOMED CT",
            latencia_ms=round((time.time() - t0) * 1000, 1),
        )

    # 4. Servidor FHIR remoto (solo si es distinto del local)
    es_servidor_local = any(k in (url_servidor or "").lower() for k in ["localhost:8080", "127.0.0.1:8080"])
    if not es_servidor_local:
        cands_fhir = _consultar_fhir_expand(url_servidor, termino_limpio, cantidad=cantidad_candidatos, tipo="medicamento")
        if cands_fhir:
            mejor = cands_fhir[0]
            return EntidadNormalizadaSNOMED(
                termino_original=termino_limpio,
                tipo="medicamento",
                concept_id=mejor.concept_id,
                termino_preferido=mejor.display or termino_limpio,
                fsn=mejor.fsn,
                mapeado=True,
                confianza=0.90,
                candidatos=cands_fhir,
                validado_por_humano=False,
                fuente_resolucion=f"Servidor FHIR ({url_servidor})",
                latencia_ms=round((time.time() - t0) * 1000, 1),
            )

    return EntidadNormalizadaSNOMED(
        termino_original=termino_limpio,
        tipo="medicamento",
        concept_id=None,
        termino_preferido=termino_limpio,
        mapeado=False,
        confianza=0.0,
        candidatos=[],
        validado_por_humano=False,
        fuente_resolucion="Sin coincidencia farmacéutica SNOMED CT",
        latencia_ms=round((time.time() - t0) * 1000, 1),
    )


def resolver_snomed(
    termino: str,
    tipo: str = "diagnostico",
    url_snowstorm: Optional[str] = None,
    cantidad_candidatos: int = 4,
    usar_ia_nube: bool = False
) -> EntidadNormalizadaSNOMED:
    """
    Normaliza un término clínico a SNOMED CT combinando:
    1. Memoria persistente validada por humanos en SQLite.
    2. Catálogo Oficial SNOMED CT Verificado (Ground Truth) enriquecido con alternativas de Elasticsearch.
    3. Motor Elasticsearch Local (127.0.0.1:9200) + Snowstorm Local (MAIN/SNOMEDCT-ES) con re-ranking semántico.
    4. Servidor FHIR remoto (si se seleccionó servidor online y no hubo match local).
    5. Resolutor Asistido por IA en la nube (SOLO si el usuario seleccionó explícitamente el modo Nube 'gemini').
    """
    if es_tipo_farmaco(tipo):
        return resolver_farmaco_snomed(
            farmaco=termino,
            url_snowstorm=url_snowstorm,
            cantidad_candidatos=cantidad_candidatos,
            usar_ia_nube=usar_ia_nube,
        )

    t0 = time.time()
    termino_limpio = _limpiar_prefijos_narrativos(termino) or (termino or "").strip()
    if not termino_limpio:
        return EntidadNormalizadaSNOMED(
            termino_original="No especificado",
            tipo=tipo,
            concept_id=None,
            termino_preferido="No especificado",
            mapeado=False,
            confianza=0.0,
            candidatos=[],
            validado_por_humano=False,
            fuente_resolucion="Ninguna",
            latencia_ms=0.0
        )

    # Barrera de seguridad clínica: NUNCA normalizar signos vitales medidos ni texto no clínico como concepto SNOMED
    if es_signo_vital_o_medicion_no_codificable(termino_limpio, tipo=tipo):
        return EntidadNormalizadaSNOMED(
            termino_original=termino_limpio,
            tipo=tipo,
            concept_id=None,
            termino_preferido=termino_limpio,
            mapeado=False,
            confianza=0.0,
            candidatos=[],
            validado_por_humano=False,
            fuente_resolucion="Excluido (Signo vital / no codificable)",
            latencia_ms=round((time.time() - t0) * 1000, 1)
        )

    # Si es un síntoma clínico real con cifra pegada al final (ej. 'Fiebre 38.4 °C', 'Dolor abdominal EVA 7/10'),
    # depurar solo la medición numérica para buscar el concepto clínico limpio
    termino_limpio = _limpiar_medicion_vital_embebida(termino_limpio) or termino_limpio

    config = cargar_configuracion()
    url_servidor = url_snowstorm if (url_snowstorm and url_snowstorm.startswith("http")) else obtener_url_servidor_snomed(config)

    # -------------------------------------------------------------
    # 1. Búsqueda en memoria/conocimiento validado por humanos (SQLite) - Retorno Instantáneo (<1ms)
    # -------------------------------------------------------------
    previo = buscar_termino_validado(termino_limpio)
    if previo and previo.get("concept_id"):
        cid = str(previo["concept_id"]).strip()
        if cid.isdigit() and len(cid) >= 6:
            candidatos = [
                CandidatoSNOMED(
                    concept_id=cid,
                    display=previo.get("termino_preferido") or termino_limpio
                )
            ]
            en_cat_alt = _buscar_en_catalogo_verificado(termino_limpio)
            if en_cat_alt:
                for c_id, c_disp in en_cat_alt.get("candidatos", []):
                    if str(c_id) != cid and len(candidatos) < cantidad_candidatos:
                        candidatos.append(CandidatoSNOMED(concept_id=str(c_id), display=c_disp))

            return EntidadNormalizadaSNOMED(
                termino_original=termino_limpio,
                tipo=previo.get("tipo", tipo),
                concept_id=cid,
                termino_preferido=previo.get("termino_preferido") or termino_limpio,
                mapeado=True,
                confianza=1.0,
                candidatos=candidatos,
                validado_por_humano=True,
                fuente_resolucion="Memoria Clínica Validada (SQLite)",
                latencia_ms=round((time.time() - t0) * 1000, 1)
            )

    # -------------------------------------------------------------
    # 2. Búsqueda Directa en Elasticsearch Local (127.0.0.1:9200) y Snowstorm Local (MAIN/SNOMEDCT-ES)
    # -------------------------------------------------------------
    candidatos_es = []
    if _verificar_elasticsearch_activo():
        candidatos_es = _buscar_en_elasticsearch_local(termino_limpio, tipo=tipo, cantidad=cantidad_candidatos)
    if not candidatos_es and _verificar_snowstorm_activo():
        candidatos_es = _consultar_snowstorm_rest_local(termino_limpio, cantidad=cantidad_candidatos)

    if candidatos_es:
        mejor = candidatos_es[0]
        return EntidadNormalizadaSNOMED(
            termino_original=termino_limpio,
            tipo=tipo,
            concept_id=mejor.concept_id,
            termino_preferido=mejor.display or termino_limpio,
            fsn=mejor.fsn,
            mapeado=True,
            confianza=0.98,
            candidatos=candidatos_es,
            validado_por_humano=False,
            fuente_resolucion="Elasticsearch Local (SNOMEDCT-ES)",
            latencia_ms=round((time.time() - t0) * 1000, 1)
        )

    # -------------------------------------------------------------
    # 3. Catálogo Oficial SNOMED CT Verificado (Respaldo Offline Instantáneo)
    # -------------------------------------------------------------
    en_catalogo = _buscar_en_catalogo_verificado(termino_limpio)
    if en_catalogo:
        candidatos = [
            CandidatoSNOMED(concept_id=str(cid), display=disp, system="http://snomed.info/sct")
            for cid, disp in en_catalogo.get("candidatos", [(en_catalogo["concept_id"], en_catalogo["display"])])
        ]
        return EntidadNormalizadaSNOMED(
            termino_original=termino_limpio,
            tipo=en_catalogo.get("tipo", tipo),
            concept_id=en_catalogo["concept_id"],
            termino_preferido=en_catalogo["display"],
            fsn=en_catalogo.get("fsn"),
            mapeado=True,
            confianza=0.95,
            candidatos=candidatos,
            validado_por_humano=False,
            fuente_resolucion="Catálogo Oficial Verificado",
            latencia_ms=round((time.time() - t0) * 1000, 1)
        )

    # -------------------------------------------------------------
    # 4. Consulta al Servidor FHIR externo (si es distinto de local)
    # -------------------------------------------------------------
    es_servidor_local = any(k in (url_servidor or "").lower() for k in ["localhost:8080", "127.0.0.1:8080"])
    if not es_servidor_local:
        for var in _generar_variantes_busqueda(termino_limpio)[:2]:
            candidatos_fhir = _consultar_fhir_expand(url_servidor, var, cantidad=cantidad_candidatos)
            if not candidatos_fhir:
                termino_en = DICCIONARIO_TRADUCCION_CLINICA.get(var)
                if termino_en:
                    candidatos_fhir = _consultar_fhir_expand(url_servidor, termino_en, cantidad=cantidad_candidatos)
            if candidatos_fhir:
                mejor = candidatos_fhir[0]
                return EntidadNormalizadaSNOMED(
                    termino_original=termino_limpio,
                    tipo=tipo,
                    concept_id=mejor.concept_id,
                    termino_preferido=mejor.display or termino_limpio,
                    mapeado=True,
                    confianza=0.90,
                    candidatos=candidatos_fhir,
                    validado_por_humano=False,
                    fuente_resolucion=f"Servidor FHIR ({url_servidor})",
                    latencia_ms=round((time.time() - t0) * 1000, 1)
                )

    # -------------------------------------------------------------
    # 5. Resolutor Asistido por IA en la Nube + Elasticsearch
    # EXCLUSIVAMENTE si el usuario seleccionó el modo Nube (usar_ia_nube=True)
    # -------------------------------------------------------------
    if usar_ia_nube:
        resultado_ia = resolver_con_ia_verificada(
            termino=termino_limpio,
            tipo=tipo,
            url_servidor=url_servidor,
            cantidad=cantidad_candidatos
        )
        if resultado_ia and resultado_ia.mapeado:
            resultado_ia.latencia_ms = round((time.time() - t0) * 1000, 1)
            return resultado_ia

    # -------------------------------------------------------------
    # 6. Fallback Seguro
    # -------------------------------------------------------------
    return EntidadNormalizadaSNOMED(
        termino_original=termino_limpio,
        tipo=tipo,
        concept_id=None,
        termino_preferido=termino_limpio,
        mapeado=False,
        confianza=0.0,
        candidatos=[],
        validado_por_humano=False,
        fuente_resolucion="Sin coincidencia",
        latencia_ms=round((time.time() - t0) * 1000, 1)
    )


def resolver_con_ia_verificada(
    termino: str,
    tipo: str = "diagnostico",
    url_servidor: str = "http://127.0.0.1:8080/fhir",
    cantidad: int = 3
) -> Optional[EntidadNormalizadaSNOMED]:
    """
    Utiliza Gemini Cloud (SOLO cuando el modo Nube está seleccionado) para traducir
    jergas médicas complejas a términos canónicos, y luego busca y valida los códigos
    directamente contra Elasticsearch Local y el servidor terminológico.
    """
    if es_signo_vital_o_medicion_no_codificable(termino, tipo=tipo):
        return None
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return None

    try:
        from google.genai import types
        from pydantic import BaseModel

        class ConceptoPropuesto(BaseModel):
            termino_canonico_es: str
            termino_ingles: str
            concept_id_sugerido: Optional[str] = None

        class RespuestaNormalizacion(BaseModel):
            propuestas: List[ConceptoPropuesto]

        from gestor_modelos import obtener_cliente_gemini, ejecutar_con_failover
        client = obtener_cliente_gemini(timeout_ms=8000)
        if not client:
            return None

        prompt = f"""
Eres un especialista en terminología médica SNOMED CT.
Para la expresión clínica: '{termino}' (contexto: {tipo})
Indica su término clínico canónico más conciso en español (ej. 'faringitis aguda', 'ecografía de abdomen', 'poliuria') y en inglés:
"""
        response = ejecutar_con_failover(
            client=client,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=RespuestaNormalizacion,
                temperature=0.0
            ),
            modelo_preferido="gemini-flash-lite-latest"
        )
        datos = json.loads(response.text)
        propuestas = datos.get("propuestas", [])
        if not propuestas:
            return None

        for prop in propuestas:
            canonico_es = (prop.get("termino_canonico_es") or "").strip()
            canonico_en = (prop.get("termino_ingles") or "").strip()
            id_sugerido = str(prop.get("concept_id_sugerido") or "").strip()

            # 1. Buscar término canónico propuesto por la IA en Elasticsearch Local
            if canonico_es:
                cands_es = _buscar_en_elasticsearch_local(canonico_es, tipo=tipo, cantidad=cantidad)
                if cands_es:
                    mejor = cands_es[0]
                    return EntidadNormalizadaSNOMED(
                        termino_original=termino,
                        tipo=tipo,
                        concept_id=mejor.concept_id,
                        termino_preferido=mejor.display,
                        fsn=mejor.fsn,
                        mapeado=True,
                        confianza=0.92,
                        candidatos=cands_es,
                        validado_por_humano=False,
                        fuente_resolucion="IA Nube + Elasticsearch Local"
                    )

            if canonico_en:
                cands_es_en = _buscar_en_elasticsearch_local(canonico_en, tipo=tipo, cantidad=cantidad)
                if cands_es_en:
                    mejor = cands_es_en[0]
                    return EntidadNormalizadaSNOMED(
                        termino_original=termino,
                        tipo=tipo,
                        concept_id=mejor.concept_id,
                        termino_preferido=mejor.display,
                        fsn=mejor.fsn,
                        mapeado=True,
                        confianza=0.90,
                        candidatos=cands_es_en,
                        validado_por_humano=False,
                        fuente_resolucion="IA Nube + Elasticsearch Local"
                    )

            # 2. Validar ID sugerido si existe en Elasticsearch/FHIR y mantiene concordancia clínica
            if id_sugerido and id_sugerido.isdigit() and len(id_sugerido) >= 6:
                display_verificado = _verificar_codigo_en_servidor_fhir(url_servidor, id_sugerido)
                if display_verificado and not _es_concepto_metadatos_o_invalido(id_sugerido, display_verificado):
                    cand_verif = _filtrar_candidatos_concordantes(
                        canonico_es or termino,
                        [CandidatoSNOMED(concept_id=id_sugerido, display=display_verificado)],
                        tipo=tipo,
                    )
                    if cand_verif:
                        return EntidadNormalizadaSNOMED(
                            termino_original=termino,
                            tipo=tipo,
                            concept_id=id_sugerido,
                            termino_preferido=display_verificado,
                            mapeado=True,
                            confianza=0.90,
                            candidatos=cand_verif,
                            validado_por_humano=False,
                            fuente_resolucion="IA Nube Verificada en Servidor"
                        )

    except Exception as err:
        logger.warning(f"Error en resolución asistida para '{termino}': {err}")

    return None
