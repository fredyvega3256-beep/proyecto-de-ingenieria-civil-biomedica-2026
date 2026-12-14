"""
Script de verificación y prueba del Agente Clínico y su ciclo de aprendizaje.
"""
import os
import json
from persistencia_aprendizaje import (
    inicializar_bd,
    guardar_retroalimentacion,
    buscar_termino_validado,
    obtener_ejemplos_few_shot,
    listar_terminos_validados
)
from normalizador_snomed import resolver_snomed
from schemas import (
    FichaClinicaEstructurada,
    EntidadClinica,
    MedicamentoPrescrito
)
from agente_clinico import normalizar_ficha, _construir_system_prompt

def test_ciclo_completo():
    print("=" * 70)
    print("1. INICIALIZANDO CAPA DE PERSISTENCIA (SQLite)")
    print("=" * 70)
    inicializar_bd()
    print("Base de datos y tablas listas.")

    print("\n" + "=" * 70)
    print("2. VERIFICACIÓN DE RESOLUCIÓN TERMINOLÓGICA (Capa 3)")
    print("=" * 70)
    
    # Caso A: Jerga médica local resuelta por memoria validada
    termino_a = "dolor en fid"
    res_a = resolver_snomed(termino_a, tipo="diagnostico")
    print(f"Termino: '{termino_a}'")
    print(f"-> Mapeado: {res_a.mapeado} | SNOMED ConceptID: {res_a.concept_id} | Display: '{res_a.termino_preferido}' | Confianza: {res_a.confianza}")
    assert res_a.concept_id == "442651006"

    # Caso B: Término clínico estándar resuelto vía FHIR
    termino_b = "appendicitis"
    res_b = resolver_snomed(termino_b, tipo="diagnostico")
    print(f"\nTermino: '{termino_b}'")
    print(f"-> Mapeado: {res_b.mapeado} | SNOMED ConceptID: {res_b.concept_id} | Display: '{res_b.termino_preferido}' | Confianza: {res_b.confianza}")

    print("\n" + "=" * 70)
    print("3. PRUEBA DE NORMALIZACIÓN DE FICHA CLÍNICA ESTRUCTURADA")
    print("=" * 70)
    
    ficha_simulada = FichaClinicaEstructurada(
        edad_paciente="28 años",
        sexo_paciente="Femenino",
        motivo_consulta="Dolor abdominal agudo de 12 horas de evolución",
        anamnesis_resumen="Paciente consulta por dolor iniciado en epigastrio que migró a fosa ilíaca derecha. Febril 38.2°C, rebote positivo.",
        condiciones_diagnosticos=[
            EntidadClinica(termino="dolor en fid", tipo="diagnostico"),
            EntidadClinica(termino="guata dura con rebote", tipo="sintoma"),
            EntidadClinica(termino="apendice a punto de perforarse", tipo="diagnostico")
        ],
        procedimientos_solicitados=[
            EntidadClinica(termino="sacar apendice por laparoscopia", tipo="procedimiento")
        ],
        medicamentos=[
            MedicamentoPrescrito(farmaco="Ketorolaco", dosis="30 mg", via="EV"),
            MedicamentoPrescrito(farmaco="Ceftriaxona", dosis="1 g", via="EV")
        ]
    )

    ficha_normalizada = normalizar_ficha(ficha_simulada)
    print("\nFicha Clínica Estandarizada a SNOMED CT:")
    print(json.dumps(ficha_normalizada.model_dump(), indent=2, ensure_ascii=False))

    print("\n" + "=" * 70)
    print("4. SIMULACIÓN DE APRENDIZAJE HUMAN-IN-THE-LOOP (Capa 4)")
    print("=" * 70)
    print("Simulando que un médico corrige una expresión coloquial nueva en la interfaz:")
    nueva_jerga = "tripa tapada con dolor"
    concept_id_correcto = "81060008"
    termino_snomed = "Obstrucción intestinal"
    
    guardar_retroalimentacion(
        termino_original=nueva_jerga,
        concept_id=concept_id_correcto,
        termino_preferido=termino_snomed,
        tipo="diagnostico",
        comentario="Validado por cirujano de turno"
    )
    print(f"Guardado en SQLite: '{nueva_jerga}' -> {concept_id_correcto} ({termino_snomed})")

    # Inmediatamente después, el normalizador y el prompt deben conocerlo:
    res_nuevo = resolver_snomed(nueva_jerga)
    print(f"Resolución inmediata del nuevo término:")
    print(f"-> Mapeado: {res_nuevo.mapeado} | ConceptID: {res_nuevo.concept_id} | Display: '{res_nuevo.termino_preferido}' | Validado por humano: {res_nuevo.validado_por_humano}")
    assert res_nuevo.concept_id == concept_id_correcto

    print("\nVerificando inyección dinámica en el nuevo System Prompt del Agente:")
    prompt = _construir_system_prompt()
    assert nueva_jerga in prompt
    print("El nuevo término validado ya está presente en el Few-Shot Dinámico del LLM!")
    print("\n¡Todas las pruebas del pipeline de 4 capas fueron superadas exitosamente!")

if __name__ == "__main__":
    test_ciclo_completo()
