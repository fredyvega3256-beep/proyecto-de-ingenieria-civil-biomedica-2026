"""
Módulo de Normalización de Dictado Clínico por Voz (Español Clínico / Chile).

Filtra muletillas vocales ("aaaa", "eeee", "ehhh", "mmmm", "o sea", repeticiones
por tartamudeo y ruido conversacional), convierte números hablados en español a
dígitos fisiológicos, rescata signos vitales hablados (PA, FC, FR, T°, SatO2,
EVA, HGT y categoría ESI si se menciona) y normaliza la redacción en texto libre
clínico listo para el Agente IA de SNOMED CT.
"""

import base64
import json
import logging
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("NormalizadorVozClinica")


ESI_OPCIONES_MAP = {
    "1": "C1 - Riesgo Vital",
    "2": "C2 - Alta Complejidad",
    "3": "C3 - Urgencia Mediana",
    "4": "C4 - Urgencia Baja",
    "5": "C5 - Consulta General",
}

_UNIDADES_ES = {
    "cero": 0,
    "uno": 1,
    "un": 1,
    "una": 1,
    "dos": 2,
    "tres": 3,
    "cuatro": 4,
    "cinco": 5,
    "seis": 6,
    "siete": 7,
    "ocho": 8,
    "nueve": 9,
    "diez": 10,
    "once": 11,
    "doce": 12,
    "trece": 13,
    "catorce": 14,
    "quince": 15,
    "dieciseis": 16,
    "dieciséis": 16,
    "diecisiete": 17,
    "dieciocho": 18,
    "diecinueve": 19,
    "veinte": 20,
    "veintiuno": 21,
    "veintiun": 21,
    "veintiún": 21,
    "veintidos": 22,
    "veintidós": 22,
    "veintitres": 23,
    "veintitrés": 23,
    "veinticuatro": 24,
    "veinticinco": 25,
    "veintiseis": 26,
    "veintiséis": 26,
    "veintisiete": 27,
    "veintiocho": 28,
    "veintinueve": 29,
}

_DECENAS_ES = {
    "treinta": 30,
    "cuarenta": 40,
    "cincuenta": 50,
    "sesenta": 60,
    "setenta": 70,
    "ochenta": 80,
    "noventa": 90,
}

_CENTENAS_ES = {
    "cien": 100,
    "ciento": 100,
    "doscientos": 200,
    "doscientas": 200,
    "trescientos": 300,
    "trescientas": 300,
    "cuatrocientos": 400,
    "cuatrocientas": 400,
    "quinientos": 500,
    "quinientas": 500,
    "seiscientos": 600,
    "setecientos": 700,
    "ochocientos": 800,
    "novecientos": 900,
}

_TODAS_PALABRAS_NUM = set(_UNIDADES_ES) | set(_DECENAS_ES) | set(_CENTENAS_ES) | {"mil"}

# Contextos donde un número simple "un"/"una"/"uno" debe interpretarse como número y no artículo
_PALABRAS_CUE_NUMERICO = {
    "eva", "dolor", "escala", "grado", "esi", "categoria", "categoría",
    "nivel", "coma", "punto", "sobre", "de", "con", "por", "cada",
    "temperatura", "fiebre", "saturacion", "saturación", "pulso",
    "presion", "presión", "frecuencia", "hgt", "glicemia", "glucemia",
    "dosis", "mg", "ml", "cc", "ui", "gramo", "gramos", "tableta", "comprimido",
}

# Unidades temporales o clínicas donde "un"/"una" puede ser cantidad pero preferimos preservar artículo en prosa general
_SUSTANTIVOS_POST_ARTICULO = {
    "paciente", "cuadro", "dolor", "poco", "rato", "momento", "dia", "día",
    "semana", "mes", "ano", "año", "hora", "antecedente", "sintoma", "síntoma",
    "episodio", "examen", "suero", "farmaco", "fármaco", "medicamento", "box",
    "golpe", "caida", "caída", "herida", "alergia", "fiebre", "tos", "masa",
    "lesion", "lesión", "fractura", "infeccion", "infección", "receta", "toma",
}

# Frases conversacionales/ambientales que no aportan valor clínico
_PATRONES_MULETILLAS_FRASES = [
    r"\b(?:probando\s+micr[oó]fono|probando\s+uno\s+dos\s+tres|uno\s+dos\s+tres\s+probando)\b",
    r"\b(?:a\s+ver\s+d[eé]jame\s+ver|d[eé]jame\s+ver|esp[eé]rame\s+un\s+segundo|espera\s+un\s+segundo|dame\s+un\s+segundo|un\s+segundito|un\s+segundo)\b",
    r"\b(?:c[oó]mo\s+se\s+llama|este\s+c[oó]mo\s+era|c[oó]mo\s+era|qu[eé]\s+m[aá]s\s+era|qu[eé]\s+m[aá]s)\b",
    r"\b(?:o\s+sea|digamos|como\s+que|ya\s+po|ya\s+pues|eh\s+ya|ah\s+ya|ya\s+mira|mira\s+ac[aá]|bueno\s+ac[aá]|eso\s+ser[ií]a|nada\s+pues|nada\s+m[aá]s\s+por\s+ahora|a\s+ver)\b",
    r"\b(?:hola\s+hola|al[oó]\s+al[oó]|perd[oó]n\s+perd[oó]n)\b",
]

# Alargamientos vocálicos y hesitaciones ("aaaa", "eeeee", "heeee", "haaaa", "ehhh", "mmmm", "emmm", "ajá", "uhhh")
# Preserva preposiciones válidas de 1 letra: "a", "e", "o", "u", "y"
_PATRON_HESITACIONES = re.compile(
    r"(?i)(?:^|(?<=[\s,;:.!?¡¿(—-]))"
    r"(?:"
    r"h+[aá]{2,}h*|h+[eé]{2,}h*|h+[ií]{2,}h*|h+[oó]{2,}h*|h+[uú]{2,}h*|"
    r"[aá]{2,}h*|"
    r"[eé]{2,}h*|"
    r"[ií]{2,}h*|"
    r"[oó]{2,}h*|"
    r"[uú]{2,}h*|"
    r"e+h+|a+h+|o+h+|u+h+|h+e+h+|"
    r"m{2,}h*|h+m+|e+m+|a+m+h+|u+m+|"
    r"este{2,}|estooo+|"
    r"aj[aá]+|uj[uú]m+|mh+m+|pff+|shh+|tss+"
    r")"
    r"(?=$|[\s,;:.!?)\]\"'—-])"
)

# Muletillas sueltas al inicio o rodeadas de comas ("bueno,", "pues,", "entonces,", "mira,", "este,", "listo,", "ya,", "hola,", "aló,")
_PATRON_MULETILLAS_INICIO = re.compile(
    r"(?i)(?:^|(?<=[.!?]\s)|(?<=,\s))"
    r"(?:bueno|pues|este|mira|a\s+ver|oye|oiga|entonces|ya|listo|okay|ok|perd[oó]n|disculpa|hola+|al[oó]+|buenas|diga|d[ií]game)"
    r"(?:,\s+|\s+(?=(?:bueno|pues|este|mira|entonces|listo|ya|hola+|al[oó]+|el|la|los|las|paciente|signos|tiene|presenta|refiere|consulta|viene|presion|presi[oó]n|pa\b|fc\b|fr\b|saturaci[oó]n|temperatura|frecuencia|dolor|diagn[oó]stico|dx|sospecha|se|administrar|solicito|solicitar|instalar|pasar|indicar|toma|receta|cuadro|fiebre|tos|disnea|cefalea)))"
)

# Expresiones típicas de conversaciones o ruido ambiental/operativo de box ajenas a la anamnesis clínica
_PATRONES_RUIDO_AMBIENTAL = [
    r"(?:—|--)\s*[^—\n]{2,80}?(?:foto|c[aá]mara|manguito|ahora|voy\s+a|espera|p[aá]same)[^—\n]{0,40}(?:—|--)",
    r"\b(?:sac[oó]\s+(?:una\s+)?foto(?:\s+de\s+(?:la\s+)?(?:lesi[oó]n|herida|ficha))?(?:\s+ahora)?|tom[oó]\s+(?:una\s+)?foto(?:\s+de\s+(?:la\s+)?(?:lesi[oó]n|herida|ficha))?(?:\s+ahora)?)(?:\s*,?\s*(?:ya|listo))?\b",
    r"\b(?:(?:ya\s+)?s[ií]\s*,?\s*|claro\s*,?\s*|perfecto\s*,?\s*|bueno\s*,?\s*|hola+\s*,?\s*|al[oó]+\s*,?\s*)?(?:se[ñn]or[ao]?|se[ñn]orita|sra\.?|sr\.?|do[ñn]a|don|caballero|joven|disculpe|mamita|jefe)\s*,?\s*(?:no\s+se\s+preocupe(?:\s+de\s+inmediato|\s+enseguida|\s+en\s+seguida|\s+ya\s+voy)?|de\s+inmediato(?:\s+l[oa]\s+atiendo)?|enseguida(?:\s+l[oa]\s+atiendo)?|en\s+seguida(?:\s+l[oa]\s+atiendo)?|(?:deme|esp[ée]reme|d[ée]jeme)(?:\s+un\s+(?:segund(?:o|ito)|moment(?:o|ito)|ratito))?(?:\s+que\s+ya\s+(?:l[oa]\s+)?atiendo)?|tome\s+asiento(?:\s+por\s+favor)?|si[eé]ntese(?:\s+por\s+favor|\s+ac[aá])?|pase\s+(?:adelante|por\s+ac[aá])|espere(?:\s+(?:afuera|aqu[ií]|un\s+(?:poco|momento|momentito|segundo|segundito|ratito)))?)(?:\s+(?:de\s+inmediato|enseguida|en\s+seguida|por\s+favor))?\b",
    r"\b(?:(?:s[ií]\s*,?\s*)?al[oó]+(?:\s*,?\s*(?:s[ií]|d[ií]game|diga|qui[eé]n\s+habla|buenas?))?|hola+(?:\s*,?\s*(?:c[oó]mo\s+est[aá]s?|qu[eé]\s+tal|buen(?:os|as)\s+(?:d[ií]as|tardes|noches)|buen\s+d[ií]a|buenas?|doctor[a]?|doc|se[ñn]or[ao]?|caballero))?|qu[eé]\s+tal|buen\s+d[ií]a|buen(?:os|as)\s+(?:d[ií]as|tardes|noches)(?:\s+doctor[a]?)?|buenas\s*,|hasta\s+luego|nos\s+vemos|chao+|adi[oó]s|muchas\s+gracias|gracias\s+doctor[a]?|ya\s+voy(?:\s+llegando)?)\b",
    r"\b(?:s[ií]\s*,?\s*)?(?:esto|eso)\s+(?:puede\s+ser|podr[ií]a\s+ser|ser[ií]a|no\s+funciona|s[ií]\s+funciona|no\s+va|s[ií]\s+va)(?:\s+otro)?\b",
    r"\b(?:yo\s+creo\s+que\s+(?:s[ií]|no)\s+(?:puede\s+ser|funciona)(?:\s+otro)?|no\s+entiendo\s+por\s*qu[eé]\s+(?:s[ií]|no)\s+funciona(?:\s+(?:aqu[ií]|ac[aá]|el\s+otro))?(?:\s+pero\s+no\s+funciona(?:\s+(?:el\s+otro|aqu[ií]|ac[aá]))?)?|por\s+qu[eé]\s+(?:s[ií]|no)\s+funciona\s+(?:aqu[ií]|ac[aá]|esto|eso))\b",
    r"\b(?:huev[oó]n|we[oó]n|weon|wn|conchetumare|ctm|chucha|cachai)\b",
    r"\b(?:oye\s*,?\s*)?(?:p[aá]same\s+(?:el|la|los|las|un|una)\s+[a-záéíóúüñ]+(?:\s+(?!por\s+favor\b|porfa\b|cierra\b|abre\b|apaga\b|baja\b|presi[oó]n\b|signos\b|pa\b|fc\b|fr\b|listo\b|ya\b)[a-záéíóúüñ]+)?(?:\s+(?:por\s+favor|porfa))?|tr[aá]eme\s+(?:un|una|el|la)\s+[a-záéíóúüñ]+(?:\s+(?!por\s+favor\b|porfa\b|cierra\b|abre\b|apaga\b|baja\b|presi[oó]n\b|signos\b|pa\b|fc\b|fr\b|listo\b|ya\b)[a-záéíóúüñ]+)?(?:\s+(?:por\s+favor|porfa))?|cierra\s+la\s+puerta(?:\s+(?:por\s+favor|porfa))?|abre\s+la\s+(?:puerta|ventana)(?:\s+(?:por\s+favor|porfa))?|apaga\s+la\s+(?:tele|televisi[oó]n|luz|radio|m[uú]sica)(?:\s+(?:por\s+favor|porfa))?|baja\s+el\s+volumen(?:\s+(?:por\s+favor|porfa))?)\b",
    r"\b(?:qu[eé]\s+hora\s+es|tienes\s+hora|d[oó]nde\s+(?:dejaste|est[aá])\s+(?:mi|el|la)\s+(?:caf[eé]|celular|tel[eé]fono|llave|llaves|mochila|bolso|l[aá]piz|chaqueta))\b",
    r"\b(?:vamos\s+a\s+(?:almorzar|comer|tomar\s+caf[eé]|tomar\s+once)|me\s+voy\s+a\s+(?:almorzar|comer|la\s+casa)|qu[eé]\s+vamos\s+a\s+(?:almorzar|comer)|compra\s+(?:pan|leche|bebida)|tengo\s+hambre)\b",
    r"\b(?:contesta\s+el\s+(?:tel[eé]fono|celular)|me\s+est[aá]n\s+llamando|al[oó]\s+(?:qui[eé]n\s+habla|dime|s[ií])|te\s+llamo\s+(?:despu[eé]s|luego|m[aá]s\s+tarde)|corta\s+el\s+tel[eé]fono)\b",
    r"\b(?:est[aá]\s+lloviendo|hace\s+mucho\s+(?:fr[ií]o|calor)\s+afuera|viste\s+el\s+partido|qui[eé]n\s+gan[oó]\s+el\s+partido|qu[eé]\s+tr[aá]fico|pagar\s+la\s+cuenta\s+de\s+la\s+(?:luz|agua|internet))\b",
    r"\b(?:c[oó]rrete\s+un\s+poco|mueve\s+la\s+silla|silencio\s+por\s+favor|c[aá]llate|c[aá]llense|deja\s+de\s+(?:saltar|gritar|molestar|jugar)|estoy\s+grabando|estoy\s+dictando|no\s+me\s+interrumpas)\b",
    r"\b(?:oye\s+[a-záéíóúüñ]+(?:\s+p[aá]same|\s+ven|\s+mira|\s+espera|\s+dile)|\b(?:ja){2,}|jaja+|jeje+)\b",
]

# Vocabulario de señal clínica positiva: si una cláusula contiene alguno, tiene relevancia clínica
_PATRON_SENAL_CLINICA = re.compile(
    r"(?i)\b(?:"
    r"paciente|var[oó]n|mujer|hombre|niñ[oa]|lactante|adulto|ancian[oa]|gestante|embaraz\w*|"
    r"a[ñn]os?|meses|d[ií]as?|horas?|semanas?|evoluci[oó]n|inicio|desde\s+hace|comenz[oó]|empez[oó]|"
    r"consulta|ingresa|acude|presenta|refiere|relata|manifiesta|niega|antecedentes?|m[oó]rbid\w*|quir[uú]rgic\w*|"
    r"alergi\w*|al[eé]rgic\w*|cr[oó]nic\w*|hipertens\w*|diabet\w*|asm[aá]\w*|epoc|hipotiroid\w*|cardiopat\w*|epilep\w*|"
    r"dolor\w*|duele|molestia|ardor|picaz[oó]n|prurito|fiebre|febril|afebril|escalofr[ií]os?|calosfr[ií]os?|"
    r"tos|expectoraci[oó]n|disnea|ahogo|falta\s+de\s+aire|sibilancias?|congesti[oó]n|odinofagia|irritaci[oó]n|"
    r"n[aá]useas?|v[oó]mit\w*|diarrea|estre[ñn]imiento|acidez|reflujo|pirosis|distensi[oó]n|"
    r"cefalea|mareo\w*|v[eé]rtigo|s[ií]ncope|desmayo|convulsi[oó]n|parestesia|debilidad|palpitaciones|"
    r"hemorrag\w*|sangrad\w*|hematoma|equimosis|herida|corte|laceraci[oó]n|quemadura|fractura|esguince|luxaci[oó]n|golpe|ca[ií]da|trauma\w*|"
    r"edema|hinchaz[oó]n|eritema|exantema|rash|lesi[oó]n|masa|tumoraci[oó]n|inflamaci[oó]n|infecci[oó]n|absceso|"
    r"disuria|poliuria|hematuria|orina|micci[oó]n|secreci[oó]n|flujo|"
    r"cabeza|cuello|garganta|far[ií]ng\w*|am[ií]gdal\w*|o[ií]do|otitis|ojo|ocular|nariz|senos|t[oó]rax|pecho|pulm[oó]n\w*|coraz[oó]n|"
    r"abdomen|abdominal|est[oó]mago|epigastrio|hipocondrio|fosa\s+il[ií]aca|flanco|lumbar|espalda|columna|cervical|"
    r"brazo|hombro|codo|mu[ñn]eca|mano|dedo|cadera|muslo|rodilla|pierna|tobillo|pie|piel|mucosa|"
    r"presi[oó]n|tensi[oó]n|pa|fc|fr|frecuencia|pulso|latidos|respiraciones|temperatura|temp|t°|saturaci[oó]n|satura\w*|sato2|spo2|oximetr[ií]a|ox[ií]geno|eva|hgt|glicemia|glucemia|hemoglucotest|"
    r"mmhg|lpm|rpm|mg/dl|grados?|°c|%|taquicard\w*|bradicard\w*|taquipne\w*|hipotens\w*|desatur\w*|normotens\w*|eupneic\w*|l[uú]cid\w*|orientad\w*|glasgow|"
    r"categor[ií]a|categorizaci[oó]n|esi|triage|c[1-5]|prioridad|box|urgencia|alta|observaci[oó]n|hospitaliz\w*|deriv\w*|"
    r"diagn[oó]stic\w*|dx|sospecha|descartar|probable|impresi[oó]n|cuadro|s[ií]ndrome|"
    r"faringoamigdal\w*|amigdalitis|faringitis|bronquitis|neumon[ií]a|apendicitis|colecistitis|gastroenteritis|cistitis|pielonefritis|itu|celulitis|migra[ñn]a|infarto|angina|acv|lumbago|lumbalgia|crisis|"
    r"examen\w*|laboratorio|hemograma|pcr|perfil|electrolitos|orina\s+completa|urocultivo|troponina|d[ií]mero|rx|radiograf[ií]a|ecograf[ií]a|eco|tac|esc[aá]ner|scanner|resonancia|ecg|electrocardiograma|hisopado|test\s+r[aá]pido|muestra|"
    r"administrar|indico|indica|indicar|indicaciones|solicito|solicitar|tomar|toma\s+de|instalar|pasar\s+(?:suero|soluci[oó]n|bolo|f[aá]rmaco|medicamento|analg[eé]sico|ev|iv|\d+\s*ml)|v[ií]a\s+venosa|vvp|sng|foley|suero|fisiol[oó]gico|nebulizaci[oó]n|ox[ií]geno|curaci[oó]n|sutura|inmoviliz\w*|yeso|receta|f[aá]rmaco|medicamento|dosis|comprimid\w*|c[aá]psula\w*|gotas|jarabe|ampolla|mg|ml|gr|ui|ev|vo|im|sc|control|reposo|r[eé]gimen|hidrataci[oó]n|sos|cada\s+\d+|por\s+\d+|c/\d+|vigil|consciente|estable|grave|cr[ií]tic\w*|"
    r"paracetamol|ibuprofeno|ketorolaco|ketoprofeno|diclofenaco|metamizol|dipirona|tramadol|morfina|omeprazol|ondansetr[oó]n|metoclopramida|viadil|pargeverina|amoxicilina|azitromicina|ceftriaxona|ciprofloxacino|nitrofuranto[ií]na|prednisona|hidrocortisona|dexametasona|salbutamol|ipratropio|clorfenamina|loratadina|adrenalina|aspirina|losart[aá]n|enalapril|amlodipino|metformina|insulina|captopril|furosemida|heparina|atorvastatina|clonazepam|diazepam"
    r")\b"
)

SYSTEM_PROMPT_FILTRO_ANAMNESIS = """Eres un asistente de limpieza de dictado clínico hospitalario en español (Chile).
Tu ÚNICA tarea es limpiar una transcripción bruta de micrófono para dejar exclusivamente la información clínica válida.
REGLAS ESTRICTAS:
1. ELIMINA todas las muletillas y hesitaciones ("aaaa", "eeee", "ehhh", "mmm", "este", "o sea", "bueno", "ya po", "digamos", tartamudeos).
2. ELIMINA todo ruido de fondo, saludos, interrupciones o conversaciones colaterales que NO correspondan a la anamnesis, examen físico, signos vitales, antecedentes, diagnósticos, exámenes, procedimientos, fármacos o indicaciones médicas del paciente (por ejemplo: pedir café, hablar con terceros, comentar el clima/partidos/teléfono/puertas/sillas/hora/almuerzo).
3. CORRIGE errores fonéticos evidentes del reconocimiento de voz en términos clínicos (por ejemplo: "Creo que van a ser respiratoria de 24" -> "frecuencia respiratoria de 24", "antecede de asma" -> "antecedente de asma", "132,84 de mercurio" -> "PA 132/84 mmHg", "T°38,4 C° C°" -> "T° 38.4 °C").
4. CONSERVA íntegra y fielmente toda información clínica real sin inventar ni cambiar datos clínicos válidos (edad, sexo, síntomas, signos vitales, alergias, patologías crónicas, fármacos, exámenes, diagnósticos e indicaciones).
5. Devuelve ÚNICAMENTE JSON válido con el esquema:
{"texto_clinico_limpio": "string", "fragmentos_ruido_descartados": ["string"]}"""


def reparar_autocorrecciones_habladas(texto: str) -> str:
    """
    Resuelve autocorrecciones naturales del clínico durante el dictado:
    - Signos vitales: 'presión 145 con... no, perdón, 148 con 92' -> 'presión 148 con 92'
    - Sexo/género: 'paciente femenina no perdón masculino' -> 'paciente masculino'
    - Edad: '45 años no perdón 54 años' -> '54 años'
    - Reinicio de frase abortada: 'tiene signos vitales con 1 perdón tiene signos vitales de' -> 'tiene signos vitales de'
    Conserva únicamente el dato final corregido y descarta el intento abortado.
    """
    if not texto:
        return ""
    res = texto

    # 1. Reinicio de cláusula abortada donde el clínico repite el mismo encabezado tras 'perdón'
    res = re.sub(
        r"(?i)\b((?:tiene\s+)?signos\s+vitales|presi[oó]n(?:\s+art[ei]ri?al)?|frecuencia\s+(?:card[ií]aca|respiratoria)|temperatura|saturaci[oó]n|consulta|paciente)\b"
        r"[^.,;\n]{0,28}?\b(?:no\s*,?\s*)?(?:perd[oó]n|disculpa|rectifico|mejor\s+dicho)\s*[,:\-—]?\s*(?=\1\b)",
        "",
        res,
    )

    # 2. Autocorrección de sexo/género del paciente ('paciente femenina no perdón masculino')
    res = re.sub(
        r"(?i)\b(femenin[oa]|mujer|masculin[oa]|hombre|var[oó]n|niñ[oa])\b"
        r"\s*(?:\.{2,3}|,|;|—|-|\s)*\s*"
        r"(?:no\s*,?\s*(?:perd[oó]n|disculpa|mejor|quise\s+decir|es)?|perd[oó]n|disculpa|rectifico|mejor\s+dicho)"
        r"\s*[,:\-—]?\s*"
        r"\b(femenin[oa]|mujer|masculin[oa]|hombre|var[oó]n|niñ[oa])\b",
        r"\2",
        res,
    )

    # 3. Autocorrección de edad ('45 años, no perdón, 54 años')
    res = re.sub(
        r"(?i)\b\d{1,3}\s*(?:a[ñn]os?)?\s*(?:\.{2,3}|,|;|—|-|\s)*\s*"
        r"(?:no\s*,?\s*(?:perd[oó]n|disculpa|son|tiene)?|perd[oó]n|disculpa|rectifico)"
        r"\s*[,:\-—]?\s*(\d{1,3}\s*a[ñn]os?)\b",
        r"\1",
        res,
    )

    # 4. Autocorrección de cifras de signos vitales
    res = re.sub(
        r"(?i)\b("
        r"presi[oó]n(?:\s+art[ei]ri?al)?|tensi[oó]n(?:\s+arterial)?|p\.?\s*/?\s*a\.?|"
        r"frecuencia\s+card[ií]aca|f\.?\s*c\.?|pulso|"
        r"frecuencia\s+respiratoria|respiratoria|f\.?\s*r\.?|"
        r"temperatura(?:\s+axilar|\s+corporal)?|temp\.?|t\s*°|"
        r"saturaci[oó]n(?:\s+de\s+ox[ií]geno)?|satura(?:ndo)?|sat\s*o2|spo2|"
        r"eva|uneva|hgt|hemoglucotest|glicemia"
        r")\s*(?:de|en|es\s+de|:)?\s*"
        r"\d{1,3}(?:[.,]\d{1,3})?(?:\s*(?:con|sobre|/|por)\s*(?:\d{1,3})?)?"
        r"\s*(?:\.{2,3}|,|;|—|-|\s)*\s*"
        r"(?:no\s*,?\s*(?:perd[oó]n|disculpa|mejor|quise\s+decir|son|es)?|perd[oó]n|disculpa|rectifico|correcci[oó]n|mejor\s+dicho)"
        r"\s*[,:\-—]?\s*"
        r"(\d{1,3}(?:[.,]\d{1,3})?(?:\s*(?:con|sobre|/|por)\s*\d{1,3})?)",
        r"\1 \2",
        res,
    )
    return res


def reparar_errores_foneticos_asr_clinico(texto: str) -> str:
    """
    Repara artefactos típicos de reconocimiento de voz en español (Web Speech API)
    en dictados clínicos sin alterar ni inventar datos del paciente:
    - 'Creo que van a ser respiratoria de 24' -> 'frecuencia respiratoria de 24'
    - 'presion arterial de 132,84 de mercurio' -> 'presión arterial de 132/84 mmHg'
    - 'T°38,4 C° C°' -> 'T° 38.4 °C'
    - 'antecede de asma' -> 'antecedente de asma'
    - 'disnea progresiva y productiva' -> 'disnea progresiva y tos productiva'
    """
    if not texto:
        return ""
    res = texto

    # 1. Confusiones fonéticas conocidas de Web Speech API en español clínico
    reemplazos = [
        (r"(?i)\bpresi[oó]n\s+(?:artirial|arteria|arteral|aterial)\b", "presión arterial"),
        (r"(?i)\bsigno\s+vitales\b", "signos vitales"),
        (r"(?i)\bcreo\s+que\s+(?:van\s+a\s+ser|va\s+a\s+ser|iba\s+a\s+ser)\s+respiratoria\b", "frecuencia respiratoria"),
        (r"(?i)\b(?:frecuencias|presencia|secuencia)\s+respiratoria\b", "frecuencia respiratoria"),
        (r"(?i)\b(?:frecuencias|presencia|secuencia)\s+card[ií]aca\b", "frecuencia cardíaca"),
        (r"(?i)\b(?:facturaci[oó]n|fracturaci[oó]n|satirizaci[oó]n)\s+(?:de\s+)?(?:ox[ií]geno|o\s*2)\b", "saturación de oxígeno"),
        (r"(?i)\bsat\s*[o0]\s*(?:2|dos)\b", "SatO2"),
        (r"(?i)\bsato\s*(?:2|dos)\b", "SatO2"),
        (r"(?i)\bsp\s*[o0]\s*(?:2|dos)\b", "SpO2"),
        (r"(?i)\bsaturaci[oó]n\s+(?:de\s+)?[o0]\s*(?:2|dos)\b", "saturación de oxígeno"),
        (r"(?i)\b(?:un\s*eva|una\s*eva|uneva|unaeva|un\s+eba|eba)\b(?=\s*(?:de|en|:)?\s*\d{1,2}\b)", "EVA"),
        (r"(?i)\b(?:es\s+su\s+)?usaria\s+de\b", "usuaria de"),
        (r"(?i)\b(?:es\s+su\s+)?usario\s+de\b", "usuario de"),
        (r"(?i)\balergias?\s+conocidad(?:es)?\b", "alergias conocidas"),
        (r"(?i)\bantecede\s+(?:de|por)\b", "antecedente de"),
        (r"(?i)\bdisnea\s+progresiva\s+y\s+productiva\b", "disnea progresiva y tos productiva"),
        (r"(?i)\bmil[ií]metros\s+de\s+mercurio\b", "mmHg"),
        (r"(?i)\b(?<=[\d])\s+de\s+mercurio\b", " mmHg"),
        (r"(?i)\bt\s*°\s*(\d{2})", r"T° \1"),
    ]
    for pat, repl in reemplazos:
        res = re.sub(pat, repl, res)

    # 1b. Artefacto ASR español de centenas en FC ('52' -> '502', '64' -> '604', '88' -> '808'):
    #     301..909 lpm es fisiológicamente imposible en humanos (>250 lpm) y corresponde a decena+0+unidad.
    res = re.sub(
        r"(?i)\b(frecuencia\s+card[ií]aca|f\.?\s*c\.?|pulso)\s*(?:de|en|a|con|es\s+de|:)?\s*([3-9])0([1-9])\b",
        r"\1 de \2\3",
        res,
    )

    # 1c. Si ASR repitió 'frecuencia cardíaca' dos veces seguidas en lugar de 'frecuencia respiratoria'
    #     (ej. 'frecuencia cardíaca de 52 latidos por minuto una frecuencia cardíaca de 18') y no hay FR explícita:
    if not re.search(r"(?i)\b(?:respiratoria|f\.?\s*r\.?|rpm|respiraciones)\b", res):
        def _reparar_segunda_fc_como_fr(m: re.Match) -> str:
            fc1 = int(m.group(2))
            fr2 = int(m.group(4))
            if 35 <= fc1 <= 220 and 8 <= fr2 <= 35:
                return f"{m.group(1)}{m.group(2)}{m.group(3)}frecuencia respiratoria de {fr2}"
            return m.group(0)

        res = re.sub(
            r"(?i)(\bfrecuencia\s+card[ií]aca\s*(?:de|en|a|con|:)?\s*)(\d{2,3})(\s*(?:lpm|latidos(?:\s+por\s+minuto)?|por\s+minuto)?\s*(?:,\s*|\s+)(?:una?\s+)?)frecuencia\s+card[ií]aca\s*(?:de|en|a|con|:)?\s*(\d{1,2})\b(?!\s*(?:lpm|latidos))",
            _reparar_segunda_fc_como_fr,
            res,
        )

    # 2. Presión arterial transcrita con coma o punto decimal ("132,84", "presión arterial de 88.54")
    def _reemplazar_pa_coma(m: re.Match) -> str:
        pref = m.group(1)
        sis, dia = int(m.group(2)), int(m.group(3))
        if 50 <= sis <= 280 and 25 <= dia <= 180 and sis > dia:
            return f"{pref} {sis}/{dia}"
        return m.group(0)

    res = re.sub(
        r"(?i)\b(presi[oó]n(?:\s+arterial)?|tensi[oó]n(?:\s+arterial)?|p\.?\s*/?\s*a\.?)\s*(?:de|en|con|es\s+de|:)?\s*(\d{2,3})\s*[,.]\s*(\d{2,3})\b",
        _reemplazar_pa_coma,
        res,
    )
    res = re.sub(
        r"(?i)\b(\d{2,3})\s*[,.]\s*(\d{2,3})\s*(?:mm\s*hg|mmhg|de\s+mercurio)\b",
        lambda m: (
            f"{m.group(1)}/{m.group(2)} mmHg"
            if (50 <= int(m.group(1)) <= 280 and 25 <= int(m.group(2)) <= 180 and int(m.group(1)) > int(m.group(2)))
            else m.group(0)
        ),
        res,
    )

    # 3. Temperatura con coma decimal española ("38,4" -> "38.4") y unidades "C°" / "C° C°" / "°C °C"
    res = re.sub(
        r"(?i)(\b(?:3[2-9]|4[0-3]))\s*,\s*(\d{1,2})\b(?=\s*(?:°\s*c|c\s*°|grados?|\b|$|[,.;]))",
        r"\1.\2",
        res,
    )
    # Normalizar "C°" invertido y colapsar duplicaciones ("C° C°", "°C °C", "°C C°")
    res = re.sub(r"(?i)\b(\d{2}(?:\.\d{1,2})?)\s*(?:(?:°\s*c|c\s*°)(?:\s*(?:°\s*c|c\s*°))*)", r"\1 °C", res)
    res = re.sub(r"(?i)(?:°\s*c|c\s*°)(?:\s+(?:°\s*c|c\s*°))+", "°C", res)

    # 4. Normalizar "de mercurio" remanente tras presión "132/84 de mercurio" -> "132/84 mmHg"
    res = re.sub(r"(?i)\b(\d{2,3}/\d{2,3})\s+(?:mil[ií]metros\s+)?de\s+mercurio\b", r"\1 mmHg", res)

    # 5. Colapsar unidades repetidas
    res = re.sub(r"(?i)\bmmHg(?:\s+mmHg)+\b", "mmHg", res)
    res = re.sub(r"%\s*%", "%", res)
    return res


def _quitar_tildes(txt: str) -> str:
    norm = unicodedata.normalize("NFKD", txt)
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def _parsear_secuencia_num_es(palabras: List[str]) -> Optional[int]:
    """Convierte una secuencia corta de palabras numéricas españolas (0..9999) a entero."""
    if not palabras:
        return None
    tokens = [_quitar_tildes(p.lower()) for p in palabras if p]
    if not tokens:
        return None

    total = 0
    actual = 0
    i = 0
    consumidos = 0
    while i < len(tokens):
        t = tokens[i]
        if t == "y":
            if i == 0 or i == len(tokens) - 1:
                return None
            i += 1
            continue
        if t == "mil":
            if actual == 0:
                actual = 1
            total += actual * 1000
            actual = 0
            consumidos += 1
        elif t in _CENTENAS_ES:
            actual += _CENTENAS_ES[t]
            consumidos += 1
        elif t in _DECENAS_ES:
            actual += _DECENAS_ES[t]
            consumidos += 1
        elif t in _UNIDADES_ES:
            actual += _UNIDADES_ES[t]
            consumidos += 1
        else:
            return None
        i += 1
    if consumidos == 0:
        return None
    return total + actual


def convertir_numeros_hablados_es(texto: str) -> str:
    """
    Convierte números hablados en español a dígitos en contexto clínico:
    - 'ciento veinte sobre ochenta' -> '120/80'
    - 'treinta y ocho coma cinco' -> '38.5'
    - 'noventa y cuatro por ciento' -> '94%'
    Preserva artículos naturales como 'un paciente', 'una hora', 'un dolor'.
    """
    if not texto:
        return ""

    # Proteger "por ciento" ANTES de convertir la palabra "ciento" en 100
    texto = re.sub(r"(?i)\bpor\s+ciento\b", "%", texto)

    # Tokenizar conservando separadores
    partes = re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]+|[^A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]+", texto)
    out: List[str] = []
    n = len(partes)
    i = 0

    def _prev_word(idx_out: List[str]) -> str:
        for tok in reversed(idx_out):
            if re.match(r"^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]+$", tok):
                return _quitar_tildes(tok.lower())
        return ""

    def _next_word(pos: int) -> str:
        for j in range(pos, n):
            if re.match(r"^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]+$", partes[j]):
                return _quitar_tildes(partes[j].lower())
        return ""

    while i < n:
        tok = partes[i]
        tok_low = _quitar_tildes(tok.lower())

        if tok_low in _TODAS_PALABRAS_NUM:
            # Recolectar secuencia contigua de palabras numéricas (permitiendo 'y' entre decena y unidad)
            seq_words = [tok]
            seq_end = i + 1
            j = i + 1
            while j + 1 < n:
                sep = partes[j]
                nxt = partes[j + 1]
                nxt_low = _quitar_tildes(nxt.lower())
                if not re.fullmatch(r"\s+", sep):
                    break
                if nxt_low in _TODAS_PALABRAS_NUM:
                    # Evitar fusionar dos números independientes de presión arterial como "ciento veinte ochenta"
                    prev_seq_low = _quitar_tildes(seq_words[-1].lower())
                    val_parcial = _parsear_secuencia_num_es(seq_words)
                    if val_parcial is not None and val_parcial >= 60 and nxt_low in (_DECENAS_ES.keys() | _CENTENAS_ES.keys()):
                        # Ej. "ciento veinte ochenta" -> dos números separados ("120 80")
                        if prev_seq_low not in _CENTENAS_ES:
                            break
                    if prev_seq_low in _UNIDADES_ES and nxt_low in _UNIDADES_ES:
                        break
                    if prev_seq_low in _DECENAS_ES and nxt_low in _DECENAS_ES:
                        break
                    seq_words.append(nxt)
                    seq_end = j + 2
                    j += 2
                elif nxt_low == "y" and j + 3 < n and re.fullmatch(r"\s+", partes[j + 2]):
                    after_y = _quitar_tildes(partes[j + 3].lower())
                    prev_seq_low = _quitar_tildes(seq_words[-1].lower())
                    if prev_seq_low in _DECENAS_ES and after_y in _UNIDADES_ES and _UNIDADES_ES[after_y] in range(1, 10):
                        seq_words.extend([nxt, partes[j + 3]])
                        seq_end = j + 4
                        j += 4
                    else:
                        break
                else:
                    break

            # Si es una sola palabra "un" / "una" / "uno", evitar romper artículos naturales
            if len(seq_words) == 1 and tok_low in ("un", "una", "uno"):
                prev_w = _prev_word(out)
                next_w = _next_word(seq_end)
                es_contexto_num = (
                    prev_w in _PALABRAS_CUE_NUMERICO
                    or next_w in ("coma", "punto", "sobre", "de", "por", "mg", "ml", "g", "cc", "ui", "litro", "litros", "porciento")
                )
                if next_w in _SUSTANTIVOS_POST_ARTICULO or not es_contexto_num:
                    out.append(tok)
                    i += 1
                    continue

            val = _parsear_secuencia_num_es(seq_words)
            if val is not None:
                out.append(str(val))
                i = seq_end
                continue

        out.append(tok)
        i += 1

    res = "".join(out)

    # Decimales hablados: "38 coma 5" / "38 punto 4" -> "38.5" / "38.4"
    res = re.sub(r"\b(\d{1,3})\s+(?:coma|punto)\s+(\d{1,2})\b", r"\1.\2", res, flags=re.IGNORECASE)
    # Porcentajes hablados: "94 %" o "94 por ciento" -> "94%"
    res = re.sub(r"\b(\d{1,3}(?:\.\d+)?)\s*(?:%|por\s*ciento)\b", r"\1%", res, flags=re.IGNORECASE)
    # Fracciones habladas de dolor o presión: "8 de 10" / "8 sobre 10" -> "8/10" (en EVA) o "120 sobre 80" -> "120/80"
    res = re.sub(
        r"\b(1?\d\d|2\d\d|[6-9]\d)\s+(?:sobre|partido\s+en|partido\s+por|con|por)\s+([3-9]\d|1[0-7]\d)\b",
        r"\1/\2",
        res,
        flags=re.IGNORECASE,
    )
    res = re.sub(
        r"(?i)\b(eva(?:\s+del?\s+dolor)?|dolor(?:\s+eva)?|escala(?:\s+visual)?(?:\s+del?)?\s+dolor)\s*(?:de|en|nivel|de\s+intensidad)?\s*(\d{1,2})\s*(?:de|sobre)\s*10\b",
        r"\1 \2/10",
        res,
    )
    return res


def filtrar_muletillas_y_ruido_texto(texto: str) -> Tuple[str, int]:
    """
    Elimina muletillas, vocales alargadas ('aaaa', 'eeee', 'ehhh', 'mmmm'),
    frases de relleno conversacional y tartamudeos repetitivos preservando
    todo el contenido clínico relevante.
    """
    if not texto or not texto.strip():
        return "", 0

    limpio = texto.strip()
    eliminadas = 0

    # 1. Frases conversacionales/ambientales
    for pat in _PATRONES_MULETILLAS_FRASES:
        limpio, n_sub = re.subn(pat, " ", limpio, flags=re.IGNORECASE)
        eliminadas += n_sub

    # 2. Alargamientos vocálicos y hesitaciones ("aaaa", "eeee", "ehh", "mmm")
    limpio, n_hes = _PATRON_HESITACIONES.subn(" ", limpio)
    eliminadas += n_hes

    # Compactar espacios antes de evaluar muletillas de inicio de oración
    limpio = re.sub(r"[ \t]{2,}", " ", limpio).strip()

    # 3. Muletillas aisladas al inicio de oración o tras coma
    for _ in range(2):
        limpio, n_ini = _PATRON_MULETILLAS_INICIO.subn(" ", limpio)
        eliminadas += n_ini
        limpio = re.sub(r"[ \t]{2,}", " ", limpio).strip()
        if n_ini == 0:
            break

    # 4. Repeticiones por tartamudeo ("dolor dolor", "tiene tiene fiebre")
    for _ in range(3):
        limpio, n_dup = re.subn(
            r"(?i)\b([a-záéíóúüñ]{2,})(?:\s+|,\s*)\1\b",
            r"\1",
            limpio,
        )
        if n_dup == 0:
            break
        eliminadas += n_dup

    # 5. Puntuación hablada explícita (cuidando no romper "coma" decimal que ya se maneja antes/después)
    limpio = re.sub(r"(?i)\bpunto\s+y\s+aparte\b", ".\n", limpio)
    limpio = re.sub(r"(?i)\bpunto\s+seguido\b", ". ", limpio)
    limpio = re.sub(r"(?i)\bdos\s+puntos\b", ": ", limpio)

    # Limpieza de puntuación residual tras eliminar muletillas y puntos suspensivos
    limpio = re.sub(r"\.{2,}", ". ", limpio)
    limpio = re.sub(r"\s+([,.;:])", r"\1", limpio)
    limpio = re.sub(r"\.\s*,", ". ", limpio)
    limpio = re.sub(r",\s*\.", ".", limpio)
    limpio = re.sub(r"([,.;:])\1+", r"\1", limpio)
    limpio = re.sub(r"^[\s,.;:\-—]+", "", limpio)
    limpio = re.sub(r"[ \t]{2,}", " ", limpio)
    limpio = re.sub(r"\n{3,}", "\n\n", limpio).strip()

    return limpio, eliminadas


def extraer_signos_vitales_de_voz(texto: str) -> Tuple[Dict[str, str], Optional[str]]:
    """
    Extrae signos vitales estructurados (PA, FC, FR, T, SatO2, EVA, HGT) y
    categoría ESI opcional desde el texto hablado ya convertido a dígitos.
    """
    signos: Dict[str, str] = {}
    categoria_esi: Optional[str] = None
    if not texto:
        return signos, categoria_esi

    # 1. Presión Arterial (PA): 50-280 / 25-180 (acepta "/", "-", ",", "." y espacio)
    for m_pa in re.finditer(
        r"(?i)\b(?:presi[oó]n(?:\s+arterial)?|tensi[oó]n(?:\s+arterial)?|p\.?\s*/?\s*a\.?|hipertens\w*\s+con)\s*"
        r"(?:de|en|con|es\s+de|:)?\s*(\d{2,3})\s*(?:/|-|,|\.|\s+)\s*(\d{2,3})\b",
        texto,
    ):
        sis, dia = int(m_pa.group(1)), int(m_pa.group(2))
        if 50 <= sis <= 280 and 25 <= dia <= 180 and sis > dia:
            signos["PA"] = f"{sis}/{dia}"
            break
    if "PA" not in signos:
        for m_pa in re.finditer(r"(?i)\b(\d{2,3})\s*(?:/|,|\.)\s*(\d{2,3})\s*(?:mm\s*hg|mmhg|(?:mil[ií]metros\s+)?de\s+mercurio)\b", texto):
            sis, dia = int(m_pa.group(1)), int(m_pa.group(2))
            if 50 <= sis <= 280 and 25 <= dia <= 180 and sis > dia:
                signos["PA"] = f"{sis}/{dia}"
                break

    # 2. Frecuencia Cardíaca (FC): 25-250 lpm (usa finditer para no abortar si hay cifra espuria previa;
    #    excluye "oximetría de pulso 95%" para no confundir SatO2 con pulso cardíaco)
    for m_fc in re.finditer(
        r"(?i)(?:(?<!oximetr[ií]a\sde\s)\bpulso(?:\s+radial|\s+card[ií]aco)?|"
        r"\b(?:frecuencia\s+card[ií]aca|f\.?\s*c\.?|latidos|"
        r"taquic[aá]rdic\w*(?:\s+a|\s+de|\s+con)?|bradic[aá]rdic\w*(?:\s+a|\s+de|\s+con)?))\s*"
        r"(?:de|en|a|con|es\s+de|:)?\s*(\d{2,3})\b(?!\s*(?:%|por\s*ciento))(?:\s*(?:lpm|latidos(?:\s+por\s+minuto)?|por\s+minuto))?",
        texto,
    ):
        fc_val = int(m_fc.group(1))
        if 25 <= fc_val <= 250:
            signos["FC"] = f"{fc_val} lpm"
            break
    if "FC" not in signos:
        for m_fc in re.finditer(r"(?i)\b(\d{2,3})\s*(?:lpm|latidos\s+por\s+minuto)\b", texto):
            fc_val = int(m_fc.group(1))
            if 25 <= fc_val <= 250:
                signos["FC"] = f"{fc_val} lpm"
                break

    # 3. Frecuencia Respiratoria (FR): 6-70 rpm
    for m_fr in re.finditer(
        r"(?i)\b(?:frecuencia\s+respiratoria|respiratoria|f\.?\s*r\.?|respiraciones|taquipne\w*(?:\s+a|\s+de|\s+con)?)\s*"
        r"(?:de|en|a|con|es\s+de|:)?\s*(\d{1,2})\b(?:\s*(?:rpm|respiraciones(?:\s+por\s+minuto)?|por\s+minuto))?",
        texto,
    ):
        fr_val = int(m_fr.group(1))
        if 6 <= fr_val <= 70:
            signos["FR"] = f"{fr_val} rpm"
            break
    if "FR" not in signos:
        for m_fr in re.finditer(r"(?i)\b(\d{1,2})\s*(?:rpm|respiraciones\s+por\s+minuto)\b", texto):
            fr_val = int(m_fr.group(1))
            if 6 <= fr_val <= 70:
                signos["FR"] = f"{fr_val} rpm"
                break

    # 4. Temperatura (T°): 32.0 - 43.0 °C (acepta punto y coma decimal, °C, C° y grados Celsius)
    m_temp = re.search(
        r"(?i)\b(?:temperatura(?:\s+axilar|\s+corporal|\s+de)?|temp\.?|t\s*°|fiebre\s+de|febril(?:\s+de|\s+con)?|afebril(?:\s+de|\s+con)?)\s*"
        r"(?:de|en|con|es\s+de|:)?\s*(\d{2}(?:[.,]\d{1,2})?)\b(?:\s*(?:°\s*c|c\s*°|grados?(?:\s+cent[ií]grados?|\s+celsius)?))?",
        texto,
    )
    if not m_temp:
        m_temp = re.search(r"(?i)\b(\d{2}(?:[.,]\d{1,2})?)\s*(?:°\s*c|c\s*°|grados?(?:\s+cent[ií]grados?|\s+celsius)?)\b", texto)
    if m_temp:
        try:
            raw_t = m_temp.group(1).replace(",", ".")
            t_val = float(raw_t)
            if 32.0 <= t_val <= 43.0:
                t_fmt = f"{t_val:.1f}" if "." in raw_t or t_val != int(t_val) else f"{int(t_val)}"
                signos["T"] = f"{t_fmt} °C"
        except ValueError:
            pass

    # 5. Saturación de Oxígeno (SatO2 / SpO2): 40-100% (cubre múltiples formas habladas, abreviaturas con punto "sat." y fallos ASR)
    _pat_sat_primario = (
        r"(?i)\b(?:saturaci[oó]n(?:\s+(?:de\s+)?(?:ox[ií]geno|o\s*2|02))?|satura(?:ndo|da|do)?|saturo|"
        r"sat\s*[o0]\s*2|sato\s*2|sp\s*[o0]\s*2|spo2|sat\.?|satu|oximetr[ií]a(?:\s+de\s+pulso)?|"
        r"ox[ií]geno(?:\s+ambiental)?|o2)(?:(?<=\w)\b|(?<=\.))"
        r"(?:\s+(?:en\s+)?(?:aire\s+)?(?:ambiental|ambiente|fio2\s*(?:ambiental|21%?)?|del\s+paciente|arterial|perif[ée]rica|de\s+pulso))?"
        r"\s*(?:es\s+de|est[aá]\s+(?:en|al|a)|se\s+encuentra\s+(?:en|al)|marca(?:ndo)?|marc[oó]|al|de|del|en|con|a|es|:|=)?\s*"
        r"(\d{2,3})\s*(?:%|por\s*ciento)?\b"
    )
    for m_sat in re.finditer(_pat_sat_primario, texto):
        sat_val = int(m_sat.group(1))
        if 40 <= sat_val <= 100:
            signos["SatO2"] = f"{sat_val}%"
            break
    if "SatO2" not in signos:
        # Respaldo A: "95% ambiental", "91 por ciento de oxígeno", "94% aire ambiental"
        m_sat_fb = re.search(
            r"(?i)\b(\d{2,3})\s*(?:%|por\s*ciento)\s*(?:de\s+ox[ií]geno|de\s+o2|ambiental|aire\s+ambiental|con\s+aire\s+ambiental|fi?o2\s*(?:ambiental|21%?)|en\s+oximetr[ií]a)\b",
            texto,
        )
        if m_sat_fb:
            sat_val = int(m_sat_fb.group(1))
            if 40 <= sat_val <= 100:
                signos["SatO2"] = f"{sat_val}%"
    if "SatO2" not in signos:
        # Respaldo B: si se mencionó saturación/oxígeno/oximetría y aparece un porcentaje clínico (40-100%) cercano
        m_sat_near = re.search(
            r"(?i)\b(?:saturaci[oó]n|satura\w*|sato2|spo2|oximetr[ií]a|ox[ií]geno)[^.;\n]{0,35}?\b(\d{2,3})\s*(?:%|por\s*ciento)\b",
            texto,
        )
        if m_sat_near:
            sat_val = int(m_sat_near.group(1))
            if 40 <= sat_val <= 100:
                signos["SatO2"] = f"{sat_val}%"

    # 6. Escala Visual Análoga del Dolor (EVA): 0-10
    m_eva = re.search(
        r"(?i)\b(?:eva(?:\s+del?\s+dolor)?|escala(?:\s+visual)?(?:\s+del?)?\s+dolor)\s*"
        r"(?:de|en|es\s+de|:)?\s*(\d{1,2})(?:\s*/\s*10)?\b",
        texto,
    )
    if not m_eva:
        m_eva = re.search(
            r"(?i)\bdolor(?:\s+intenso|\s+moderado|\s+leve)?\s*(?:de|en|nivel)?\s*(\d{1,2})\s*/\s*10\b",
            texto,
        )
    if m_eva:
        eva_val = int(m_eva.group(1))
        if 0 <= eva_val <= 10:
            signos["EVA"] = f"{eva_val}/10"

    # 7. Hemoglucotest / Glicemia (HGT): 20-700 mg/dL
    m_hgt = re.search(
        r"(?i)\b(?:hgt(?:\s+capilar)?|hemoglucotest(?:\s+capilar)?|glicemia(?:\s+capilar)?|glucemia(?:\s+capilar)?)\s*"
        r"(?:en\s+triage\s+)?(?:que\s+marc[oó]|marc[oó]|marca|de|en|con|es\s+de|:)?\s*(\d{2,3})\b"
        r"(?:\s*(?:mg\s*/?\s*dl|miligramos?\s+por\s+decilitro))?",
        texto,
    )
    if m_hgt:
        hgt_val = int(m_hgt.group(1))
        if 20 <= hgt_val <= 700:
            signos["HGT"] = f"{hgt_val} mg/dL"

    # 8. Categorización ESI opcional si fue dictada o redactada explícitamente (ej. "Categoría ESI C3", "Prioridad C2", "ESI 4")
    m_esi = re.search(
        r"(?i)\b(?:categor[ií]a|categorizaci[oó]n|prioridad|esi)\s*(?:(?:esi|triage)\s*)?(?:es\s+)?c?\s*([1-5])\b",
        texto,
    )
    if m_esi:
        categoria_esi = ESI_OPCIONES_MAP.get(m_esi.group(1))

    return signos, categoria_esi


def _estandarizar_expresiones_clinicas_en_texto(texto: str, signos: Dict[str, str]) -> str:
    """
    Limpia y estandariza las menciones de signos vitales dentro de la prosa clínica
    libre para que el texto sea legible y óptimo para el Agente IA SNOMED CT.
    """
    res = texto

    # Presión arterial hablada -> "PA 140/90 mmHg" (incluye coma "132,84" y "de mercurio")
    res = re.sub(
        r"(?i)\b(?:presi[oó]n(?:\s+arterial)?|tensi[oó]n(?:\s+arterial)?|p\.?\s*/?\s*a\.?)\s*(?:de|en|con|es\s+de|:)?\s*(\d{2,3})\s*(?:/|-|,|\s+)\s*(\d{2,3})(?:\s*(?:mm\s*hg|mmhg|(?:mil[ií]metros\s+)?de\s+mercurio))?\b",
        lambda m: (
            f"PA {m.group(1)}/{m.group(2)} mmHg"
            if (50 <= int(m.group(1)) <= 280 and 25 <= int(m.group(2)) <= 180 and int(m.group(1)) > int(m.group(2)))
            else m.group(0)
        ),
        res,
    )

    # Frecuencia cardíaca hablada -> "FC 96 lpm"
    res = re.sub(
        r"(?i)\b(?:frecuencia\s+card[ií]aca|f\.?\s*c\.?|pulso(?:\s+radial|\s+card[ií]aco)?)\s*(?:de|en|a|con|es\s+de|:)?\s*(\d{2,3})(?:\s*(?:lpm|latidos(?:\s+por\s+minuto)?|por\s+minuto))?\b",
        lambda m: f"FC {m.group(1)} lpm" if 25 <= int(m.group(1)) <= 250 else m.group(0),
        res,
    )

    # Frecuencia respiratoria hablada -> "FR 20 rpm"
    res = re.sub(
        r"(?i)\b(?:frecuencia\s+respiratoria|respiratoria|f\.?\s*r\.?)\s*(?:de|en|a|con|es\s+de|:)?\s*(\d{1,2})(?:\s*(?:rpm|respiraciones(?:\s+por\s+minuto)?|por\s+minuto))?\b",
        lambda m: f"FR {m.group(1)} rpm" if 6 <= int(m.group(1)) <= 70 else m.group(0),
        res,
    )

    # Temperatura hablada -> "T° 38.5 °C" (acepta coma o punto decimal, °C, C° y elimina duplicaciones)
    res = re.sub(
        r"(?i)\b(?:temperatura(?:\s+axilar|\s+corporal)?|temp\.?|t\s*°)\s*(?:de|en|con|es\s+de|:)?\s*(\d{2}(?:[.,]\d{1,2})?)(?:\s*(?:(?:°\s*c|c\s*°)(?:\s*(?:°\s*c|c\s*°))*|grados?(?:\s+cent[ií]grados?|\s+celsius)?))?",
        lambda m: (
            f"T° {m.group(1).replace(',', '.')} °C"
            if 32.0 <= float(m.group(1).replace(",", ".")) <= 43.0
            else m.group(0)
        ),
        res,
    )
    res = re.sub(
        r"(?i)\b(fiebre\s+de|febril(?:\s+de|\s+con)?)\s*(\d{2}(?:[.,]\d{1,2})?)(?:\s*(?:(?:°\s*c|c\s*°)(?:\s*(?:°\s*c|c\s*°))*|grados?(?:\s+cent[ií]grados?|\s+celsius)?))?",
        lambda m: (
            f"{m.group(1)} {m.group(2).replace(',', '.')} °C"
            if 35.0 <= float(m.group(2).replace(",", ".")) <= 43.0
            else m.group(0)
        ),
        res,
    )
    res = re.sub(r"(?i)(?:°\s*c|c\s*°)(?:\s+(?:°\s*c|c\s*°))+", "°C", res)

    # Saturación hablada -> "SatO2 94%" (preservando 'ambiental' si estaba antes del número)
    def _reemplazar_sato2_texto(m: re.Match) -> str:
        val_int = int(m.group(2))
        if not (40 <= val_int <= 100):
            return m.group(0)
        amb = (m.group(1) or "").strip()
        suf_amb = " ambiental" if amb and "ambiental" in amb.lower() else ""
        return f"SatO2 {val_int}%{suf_amb}"

    res = re.sub(
        r"(?i)\b(?:saturaci[oó]n(?:\s+(?:de\s+)?(?:ox[ií]geno|o\s*2|02))?|satura(?:ndo|da|do)?|saturo|"
        r"sat\s*[o0]\s*2|sato\s*2|sp\s*[o0]\s*2|spo2|sat\.?|satu|oximetr[ií]a(?:\s+de\s+pulso)?)\b"
        r"(\s+(?:en\s+)?(?:aire\s+)?(?:ambiental|ambiente|del\s+paciente|arterial|perif[ée]rica))?"
        r"\s*(?:es\s+de|est[aá]\s+(?:en|al|a)|marca(?:ndo)?|marc[oó]|al|de|del|en|con|a|es|:|=)?\s*"
        r"(\d{2,3})(?:\s*(?:%|por\s*ciento))?\b",
        _reemplazar_sato2_texto,
        res,
    )
    res = re.sub(r"(?i)%\s*por\s*ciento\b", "%", res)
    res = re.sub(r"%\s*%", "%", res)

    # EVA hablada -> "EVA 8/10"
    res = re.sub(
        r"(?i)\b(?:eva(?:\s+del?\s+dolor)?|escala(?:\s+visual)?(?:\s+del?)?\s+dolor)\s*(?:de|en|es\s+de|:)?\s*(\d{1,2})(?:\s*/\s*10)?\b",
        lambda m: f"EVA {m.group(1)}/10" if 0 <= int(m.group(1)) <= 10 else m.group(0),
        res,
    )

    # HGT hablado -> "HGT 240 mg/dL" (consume también 'que marcó' y 'miligramos por decilitro' sin duplicar)
    res = re.sub(
        r"(?i)\b(?:hgt|hemoglucotest|glicemia(?:\s+capilar)?|glucemia(?:\s+capilar)?)\s*"
        r"(?:que\s+marc[oó]|marc[oó]|marca|de|en|con|es\s+de|:)?\s*(\d{2,3})"
        r"(?:\s*(?:mg\s*/?\s*dl|miligramos?\s+por\s+decilitro))?\b",
        lambda m: f"HGT {m.group(1)} mg/dL" if 20 <= int(m.group(1)) <= 700 else m.group(0),
        res,
    )

    # Limpiar artículos redundantes delante de siglas estandarizadas ('una FC 52 lpm' -> 'FC 52 lpm')
    res = re.sub(r"(?i)\b(?:una?|el|la)\s+(?=(?:PA|FC|FR|SatO2|T°|EVA|HGT)\s+\d)", "", res)

    # Espaciado y capitalización de inicio de oración
    res = re.sub(r"[ \t]{2,}", " ", res)
    res = re.sub(r"\s+([,.;:])", r"\1", res)
    res = re.sub(r"([,.;:])([^\s\n\d/])", r"\1 \2", res)
    res = res.strip()

    if res:
        lineas = res.splitlines()
        lineas_fmt = []
        for ln in lineas:
            ln = ln.strip()
            if not ln:
                continue
            ln = re.sub(
                r"(^|[.!?]\s+)([a-záéíóúüñ])",
                lambda m: m.group(1) + m.group(2).upper(),
                ln,
            )
            lineas_fmt.append(ln)
        res = "\n".join(lineas_fmt)

    return res


def _tiene_senal_clinica(clausula: str) -> bool:
    if not clausula or not clausula.strip():
        return False
    if _PATRON_SENAL_CLINICA.search(clausula):
        return True
    # Cifras con formato de signos vitales explícitos (ej. "140/90", "38.5", "95%", "8/10")
    if re.search(r"\b(?:\d{2,3}\s*/\s*\d{2,3}|\d{2}\.\d|\d{2,3}%|\d{1,2}/10)\b", clausula):
        return True
    return False


def _es_ruido_ambiental_clausula(clausula: str) -> bool:
    for pat in _PATRONES_RUIDO_AMBIENTAL:
        if re.search(pat, clausula, flags=re.IGNORECASE):
            return True
    return False


_PATRON_INICIO_CLINICO_CORRIDO = re.compile(
    r"(?i)\b(?:"
    r"ingreso\s+(?:de\s+)?(?:paciente|niñ[oa]|lactante|adult[oa]|var[oó]n|mujer|hombre)|"
    r"paciente\s+(?:masculin[oa]|femenin[oa]|de\s+\d+|consulta|ingresa|acude|refiere|presenta|tra[ií]d[oa]|con\s+antecedente|con\s+dolor|con\s+fiebre)|"
    r"(?:masculin[oa]|femenin[oa]|var[oó]n|mujer|niñ[oa])\s+(?:de\s+)?\d{1,3}\s+a[ñn]os|"
    r"motivo\s+de\s+consulta\s*:?|"
    r"dx\s*:|"
    r"diagn[oó]stico\s*:"
    r")\b"
)


def _recortar_preambulo_no_clinico(texto: str) -> Tuple[str, Optional[str]]:
    """
    En dictados corridos de Web Speech API sin puntuación, si el usuario habló conversación
    ajena ANTES de comenzar la nota clínica ('qué tal por qué sí funciona aquí... ya entonces ingreso de paciente masculino...'),
    recorta íntegramente todo el preámbulo que carece de señal clínica.
    """
    m = _PATRON_INICIO_CLINICO_CORRIDO.search(texto)
    if not m or m.start() < 4:
        return texto, None
    prefijo = texto[:m.start()].strip(" ,;:.—-")
    if not prefijo:
        return texto, None
    if not _tiene_senal_clinica(prefijo):
        return texto[m.start():].strip(), prefijo
    return texto, None


def filtrar_ruido_fondo_no_clinico(texto: str) -> Tuple[str, List[str]]:
    """
    Filtra frases o comentarios de fondo captados por el micrófono que no concuerdan
    con la anamnesis, signos vitales, antecedentes o indicaciones clínicas.
    Conserva íntegro todo fragmento que posea señal clínica.
    """
    if not texto or not texto.strip():
        return "", []

    # Primero limpiar incisos ambientales evidentes dentro de una misma oración
    descartados: List[str] = []
    trabajo = texto.strip()

    # 0. Recortar preámbulo conversacional corrido (sin puntuación) previo al inicio clínico real
    trabajo, preambulo_desc = _recortar_preambulo_no_clinico(trabajo)
    if preambulo_desc:
        descartados.append(preambulo_desc)

    # Separar por límites de oración/salto de línea o pausas fuertes manteniendo coherencia
    clausulas_raw = [c.strip() for c in re.split(r"(?<=[.!?;])\s+|\n+", trabajo) if c.strip()]
    if len(clausulas_raw) == 1:
        # También dividir por comas si hay incisos largos separados por coma
        sub = [c.strip() for c in re.split(r"\s*,\s*", trabajo) if c.strip()]
        if len(sub) > 1 and any(_es_ruido_ambiental_clausula(x) for x in sub):
            clausulas_raw = sub

    hay_alguna_clinica = any(_tiene_senal_clinica(c) for c in clausulas_raw)
    clausulas_validas: List[str] = []

    for cl in clausulas_raw:
        cl_limpia = cl.strip(" ,;:-¿?¡!")
        if not cl_limpia or not re.search(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]", cl_limpia):
            continue

        tiene_clin = _tiene_senal_clinica(cl_limpia)
        es_amb = _es_ruido_ambiental_clausula(cl_limpia)

        if not tiene_clin and es_amb:
            descartados.append(cl_limpia)
            continue

        # Si hay contenido clínico en otras oraciones y esta oración aislada NO tiene ninguna señal clínica
        # ni continúa una medición/relato clínico (ej. charla colateral, saludos 'aló'/'hola', ruido de pasillo)
        if hay_alguna_clinica and not tiene_clin:
            descartados.append(cl_limpia)
            continue

        # Si la misma oración mezcla un inciso ambiental + contenido clínico (ej. "hola pásame el café, paciente con fiebre"),
        # remover el fragmento ambiental puntual insertando límite de oración ('. ') sin tocar el contenido clínico.
        if tiene_clin and es_amb:
            sub_cl = cl_limpia
            for pat in _PATRONES_RUIDO_AMBIENTAL:
                encontrados = [m.group(0).strip() for m in re.finditer(pat, sub_cl, flags=re.IGNORECASE) if m.group(0).strip()]
                if encontrados:
                    descartados.extend(encontrados)
                    sub_cl = re.sub(pat, ". ", sub_cl, flags=re.IGNORECASE)
            sub_cl = re.sub(r"\s*\.\s*(?:\.\s*)+", ". ", sub_cl)
            sub_cl = re.sub(r"\.\s+y\s+(?=(?:PA|FC|FR|SatO2|T°|EVA|HGT|presi[oó]n|frecuencia|temperatura|saturaci[oó]n)\b)", ", ", sub_cl, flags=re.IGNORECASE)
            sub_cl = re.sub(r"^[\s,.;:\-—]+", "", sub_cl)
            sub_cl = re.sub(r"[ \t]{2,}", " ", sub_cl).strip(" ,;:-")
            # Limpiar muletillas que quedaron inmediatamente tras la interrupción removida ("... . ya signos vitales")
            for _ in range(3):
                sub_cl_new, n_post = _PATRON_MULETILLAS_INICIO.subn(" ", sub_cl)
                sub_cl = re.sub(r"[ \t]{2,}", " ", sub_cl_new).strip(" ,;:-.")
                if n_post == 0:
                    break
            if sub_cl:
                clausulas_validas.append(sub_cl)
        else:
            clausulas_validas.append(cl_limpia)

    if not clausulas_validas:
        return "", descartados

    resultado = ". ".join(
        c[:-1] if c.endswith(".") else c for c in clausulas_validas
    ).strip()
    resultado = re.sub(r"\.\s*\.", ".", resultado)
    resultado = re.sub(r"[ \t]{2,}", " ", resultado).strip()
    return resultado, descartados


def filtrar_concordancia_paciente_y_urgencias(
    texto: str,
    paciente_sexo: str = "",
    contexto: str = "triage",
) -> Tuple[str, List[str]]:
    """
    Aplica filtros de concordancia clínica de urgencias y concordancia demográfica
    con el sexo del paciente activo:
    - Si el paciente es Masculino: elimina vocativos/referencias discordantes femeninas
      ('señora', 'doña', 'mamita', 'dama', 'señorita', 'seño', 'estimada') y menciones
      gineco-obstétricas imposibles ('embarazada', 'gestante'), ajustando concordancia
      de adjetivos clínicos si corresponden.
    - Si el paciente es Femenino: elimina vocativos/referencias ambientales masculinas
      ('caballero', 'señor', 'don', 'jefe', 'estimado').
    """
    if not texto or not texto.strip():
        return "", []

    ajustes: List[str] = []
    res = texto.strip()
    sexo_low = str(paciente_sexo or "").strip().lower()
    es_femenino = any(k in sexo_low for k in ("fem", "mujer")) or sexo_low == "f"
    es_masculino = (not es_femenino) and (any(k in sexo_low for k in ("masc", "hombre", "varon", "varón")) or sexo_low == "m")

    if es_masculino:
        pat_voc_fem = re.compile(
            r"(?i)(?:^|(?<=[\s,.;:!?¡¿(—-]))"
            r"(?:(?:hola+|al[oó]+|buenas?|s[ií]|ya|oiga|oye|mira|pase|espere|disculpe|perd[oó]n|la)\s*,?\s*)*"
            r"\b(?:se[ñn]ora|se[ñn]orita|sra\.?|do[ñn]a|mamita|se[ñn]o|dama|estimada)\b"
            r"(?:\s*,?\s*(?:espere|pase|si[eé]ntese|por\s+favor|porfa|un\s+segundo|un\s+momento|no\s+se\s+preocupe|ya\s+voy|ya\s+la\s+atiendo|de\s+inmediato))*"
            r"(?=$|[\s,.;:!?)\]\"'—-])"
        )
        encontrados = [m.group(0).strip() for m in pat_voc_fem.finditer(res) if m.group(0).strip()]
        if encontrados:
            res = pat_voc_fem.sub(" ", res)
            ajustes.append(f"Concordancia sexo Masculino: eliminado vocativo femenino ({', '.join(dict.fromkeys(encontrados))})")

        # Eliminar cláusulas obstétricas imposibles en paciente masculino
        pat_obst = re.compile(
            r"(?i)\b(?:cursando\s+)?(?:embarazo(?:\s+de\s+\d+\s+semanas)?|embarazada|gestante(?:\s+de\s+\d+\s+semanas)?|preeclampsia|parto\s+en\s+curso)\b"
        )
        obs_hits = [m.group(0).strip() for m in pat_obst.finditer(res) if m.group(0).strip()]
        if obs_hits:
            res = pat_obst.sub(" ", res)
            ajustes.append(f"Concordancia sexo Masculino: descartado dato obstétrico discordante ({', '.join(dict.fromkeys(obs_hits))})")

        # Alinear adjetivos de género discordantes en la narración del paciente masculino
        for pat_g, repl_g in (
            (r"(?i)\bpaciente\s+femenina\b", "paciente masculino"),
            (r"(?i)\busuaria\s+de\b", "usuario de"),
            (r"(?i)\bal[eé]rgica\s+a\b", "alérgico a"),
            (r"(?i)\btra[ií]da\s+por\b", "traído por"),
            (r"(?i)\bderivada\s+(?:de|desde|por)\b", "derivado de"),
        ):
            res_n, n_g = re.subn(pat_g, repl_g, res)
            if n_g:
                res = res_n
                ajustes.append("Concordancia gramatical ajustada a paciente Masculino")

    elif es_femenino:
        pat_voc_masc = re.compile(
            r"(?i)(?:^|(?<=[\s,.;:!?¡¿(—-]))"
            r"(?:(?:hola+|al[oó]+|buenas?|s[ií]|ya|oiga|oye|mira|pase|espere|disculpe|perd[oó]n|el)\s*,?\s*)*"
            r"\b(?:se[ñn]or|sr\.?|caballero|don|jefe|estimado)\b"
            r"(?:\s*,?\s*(?:espere|pase|si[eé]ntese|por\s+favor|porfa|un\s+segundo|un\s+momento|no\s+se\s+preocupe|ya\s+voy|ya\s+lo\s+atiendo|de\s+inmediato))*"
            r"(?=$|[\s,.;:!?)\]\"'—-])"
        )
        encontrados = [m.group(0).strip() for m in pat_voc_masc.finditer(res) if m.group(0).strip()]
        if encontrados:
            res = pat_voc_masc.sub(" ", res)
            ajustes.append(f"Concordancia sexo Femenino: eliminado vocativo masculino ({', '.join(dict.fromkeys(encontrados))})")

        for pat_g, repl_g in (
            (r"(?i)\bpaciente\s+masculino\b", "paciente femenina"),
            (r"(?i)\busuario\s+de\b", "usuaria de"),
            (r"(?i)\bal[eé]rgico\s+a\b", "alérgica a"),
            (r"(?i)\btra[ií]do\s+por\b", "traída por"),
            (r"(?i)\bderivado\s+(?:de|desde|por)\b", "derivada de"),
        ):
            res_n, n_g = re.subn(pat_g, repl_g, res)
            if n_g:
                res = res_n
                ajustes.append("Concordancia gramatical ajustada a paciente Femenino")

    # Limpieza de puntuación residual tras eliminar vocativos discordantes
    res = re.sub(r"\s+([,.;:])", r"\1", res)
    res = re.sub(r"([,.;:])\s*[,.;:]+", r"\1", res)
    res = re.sub(r"^[\s,.;:\-—]+", "", res)
    res = re.sub(r"[ \t]{2,}", " ", res).strip(" ,;:-")
    return res, list(dict.fromkeys(ajustes))


def _validar_salida_llm_sin_alucinaciones(texto_base: str, texto_llm: str) -> bool:
    """
    Guardrail anti-alucinación para el filtro semántico de voz:
    - No puede inventar números nuevos (cifras de signos vitales, dosis o edades) ausentes del original.
    - No puede ser excesivamente más largo que la entrada (el filtro recorta ruido, no redacta historia nueva).
    """
    if not texto_llm or not texto_llm.strip():
        return False
    if len(texto_llm) > max(len(texto_base) * 1.35 + 40, 120):
        return False
    nums_base = set(re.findall(r"\d+(?:[.,]\d+)?", texto_base))
    nums_llm = set(re.findall(r"\d+(?:[.,]\d+)?", texto_llm))
    # Permitir pequeñas normalizaciones de coma/punto ('38,4' -> '38.4')
    nums_base_norm = {n.replace(",", ".") for n in nums_base}
    nums_llm_norm = {n.replace(",", ".") for n in nums_llm}
    nuevos = nums_llm_norm - nums_base_norm
    if nuevos:
        # Solo rechazar si introdujo números que no existían en la base original
        return False
    return True


def _construir_prompt_filtro_clinico(
    contexto: str = "triage",
    paciente_sexo: str = "",
    paciente_edad: str = "",
    diagnostico_contexto: str = "",
) -> str:
    reglas_paciente = []
    if paciente_sexo:
        sexo_low = paciente_sexo.lower()
        if any(k in sexo_low for k in ("masc", "hombre", "varon", "varón")) or sexo_low == "m":
            reglas_paciente.append(
                "- SEXO DEL PACIENTE ACTIVO: Masculino. "
                "ELIMINA obligatoriamente cualquier vocativo o mención discordante dirigida a mujeres "
                "(como 'señora', 'doña', 'mamita', 'señorita') y cualquier dato obstétrico/ginecológico incompatible con un hombre. "
                "NO agregues edad ni datos que no hayan sido dictados en el texto."
            )
        elif any(k in sexo_low for k in ("fem", "mujer")) or sexo_low == "f":
            reglas_paciente.append(
                "- SEXO DEL PACIENTE ACTIVO: Femenino. "
                "ELIMINA obligatoriamente cualquier vocativo ambiental masculino discordante "
                "(como 'señor', 'caballero', 'don', 'jefe'). "
                "NO agregues edad ni datos que no hayan sido dictados en el texto."
            )
    if diagnostico_contexto:
        reglas_paciente.append(
            f"- CONTEXTO CLÍNICO DE URGENCIAS DEL PACIENTE: {diagnostico_contexto}. "
            "Conserva solo información coherente con la atención de urgencias, evolución, exámenes, procedimientos y receta."
        )
    bloque_ctx = "\n".join(reglas_paciente)
    tipo_atn = "Evaluación Médica en Box de Urgencias" if contexto == "medico" else "Triage / Atención de Urgencias"
    return (
        f"{SYSTEM_PROMPT_FILTRO_ANAMNESIS}\n"
        f"CONTEXTO ACTUAL: {tipo_atn}.\n"
        "REGLAS ADICIONALES OBLIGATORIAS:\n"
        "6. ELIMINA saludos, llamadas y frases de pasillo ('aló', 'hola', 'buenas', 'buenos días/tardes', 'chao', 'gracias', 'diga', 'dígame', 'ya voy').\n"
        "7. Conserva ÚNICAMENTE información concordante con una evaluación/diagnóstico de urgencias clínicas.\n"
        "8. NUNCA inventes cifras, dosis, signos vitales ni diagnósticos que no estén en el texto original.\n"
        + (f"{bloque_ctx}\n" if bloque_ctx else "")
    )


def _filtrar_contexto_con_ia(
    texto_limpio_base: str,
    motor_ia: str = "local",
    modelo_ia: Optional[str] = None,
    contexto: str = "triage",
    paciente_sexo: str = "",
    paciente_edad: str = "",
    diagnostico_contexto: str = "",
    usar_llm_filtro: bool = False,
) -> Tuple[Optional[str], List[str], str]:
    """
    Capa semántica IA (Ollama local Qwen3:4b / Qwen2.5:3b o Gemini Cloud) que descarta
    conversaciones de fondo, saludos y menciones discordantes con el paciente y urgencias,
    validando que no se inventen datos.
    """
    palabras = texto_limpio_base.split()
    if len(palabras) < 3:
        return None, [], "Reglas clínicas locales"

    schema_filtro = {
        "type": "object",
        "properties": {
            "texto_clinico_limpio": {"type": "string"},
            "fragmentos_ruido_descartados": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "required": ["texto_clinico_limpio", "fragmentos_ruido_descartados"],
    }

    motor = str(motor_ia or "local").strip().lower()
    prompt_sistema = _construir_prompt_filtro_clinico(
        contexto=contexto,
        paciente_sexo=paciente_sexo,
        paciente_edad=paciente_edad,
        diagnostico_contexto=diagnostico_contexto,
    )

    # 1. Modo Local / Ollama: ejecutar Ollama local (qwen3:4b think=False / qwen2.5:3b) cuando
    #    el usuario presiona explícitamente el botón "Filtrar ruido" (usar_llm_filtro=True) o motor == 'ollama'
    if motor == "ollama" or (motor == "local" and usar_llm_filtro):
        try:
            from gestor_modelos import comprobar_ollama_disponible, asegurar_ollama_activo, ejecutar_con_ollama, ULTIMA_EJECUCION_IA
            ollama_ok = comprobar_ollama_disponible()
            if not ollama_ok and usar_llm_filtro:
                ollama_ok = asegurar_ollama_activo(esperar_seg=6.0)
            if ollama_ok:
                resp = ejecutar_con_ollama(
                    texto_libre=texto_limpio_base,
                    system_prompt=prompt_sistema,
                    schema_dict=schema_filtro,
                    timeout=26.0,
                    user_prompt_prefix="Filtra ruido conversacional (incluso en texto corrido sin signos de puntuación), saludos, acciones operativas (sacar foto, pedir manguito) y discordancias clínicas en JSON:",
                    num_ctx=1024,
                    num_predict=260,
                )
                txt_out = str(resp.get("texto_clinico_limpio") or "").strip()
                frags = [str(x).strip() for x in (resp.get("fragmentos_ruido_descartados") or []) if str(x).strip()]
                modelo_usado = ULTIMA_EJECUCION_IA.get("modelo") or "qwen"
                if txt_out and _validar_salida_llm_sin_alucinaciones(texto_limpio_base, txt_out):
                    return txt_out, frags, f"Ollama Local ({modelo_usado})"
                if not txt_out and frags and not _tiene_senal_clinica(texto_limpio_base):
                    return "", frags, f"Ollama Local ({modelo_usado})"
            else:
                return None, [], "Reglas clínicas locales (Ollama no activo)"
        except Exception as exc:
            logger.debug(f"Filtro semántico Ollama omitido (fallback determinista): {exc}")
            return None, [], "Reglas clínicas locales (respaldo)"

    # 2. Modo Nube (Gemini Cloud) usando ejecutar_con_failover (gemini-flash-lite-latest / gemini-3-flash-preview)
    if motor == "gemini":
        try:
            from google.genai import types
            from gestor_modelos import obtener_cliente_gemini, ejecutar_con_failover, ULTIMA_EJECUCION_IA
            client = obtener_cliente_gemini(timeout_ms=9000)
            if client is not None:
                config = types.GenerateContentConfig(
                    system_instruction=prompt_sistema,
                    response_mime_type="application/json",
                    response_schema=schema_filtro,
                    temperature=0.0,
                )
                resp = ejecutar_con_failover(
                    client=client,
                    contents=f"Filtra ruido, saludos y discordancias clínicas en JSON:\n{texto_limpio_base}",
                    config=config,
                    modelo_preferido=modelo_ia,
                )
                raw_json = (getattr(resp, "text", None) or "").strip()
                if raw_json.startswith("```"):
                    raw_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_json, flags=re.IGNORECASE)
                parsed = json.loads(raw_json)
                txt_out = str(parsed.get("texto_clinico_limpio") or "").strip()
                frags = [str(x).strip() for x in (parsed.get("fragmentos_ruido_descartados") or []) if str(x).strip()]
                mod_usado = ULTIMA_EJECUCION_IA.get("modelo") or (modelo_ia or "gemini-flash-lite")
                if txt_out and _validar_salida_llm_sin_alucinaciones(texto_limpio_base, txt_out):
                    return txt_out, frags, f"Gemini Cloud ({mod_usado})"
                if not txt_out and frags and not _tiene_senal_clinica(texto_limpio_base):
                    return "", frags, f"Gemini Cloud ({mod_usado})"
        except Exception as exc:
            logger.debug(f"Filtro semántico Gemini omitido (fallback determinista): {exc}")
            return None, [], "Reglas clínicas locales (respaldo Gemini)"

    return None, [], "Reglas clínicas locales"


_VOCABULARIO_CLINICO_ASR = [
    "SNOMED", "Triage", "ESI", "SatO2", "SpO2", "FiO2", "HGT", "hemoglucotest",
    "mmHg", "lpm", "rpm", "EVA", "VVP", "ECG", "electrocardiograma",
    "disnea", "taquipnea", "bradicardia", "taquicardia", "hipotensión", "hipertensión",
    "afebril", "subfebril", "febril", "diaforesis", "mareos", "vértigo", "síncope",
    "hipocondrio derecho", "fosa ilíaca derecha", "epigastrio", "colecistitis aguda",
    "apendicitis aguda", "neumonía", "asma bronquial", "EPOC", "SCA", "ACV",
    "losartán", "carvedilol", "ketorolaco", "ondansetrón", "paracetamol", "ibuprofeno",
    "metamizol", "salbutamol", "budesonida", "omeprazol", "amoxicilina", "ceftriaxona",
    "suero fisiológico", "hemograma", "PCR", "perfil hepático", "electrolitos plasmáticos",
    "glicemia", "troponina", "ecografía abdominal", "radiografía de tórax",
]


def _audio_wav_es_silencio(audio_bytes: bytes) -> bool:
    """Detecta rápidamente si un buffer WAV PCM de 16 bits es puro silencio (evita alucinaciones)."""
    if len(audio_bytes) < 64 or audio_bytes[:4] != b"RIFF" or audio_bytes[8:12] != b"WAVE":
        return False
    try:
        import io
        import wave
        import array

        with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
            if wf.getsampwidth() != 2:
                return False
            frames = wf.readframes(min(wf.getnframes(), 48000 * 60))
            if not frames:
                return True
            samples = array.array("h")
            samples.frombytes(frames)
            if not samples:
                return True
            peak = max(abs(x) for x in samples)
            return peak < 120
    except Exception:
        return False


def transcribir_audio_clinico_b64(
    audio_b64: str,
    mime_type: str = "audio/webm",
) -> Dict[str, Any]:
    """
    Motor de transcripción de voz a texto (verbatim) en servidor usando Gemini 3.5 Transcribe
    (y respaldo seguro Gemini Flash-Lite) para dictado directo desde PC/navegadores sin Web Speech
    o cuando el motor del navegador no detecta voz en Windows.
    Transcribe literalmente lo escuchado sin inventar contenido en silencio.
    """
    t0 = time.perf_counter()
    raw_b64 = str(audio_b64 or "").strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        header, raw_b64 = raw_b64.split(",", 1)
        m_mime = re.search(r"data:([^;]+)", header)
        if m_mime:
            mime_type = m_mime.group(1).strip()

    if not raw_b64:
        raise ValueError("No se recibió audio para transcribir.")

    # Validar base64 y tamaño razonable (< 12 MB)
    try:
        audio_bytes = base64.b64decode(raw_b64, validate=False)
    except Exception as exc:
        raise ValueError(f"Audio base64 inválido: {exc}")
    if len(audio_bytes) < 500 or _audio_wav_es_silencio(audio_bytes):
        return {"ok": True, "transcripcion": "", "motor": "silencio", "latencia_ms": 0.0}
    if len(audio_bytes) > 12_000_000:
        raise ValueError("La grabación de audio excede el límite máximo de 12 MB.")

    # Normalizar MIME (quitar parámetros como ";codecs=opus") y mapear audio/mp4 -> audio/m4a
    mime_limpio = (mime_type or "audio/webm").split(";")[0].strip().lower()
    if mime_limpio == "audio/mp4":
        mime_limpio = "audio/m4a"
    if mime_limpio not in (
        "audio/webm", "audio/ogg", "audio/m4a", "audio/mpeg",
        "audio/wav", "audio/mp3", "audio/aac", "audio/opus", "audio/flac"
    ):
        mime_limpio = "audio/webm"

    from gestor_modelos import obtener_cliente_gemini
    client = obtener_cliente_gemini(timeout_ms=28000)
    if client is None:
        raise RuntimeError("No hay GEMINI_API_KEY configurada para transcripción de respaldo en servidor.")

    ultimo_error = None

    # 1. Modelo dedicado de transcripción (gemini-3.5-transcribe): alta precisión clínica y 0 alucinaciones en silencio
    try:
        inter = client.interactions.create(
            model="gemini-3.5-transcribe",
            input=[
                {"type": "audio", "data": raw_b64, "mime_type": mime_limpio},
            ],
            generation_config={
                "transcription_config": {
                    "mode": "verbatim",
                    "language_codes": ["es-CL", "es"],
                    "custom_vocabulary": _VOCABULARIO_CLINICO_ASR,
                }
            },
            store=False,
            timeout=25.0,
        )
        texto = (getattr(inter, "output_text", None) or "").strip()
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": True,
            "transcripcion": texto,
            "motor": "Gemini 3.5 Transcribe",
            "latencia_ms": lat_ms,
        }
    except Exception as exc:
        ultimo_error = exc
        logger.warning(f"gemini-3.5-transcribe falló ({exc}); intentando respaldo multimodal.")

    # 2. Respaldo multimodal con prompt estricto anti-alucinaciones (sin ejemplos clínicos que copiar)
    prompt_asr = (
        "Transcribe literalmente en español de Chile únicamente las palabras habladas que realmente se escuchen en este audio. "
        "Respeta números, signos vitales, fármacos y términos médicos tal como se pronuncian. "
        "No resumas ni agregues comentarios. "
        "REGLA ESTRICTA: si el audio está en silencio, solo tiene ruido de fondo o no contiene voz humana inteligible, "
        "responde exactamente con la palabra VACIO y no inventes ninguna frase."
    )
    for modelo in ("gemini-3.5-flash-lite", "gemini-4-hydrogen"):
        try:
            inter = client.interactions.create(
                model=modelo,
                input=[
                    {"type": "text", "text": prompt_asr},
                    {"type": "audio", "data": raw_b64, "mime_type": mime_limpio},
                ],
                store=False,
                timeout=22.0,
            )
            texto = (getattr(inter, "output_text", None) or "").strip()
            if re.fullmatch(r"(?:VAC[IÍ]O|SILENCIO|NONE|N/A|\[(?:silencio|vac[ií]o)\])\.?", texto, re.IGNORECASE):
                texto = ""
            lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return {
                "ok": True,
                "transcripcion": texto,
                "motor": f"Gemini Audio ({modelo})",
                "latencia_ms": lat_ms,
            }
        except Exception as exc:
            ultimo_error = exc
            logger.warning(f"Transcripción audio Gemini falló con '{modelo}': {exc}")
            continue

    raise RuntimeError(f"No se pudo transcribir el audio en el servidor: {ultimo_error}")


def normalizar_texto_voz_clinica(
    texto_bruto: str,
    contexto: str = "triage",
    filtrar_ruido_fondo: bool = True,
    filtrar_contexto_ia: bool = False,
    motor_ia: str = "local",
    modelo_ia: Optional[str] = None,
    paciente_sexo: str = "",
    paciente_edad: str = "",
    diagnostico_contexto: str = "",
    usar_llm_filtro: bool = False,
) -> Dict[str, Any]:
    """
    Pipeline principal de normalización y filtrado de dictado clínico:
    1. Elimina muletillas, saludos ('aló', 'hola', 'buenas'), alargamientos vocales y tartamudeos.
    2. Filtra ruido/conversaciones de fondo y valida concordancia demográfica con el sexo del
       paciente activo y contexto de urgencias (capa determinista < 3 ms + capa semántica IA
       con Ollama local Qwen o Gemini Cloud).
    3. Convierte números hablados en español a cifras y unidades clínicas.
    4. Rescata signos vitales (PA, FC, FR, T°, SatO2, EVA, HGT) y ESI opcional.
    """
    t0 = time.perf_counter()
    raw = str(texto_bruto or "").strip()
    if not raw:
        return {
            "ok": True,
            "contexto": contexto,
            "texto_original": "",
            "texto_normalizado": "",
            "signos_vitales": {},
            "categoria_esi": None,
            "muletillas_eliminadas": 0,
            "ruido_fondo_eliminado": 0,
            "segmentos_descartados": [],
            "concordancia_ajustes": [],
            "motor_filtro": "Reglas clínicas locales",
            "resumen_cambios": [],
            "latencia_ms": 0.0,
        }

    # Paso 0: resolver autocorrecciones habladas ('presión 145 con... no, perdón, 148 con 92' -> 'presión 148 con 92')
    # y reparar artefactos fonéticos típicos de Web Speech API
    paso0 = reparar_errores_foneticos_asr_clinico(reparar_autocorrecciones_habladas(raw))

    # Paso 1: quitar muletillas, saludos ('aló', 'hola') y hesitaciones ("aaaa", "eeee", "o sea", repeticiones)
    paso1, muletillas = filtrar_muletillas_y_ruido_texto(paso0)

    # Paso 2: filtro determinista de frases de fondo que no corresponden a la anamnesis
    segmentos_descartados: List[str] = []
    if filtrar_ruido_fondo:
        paso_fondo, desc_det = filtrar_ruido_fondo_no_clinico(paso1)
        segmentos_descartados.extend(desc_det)
        paso_trabajo = paso_fondo if paso_fondo else ("" if desc_det else paso1)
    else:
        paso_trabajo = paso1

    # Paso 2b: filtro de concordancia por sexo del paciente activo y contexto de urgencias
    concordancia_ajustes: List[str] = []
    if paso_trabajo and paciente_sexo:
        paso_trabajo, concordancia_ajustes = filtrar_concordancia_paciente_y_urgencias(
            paso_trabajo,
            paciente_sexo=paciente_sexo,
            contexto=contexto,
        )

    # Paso 2c: convertir números hablados a dígitos ANTES de invocar el LLM para que el guardrail
    # numérico no rechace conversiones válidas ('treinta minutos' -> '30 minutos')
    paso_trabajo = reparar_autocorrecciones_habladas(convertir_numeros_hablados_es(paso_trabajo))

    # Paso 3: filtro semántico con IA (Ollama local Qwen o Gemini Cloud)
    motor_filtro = "Reglas clínicas locales"
    if filtrar_contexto_ia and paso_trabajo:
        txt_ia, desc_ia, motor_usado = _filtrar_contexto_con_ia(
            paso_trabajo,
            motor_ia=motor_ia,
            modelo_ia=modelo_ia,
            contexto=contexto,
            paciente_sexo=paciente_sexo,
            paciente_edad=paciente_edad,
            diagnostico_contexto=diagnostico_contexto,
            usar_llm_filtro=usar_llm_filtro,
        )
        motor_filtro = motor_usado
        if txt_ia is not None:
            if txt_ia:
                txt_ia_limpio, mul_extra = filtrar_muletillas_y_ruido_texto(reparar_errores_foneticos_asr_clinico(txt_ia))
                if txt_ia_limpio and paciente_sexo:
                    txt_ia_limpio, aj_extra = filtrar_concordancia_paciente_y_urgencias(
                        txt_ia_limpio,
                        paciente_sexo=paciente_sexo,
                        contexto=contexto,
                    )
                    for aj in aj_extra:
                        if aj not in concordancia_ajustes:
                            concordancia_ajustes.append(aj)
                if txt_ia_limpio:
                    paso_trabajo = txt_ia_limpio
                    muletillas += mul_extra
            else:
                paso_trabajo = ""
            for d in desc_ia:
                if d and d not in segmentos_descartados:
                    segmentos_descartados.append(d)

    # Paso 4: extraer signos vitales y estandarizar expresiones clínicas en el texto final
    paso2 = reparar_autocorrecciones_habladas(convertir_numeros_hablados_es(paso_trabajo))
    signos, categoria_esi = extraer_signos_vitales_de_voz(paso2)
    texto_final = _estandarizar_expresiones_clinicas_en_texto(paso2, signos)

    alertas_voz: List[str] = []
    if "FC" not in signos:
        m_fc_atipica = re.search(
            r"(?i)\b(?:frecuencia\s+card[ií]aca|f\.?\s*c\.?|pulso)\s*(?:de|en|a|con|:)?\s*(\d{1,2})\s*(?:lpm|latidos(?:\s+por\s+minuto)?)?\b",
            paso2,
        )
        if m_fc_atipica and int(m_fc_atipica.group(1)) < 25:
            alertas_voz.append(
                f"Revisar FC captada ({m_fc_atipica.group(1)} lpm): posible pérdida de dígito al dictar (ej. 104/114/140 lpm)"
            )

    resumen: List[str] = []
    if muletillas > 0:
        resumen.append(f"{muletillas} muletilla(s)/saludo(s) eliminado(s)")
    if segmentos_descartados:
        resumen.append(f"{len(segmentos_descartados)} frase(s) de ruido de fondo filtrada(s)")
    if concordancia_ajustes:
        resumen.extend(concordancia_ajustes)
    if signos:
        resumen.append(f"{len(signos)} signo(s) vital(es) rescatado(s): {', '.join(signos.keys())}")
    if categoria_esi:
        resumen.append(f"Categoría sugerida: {categoria_esi}")
    if alertas_voz:
        resumen.extend(alertas_voz)

    lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "contexto": contexto,
        "texto_original": raw,
        "texto_normalizado": texto_final,
        "signos_vitales": signos,
        "categoria_esi": categoria_esi,
        "muletillas_eliminadas": muletillas,
        "ruido_fondo_eliminado": len(segmentos_descartados),
        "segmentos_descartados": segmentos_descartados,
        "concordancia_ajustes": concordancia_ajustes,
        "alertas_dictado": alertas_voz,
        "motor_filtro": motor_filtro,
        "resumen_cambios": resumen,
        "latencia_ms": lat_ms,
    }
