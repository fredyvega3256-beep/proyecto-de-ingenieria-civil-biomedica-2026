from typing import List, Optional
from pydantic import BaseModel, Field

class MedicamentoPrescrito(BaseModel):
    farmaco: str = Field(description="Nombre o principio activo del fármaco")
    dosis: Optional[str] = Field(default=None, description="Dosis administrada o prescrita")
    via: Optional[str] = Field(default=None, description="Vía de administración (oral, EV, IM, etc.)")
    concept_id: Optional[str] = Field(default=None, description="Código SNOMED CT verificado del fármaco o sustancia")
    termino_preferido: Optional[str] = Field(default=None, description="Descripción preferida oficial en SNOMED CT")
    fsn: Optional[str] = Field(default=None, description="Nombre completamente especificado (FSN) farmacéutico en SNOMED CT")
    mapeado: bool = Field(default=False, description="Indica si el fármaco fue verificado contra SNOMED CT")
    fuente_resolucion: Optional[str] = Field(default=None, description="Origen que validó el código SNOMED CT del fármaco")

class EntidadClinica(BaseModel):
    termino: str = Field(description="Texto exacto o concepto identificado")
    tipo: str = Field(description="diagnostico, sintoma, procedimiento o antecedente")

class FichaClinicaEstructurada(BaseModel):
    edad_paciente: Optional[str] = None
    sexo_paciente: Optional[str] = None
    motivo_consulta: str = Field(description="Motivo principal por el cual acude el paciente")
    anamnesis_resumen: str = Field(description="Resumen ordenado y cronológico de la evolución clínica")
    condiciones_diagnosticos: List[EntidadClinica] = Field(description="Diagnósticos de sospecha o confirmados, síntomas y antecedentes")
    procedimientos_solicitados: List[EntidadClinica] = Field(description="Exámenes, procedimientos o intervenciones")
    medicamentos: List[MedicamentoPrescrito] = Field(description="Medicamentos mencionados en la nota")

class CandidatoSNOMED(BaseModel):
    concept_id: str = Field(description="Identificador numérico del concepto SNOMED CT")
    display: str = Field(description="Descripción o término preferido en SNOMED CT")
    system: str = Field(default="http://snomed.info/sct", description="Sistema de codificación")
    fsn: Optional[str] = Field(default=None, description="Nombre completamente especificado (FSN)")
    score: Optional[float] = Field(default=None, description="Puntaje de relevancia en Elasticsearch/SNOMED")

class EntidadNormalizadaSNOMED(BaseModel):
    termino_original: str = Field(description="Término tal como fue extraído de la nota clínica")
    tipo: str = Field(description="diagnostico, sintoma, procedimiento o antecedente")
    concept_id: Optional[str] = Field(default=None, description="Código SNOMED CT asignado")
    termino_preferido: Optional[str] = Field(default=None, description="Término oficial / preferido de SNOMED CT")
    fsn: Optional[str] = Field(default=None, description="Nombre completamente especificado (FSN) en SNOMED CT")
    mapeado: bool = Field(default=False, description="Indica si se logró mapear con éxito")
    confianza: float = Field(default=0.0, description="Nivel de confianza del mapeo (0.0 a 1.0)")
    candidatos: List[CandidatoSNOMED] = Field(default_factory=list, description="Lista de conceptos candidatos alternativos")
    validado_por_humano: bool = Field(default=False, description="True si fue confirmado o corregido por un médico")
    fuente_resolucion: Optional[str] = Field(default=None, description="Origen que asignó el código (Elasticsearch Local, Snowstorm, Catálogo, SQLite, FHIR)")
    latencia_ms: Optional[float] = Field(default=None, description="Tiempo en ms que tomó resolver esta entidad")

class TelemetriaEjecucion(BaseModel):
    latencia_total_ms: float = Field(default=0.0, description="Tiempo total del pipeline en milisegundos")
    latencia_ia_ms: float = Field(default=0.0, description="Tiempo de extracción clínica (IA / NLP) en milisegundos")
    latencia_snomed_ms: float = Field(default=0.0, description="Tiempo de normalización SNOMED CT + Elasticsearch en milisegundos")
    motor_ia_solicitado: str = Field(default="local", description="Modo de IA solicitado por el usuario (local, gemini, auto)")
    motor_ia_usado: str = Field(default="Local", description="Detalle del motor y modelo que ejecutó la extracción")
    servidor_snomed_usado: str = Field(default="Local (Elasticsearch + Snowstorm)", description="Servidor terminológico empleado")
    total_entidades: int = Field(default=0, description="Total de diagnósticos, síntomas y procedimientos extraídos")
    entidades_mapeadas: int = Field(default=0, description="Total de entidades que recibieron código SNOMED CT")
    tasa_exito_pct: float = Field(default=100.0, description="Porcentaje de éxito en asignación SNOMED CT")

class FichaClinicaNormalizada(BaseModel):
    edad_paciente: Optional[str] = None
    sexo_paciente: Optional[str] = None
    motivo_consulta: str = Field(description="Motivo principal de consulta")
    anamnesis_resumen: str = Field(description="Resumen clínico ordenado")
    condiciones_diagnosticos: List[EntidadNormalizadaSNOMED] = Field(description="Diagnósticos normalizados con SNOMED CT")
    procedimientos_solicitados: List[EntidadNormalizadaSNOMED] = Field(description="Procedimientos normalizados con SNOMED CT")
    medicamentos: List[MedicamentoPrescrito] = Field(description="Medicamentos extraídos")
    texto_original: Optional[str] = Field(default=None, description="Texto clínico original que originó la ficha")
    telemetria: Optional[TelemetriaEjecucion] = Field(default=None, description="Métricas de latencia, motor IA y éxito terminológico")


class TareaEnfermeriaIA(BaseModel):
    categoria: str = Field(description="examen, toma_muestra, farmaco, suero o procedimiento")
    descripcion: str = Field(description="Nombre del examen, toma de muestra, fármaco a administrar, suero o procedimiento")
    dosis_via: Optional[str] = Field(default="Según indicación", description="Dosis, vía, o detalle operativo para Enfermería/TENS")
    termino_snomed: Optional[str] = Field(default=None, description="Término atómico para buscar en SNOMED CT")


class MedicamentoRecetaIA(BaseModel):
    farmaco: str = Field(description="Nombre o principio activo del medicamento recetado al paciente")
    dosis: Optional[str] = Field(default="Según indicación", description="Dosis por toma (ej. 500 mg)")
    via: Optional[str] = Field(default="Oral", description="Vía de administración ambulatoria")
    frecuencia: Optional[str] = Field(default="Según indicación", description="Frecuencia horaria (ej. Cada 24 hrs, Cada 8 hrs)")
    duracion: Optional[str] = Field(default="Según indicación médica", description="Duración del tratamiento (ej. Por 2 días, Por 7 días)")
    indicaciones: Optional[str] = Field(default="", description="Indicaciones adicionales de la receta para el paciente")


class EvaluacionMedicaIA(BaseModel):
    diagnosticos: List[EntidadClinica] = Field(default_factory=list, description="Diagnósticos clínicos confirmados o presuntivos")
    tareas_enfermeria: List[TareaEnfermeriaIA] = Field(default_factory=list, description="Exámenes, toma de muestras, sueros, procedimientos y fármacos a administrar en el Box por Enfermería/TENS")
    receta_medica: List[MedicamentoRecetaIA] = Field(default_factory=list, description="Medicamentos recetados ambulatorios para entregar receta al paciente (ej. con duración por X días o indicación de receta/alta)")
    resumen_plan: Optional[str] = Field(default="", description="Resumen breve de la evolución y plan médico")


class SeccionesIPSExtraPayload(BaseModel):
    inmunizaciones: Optional[List[dict]] = Field(default=None, description="Lista de inmunizaciones (Immunization-uv-ips)")
    resultados: Optional[List[dict]] = Field(default=None, description="Resultados de laboratorio o imágenes (Observation-results-uv-ips)")
    dispositivos_medicos: Optional[List[dict]] = Field(default=None, description="Dispositivos médicos en uso (DeviceUseStatement-uv-ips)")
    alertas: Optional[List[dict]] = Field(default=None, description="Alertas clínicas críticas (Flag-alert-uv-ips)")
    problemas_pasados: Optional[List[dict]] = Field(default=None, description="Antecedentes de problemas pasados resueltos (Condition resolved)")
    embarazo: Optional[dict] = Field(default=None, description="Estado de embarazo y fecha probable de parto (Observation-pregnancy-*)")
    estado_funcional: Optional[List[dict]] = Field(default=None, description="Estado funcional y dependencia (LOINC 47420-5)")
    voluntades_anticipadas: Optional[List[dict]] = Field(default=None, description="Voluntades anticipadas / directrices (Consent 42348-3)")
    plan_cuidado: Optional[List[dict]] = Field(default=None, description="Plan de cuidados continuos (CarePlan 18776-5)")
    relato_paciente: Optional[str] = Field(default=None, description="Relato, metas y preferencias del paciente (LOINC 81338-6)")
