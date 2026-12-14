import os

import re

import time

import json

import logging

from concurrent.futures import ThreadPoolExecutor

from typing import Optional, List, Tuple

from pathlib import Path

from google import genai

from google.genai import types



from schemas import (
    FichaClinicaEstructurada,
    FichaClinicaNormalizada,
    EntidadClinica,
    MedicamentoPrescrito,
    TelemetriaEjecucion,
    TareaEnfermeriaIA,
    MedicamentoRecetaIA,
    EvaluacionMedicaIA,
)

from persistencia_aprendizaje import (

    obtener_ejemplos_few_shot,

    guardar_ficha_historial,

    inicializar_bd

)

from normalizador_snomed import (
    resolver_snomed,
    resolver_farmaco_snomed,
    es_signo_vital_o_medicion_no_codificable,
    es_termino_no_farmaco,
)

from configuracion import cargar_configuracion, obtener_url_servidor_snomed

from gestor_modelos import (

    obtener_cliente_gemini,

    ejecutar_con_failover,

    comprobar_ollama_disponible,

    ejecutar_con_ollama,

    ULTIMA_EJECUCION_IA,

    LISTA_MODELOS_PRIORIDAD

)



logger = logging.getLogger(__name__)



# Cargar automáticamente variables de entorno desde archivo .env si existe

ENV_PATH = Path(__file__).with_name(".env")

if ENV_PATH.is_file():

    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():

        line = line.strip()

        if line and not line.startswith("#") and "=" in line:

            key, val = line.split("=", 1)

            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))





SYSTEM_PROMPT_CLINICO_BASE = """

Eres un Agente Clínico especialista en procesamiento de lenguaje natural médico y codificación terminológica SNOMED CT (con motor Elasticsearch).

Tu objetivo es analizar narrativas clínicas no estructuradas en texto libre (notas de evolución, urgencia, ingresos)

 y ordenarlas rigurosamente en una Ficha Clínica formal y estructurada.



REGLAS DE OPERACIÓN PARA MÁXIMA PRECISIÓN EN ELASTICSEARCH / SNOMED CT:

1. Extrae únicamente hechos sustentados en el texto; NO inventes diagnósticos ni antecedentes.

2. Identifica términos médicos con precisión (diagnósticos de sospecha o confirmados, síntomas, hallazgos y antecedentes).

3. Usa términos clínicos ATÓMICOS y CANÓNICOS en español estándar para que coincidan directamente en Elasticsearch SNOMED CT:

   - Ejemplo: En lugar de "dolor torácico opresivo retroesternal de 45 minutos en reposo", extrae "Dolor torácico opresivo".

   - Ejemplo: En lugar de "ecografía abdominal de urgencia", extrae "Ecografía abdominal".

   - Ejemplo: Si una frase menciona dos exámenes (ej. "test rápido de estreptococo e hisopado faríngeo"), sepáralos en dos elementos independientes.

4. Extrae la posología de medicamentos ÚNICAMENTE si el texto menciona fármacos o principios activos reales en uso o indicados. NUNCA pongas resultados de laboratorio (hemoglucotest, glicemia), signos vitales, fragmentos de frases ni medicamentos mencionados como ALERGIA ("alérgica a metamizol", "alérgico a penicilina") dentro de `medicamentos` ni dentro de `condiciones_diagnosticos`.

5. REGLA CRÍTICA DE SEGURIDAD CLÍNICA: NUNCA incluyas mediciones de signos vitales (PA, presión arterial, FC, frecuencia cardíaca, pulso, FR, frecuencia respiratoria, T°, temperatura numérica, SatO2, saturación, EVA, HGT numérico, Glasgow, categoría ESI/triage), alergias ni hallazgos negados ("sin alergias conocidas", "niega fiebre", "sin fotofobia ni vómitos") dentro de `condiciones_diagnosticos`, `procedimientos_solicitados` ni `medicamentos`. Los signos vitales y las alergias pertenecen a su propia sección, jamás son síntomas, diagnósticos ni fármacos.

"""





def _construir_system_prompt() -> str:

    """Construye el System Instruction enriquecido con ejemplos Few-Shot dinámicos."""

    few_shot = obtener_ejemplos_few_shot(limite=8)

    if few_shot:

        return f"{SYSTEM_PROMPT_CLINICO_BASE}\n\n{few_shot}"

    return SYSTEM_PROMPT_CLINICO_BASE





MODELOS_DISPONIBLES = LISTA_MODELOS_PRIORIDAD





def _extraccion_clinica_local_avanzada(texto: str) -> FichaClinicaEstructurada:

    """

    Motor NLP Clínico Local de baja latencia (< 5ms):

    Analiza narrativas clínicas en español extrayendo demografía, motivo de consulta,

    diagnósticos, síntomas, antecedentes, procedimientos y fármacos para su resolución

    inmediata en Elasticsearch / Snowstorm Local sin depender de la nube.

    """

    edad = "No especificada"

    m_edad = re.search(r"(\d{1,3})\s*(?:años|año|a\b)", texto, re.IGNORECASE)

    if m_edad:

        edad = f"{m_edad.group(1)} años"



    sexo = "No especificado"

    if re.search(r"\b(?:femenin[ao]|mujer|paciente\s+mujer|niña|diabética|hipertensa)\b", texto, re.IGNORECASE):

        sexo = "Femenino"

    elif re.search(r"\b(?:masculin[ao]|hombre|varón|niño|diabético|hipertenso)\b", texto, re.IGNORECASE):

        sexo = "Masculino"



    # Extraer motivo de consulta principal de la primera cláusula clínica (sin mezclar exámenes posteriores)

    primera_oracion = re.split(r"(?<!\baprox)(?<!\bdr)(?<!\bdra)(?<!\bobs)(?<!\bej)(?<!\d)\.(?!\d)|[;\n]", texto.strip(), flags=re.IGNORECASE)[0] if texto.strip() else "Atención clínica de urgencia"

    primera_clausula = re.split(

        r",\s*(?=(?:se\s+refiere|refiere|toma\s+de\s+signos|presenta|se\s+piden?|se\s+solicitan?|se\s+indican?|se\s+realizan?)\b)",

        primera_oracion,

        flags=re.IGNORECASE

    )[0]

    m_motivo = re.search(

        r"(?<!\bno\s)(?<!\bniega\s)(?:consulta(?:\s+en\s+urgencias)?(?:\s+por)?|acude(?:\s+acompañad[oa]\s+por\s+\w+)?\s+(?:por|refiriendo)|acude(?:\s+a\s+urgencias)?\s+por|ingresa(?:\s+a\s+urgencias)?\s+por|viene\s+por|tra[ií]d[oa]\s+por|refiriendo|refiere|presenta|sufre)\s+"
        r"(.+?)(?=\s+(?:tiene\s+signos\s+vitales|signos\s+vitales|al\s+triage|csv\b|pa\s+\d|presi[oó]n\s+arterial|fc\s+\d|frecuencia\s+card|antecedentes?\b|usuari[oa]\s+de|sin\s+alergias|no\s+presenta)\b|$)",

        primera_clausula,

        re.IGNORECASE

    )

    motivo = m_motivo.group(1).strip().capitalize() if m_motivo else primera_clausula.strip()



    # Enmascarar negaciones explícitas completas ("sin alergias conocidas", "sin vómitos", "niega alergias...", "no presenta...") para no extraerlas ni dejar adjetivos huérfanos como "Conocidas"

    texto_sin_negaciones = re.sub(

        r"\b(?:sin\s+(?:presencia\s+de\s+|evidencia\s+de\s+)?[^.;,\n|]+|niega\s+[^.;,\n|]+|no\s+(?:presenta|refiere|tiene|evidencia)\s+[^.;,\n|]+)",

        " ",

        texto,

        flags=re.IGNORECASE

    )

    texto_lower = texto_sin_negaciones.lower()



    # Catálogo de patrones clínicos (diagnósticos, síntomas y antecedentes)

    patrones_condiciones = [

        ("faringoamigdalitis aguda bacteriana", "diagnostico"),

        ("faringoamigdalitis aguda", "diagnostico"),

        ("faringitis aguda", "diagnostico"),

        ("irritación faríngea", "sintoma"),

        ("irritacion faringea", "sintoma"),

        ("eritema faríngeo", "sintoma"),

        ("placas pultáceas amigdalinas", "sintoma"),

        ("adenopatías submandibulares", "sintoma"),

        ("odinofagia", "sintoma"),


        ("dolor en fosa ilíaca derecha", "sintoma"),


        ("signo de blumberg", "sintoma"),


        ("apendicitis aguda", "diagnostico"),

        ("dolor precordial opresivo", "sintoma"),

        ("dolor precordial", "sintoma"),

        ("dolor torácico opresivo", "sintoma"),

        ("dolor torácico", "sintoma"),

        ("diaforesis", "sintoma"),
        ("diaforético", "sintoma"),
        ("diaforética", "sintoma"),
        ("dislipidemia", "antecedente"),
        ("compromiso de conciencia", "sintoma"),
        ("herida superficial en rodilla derecha", "sintoma"),
        ("herida superficial en rodilla izquierda", "sintoma"),
        ("herida superficial en rodilla", "sintoma"),
        ("mareos", "sintoma"),
        ("mareo", "sintoma"),
        ("náusea", "sintoma"),
        ("vómito", "sintoma"),
        ("palpitación", "sintoma"),
        ("sibilancia", "sintoma"),
        ("debilidad generalizada", "sintoma"),
        ("dolor abdominal en epigastrio", "sintoma"),
        ("dolor en epigastrio", "sintoma"),
        ("epigastralgia", "sintoma"),
        ("pirosis", "sintoma"),
        ("gastritis crónica", "antecedente"),
        ("palpitaciones", "sintoma"),
        ("sensación de ahogo", "sintoma"),
        ("temblor fino", "sintoma"),
        ("temblor", "sintoma"),
        ("hipertiroidismo", "antecedente"),

        ("disnea", "sintoma"),

        ("infarto agudo al miocardio", "diagnostico"),

        ("infarto agudo de miocardio", "diagnostico"),

        ("hipercolesterolemia", "antecedente"),

        ("neumonía adquirida en la comunidad", "diagnostico"),

        ("insuficiencia respiratoria aguda", "diagnostico"),

        ("tos productiva", "sintoma"),

        ("tos seca", "sintoma"),

        ("crepitaciones", "sintoma"),

        ("taquipnea", "sintoma"),

        ("dolor abdominal", "sintoma"),

        ("dolor estomacal", "sintoma"),

        ("dolor agudo", "sintoma"),

        ("náuseas", "sintoma"),

        ("vómitos", "sintoma"),

        ("anorexia", "sintoma"),

        ("exacerbación aguda de asma bronquial", "diagnostico"),

        ("asma bronquial", "antecedente"),

        ("sibilancias", "sintoma"),

        ("hipoxemia", "diagnostico"),

        ("fractura de maléolo peroneo", "diagnostico"),

        ("diabética tipo 2", "antecedente"),

        ("diabetes mellitus tipo 2", "antecedente"),

        ("dm2", "antecedente"),

        ("hta", "antecedente"),

        ("tabaquismo", "antecedente"),

        ("polidipsia", "sintoma"),

        ("poliuria", "sintoma"),

        ("compromiso del estado general", "sintoma"),

        ("deshidratación", "diagnostico"),


        ("aliento cetónico", "sintoma"),

        ("descompensación hiperglucémica", "diagnostico"),

        ("hiperglucemia", "diagnostico"),

        ("fractura maleolar de tobillo", "diagnostico"),

        ("fractura de tobillo", "diagnostico"),


        ("esguince de tobillo", "diagnostico"),

        ("edema maleolar", "sintoma"),

        ("equimosis", "sintoma"),

        ("impotencia funcional", "sintoma"),

        ("fiebre", "sintoma"),

        ("febril", "sintoma"),

        ("cefalea", "sintoma"),

        ("hipertensión arterial", "antecedente"),

        ("colelitiasis", "diagnostico"),

        ("obstrucción intestinal", "diagnostico"),

    ]



    diag_encontrados: List[EntidadClinica] = []

    vistos_cond = set()

    procs: List[EntidadClinica] = []

    vistos_proc = set()



    for term, tipo in patrones_condiciones:

        if re.search(r"\b" + re.escape(term) + r"\b", texto_lower):

            if term == "febril":

                canon = "Fiebre"

            elif term in ("diabética tipo 2", "dm2"):

                canon = "Diabetes mellitus tipo 2"

            elif term == "hta":

                canon = "Hipertensión arterial"

            else:

                canon = term.capitalize()

            clave = canon.lower()

            if not any(clave in v or v in clave for v in vistos_cond):

                vistos_cond.add(clave)

                diag_encontrados.append(EntidadClinica(termino=canon, tipo=tipo))



    # ------------------------------------------------------------------

    # ANALIZADOR GRAMATICAL / SINTÁCTICO GENERAL (PARA CASOS NUEVOS / AISLADOS)

    # Extrae antecedentes, síntomas, hallazgos, diagnósticos, procedimientos

    # y fármacos por estructura lingüística médica sin diccionarios previos.

    # ------------------------------------------------------------------

    PALABRAS_SUELTAS_INVALIDAS = {

        "intenso", "intensa", "agudo", "aguda", "leve", "moderado", "moderada", "severo", "severa",

        "sangre", "orina", "sublingual", "alivio", "reposo", "aprox", "tratamiento", "regular",

        "ambiental", "urgencias", "evolución", "evolucion", "paciente", "familiar", "acompañado",

        "acompañada", "mórbidos", "morbidos", "familiares", "escala", "eva", "inicio", "súbito", "subito",

        "cuadro"

    }



    PATRON_ES_PROCEDIMIENTO = re.compile(

        r"\b(?:an[áa]lisis|ex[áa]men(?:es)?|ecograf[íi]a|ecografia|eco\b|abominal|radiograf[íi]a|rx\b|"

        r"tomograf[íi]a|tac\b|resonancia|rmn\b|electrocardiograma|ecg\b|ekg\b|hemograma|urocultivo|"

        r"hemocultivos?|cultivo|biopsia|endoscop[íi]a|colonoscop[íi]a|espirometr[íi]a|oximetr[íi]a|"

        r"cardiotocograf[íi]a|medici[óo]n|recuento|dosaje|prueba|test\b|hisopado|frotis|punci[óo]n|"

        r"inmovilizaci[óo]n|bota\s+corta|yeso|f[ée]rula|sutura|apendicectom[íi]a|colecistectom[íi]a|"

        r"cirug[íi]a|laparoscop[íi]a|evaluaci[óo]n\s+m[ée]dica|perfil\s+bioqu[íi]mico|perfil\s+hep[áa]tico|"

        r"perfil\s+lip[íi]dico|perfil\s+renal|gases\s+venosos|gases\s+arteriales|electrolitos\s+plasm[áa]ticos|"

        r"hemoglucotest|hgt\b|cetonuria|sedimento\s+urinario|orina\s+completa)\b",

        re.IGNORECASE

    )



    def _expandir_y_dividir_lista_clinica(fragmento: str) -> List[str]:

        frag = fragmento.strip()

        # Limpiar complementos circunstanciales de irradiación o evolución ANTES de separar por 'y'

        frag = re.sub(

            r"\s+(?:que\s+inici[óo]\s+[^,;.]*|irradiado\s+a\s+[^,;.]*|con\s+irradiaci[óo]n\s+a\s+[^,;.]*|de\s+\d+\s*(?:horas|d[íi]as|minutos|semanas)\s+de\s+evoluci[óo]n(?:\s+tras\s+[^,;.]*)?)",

            "",

            frag,

            flags=re.IGNORECASE

        ).strip()

        # Expandir expresiones coordinadas de laboratorio como "análisis de orina y sangre" o "exámenes de orina y sangre"

        frag = re.sub(

            r"\b(?:ex[áa]menes\s+de\s+)?an[áa]lisis\s+de\s+orina\s+y\s+(?:de\s+)?sangre\b",

            "análisis de orina, análisis de sangre",

            frag,

            flags=re.IGNORECASE

        )

        frag = re.sub(

            r"\b(?:ex[áa]menes\s+de\s+)?an[áa]lisis\s+de\s+sangre\s+y\s+(?:de\s+)?orina\b",

            "análisis de sangre, análisis de orina",

            frag,

            flags=re.IGNORECASE

        )

        frag = re.sub(

            r"\bex[áa]menes\s+de\s+orina\s+y\s+sangre\b",

            "análisis de orina, análisis de sangre",

            frag,

            flags=re.IGNORECASE

        )

        # Evitar partir "agudo e intenso" o "severo y persistente" en dos entidades separadas

        frag = re.sub(

            r"\b(agud[oa]|intenso|intensa|sever[oa]|leve|moderad[oa])\s+(?:y|e)\s+(intenso|intensa|agud[oa]|sever[oa]|persistente|opresivo)\b",

            r"\1",

            frag,

            flags=re.IGNORECASE

        )

        partes = re.split(

            r"\s*,\s*|\s+acompañad[oa]\s+de\s+|\s+asociad[oa]\s+a\s+|\s+y\s+(?!lateral\b|pelvis\b)|\s+e\s+|\s+o\s+",

            frag,

            flags=re.IGNORECASE

        )

        return [p.strip() for p in partes if p.strip()]



    def _agregar_proc_sintactico(raw_p: str):

        t = raw_p.strip()

        t = re.sub(

            r"^(?:se\s+piden?\s+ex[áa]menes\s+de\s+|se\s+piden?\s+|se\s+solicitan?\s+ex[áa]menes\s+de\s+|"

            r"se\s+solicitan?\s+|se\s+indican?\s+|se\s+realizan?\s+|se\s+toman?\s+|"

            r"ex[áa]menes\s+de\s+(?=an[áa]lisis|hemograma|ecograf|radiograf|tomograf|cultivo|urocultivo))",

            "",

            t,

            flags=re.IGNORECASE

        ).strip()

        t = re.sub(r"\babominal(?:es)?\b", "abdominal", t, flags=re.IGNORECASE)

        t = re.sub(r"\becg\s+de\s+12\s+derivaciones\b", "Electrocardiograma de 12 derivaciones", t, flags=re.IGNORECASE)

        t = re.sub(r"\s+(?:de\s+urgencia|al\s+ingreso|prioritaria|cada\s+\d+\s*horas.*)$", "", t, flags=re.IGNORECASE).strip(" .,;:")

        if not t or len(t) < 3 or len(t) > 75:

            return

        if t.lower() in PALABRAS_SUELTAS_INVALIDAS:

            return

        if re.search(r"\b\d+(?:[.,]\d+)?\s*(?:mg|g|mcg|ug|ui|ml|cc|%)\b", t, re.IGNORECASE):

            return

        k = t.lower()

        if not any(k == v or k in v or v in k for v in vistos_proc):

            vistos_proc.add(k)

            procs.append(EntidadClinica(termino=t[:1].upper() + t[1:], tipo="procedimiento"))



    def _agregar_cond_sintactica(raw_t: str, tipo_c: str):

        t = re.sub(

            r"^(?:acompañad[oa]\s+de|asociad[oa]\s+a|cuadro\s+de\s+\d+\s*(?:días|horas)\s+de|cuadro\s+de|"

            r"se\s+refiere\s+a\s+(?:un|una)\s+|se\s+refiere\s+a\s+|refiere\s+(?:un|una)\s+|refiere\s+|"

            r"refiriendo\s+|describe\s+dolor\s+de\s+tipo\s+|describe\s+(?:un|una)\s+|describe\s+|"

            r"presenta\s+(?:un|una)\s+|presenta\s+|se\s+aprecia\s+|se\s+observa\s+|descartar\s+|probable\s+|posible\s+|un\s+|una\s+)",

            "",

            raw_t.strip(),

            flags=re.IGNORECASE

        ).strip()

        t = re.sub(r"\s+(?:de\s+inicio\s+.*|de\s+\d+\s*(?:horas|días|minutos|semanas).*|hace\s+aprox.*|tras\s+.*|irradiado\s+a\s+.*|con\s+irradiaci[óo]n\s+a\s+.*|que\s+inició.*|en\s+tratamiento.*)$", "", t, flags=re.IGNORECASE).strip()

        t = re.sub(r"\s+(?:alta\s+de\s+[\d.,]+°?c?|de\s+[\d.,]+(?:\s*°?c)?|cuantificada\s+en.*|eva\s+\d+/\d+|\(\d+\s*paquetes.*\))$", "", t, flags=re.IGNORECASE).strip()

        t = re.sub(r"\babominal(?:es)?\b", "abdominal", t, flags=re.IGNORECASE)

        t = t.strip(" .,;:")

        if not t or len(t) < 3 or len(t) > 75:

            return

        if t.lower() in PALABRAS_SUELTAS_INVALIDAS:

            return

        if es_signo_vital_o_medicion_no_codificable(t, tipo=tipo_c):

            return

        # Si el término extraído es en realidad un examen o procedimiento (ej. "análisis de orina", "ecografía abdominal"), enrutarlo a procedimientos

        if PATRON_ES_PROCEDIMIENTO.search(t):

            _agregar_proc_sintactico(t)

            return

        if re.search(r"(?:\b(?:mórbidos|familiares|urgencias|evolución|signos\s+vitales|presión\s+arterial|pa\s*:?\s*\d|fc\s*:?\s*\d|fr\s*:?\s*\d|frecuencia\s+card|frecuencia\s+resp|temperatura|saturación|sato2|spo2|lpm|rpm|mmhg|eva\s+\d|categor[ií]a\s+(?:esi\s+)?c?\d|prioridad\s+(?:esi\s+)?c?\d|esi\s+c?\d|aire\s+ambiental|oximetr[ií]a|febril\s+con\s+\d|afebril\s+con\s+\d|caída|escaleras|jugando|automedicación|tableta|box\s+de|intensidad\s+\d)\b|\d+\s*(?:%|°\s*c\b|c\s*°))", t, re.IGNORECASE):

            return

        k = t.lower()

        if not any(k == v or k in v or v in k for v in vistos_cond):

            vistos_cond.add(k)

            diag_encontrados.append(EntidadClinica(termino=t[:1].upper() + t[1:], tipo=tipo_c))



    # Segmentar en oraciones y también en cláusulas clínicas separadas por comas (como en notas rápidas de urgencia)

    oraciones_base = [o.strip() for o in re.split(r"(?<!\d)\.(?!\d)|\.(?=\s+[A-ZÁÉÍÓÚÑ])|\n+|\|", texto_sin_negaciones) if o.strip()]

    oraciones_sintacticas: List[str] = []

    for ob in oraciones_base:

        sub_clausulas = re.split(

            r",\s*(?=(?:se\s+refiere|refiere|presenta|aqueja|describe|toma\s+de\s+signos|al\s+examen|antecedentes?\s*:?|sospecha\s+de|diagn[óo]stico\s*:?|se\s+piden?|se\s+solicitan?|se\s+indican?|se\s+realizan?|se\s+toman?|se\s+deriva)\b)",

            ob,

            flags=re.IGNORECASE

        )

        oraciones_sintacticas.extend([sc.strip() for sc in sub_clausulas if sc.strip()])



    for oracion in oraciones_sintacticas:

        # 1. Antecedentes ("antecedentes de ..." o "Antecedentes: ...")

        for m_ant in re.finditer(r"\bantecedentes?(?:\s+m[óo]rbidos)?\s*(?:de|:)\s*(.+?)(?=\s+(?:consulta|acude|ingresa|presenta|refiere|quien)\b|$)", oracion, re.IGNORECASE):

            for item in _expandir_y_dividir_lista_clinica(m_ant.group(1)):

                _agregar_cond_sintactica(item, "antecedente")



        # 2. Procedimientos / Exámenes solicitados ("se piden...", "se solicita...", "se indica...", "se realiza...", "para ECG...")

        es_oracion_proc = False

        for m_pr in re.finditer(r"\b(?:se\s+solicitan?|solicitan?|se\s+piden?|piden?|se\s+indican?|se\s+realizan?|se\s+toman?|se\s+deriva\s+[^.;,]*?para)\s+(.+)$", oracion, re.IGNORECASE):

            es_oracion_proc = True

            for item in _expandir_y_dividir_lista_clinica(m_pr.group(1)):

                _agregar_proc_sintactico(item)



        if es_oracion_proc:

            continue



        # 3. Motivo de consulta y síntomas referidos ("consulta por...", "acude por...", "se refiere a...", "refiere...", "presenta...")

        for m_mot in re.finditer(

            r"(?<!\bno\s)(?<!\bniega\s)\b(?:consulta(?:\s+en\s+urgencias)?(?:\s+por)?|acude(?:\s+acompañad[oa]\s+por\s+\w+)?\s+(?:por|refiriendo)|acude(?:\s+a\s+urgencias)?\s+por|"

            r"ingresa(?:\s+a\s+urgencias)?\s+por|ingreso\s+de\s+[^,.;]{3,40}?\s+por|viene\s+por|tra[ií]d[oa]\s+por|llevad[oa]\s+por|se\s+refiere\s+a|refiere|presenta|aqueja|\baños\s+con)\s+"
            r"(.+?)(?=\s+(?:tiene\s+signos\s+vitales|signos\s+vitales|al\s+triage|csv\b|pa\s+\d|presi[oó]n\s+arterial|fc\s+\d|frecuencia\s+card|antecedentes?\b|usuari[oa]\s+de)\b|$)",

            oracion,

            re.IGNORECASE

        ):

            for item in _expandir_y_dividir_lista_clinica(m_mot.group(1)):

                _agregar_cond_sintactica(item, "sintoma")



        # 4. Hallazgos al examen físico

        if re.search(r"\bal\s+examen(?:\s+físico)?\b", oracion, re.IGNORECASE):

            resto_ex = re.sub(r"^.*?\bal\s+examen(?:\s+físico)?\s*(?:presenta|se\s+aprecia|se\s+observa|destaca)?\s*", "", oracion, flags=re.IGNORECASE)

            for item in _expandir_y_dividir_lista_clinica(resto_ex):

                _agregar_cond_sintactica(item, "sintoma")



        # 5. Sospecha clínica / Diagnósticos

        for m_diag in re.finditer(r"\b(?:sospecha(?:\s+clínica)?\s+de|diagnóstico(?:\s+presuntivo)?\s*:?|se\s+diagnostica|compatible\s+con)\s+(.+)$", oracion, re.IGNORECASE):

            for item in _expandir_y_dividir_lista_clinica(m_diag.group(1)):

                _agregar_cond_sintactica(item, "diagnostico")



    # Procedimientos y exámenes explícitos en el texto

    proc_patrones = [

        "test rápido de estreptococo",

        "test rápido faríngeo",

        "hisopado faríngeo",

        "cultivo faríngeo",

        "ecografía abdominal",

        "ecografía de abdomen",

        "sacar apendice por laparoscopia",

        "apendicectomía laparoscópica",

        "apendicectomía",

        "electrocardiograma de 12 derivaciones",

        "ecg de 12 derivaciones",

        "electrocardiograma",

        "enzimas cardíacas con troponina ultrasensible",

        "troponinas séricas",

        "radiografía de tórax",

        "radiografía de tobillo derecho anteroposterior y lateral",

        "radiografía de tobillo",

        "inmovilización con bota corta de yeso valva posterior",

        "bota corta de yeso",

        "inmovilización con férula",

        "gases venosos",

        "hemoglucotest",

        "electrolitos plasmáticos",

        "cetonuria",

        "hemograma completo",

        "hemograma",

        "proteína c reactiva",

        "tomografía computarizada de tórax",

        "tomografía computarizada",

        "hemocultivos",

        "examen de orina completa",

        "análisis de orina",

        "analisis de orina",

        "análisis de sangre",

        "analisis de sangre",

        "espirometría",

        "oximetría de pulso continua",

        "oximetría de pulso",

    ]

    texto_proc_norm = re.sub(r"\babominal(?:es)?\b", "abdominal", texto_lower)

    for p in proc_patrones:

        if re.search(r"\b" + re.escape(p) + r"\b", texto_proc_norm):

            canon_p = "Electrocardiograma de 12 derivaciones" if p == "ecg de 12 derivaciones" else (

                "Análisis de orina" if p in ("analisis de orina", "análisis de orina") else (

                    "Análisis de sangre" if p in ("analisis de sangre", "análisis de sangre") else p[:1].upper() + p[1:]

                )

            )

            if not any(canon_p.lower() in v or v in canon_p.lower() for v in vistos_proc):

                vistos_proc.add(canon_p.lower())

                procs.append(EntidadClinica(termino=canon_p, tipo="procedimiento"))



    if re.search(r"\binmoviliza\s+con\s+bota\s+corta\s+de\s+yeso(?:\s+valva\s+posterior)?\b", texto_lower):

        clave_inm = "inmovilización con bota corta de yeso valva posterior"

        if not any("yeso" in v for v in vistos_proc):

            vistos_proc.add(clave_inm)

            procs.append(EntidadClinica(termino="Inmovilización con bota corta de yeso valva posterior", tipo="procedimiento"))



    # Medicamentos

    # Medicamentos: enmascarar estrictamente cláusulas de alergias/intolerancias/negaciones para NUNCA
    # listar como fármaco prescrito o en uso un medicamento al que el paciente es ALÉRGICO (ej. "alérgica a metamizol")
    texto_para_meds = re.sub(
        r"\b(?:al[ée]rgic[oa]\s+a[^.;\n]+|alergia(?:s)?(?:\s+\w+)?\s+a[^.;\n]+|"
        r"intoleran\w+\s+a[^.;\n]+|no\s+toma\s+[^.;\n]+|sin\s+medicamentos?[^.;\n]*|niega\s+[^.;\n]+)",
        " ",
        texto,
        flags=re.IGNORECASE,
    )

    meds: List[MedicamentoPrescrito] = []

    med_patrones = [
        "penicilina benzatina",
        "paracetamol",
        "ibuprofeno",
        "ketorolaco",
        "ceftriaxona",
        "aspirina",
        "ácido acetilsalicílico",
        "clopidogrel",
        "nitroglicerina",
        "suero fisiológico 0.9%",
        "suero fisiológico",
        "insulina cristalina",
        "insulina nph",
        "insulina",
        "metformina",
        "losartán",
        "losartan",
        "carvedilol",
        "propranolol",
        "metimazol",
        "tiamazol",
        "levotiroxina",
        "bisoprolol",
        "atenolol",
        "espironolactona",
        "clopidogrel",
        "enalapril",
        "amlodipino",
        "atorvastatina",
        "furosemida",
        "salbutamol",
        "bromuro de ipratropio",
        "prednisona",
        "dexametasona",
        "hidrocortisona",
        "ondansetrón",
        "ondansetron",
        "metoclopramida",
        "diclofenaco",
        "metamizol",
        "dipirona",
        "azitromicina",
        "ciprofloxacino",
        "clonazepam",
        "clorfenamina",
        "loratadina",
        "tramadol",
        "amoxicilina",
        "omeprazol",
    ]

    for m in med_patrones:

        match = re.search(

            r"\b" + re.escape(m) + r"\b(?:\s+([\d.,]+\s*(?:mg|g|gr|mcg|ug|ml|cc|ui)\b(?!\s*/\s*(?:dl|l|ml|kg|m2)\b)))?(?:\s+(vo|ev|im|sc|subcutánea|sublingual|oral))?",

            texto_para_meds,

            re.IGNORECASE

        )

        if match:

            dosis = match.group(1) if match.group(1) else "Dosis clínica habitual"

            via = match.group(2).upper() if match.group(2) else "VO/EV"

            if not any(m.lower() in ex.farmaco.lower() or ex.farmaco.lower() in m.lower() for ex in meds):

                meds.append(MedicamentoPrescrito(farmaco=m.title(), dosis=dosis, via=via))



    # Extracción gramatical general de fármacos con posología (con límite estricto de unidad,
    # excluyendo alergias, unidades de laboratorio como mg/dL, temperaturas en grados y frases no farmacológicas)

    vistos_med = {m.farmaco.lower() for m in meds}

    for oracion in re.split(r"(?<!\d)\.(?!\d)|\n+|\|", texto_para_meds):

        for m_med in re.finditer(

            r"\b([a-záéíóúñ]{3,}(?:\s+(?:de\s+|ácido\s+)?[a-záéíóúñ]{3,})?)\s+(\d+(?:[.,]\d+)?\s*(?:mg|g|gr|mcg|ug|ui|ml|cc)\b(?!\s*/\s*(?:dl|l|ml|kg|m2|h|hr|min)\b))\s*(vía\s+oral|vo|intravenos[oa]|ev|iv|intramuscular|im|subcutáne[oa]|sc|sublingual|sl|inhalad[oa])?",

            oracion,

            re.IGNORECASE

        ):

            farmaco = m_med.group(1).strip()

            farmaco = re.sub(

                r"^(?:se\s+administra|se\s+indica|se\s+inicia|se\s+prescribe|administra|indica|inicia|prescribe|tratamiento\s+con|con|y|e|bolo\s+de|hidratación\s+con)\s+",

                "",

                farmaco,

                flags=re.IGNORECASE

            ).strip()

            if len(farmaco) >= 3 and not es_termino_no_farmaco(farmaco) and not any(farmaco.lower() in vm or vm in farmaco.lower() for vm in vistos_med):

                vistos_med.add(farmaco.lower())

                dosis = m_med.group(2).strip()

                via = (m_med.group(3) or "VO/EV").strip()

                meds.append(MedicamentoPrescrito(farmaco=farmaco.title(), dosis=dosis, via=via))



    resumen = texto.strip()



    return FichaClinicaEstructurada(

        edad_paciente=edad,

        sexo_paciente=sexo,

        motivo_consulta=motivo,

        anamnesis_resumen=resumen,

        condiciones_diagnosticos=diag_encontrados,

        procedimientos_solicitados=procs,

        medicamentos=meds

    )





def _normalizar_tipo_entidad(tipo: str, default: str = "diagnostico") -> str:

    """Asegura que el tipo de entidad sea uno de los 4 estándar para SNOMED CT."""

    t = (tipo or "").strip().lower()

    if any(k in t for k in ["diag", "sospech", "confirm", "enferm", "patolog", "trastorn"]):

        return "diagnostico"

    if any(k in t for k in ["sintom", "signo", "hallazgo", "molestia", "dolor"]):

        return "sintoma"

    if any(k in t for k in ["proc", "prueba", "examen", "laborat", "imagen", "cirug", "ecograf", "radio", "interv"]):

        return "procedimiento"

    if any(k in t for k in ["anteced", "cronico", "previo", "familiar"]):

        return "antecedente"

    return default





def _limpiar_termino_extraido(termino: str) -> str:

    """Limpia prefijos narrativos y sufijos circunstanciales que el LLM o usuario adjunta al concepto."""

    t = (termino or "").strip()

    t = re.sub(

        r"^(?:se\s+refiere\s+a\s+(?:un|una)\s+|se\s+refiere\s+a\s+|refiere\s+(?:un|una)\s+|refiere\s+|"

        r"presenta\s+(?:un|una)\s+|presenta\s+|se\s+piden?\s+ex[áa]menes\s+de\s+|se\s+piden?\s+|"

        r"se\s+solicitan?\s+ex[áa]menes\s+de\s+|se\s+solicitan?\s+|ex[áa]menes\s+de\s+(?=an[áa]lisis|orina|sangre|hemograma|ecograf|radiograf))",

        "",

        t,

        flags=re.IGNORECASE

    ).strip()

    t = re.sub(r"\babominal(?:es)?\b", "abdominal", t, flags=re.IGNORECASE)

    t = re.sub(
        r"\s+(?:de\s+urgencia|al\s+ingreso|en\s+reposo|"
        r"de\s+\d+\s*(?:horas|días|minutos).*|"
        r"desde\s+(?:ayer|anoche|esta\s+mañana|hace\s+[^.;,]+).*|"
        r"hace\s+\d+\s*(?:minutos|horas|días|semanas).*)$",
        "",
        t,
        flags=re.IGNORECASE,
    )

    t = re.sub(r"^[(\[]+|[)\]]+$", "", t).strip()
    return t.strip(" .,;:()")





def _completar_ficha(ficha: FichaClinicaEstructurada, texto_libre: str) -> FichaClinicaEstructurada:

    """Verifica y complementa datos demográficos y limpia las entidades clínicas extraídas."""

    if not ficha.edad_paciente or ficha.edad_paciente.lower() in ("no especificada", "none", ""):

        m_edad = re.search(r"(\d{1,3})\s*(?:años|año|a\b)", texto_libre, re.IGNORECASE)

        if m_edad:

            ficha.edad_paciente = f"{m_edad.group(1)} años"



    if not ficha.sexo_paciente or ficha.sexo_paciente.lower() in ("no especificado", "none", ""):

        if re.search(r"\b(?:femenin[ao]|mujer|paciente\s+mujer|niña)\b", texto_libre, re.IGNORECASE):

            ficha.sexo_paciente = "Femenino"

        elif re.search(r"\b(?:masculin[ao]|hombre|varón|niño)\b", texto_libre, re.IGNORECASE):

            ficha.sexo_paciente = "Masculino"



    patron_proc_reclasificar = re.compile(

        r"\b(?:an[áa]lisis\s+de|ex[áa]men(?:es)?\s+de|ecograf[íi]a|ecografia|radiograf[íi]a|tomograf[íi]a|"

        r"resonancia|electrocardiograma|ecg\b|ekg\b|hemograma|urocultivo|hemocultivos?|cultivo\s+de|"

        r"biopsia|endoscop[íi]a|colonoscop[íi]a|espirometr[íi]a|oximetr[íi]a|cardiotocograf[íi]a|"

        r"medici[óo]n\s+de|recuento\s+de|dosaje\s+de|prueba\s+r[áa]pida|test\s+r[áa]pido|hisopado|"

        r"inmovilizaci[óo]n|apendicectom[íi]a|colecistectom[íi]a|gases\s+venosos|hemoglucotest|"

        r"electrolitos\s+plasm[áa]ticos|sedimento\s+urinario|orina\s+completa)\b",

        re.IGNORECASE

    )



    conds_limpias: List[EntidadClinica] = []

    procs_limpios: List[EntidadClinica] = []

    vistos_c = set()

    vistos_p = set()



    for p in ficha.procedimientos_solicitados:

        t_limpio = _limpiar_termino_extraido(p.termino)

        if not t_limpio or len(t_limpio) < 3:

            continue

        if es_signo_vital_o_medicion_no_codificable(t_limpio, tipo="procedimiento"):

            continue

        k = t_limpio.lower()

        if k not in vistos_p:

            vistos_p.add(k)

            procs_limpios.append(EntidadClinica(termino=t_limpio, tipo="procedimiento"))



    for c in ficha.condiciones_diagnosticos:

        t_limpio = _limpiar_termino_extraido(c.termino)

        if not t_limpio or len(t_limpio) < 3:

            continue

        tipo_norm_c = _normalizar_tipo_entidad(c.tipo, default="diagnostico")

        # Barrera estricta: NUNCA dejar pasar signos vitales medidos (FC 96 lpm, PA 132/84, SatO2 91%, T° 38.4 °C, EVA 3/10) ni palabras huérfanas como hallazgos/síntomas

        if es_signo_vital_o_medicion_no_codificable(t_limpio, tipo=tipo_norm_c):

            continue

        # Si una condición extraída es en realidad un examen o procedimiento solicitado, moverla a procedimientos_solicitados

        if patron_proc_reclasificar.search(t_limpio) or tipo_norm_c == "procedimiento":

            if es_signo_vital_o_medicion_no_codificable(t_limpio, tipo="procedimiento"):

                continue

            k_p = t_limpio.lower()

            if k_p not in vistos_p:

                vistos_p.add(k_p)

                procs_limpios.append(EntidadClinica(termino=t_limpio, tipo="procedimiento"))

            continue

        k_c = t_limpio.lower()

        if k_c not in vistos_c:

            vistos_c.add(k_c)

            conds_limpias.append(EntidadClinica(

                termino=t_limpio,

                tipo=tipo_norm_c

            ))



    # Barrera de seguridad para fármacos primero (para impedir también que un fármaco en uso se duplique como condición)
    texto_sin_alergias = re.sub(
        r"\b(?:al[ée]rgic[oa]\s+a[^.;\n]+|alergia(?:s)?(?:\s+\w+)?\s+a[^.;\n]+|intoleran\w+\s+a[^.;\n]+)",
        " ",
        texto_libre or "",
        flags=re.IGNORECASE,
    ).lower()
    meds_limpios: List[MedicamentoPrescrito] = []
    vistos_m = set()
    for m in ficha.medicamentos or []:
        f_clean = re.sub(r"\s+", " ", (m.farmaco or "").strip(" .,;:-()"))
        if not f_clean or es_termino_no_farmaco(f_clean):
            continue
        k_m = f_clean.lower()
        # Si el texto menciona el fármaco pero SOLO dentro de una cláusula de alergia, jamás listarlo como medicamento en uso
        if texto_libre and k_m in (texto_libre or "").lower() and k_m not in texto_sin_alergias:
            continue
        if k_m not in vistos_m:
            vistos_m.add(k_m)
            meds_limpios.append(MedicamentoPrescrito(
                farmaco=f_clean,
                dosis=m.dosis,
                via=m.via,
            ))
    ficha.medicamentos = meds_limpios

    # Filtrar de condiciones_diagnosticos: cláusulas de alergia ("alérgico a ibuprofeno", "alérgia a metamizol")
    # y nombres exactos de medicamentos ya listados en `medicamentos`
    conds_finales: List[EntidadClinica] = []
    for c in conds_limpias:
        ct_low = (c.termino or "").strip().lower()
        if re.search(r"(?i)(?:^|\b)(?:al[ée]rgi[ac]a?\b|al[ée]rgic[oa]\s+a\b|alergia\s+a\b|intoleran\w+\s+a\b)", ct_low):
            continue
        if ct_low in vistos_m:
            continue
        conds_finales.append(c)

    ficha.condiciones_diagnosticos = conds_finales

    ficha.procedimientos_solicitados = procs_limpios

    return ficha





def extraer_ficha_clinica(

    texto_libre: str,

    api_key: Optional[str] = None,

    model: Optional[str] = None,

    motor_ia: str = "local"

) -> FichaClinicaEstructurada:

    """

    Capa 2: Extracción y estructuración clínica.

    REGLA ESTRICTA DE EJECUCIÓN:

      - 'gemini' (Solo Nube): ÚNICO modo que ejecuta el agente de IA en la nube (Google Gemini).

      - 'local' (Solo Local): Ejecuta exclusivamente en local (Ollama si está activo, o Motor NLP Clínico Local). NUNCA llama a la nube.

      - 'auto': Prioriza ejecución local (Ollama / Motor NLP Local); NO invoca Gemini Cloud salvo que se seleccione 'gemini'.

    """

    t0 = time.time()

    cfg = cargar_configuracion()

    motor_ia = (motor_ia or cfg.get("motor_ia", "local")).lower()

    model = model or cfg.get("modelo_ia", "gemini-flash-lite-latest")



    # =========================================================================

    # MODO NUBE EXCLUSIVO: Solo se ejecuta cuando el usuario selecciona 'gemini'

    # =========================================================================

    if motor_ia == "gemini":

        client = obtener_cliente_gemini(api_key, timeout_ms=12000)

        if not client:

            logger.warning("No hay GEMINI_API_KEY configurada. Usando extractor clínico local.")

            ficha = _extraccion_clinica_local_avanzada(texto_libre)

            ULTIMA_EJECUCION_IA["motor"] = "Local (Sin API Key Nube)"

            ULTIMA_EJECUCION_IA["modelo"] = "NLP Clínico Local"

            ULTIMA_EJECUCION_IA["latencia_ms"] = round((time.time() - t0) * 1000, 1)

            return ficha



        system_instruction = _construir_system_prompt()

        config = types.GenerateContentConfig(

            system_instruction=system_instruction,

            response_mime_type="application/json",

            response_schema=FichaClinicaEstructurada,

            temperature=0.1

        )

        try:

            print(f"\n[MODO NUBE SELECCIONADO] Ejecutando Gemini Cloud ({model})...")

            response = ejecutar_con_failover(

                client=client,

                contents=f"Procesa y estructura el siguiente texto clínico libre:\n\n{texto_libre}",

                config=config,

                modelo_preferido=model

            )

            datos_dict = json.loads(response.text)

            return _completar_ficha(FichaClinicaEstructurada(**datos_dict), texto_libre)

        except Exception as e:

            logger.error(f"Error en Gemini Cloud: {e}. Usando extractor clínico local de respaldo.")

            ficha = _extraccion_clinica_local_avanzada(texto_libre)

            ULTIMA_EJECUCION_IA["motor"] = "Respaldo Local (Fallo Nube)"

            ULTIMA_EJECUCION_IA["modelo"] = "NLP Clínico Local"

            ULTIMA_EJECUCION_IA["latencia_ms"] = round((time.time() - t0) * 1000, 1)

            return ficha



    # =========================================================================

    # MODO LOCAL / AUTO: Ejecución instantánea (< 5ms) con Motor NLP Clínico Local

    # Solo recurre a Ollama LLM si se solicitó motor_ia == 'ollama' o si el texto

    # no arrojó entidades en el analizador sintáctico local.

    # =========================================================================

    ficha_local = _completar_ficha(_extraccion_clinica_local_avanzada(texto_libre), texto_libre)

    total_ent_locales = len(ficha_local.condiciones_diagnosticos) + len(ficha_local.procedimientos_solicitados)



    usar_ollama_forzado = (motor_ia == "ollama") or (total_ent_locales == 0 and comprobar_ollama_disponible())

    if usar_ollama_forzado and comprobar_ollama_disponible():

        try:

            schema_dict = FichaClinicaEstructurada.model_json_schema()

            modelo_local = model if (model and "gemini" not in model.lower()) else None

            datos_dict = ejecutar_con_ollama(

                texto_libre=texto_libre,

                system_prompt=SYSTEM_PROMPT_CLINICO_BASE,

                schema_dict=schema_dict,

                modelo=modelo_local,

                timeout=18.0

            )

            ficha_ollama = _completar_ficha(FichaClinicaEstructurada(**datos_dict), texto_libre)
            # Fusión híbrida: complementar con entidades deterministas del motor NLP local para 100% recall
            exist_c = {x.termino.lower() for x in ficha_ollama.condiciones_diagnosticos}
            for cl in ficha_local.condiciones_diagnosticos:
                kl = cl.termino.lower()
                if not any(kl in ex or ex in kl for ex in exist_c):
                    ficha_ollama.condiciones_diagnosticos.append(cl)
                    exist_c.add(kl)
            exist_p = {x.termino.lower() for x in ficha_ollama.procedimientos_solicitados}
            for pl in ficha_local.procedimientos_solicitados:
                kl = pl.termino.lower()
                if not any(kl in ex or ex in kl for ex in exist_p):
                    ficha_ollama.procedimientos_solicitados.append(pl)
                    exist_p.add(kl)
            exist_m = {x.farmaco.lower() for x in ficha_ollama.medicamentos}
            for ml in ficha_local.medicamentos:
                kl = ml.farmaco.lower()
                if kl not in exist_m:
                    ficha_ollama.medicamentos.append(ml)
                    exist_m.add(kl)
            return _completar_ficha(ficha_ollama, texto_libre)

        except Exception as e:

            logger.warning(f"Fallo o timeout en Ollama local ({e}). Usando extractor NLP clínico local.")



    duracion_ms = round((time.time() - t0) * 1000, 1)

    ULTIMA_EJECUCION_IA["motor"] = "Motor NLP Clínico Local"

    ULTIMA_EJECUCION_IA["modelo"] = "Extractor Clínico + Elasticsearch"

    ULTIMA_EJECUCION_IA["latencia_ms"] = duracion_ms

    return ficha_local





def normalizar_ficha(

    ficha_estructurada: FichaClinicaEstructurada,

    url_snowstorm: str = "http://127.0.0.1:8080/fhir",

    texto_original: Optional[str] = None,

    usar_ia_nube: bool = False

) -> FichaClinicaNormalizada:

    """

    Capa 3: Normalización Terminológica a SNOMED CT en paralelo vía Elasticsearch Local + Snowstorm / FHIR.

    """

    tareas: List[Tuple[str, str, str, Optional[MedicamentoPrescrito]]] = []

    for entidad in ficha_estructurada.condiciones_diagnosticos:

        tareas.append(("diag", entidad.termino, entidad.tipo or "diagnostico", None))

    for entidad in ficha_estructurada.procedimientos_solicitados:

        tareas.append(("proc", entidad.termino, entidad.tipo or "procedimiento", None))

    for med in ficha_estructurada.medicamentos or []:

        if med.farmaco and not es_termino_no_farmaco(med.farmaco):

            tareas.append(("med", med.farmaco, "medicamento", med))



    def _resolver_item(item: Tuple[str, str, str, Optional[MedicamentoPrescrito]]):

        categoria, termino, tipo, med_orig = item

        if categoria == "med":

            res = resolver_farmaco_snomed(

                farmaco=termino,

                url_snowstorm=url_snowstorm,

                usar_ia_nube=usar_ia_nube,

            )

            return categoria, res, med_orig

        res = resolver_snomed(

            termino=termino,

            tipo=tipo,

            url_snowstorm=url_snowstorm,

            usar_ia_nube=usar_ia_nube

        )

        return categoria, res, None



    if len(tareas) > 1:

        with ThreadPoolExecutor(max_workers=min(8, len(tareas))) as pool:

            resultados = list(pool.map(_resolver_item, tareas))

    else:

        resultados = [_resolver_item(t) for t in tareas]



    diagnosticos_normalizados = []

    procedimientos_normalizados = []

    medicamentos_verificados: List[MedicamentoPrescrito] = []

    vistos_diag_cid = set()

    vistos_proc_cid = set()

    vistos_med_cid = set()



    for cat, r, med_orig in resultados:

        if cat == "med" and med_orig is not None:

            # Doble seguridad SNOMED CT para fármacos: solo se aceptan medicamentos verificados
            # contra Snowstorm/Elasticsearch (sustancia/producto medicinal) o Catálogo Farmacéutico Oficial.
            if not (r and r.mapeado and r.concept_id):

                logger.info(f"[SEGURIDAD FARMACOS] Descartado supuesto fármaco no verificado en SNOMED CT: '{med_orig.farmaco}'")

                continue

            clave_med = f"{r.concept_id}::{(med_orig.dosis or '').lower()}"

            if clave_med not in vistos_med_cid:

                vistos_med_cid.add(clave_med)

                medicamentos_verificados.append(MedicamentoPrescrito(

                    farmaco=med_orig.farmaco,

                    dosis=med_orig.dosis,

                    via=med_orig.via,

                    concept_id=r.concept_id,

                    termino_preferido=r.termino_preferido or med_orig.farmaco,

                    fsn=r.fsn,

                    mapeado=True,

                    fuente_resolucion=r.fuente_resolucion,

                ))

            continue

        fsn_low = (r.fsn or "").lower()

        es_fsn_proc = any(tag_p in fsn_low for tag_p in ("(procedimiento)", "(procedure)", "(elemento de evaluación)", "(elemento de evaluacion)"))

        es_fsn_cond = any(tag_c in fsn_low for tag_c in ("(trastorno)", "(hallazgo)", "(disorder)", "(finding)", "(situación)", "(situacion)"))



        # Si estaba en diagnósticos pero su concepto SNOMED CT es claramente un (procedimiento), moverlo a procedimientos_solicitados

        if cat == "diag" and es_fsn_proc:

            r.tipo = "procedimiento"

            clave = r.concept_id or r.termino_original.lower()

            if clave not in vistos_proc_cid:

                vistos_proc_cid.add(clave)

                procedimientos_normalizados.append(r)

        elif cat == "proc" and es_fsn_cond and "cetonuria" not in r.termino_original.lower():

            r.tipo = "sintoma" if "(hallazgo)" in fsn_low else "diagnostico"

            clave = r.concept_id or r.termino_original.lower()

            if clave not in vistos_diag_cid:

                vistos_diag_cid.add(clave)

                diagnosticos_normalizados.append(r)

        elif cat == "diag":

            clave = r.concept_id or r.termino_original.lower()

            if clave not in vistos_diag_cid:

                vistos_diag_cid.add(clave)

                diagnosticos_normalizados.append(r)

        else:

            clave = r.concept_id or r.termino_original.lower()

            if clave not in vistos_proc_cid:

                vistos_proc_cid.add(clave)

                procedimientos_normalizados.append(r)



    return FichaClinicaNormalizada(

        edad_paciente=ficha_estructurada.edad_paciente,

        sexo_paciente=ficha_estructurada.sexo_paciente,

        motivo_consulta=ficha_estructurada.motivo_consulta,

        anamnesis_resumen=ficha_estructurada.anamnesis_resumen,

        condiciones_diagnosticos=diagnosticos_normalizados,

        procedimientos_solicitados=procedimientos_normalizados,

        medicamentos=medicamentos_verificados,

        texto_original=texto_original

    )





def procesar_nota_clinica_completa(

    texto_libre: str,

    api_key: Optional[str] = None,

    url_snowstorm: Optional[str] = None,

    model: Optional[str] = None,

    motor_ia: Optional[str] = None

) -> FichaClinicaNormalizada:

    """

    Pipeline Orquestador Completo con Telemetría de Latencia:

    1. Ingesta (Capa de Percepción).

    2. Extracción estructurada (Nube Gemini SOLO si motor_ia == 'gemini'; de lo contrario 100% Local).

    3. Estandarización SNOMED CT con Elasticsearch Local + Snowstorm en paralelo.

    4. Persistencia en historial de base de datos + reporte de telemetría.

    """

    t_inicio_total = time.time()

    inicializar_bd()

    cfg = cargar_configuracion()

    url_snowstorm = url_snowstorm or obtener_url_servidor_snomed(cfg)

    model = model or cfg.get("modelo_ia", "gemini-flash-lite-latest")

    motor_ia = (motor_ia or cfg.get("motor_ia", "local")).lower()

    usar_nube = (motor_ia == "gemini")



    # Paso 1 y 2: Extracción clínica y medición de latencia IA

    t_ia = time.time()

    ficha_estructurada = extraer_ficha_clinica(texto_libre, api_key=api_key, model=model, motor_ia=motor_ia)

    latencia_ia_ms = round((time.time() - t_ia) * 1000, 1)



    # Paso 3: Normalización terminológica contra Elasticsearch + Snowstorm y medición de latencia

    t_snomed = time.time()

    ficha_normalizada = normalizar_ficha(

        ficha_estructurada,

        url_snowstorm=url_snowstorm,

        texto_original=texto_libre,

        usar_ia_nube=usar_nube

    )

    latencia_snomed_ms = round((time.time() - t_snomed) * 1000, 1)

    latencia_total_ms = round((time.time() - t_inicio_total) * 1000, 1)



    # Calcular métricas de éxito terminológico

    todas_entidades = list(ficha_normalizada.condiciones_diagnosticos) + list(ficha_normalizada.procedimientos_solicitados)

    total_ent = len(todas_entidades)

    mapeadas = sum(1 for e in todas_entidades if e.mapeado and e.concept_id)

    tasa_pct = round((mapeadas / total_ent) * 100.0, 1) if total_ent > 0 else 100.0



    es_local_srv = any(k in (url_snowstorm or "").lower() for k in ["localhost:8080", "127.0.0.1:8080", "9200"])

    nombre_srv = "Elasticsearch + Snowstorm Local (MAIN/SNOMEDCT-ES)" if es_local_srv else f"FHIR + Elasticsearch ({url_snowstorm})"



    ficha_normalizada.telemetria = TelemetriaEjecucion(

        latencia_total_ms=latencia_total_ms,

        latencia_ia_ms=latencia_ia_ms,

        latencia_snomed_ms=latencia_snomed_ms,

        motor_ia_solicitado=motor_ia,

        motor_ia_usado=f"{ULTIMA_EJECUCION_IA.get('motor', 'Local')} ({ULTIMA_EJECUCION_IA.get('modelo', model)})",

        servidor_snomed_usado=nombre_srv,

        total_entidades=total_ent,

        entidades_mapeadas=mapeadas,

        tasa_exito_pct=tasa_pct

    )



    # Paso 4: Registro histórico en base de datos

    try:

        guardar_ficha_historial(

            texto_original=texto_libre,

            ficha_estructurada_dict=ficha_estructurada.model_dump(),

            ficha_normalizada_dict=ficha_normalizada.model_dump()

        )

    except Exception as e:

        logger.warning(f"No se pudo guardar la ficha en el historial: {e}")



    return ficha_normalizada





SYSTEM_PROMPT_MEDICO_BOX = """
Eres un Agente Clínico asistente del Médico de Turno en Urgencias (Chile).
Analiza la nota de evolución u órdenes escritas en texto libre por el médico y clasifícalas con máxima precisión en TRES grupos excluyentes:

1. `diagnosticos`: Diagnósticos médicos confirmados o presuntivos en términos SNOMED CT atómicos en español (ej. "Faringoamigdalitis aguda", "Apendicitis aguda", "Bronquitis aguda").
2. `tareas_enfermeria`: TODAS las tareas ejecutables por Enfermería / TENS dentro del Box de Urgencias:
   - `categoria = "toma_muestra"`: Toma de muestras biológicas (toma de muestra de sangre, muestra venosa, hisopado faríngeo/nasal, hemocultivos, urocultivo, muestra de orina, gases arteriales/venosos).
   - `categoria = "examen"`: Exámenes diagnósticos requeridos (hemograma, PCR, electrolitos plasmáticos, electrocardiograma, radiografía de tórax, ecografía abdominal, TAC, hemoglucotest, test rápido).
   - `categoria = "suero"`: Sueros o hidratación parenteral en Box (Suero Fisiológico 0.9%, Ringer Lactato, etc.).
   - `categoria = "farmaco"`: Fármacos a ADMINISTRAR en el Box de Urgencias (vía EV, IM, SC, inhalatoria inmediata, dosis única en box, etc.).
   - `categoria = "procedimiento"`: Procedimientos de enfermería/TENS en Box (vía venosa periférica, curación, sutura, nebulización, inmovilización/yeso, oxigenoterapia, sonda).
3. `receta_medica`: MEDICAMENTOS RECETADOS AMBULATORIOS para entregarle receta médica al paciente (tratamiento por días, cada X horas en casa/domicilio/al alta, o cuando dice "receta", "se receta", "por X días cada X hrs", por ejemplo "paracetamol por 2 dias cada 24 hrs").
   - Nunca pongas una receta ambulatoria (por días / al alta) dentro de `tareas_enfermeria`.
   - Si en un mismo texto se indica administrar un fármaco en Box Y además se receta para domicilio, separa ambos en su categoría correspondiente.
"""


def _clasificar_categoria_tarea_medico(descripcion: str, texto_contexto: str = "") -> str:
    def _buscar_cat(txt: str) -> Optional[str]:
        if re.search(
            r"\b(?:suero\s+(?:fisiol[óo]gico|glucosado|ringer)|ringer\s+lactato|sf\s*0[.,]9%?|hidrataci[óo]n\s+ev)\b",
            txt,
        ):
            return "suero"
        if re.search(
            r"\b(?:toma\s+de\s+muestra|tomar\s+muestra|extracci[óo]n\s+de\s+muestra|muestra\s+(?:de|venosa|arterial|sangu[íi]nea)|"
            r"hisopado|frotis|hemocultivos?|urocultivos?|gases\s+(?:venosos|arteriales)|punción|puncion)\b",
            txt,
        ):
            return "toma_muestra"
        if re.search(
            r"\b(?:hemograma|prote[íi]na\s+c\s+reactiva|\bpcr\b|\belp\b|electrolitos|funci[óo]n\s+renal|perfil\s+(?:bioqu[íi]mico|hep[áa]tico|lip[íi]dico|renal)|"
            r"electrocardiograma|\becg\b|\bekg\b|radiograf[íi]a|\brx\b|ecograf[íi]a|\beco\b|tomograf[íi]a|\btac\b|resonancia|\brmn\b|"
            r"hemoglucotest|\bhgt\b|glicemia|cetonuria|sedimento|orina\s+completa|troponina|enzimas|d[íi]mero\s+d|test\s+r[áa]pido|examen|an[áa]lisis|prueba)\b",
            txt,
        ):
            return "examen"
        if re.search(
            r"\b(?:ketorolaco|paracetamol|metamizol|ibuprofeno|ceftriaxona|penicilina|salbutamol|hidrocortisona|dexametasona|"
            r"ondansetr[óo]n|ondansetron|metoclopramida|omeprazol|furosemida|insulina|nitroglicerina|aspirina|clopidogrel|tramadol|viadil)\b",
            txt,
        ) and not re.search(r"\b(?:nebulizaci[óo]n|examen|toma\s+de\s+muestra)\b", txt):
            return "farmaco"
        return None

    cat_desc = _buscar_cat((descripcion or "").lower())
    if cat_desc:
        return cat_desc
    if texto_contexto:
        cat_ctx = _buscar_cat(texto_contexto.lower())
        if cat_ctx:
            return cat_ctx
    return "procedimiento"


def _limpiar_frase_duracion(raw: str) -> str:
    txt = re.sub(r"\s+", " ", (raw or "").strip())
    txt = re.sub(r"\bdias\b", "días", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\bdia\b", "día", txt, flags=re.IGNORECASE)
    txt = re.sub(r"^(?:x)\s+", "Por ", txt, flags=re.IGNORECASE)
    return (txt[:1].upper() + txt[1:]) if txt else ""


def _extraer_posologia_completa(seg: str, defecto_via: str = "") -> dict:
    s = (seg or "").strip()
    m_dosis = re.search(
        r"\b(\d+(?:[.,]\d+)*(?:\s*/\s*\d+(?:[.,]\d+)*)?\s*(?:mg|g|gr|mcg|ug|ui|ml|cc|%|gota(?:s)?|puff(?:s)?|comp(?:rimido)?s?|tab(?:leta)?s?|c[áa]ps(?:ula)?s?))\b",
        s,
        re.IGNORECASE,
    )
    m_via = re.search(
        r"\b(v[íi]a\s+oral|\bvo\b|oral|endovenos[oa]|\bev\b|intravenos[oa]|\biv\b|intramuscular|\bim\b|subcut[áa]ne[oa]|\bsc\b|sublingual|\bsl\b|inhalad[oa]|t[óo]pic[oa])\b",
        s,
        re.IGNORECASE,
    )
    m_freq = re.search(
        r"\b(cada\s+\d+\s*(?:h|hr|hrs|hora|horas)|c\s*/\s*\d+\s*h?(?:rs)?|una\s+vez\s+al\s+d[íi]a|dos\s+veces\s+al\s+d[íi]a|tres\s+veces\s+al\s+d[íi]a|cada\s+mañana|cada\s+noche|en\s+la\s+noche|\bsos\b)\b",
        s,
        re.IGNORECASE,
    )
    m_dur = re.search(
        r"\b((?:por|durante|x)\s+\d+\s*(?:d[íi]a|d[íi]as|semana|semanas|mes|meses))\b",
        s,
        re.IGNORECASE,
    )
    dosis = m_dosis.group(1).strip() if m_dosis else "Según indicación"
    via_raw = m_via.group(1).strip() if m_via else defecto_via
    via_upper = via_raw.upper()
    if via_upper in ("VO", "ORAL", "VÍA ORAL", "VIA ORAL"):
        via = "Oral (VO)"
    elif via_upper in ("EV", "IV", "ENDOVENOSO", "ENDOVENOSA", "INTRAVENOSO", "INTRAVENOSA"):
        via = "EV"
    elif via_upper in ("IM", "INTRAMUSCULAR"):
        via = "IM"
    elif via_upper in ("SC", "SUBCUTÁNEO", "SUBCUTÁNEA", "SUBCUTANEO", "SUBCUTANEA"):
        via = "SC"
    elif via_upper in ("SL", "SUBLINGUAL"):
        via = "Sublingual"
    else:
        via = via_raw or defecto_via

    freq_raw = m_freq.group(1).strip() if m_freq else ""
    if freq_raw:
        freq_raw = re.sub(r"^c\s*/\s*(\d+)\s*h?(?:rs)?$", r"Cada \1 hrs", freq_raw, flags=re.IGNORECASE)
        freq = freq_raw[:1].upper() + freq_raw[1:]
    else:
        freq = ""

    dur = _limpiar_frase_duracion(m_dur.group(1)) if m_dur else ""
    return {
        "dosis": dosis,
        "via": via,
        "frecuencia": freq,
        "duracion": dur,
    }


def _extraccion_evaluacion_medica_local(texto_libre: str) -> EvaluacionMedicaIA:
    """
    Extractor clínico local para el módulo de Médico de Turno (< 5 ms):
    Separa Diagnósticos, Tareas para Enfermería/TENS (Exámenes, Toma de muestras, Sueros,
    Procedimientos y Fármacos a administrar en Box) y Receta Médica ambulatoria (ej. 'paracetamol por 2 dias cada 24 hrs').
    """
    texto = (texto_libre or "").strip()
    base = _extraccion_clinica_local_avanzada(texto)

    diagnosticos: List[EntidadClinica] = []
    vistos_diag = set()

    def _add_diag(term: str, tipo_d: str = "diagnostico"):
        clean = re.sub(r"^(?:dx|diagnostico|diagn[óo]stico|impresi[óo]n\s+diagn[óo]stica|confirmado|se\s+diagnostica|patolog[íi]a)\s*:?\s*", "", term.strip(), flags=re.IGNORECASE)
        clean = clean.strip(" .,;:-")
        if len(clean) < 3 or len(clean) > 90:
            return
        if es_signo_vital_o_medicion_no_codificable(clean, tipo=tipo_d):
            return
        # Descartar fragmentos que en realidad son órdenes, fármacos o recetas
        if re.search(r"\b(?:toma\s+de\s+muestra|receta|administrar|solicitar|pedir|cada\s+\d+\s*h|por\s+\d+\s*d[íi]as|suero\s+fisiol|\d+\s*(?:mg|ml|ui))\b", clean, re.IGNORECASE):
            return
        k = clean.lower()
        if k not in vistos_diag:
            vistos_diag.add(k)
            diagnosticos.append(EntidadClinica(termino=clean[:1].upper() + clean[1:], tipo=tipo_d))

    # 1. Diagnósticos ya detectados por el motor clínico base + patrones adicionales de urgencias
    for c in base.condiciones_diagnosticos:
        if c.tipo in ("diagnostico", "sintoma"):
            _add_diag(c.termino, c.tipo)

    patrones_dx_medico = [
        "faringoamigdalitis aguda estreptocócica", "faringoamigdalitis aguda", "amigdalitis aguda",
        "bronquitis aguda", "neumonía adquirida en la comunidad", "neumonía", "lumbago agudo",
        "lumbago mecánico", "cólico renal", "cólico biliar", "colecistitis aguda",
        "gastroenteritis aguda", "infección del tracto urinario", "pielonefritis aguda",
        "otitis media aguda", "sinusitis aguda", "celulitis", "urticaria aguda",
        "crisis hipertensiva", "migraña", "cefalea tensional", "gastritis aguda",
        "deshidratación", "apendicitis aguda", "esguince de tobillo", "fractura de tobillo",
    ]
    txt_lower = texto.lower()
    for pdx in patrones_dx_medico:
        if re.search(r"\b" + re.escape(pdx) + r"\b", txt_lower):
            _add_diag(pdx, "diagnostico")

    # Cláusulas explícitas de diagnóstico médico ("Dx: ...", "Diagnóstico: ...")
    for m_dx in re.finditer(
        r"\b(?:diagn[óo]stico(?:\s+m[ée]dico|\s+confirmado|\s+principal)?|impresi[óo]n\s+diagn[óo]stica|\bdx)\s*:?\s*([^.;\n]+)",
        texto,
        re.IGNORECASE,
    ):
        crudo = re.split(
            r"\b(?:se\s+(?:solicita|pide|indica|toma|administra|receta)|solicitar|pedir|toma\s+de\s+muestra|administrar|receta)\b",
            m_dx.group(1),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        for parte in re.split(r"\s*,\s*|\s+y\s+(?!agud|cr[óo]nic)", crudo, flags=re.IGNORECASE):
            _add_diag(parte, "diagnostico")

    tareas: List[TareaEnfermeriaIA] = []
    vistos_tareas = set()

    def _add_tarea(cat: str, desc: str, dosis_via: str = "Según indicación", snomed_q: Optional[str] = None):
        clean_desc = re.sub(r"\s+", " ", (desc or "").strip(" .,;:-"))
        if len(clean_desc) < 2:
            return
        key = (cat.lower(), clean_desc.lower())
        if key in vistos_tareas:
            return
        vistos_tareas.add(key)
        tareas.append(TareaEnfermeriaIA(
            categoria=cat,
            descripcion=clean_desc[:1].upper() + clean_desc[1:],
            dosis_via=(dosis_via or "Según indicación").strip(),
            termino_snomed=(snomed_q or clean_desc).strip(),
        ))

    # 2. Detectar explícitamente TOMA DE MUESTRAS
    for m_tm in re.finditer(
        r"\b(toma\s+de\s+muestras?(?:\s+(?:de|para)\s+[^.;,\n]+)?|tomar\s+muestras?(?:\s+(?:de|para)\s+[^.;,\n]+)?|"
        r"hisopado\s+(?:far[íi]ngeo|nasofar[íi]ngeo|nasal|[óo]tico|uretral|vaginal)|hemocultivos?|urocultivo|"
        r"gases\s+(?:arteriales|venosos)|muestra\s+(?:de\s+sangre|venosa|arterial|de\s+orina))\b",
        texto,
        re.IGNORECASE,
    ):
        frase_tm = m_tm.group(1).strip()
        frase_tm = re.split(
            r"\b(?:administrar|se\s+administra|receta|se\s+receta|indico\s+receta|suero|ketorolaco|paracetamol)\b",
            frase_tm,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip(" .,;:")
        _add_tarea("toma_muestra", frase_tm, "Toma de muestra en Box (Enf./TENS)", frase_tm)

    # Evitar ítem genérico "Toma de muestra" si ya existen tomas específicas (ej. "Hisopado faringeo")
    if any(t.categoria == "toma_muestra" and t.descripcion.lower() not in ("toma de muestra", "toma de muestras", "tomar muestra", "tomar muestras") for t in tareas):
        tareas = [t for t in tareas if not (t.categoria == "toma_muestra" and t.descripcion.lower() in ("toma de muestra", "toma de muestras", "tomar muestra", "tomar muestras"))]

    # 3. Exámenes, sueros y procedimientos
    for pr in base.procedimientos_solicitados:
        cat_pr = _clasificar_categoria_tarea_medico(pr.termino)
        # Los sueros se extraen con volumen y vía exactos en el bloque Sueros EV
        if cat_pr == "suero":
            continue
        term_low = pr.termino.strip().lower()
        if cat_pr == "toma_muestra" and any(
            term_low in t.descripcion.lower() or t.descripcion.lower() in term_low
            for t in tareas if t.categoria == "toma_muestra"
        ):
            continue
        _add_tarea(
            cat_pr,
            pr.termino,
            "Toma de muestra / Laboratorio" if cat_pr == "toma_muestra" else ("Solicitado en Box" if cat_pr == "examen" else "Ejecutar en Box"),
            pr.termino,
        )

    for m_tr in re.finditer(
        r"\b(test\s+r[áa]pido(?:\s+de\s+[a-záéíóúñ]+(?:\s+[a-záéíóúñ]+)?)?)\b",
        texto,
        re.IGNORECASE,
    ):
        tr_txt = re.sub(r"\s+", " ", m_tr.group(1).strip())
        tr_norm = re.sub(r"\brapido\b", "rápido", tr_txt, flags=re.IGNORECASE)
        tr_low = tr_norm.lower()
        if not any(tr_low in t.descripcion.lower() or t.descripcion.lower() in tr_low for t in tareas if t.categoria == "examen"):
            _add_tarea("examen", tr_norm[:1].upper() + tr_norm[1:], "Enfermería / TENS en Box", tr_norm)

    examenes_extra = [
        ("PCR / Proteína C reactiva", r"\b(?:prote[íi]na\s+c\s+reactiva|\bpcr)\b", "examen", "Proteína C reactiva"),
        ("Electrolitos plasmáticos (ELP)", r"\b(?:electrolitos(?:\s+plasm[áa]ticos)?|\belp)\b", "examen", "Electrolitos plasmáticos"),
        ("Función renal (Creatinina / BUN)", r"\bfunci[óo]n\s+renal\b", "examen", "Prueba de función renal"),
        ("Perfil hepático", r"\bperfil\s+hep[áa]tico\b", "examen", "Perfil hepático"),
        ("Glicemia / Glucosa sanguínea", r"\bglicemia\b", "examen", "Medición de glucosa"),
        ("Pruebas de coagulación (TP / TTPK)", r"\b(?:pruebas\s+de\s+coagulaci[óo]n|\btpk?\b|\bttpa?\b|\binr\b)\b", "examen", "Tiempo de protrombina"),
        ("Hemograma completo", r"\bhemograma(?:\s+completo)?\b", "examen", "Hemograma"),
        ("Electrocardiograma 12 derivaciones", r"\b(?:electrocardiograma|\becg|\bekg)\b", "examen", "Electrocardiograma"),
        ("Radiografía de tórax", r"\b(?:radiograf[íi]a\s+de\s+t[óo]rax|\brx\s+(?:de\s+)?t[óo]rax)\b", "examen", "Radiografía de tórax"),
        ("Radiografía de tobillo AP/L", r"\b(?:radiograf[íi]a\s+de\s+tobillo|\brx\s+(?:de\s+)?tobillo)\b", "examen", "Radiografía de tobillo"),
        ("TAC de cerebro sin contraste", r"\b(?:tac\s+(?:de\s+)?cerebro|tomograf[íi]a\s+(?:de\s+)?cerebro|scanner\s+cerebral)\b", "examen", "Tomografía computarizada de cerebro"),
        ("Ecografía abdominal", r"\b(?:ecograf[íi]a\s+abdominal|\beco\s+abdominal)\b", "examen", "Ecografía abdominal"),
        ("Ecografía renal y vesical", r"\b(?:ecograf[íi]a\s+renal|\beco\s+renal)\b", "examen", "Ecografía renal"),
        ("Orina completa", r"\borina\s+completa\b", "examen", "Análisis de orina"),
        ("Hemoglucotest (HGT)", r"\b(?:hemoglucotest|\bhgt)\b", "examen", "Medición de glucosa"),
        ("Instalación de Vía Venosa Periférica (VVP)", r"\b(?:v[íi]a\s+venosa(?:\s+perif[ée]rica)?|\bvvp)\b", "procedimiento", "Cateterización venosa"),
        ("Nebulización terapéutica", r"\bnebulizaci[óo]n(?:es)?\b", "procedimiento", "Nebulización"),
        ("Inmovilización ortopédica / férula", r"\b(?:inmovilizaci[óo]n|f[ée]rula|bota\s+ortop[ée]dica|yeso)\b", "procedimiento", "Inmovilización"),
        ("Curación de herida", r"\bcuraci[óo]n(?:\s+de\s+herida)?\b", "procedimiento", "Curación de herida"),
        ("Oxigenoterapia", r"\boxigenoterapia\b", "procedimiento", "Oxigenoterapia"),
    ]
    for label_ex, pat_ex, cat_ex, sn_ex in examenes_extra:
        if re.search(pat_ex, texto, re.IGNORECASE):
            if not any(sn_ex.lower() in t.descripcion.lower() or t.descripcion.lower() in label_ex.lower() for t in tareas if t.categoria == cat_ex):
                _add_tarea(cat_ex, label_ex, "Enfermería / TENS en Box", sn_ex)

    # Sueros EV
    for m_sf in re.finditer(
        r"\b(suero\s+(?:fisiol[óo]gico(?:\s+0[.,]9%?)?|glucosado(?:\s+\d+%?)?|ringer)|ringer\s+lactato|\bsf\s*0[.,]9%?)(?:\s+(\d+\s*(?:ml|cc|l)))?(?:\s+(ev|iv|en\s+bolo|en\s+infusi[óo]n))?",
        texto,
        re.IGNORECASE,
    ):
        nom_sf = m_sf.group(1).strip()
        if nom_sf.lower().startswith("sf"):
            nom_sf = "Suero Fisiológico 0.9%"
        else:
            nom_sf = re.sub(r"\bFisiologico\b", "Fisiológico", nom_sf.title())
        vol = m_sf.group(2).strip() if m_sf.group(2) else "500 ml"
        via_sf = (m_sf.group(3) or "EV").upper()
        _add_tarea("suero", nom_sf, f"{vol} {via_sf}".strip(), nom_sf)

    # 4. Segmentación por cláusulas para separar Fármacos en Box vs Receta Médica Ambulatoria
    # Insertar separadores antes de marcadores clave para evitar mezclar acciones en una misma oración larga
    texto_prep = re.sub(
        r"\b(?=(?:receta(?:\s+m[ée]dica)?\s*:?|se\s+(?:deja\s+)?receta|indico\s+receta|para\s+(?:la\s+casa|domicilio)\s*:?|al\s+alta\s*:?|administrar\s+|en\s+box\s*:?))",
        " | ",
        texto,
        flags=re.IGNORECASE,
    )
    clausulas_raw = [c.strip() for c in re.split(r"(?<!\d)\.(?!\d)|[;\n\|]+", texto_prep) if c.strip()]

    CATALOGO_FARMACOS = [
        "amoxicilina con ácido clavulánico", "amoxicilina con acido clavulanico", "amoxicilina ácido clavulánico",
        "amoxicilina acido clavulanico", "amoxicilina clavulánico", "amoxicilina clavulanico",
        "sulfato de magnesio", "penicilina benzatina", "salbutamol", "bromuro de ipratropio", "sales de rehidratación",
        "paracetamol", "ibuprofeno", "ketorolaco", "metamizol", "dipirona", "diclofenaco",
        "naproxeno", "ketoprofeno", "tramadol", "celecoxib", "ácido mefenámico",
        "amoxicilina", "azitromicina", "ceftriaxona", "ciprofloxacino", "levofloxacino",
        "cefadroxilo", "cloxacilina", "cotrimoxazol", "metronidazol", "nitrofurantoína",
        "omeprazol", "esomeprazol", "famotidina", "domperidona", "ondansetrón", "ondansetron",
        "metoclopramida", "pargeverina", "viadil", "loperamida",
        "budesonida", "prednisona", "hidrocortisona", "betametasona", "dexametasona",
        "clorfenamina", "loratadina", "cetirizina", "levocetirizina",
        "losartán", "losartan", "enalapril", "amlodipino", "labetalol", "furosemida", "metformina",
        "insulina cristalina", "aspirina", "ácido acetilsalicílico", "clopidogrel",
        "atorvastatina", "nitroglicerina", "ciclobenzaprina", "clonazepam", "fluconazol",
    ]
    patron_farmacos_cat = "|".join(re.escape(f) for f in sorted(CATALOGO_FARMACOS, key=len, reverse=True))

    recetas: List[MedicamentoRecetaIA] = []
    vistos_receta = set()

    def _add_receta(farmaco: str, pos: dict, ind_extra: str = ""):
        clean_f = re.sub(r"\s+", " ", farmaco.strip(" .,;:-"))
        if not clean_f or "suero" in clean_f.lower():
            return
        k = (clean_f.lower(), pos.get("frecuencia", "").lower(), pos.get("duracion", "").lower())
        if k in vistos_receta:
            return
        vistos_receta.add(k)
        recetas.append(MedicamentoRecetaIA(
            farmaco=clean_f[:1].upper() + clean_f[1:],
            dosis=pos.get("dosis") or "Según indicación",
            via=pos.get("via") or "Oral (VO)",
            frecuencia=pos.get("frecuencia") or "Según indicación",
            duracion=pos.get("duracion") or "Según indicación médica",
            indicaciones=ind_extra,
        ))

    STOP_WORDS_FARMACO = {
        "cada", "por", "para", "con", "sin", "hacia", "desde", "entre", "sobre", "durante",
        "paciente", "adulto", "pediatrico", "pediátrico", "toma", "muestra", "examen",
        "examenes", "exámenes", "solicitar", "pedir", "administrar", "receta", "recetar",
        "diagnostico", "diagnóstico", "suero", "dosis", "hora", "horas", "dias", "días",
        "oral", "caja", "urgencia", "urgencias", "indicaciones", "indica", "deja",
    }

    for cl in clausulas_raw:
        cl_low = cl.lower()
        ctx_receta = bool(re.search(
            r"\b(?:receta(?:\s+m[ée]dica)?|se\s+receta|recetar|prescribo|al\s+alta|en\s+domicilio|para\s+(?:su|la)?\s*casa|ambulatori[oa]|se\s+env[íi]a\s+con)\b",
            cl_low,
        ))
        ctx_box = bool(re.search(
            r"\b(?:en\s+box|en\s+urgencia|administrar|pasar\s+ev|dosis\s+[úu]nica|ahora\b|stat\b|bolo\b)\b",
            cl_low,
        ))

        # Dividir múltiples medicamentos en una misma cláusula sin romper 'ácido clavulánico' ni 'cada X hrs por Y días'
        subsegs = re.split(
            r"\s*,\s*|\s+(?:y|e)\s+(?=(?:" + patron_farmacos_cat + r"|suero\b|ringer\b|sf\b|(?!cada\b|por\b|durante\b|para\b)[a-záéíóúñ]{4,}\s+(?:\d|por\s+\d|cada\s+\d|vo\b|ev\b|im\b)))",
            cl,
            flags=re.IGNORECASE,
        )

        for seg in subsegs:
            seg_clean = seg.strip()
            if not seg_clean or re.match(r"^(?:suero|ringer|sf)\b", seg_clean, re.IGNORECASE):
                continue

            m_cat = re.search(rf"\b({patron_farmacos_cat})\b(.*)$", seg_clean, re.IGNORECASE)
            farmaco_nombre = ""
            cola_pos = ""
            if m_cat:
                farmaco_nombre = m_cat.group(1).strip()
                cola_pos = m_cat.group(2).strip()
            elif not re.search(r"\b(?:suero|ringer)\b", seg_clean, re.IGNORECASE):
                # Respaldo genérico para fármacos fuera de catálogo cuando hay dosis, frecuencia o duración explícita
                m_gen = re.search(
                    r"\b([a-záéíóúñ]{4,}(?:\s+[a-záéíóúñ]{4,})?)\s+((?:\d+(?:[.,]\d+)?\s*(?:mg|g|gr|mcg|ug|ui|ml|gotas?|comp(?:rimido)?s?)\b(?!\s*/\s*(?:dl|l|ml|kg|m2)\b)|(?:por|durante)\s+\d+\s*d[íi]as?|cada\s+\d+\s*(?:h|hr|hrs|horas?)).*)$",
                    seg_clean,
                    re.IGNORECASE,
                )
                if m_gen:
                    cand = re.sub(
                        r"^(?:se\s+receta|receta\s+(?:de|m[ée]dica)?|recetar|administrar|indicar|indico|prescribir|iniciar|dar|dejar|con)\s+",
                        "",
                        m_gen.group(1).strip(),
                        flags=re.IGNORECASE,
                    ).strip()
                    palabras = [w.lower() for w in cand.split()]
                    if cand and len(cand) >= 4 and not any(w in STOP_WORDS_FARMACO for w in palabras) and not es_termino_no_farmaco(cand):
                        farmaco_nombre = cand
                        cola_pos = m_gen.group(2).strip()

            if not farmaco_nombre:
                continue

            pos = _extraer_posologia_completa(cola_pos, defecto_via="Oral (VO)" if ctx_receta else "")
            es_parenteral = pos["via"] in ("EV", "IM", "SC")
            tiene_duracion = bool(pos["duracion"])
            tiene_frecuencia_amb = bool(pos["frecuencia"]) and not es_parenteral

            if tiene_duracion or (ctx_receta and not (es_parenteral and ctx_box)) or (tiene_frecuencia_amb and not ctx_box):
                if not pos["via"]:
                    pos["via"] = "Oral (VO)"
                _add_receta(farmaco_nombre, pos)
            else:
                via_box = pos["via"] or "Según indicación"
                det_partes = [p for p in (pos["dosis"] if pos["dosis"] != "Según indicación" else "", via_box, pos["frecuencia"]) if p]
                dosis_via_txt = " ".join(det_partes).strip() or "Administrar en Box"
                _add_tarea("farmaco", farmaco_nombre, dosis_via_txt, farmaco_nombre)

    return EvaluacionMedicaIA(
        diagnosticos=diagnosticos,
        tareas_enfermeria=tareas,
        receta_medica=recetas,
        resumen_plan=texto,
    )


def procesar_evaluacion_medica_ia(
    texto_libre: str,
    api_key: Optional[str] = None,
    url_snowstorm: Optional[str] = None,
    model: Optional[str] = None,
    motor_ia: Optional[str] = None,
) -> dict:
    """
    Pipeline IA para el Módulo 3 (Médico de Turno):
    1. Extrae diagnósticos, tareas para Enfermería/TENS (exámenes, toma de muestras, fármacos en Box,
       sueros y procedimientos) y receta médica ambulatoria (ej. 'paracetamol por 2 dias cada 24 hrs').
    2. Normaliza diagnósticos y tareas con SNOMED CT vía Elasticsearch + Snowstorm en paralelo.
    3. Devuelve borrador editable listo para revisión y aceptación del Médico.
    """
    t0 = time.time()
    texto = (texto_libre or "").strip()
    if not texto:
        raise ValueError("Debes escribir texto clínico antes de extraer con IA.")

    cfg = cargar_configuracion()
    url_snowstorm = url_snowstorm or obtener_url_servidor_snomed(cfg)
    model = model or cfg.get("modelo_ia", "gemini-flash-lite-latest")
    motor_solicitado = (motor_ia or cfg.get("motor_ia", "local")).lower()
    usar_nube = motor_solicitado == "gemini"

    eval_ia: Optional[EvaluacionMedicaIA] = None
    motor_usado = "Motor NLP Clínico Local"

    if motor_solicitado == "gemini":
        client = obtener_cliente_gemini(api_key, timeout_ms=12000)
        if client:
            try:
                config = types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT_MEDICO_BOX,
                    response_mime_type="application/json",
                    response_schema=EvaluacionMedicaIA,
                    temperature=0.1,
                )
                resp = ejecutar_con_failover(
                    client=client,
                    contents=f"Analiza y clasifica la siguiente indicación / evolución médica:\n\n{texto}",
                    config=config,
                    modelo_preferido=model,
                )
                eval_ia = EvaluacionMedicaIA(**json.loads(resp.text))
                motor_usado = f"Gemini Cloud ({ULTIMA_EJECUCION_IA.get('modelo', model)})"
            except Exception as e:
                logger.warning(f"Fallo Gemini evaluación médica ({e}). Usando extractor local.")

    if eval_ia is None:
        eval_ia = _extraccion_evaluacion_medica_local(texto)
        lat_ia_ms = round((time.time() - t0) * 1000, 1)
        if motor_solicitado == "ollama" and comprobar_ollama_disponible():
            try:
                datos_ol = ejecutar_con_ollama(
                    texto_libre=texto,
                    system_prompt=SYSTEM_PROMPT_MEDICO_BOX,
                    schema_dict=EvaluacionMedicaIA.model_json_schema(),
                    modelo=model if (model and "gemini" not in model.lower()) else None,
                    timeout=6.0,
                )
                eval_ia = EvaluacionMedicaIA(**datos_ol)
                motor_usado = "Ollama Local"
            except Exception as e:
                logger.warning(f"Fallo Ollama evaluación médica ({e}). Manteniendo NLP Clínico Local.")
        else:
            motor_usado = f"NLP Clínico Local ({lat_ia_ms} ms)"

    lat_ia_ms = round((time.time() - t0) * 1000, 1)
    t_snomed = time.time()

    # Filtrar signos vitales medidos que cualquier LLM pudiera haber incluido en diagnósticos médicos
    eval_ia.diagnosticos = [
        d for d in eval_ia.diagnosticos
        if d.termino and not es_signo_vital_o_medicion_no_codificable(d.termino, tipo=d.tipo or "diagnostico")
    ]

    # Normalizar diagnósticos, tareas y receta médica con SNOMED CT en paralelo
    snomed_jobs: List[Tuple[str, int, str, str]] = []
    for idx, d in enumerate(eval_ia.diagnosticos):
        snomed_jobs.append(("diag", idx, d.termino, d.tipo or "diagnostico"))
    for idx, tr in enumerate(eval_ia.tareas_enfermeria):
        q_term = (tr.termino_snomed or tr.descripcion or "").strip()
        if q_term:
            tipo_s = "procedimiento" if tr.categoria in ("examen", "toma_muestra", "procedimiento") else "medicamento"
            snomed_jobs.append(("tarea", idx, q_term, tipo_s))
    for idx, rec in enumerate(eval_ia.receta_medica):
        f_rec = (rec.farmaco or "").strip()
        if f_rec and not es_termino_no_farmaco(f_rec):
            snomed_jobs.append(("receta", idx, f_rec, "medicamento"))

    def _run_snomed(job: Tuple[str, int, str, str]):
        kind, idx, term, tipo_s = job
        res = resolver_snomed(termino=term, tipo=tipo_s, url_snowstorm=url_snowstorm, usar_ia_nube=usar_nube)
        return kind, idx, res

    if len(snomed_jobs) > 1:
        with ThreadPoolExecutor(max_workers=min(8, len(snomed_jobs))) as pool:
            snomed_res = list(pool.map(_run_snomed, snomed_jobs))
    else:
        snomed_res = [_run_snomed(j) for j in snomed_jobs]

    diag_map = {idx: res for kind, idx, res in snomed_res if kind == "diag"}
    tarea_map = {idx: res for kind, idx, res in snomed_res if kind == "tarea"}
    receta_map = {idx: res for kind, idx, res in snomed_res if kind == "receta"}

    diagnosticos_out = []
    for idx, d in enumerate(eval_ia.diagnosticos):
        norm = diag_map.get(idx)
        diagnosticos_out.append({
            "termino_original": d.termino,
            "termino_preferido": (norm.termino_preferido if norm and norm.concept_id else d.termino),
            "concept_id": (norm.concept_id or "") if norm else "",
            "tipo": "diagnostico" if (d.tipo or "diagnostico") != "sintoma" else "sintoma",
            "mapeado": bool(norm and norm.mapeado),
            "fuente_resolucion": norm.fuente_resolucion if norm else None,
        })

    CAT_VALIDAS = {"examen", "toma_muestra", "farmaco", "suero", "procedimiento"}
    tareas_out = []
    for idx, tr in enumerate(eval_ia.tareas_enfermeria):
        cat_clean = (tr.categoria or "").strip().lower()
        if cat_clean not in CAT_VALIDAS:
            cat_clean = _clasificar_categoria_tarea_medico(tr.descripcion)
        norm = tarea_map.get(idx)
        if cat_clean in ("farmaco", "suero") and es_termino_no_farmaco(tr.descripcion):
            continue
        tareas_out.append({
            "categoria": cat_clean,
            "descripcion": tr.descripcion,
            "dosis_via": tr.dosis_via or "Según indicación",
            "codigo_snomed": (norm.concept_id or "") if norm else "",
            "termino_preferido_snomed": (norm.termino_preferido or tr.descripcion) if norm else tr.descripcion,
        })

    recetas_out = []
    for idx, r in enumerate(eval_ia.receta_medica):
        f_nom = (r.farmaco or "").strip()
        if not f_nom or es_termino_no_farmaco(f_nom):
            continue
        norm_r = receta_map.get(idx)
        if not (norm_r and norm_r.mapeado and norm_r.concept_id):
            continue
        recetas_out.append({
            "farmaco": f_nom,
            "dosis": r.dosis or "Según indicación",
            "via": r.via or "Oral (VO)",
            "frecuencia": r.frecuencia or "Según indicación",
            "duracion": r.duracion or "Según indicación médica",
            "indicaciones": r.indicaciones or "",
            "concept_id": norm_r.concept_id,
            "termino_preferido": norm_r.termino_preferido or f_nom,
            "mapeado": True,
        })

    lat_snomed_ms = round((time.time() - t_snomed) * 1000, 1)
    lat_total_ms = round((time.time() - t0) * 1000, 1)

    return {
        "ok": True,
        "diagnosticos": diagnosticos_out,
        "tareas_enfermeria": tareas_out,
        "receta_medica": recetas_out,
        "resumen_plan": eval_ia.resumen_plan or texto,
        "telemetria": {
            "motor_ia_usado": motor_usado,
            "latencia_ia_ms": lat_ia_ms,
            "latencia_snomed_ms": lat_snomed_ms,
            "latencia_total_ms": lat_total_ms,
        },
    }


if __name__ == "__main__":

    print("Módulo agente_clinico listo.")

    inicializar_bd()

    print("Few-shot dinámico generado para el prompt:")

    print(_construir_system_prompt())

