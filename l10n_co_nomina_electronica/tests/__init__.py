from . import test_cune
from . import test_leave_integration
from . import test_dian_response_parser
from . import test_dian_matching
from . import test_ne_consecutive

from . import test_ne_xml_namespaces
from . import test_habilitacion_engine
from . import test_input_types
from . import test_dian_status_recheck
from . import test_dias_trabajados
from . import test_dian_config
from . import test_rule_parameters_exist
from . import test_liquidacion_indemnizacion
from . import test_liquidacion_fecha_parametros
from . import test_liquidacion_vacaciones
from . import test_pdf_recibo_neto
from . import test_cantidad_real
from . import test_prima_neto
from . import test_liquidacion_tramo_ausencias
from . import test_liquidacion_inicio_tramo
from . import test_liquidacion_incapacidades
from . import test_estructuras_sin_dias_trabajados
from . import test_dian_pais_moneda
from . import test_liquidacion_wizard_departure
from . import test_ausencias_nomina
from . import test_tipo_documento_dian
from . import test_identificacion_sincronizada
from . import test_pago_cuenta_bancaria
from . import test_migracion_identificacion
from . import test_ui_sin_colores_propios
from . import test_certification_wizard_period
from . import test_localizacion_nomina
from . import test_migracion_payroll_package
from . import test_structure_type_default
from . import test_arl_clase_riesgo
from . import test_net_wage
from . import test_contrato_etiquetas
from . import test_nota_ajuste_eliminar
from . import test_consulta_estado_por_cune
from . import test_actividad_economica_arl
from . import test_terceros_entidades
from . import test_terceros_deducciones_contrato
from . import test_libranzas_tope
from . import test_asiento_tercero
from . import test_asiento_por_tercero
from . import test_asiento_importes_fijos
from . import test_embargos_refactor
from . import test_embargo_nombre_linea
from . import test_formatos_de_mensajes
from . import test_porcentaje_horas_dominicales
from . import test_validacion_afiliacion
from . import test_pension_no_exigida
from . import test_aprendiz_regimen
from . import test_aprendiz_prestaciones
from . import test_aprendiz_apoyo
from . import test_pago_dominical_mensual
from . import test_dia_de_descanso
from . import test_liquidacion_embargo_libranza
from . import test_ibc_unico
from . import test_dias_cotizados
from . import test_ibc_mensual
from . import test_ibc_mes_anterior
from . import test_pila_planilla
from . import test_pila_horas_laboradas
from . import test_pila_ubicacion_laboral
from . import test_pila_cotizantes
from . import test_exoneracion_114_1
from . import test_ne_consecutivo_sin_huecos
from . import test_habilitacion_permisos
from . import test_nombres_empleado
from . import test_ugpp_dias
from . import test_ugpp_marco
from . import test_ugpp_aportante
from . import test_ugpp_conceptos
from . import test_ugpp_agrupador
from . import test_ugpp_oficio
from . import test_ugpp_info_nomina
from . import test_ugpp_soportes
from . import test_comprobante_colilla
from . import test_desglose_recibo
from . import test_comprobantes_agrupador
from . import test_comprobante_pago
from . import test_conciliacion_comprobantes
from . import test_representacion_grafica
from . import test_representacion_grafica_informe
from . import test_representacion_entrega
from . import test_recibos_solapados
from . import test_sln_aportes
from . import test_ajustes_generales
from . import test_dias_prestacion
from . import test_incapacidad_piso_smmlv
from . import test_liquidacion_prima_ibc
from . import test_jornada_15_julio_parametros
from . import test_retefuente_config_anio
from . import test_renta_exenta_tope
from . import test_retefuente_limite_global
from . import test_retefuente_regla_unica
from . import test_migracion_max_renta_exenta
from . import test_contrato_integral_piso
from . import test_multiempresa_inercia
from . import test_secuencias_por_compania
from . import test_retefuente_config_compartida
from . import test_multiempresa_aislamiento
from . import test_multiempresa_descubrimiento
from . import test_multiempresa_seguridad
from . import test_oficial_genera_xml
from . import test_guarda_de_transmision
from . import test_porcentajes_deducciones_xml
from . import test_oficial_alcance
from . import test_informes_compania_del_recibo
from . import test_inercia_informes
from . import test_periodos_cruzan_mes
from . import test_periodos_ibc_semanal
from . import test_nota_cambio_tipo_documento
from . import test_guarda_duracion_periodo
from . import test_alinear_reglas_nativas
from . import test_aviso_periodicidad
from . import test_application_response_adjunto
from . import test_marcar_lote_pagado
from . import test_liquidacion_empleado_archivado
from . import test_informe_recibo_colombiano
from . import test_vista_partner_entidad_nomina
from . import test_wizards_compania_del_registro
from . import test_vistas_por_pais
from . import test_aviso_anio_siguiente
from . import test_defaults_sin_asumir
from . import test_tabla_marginal_parametros
from . import test_incapacidad_misma_enfermedad
from . import test_incapacidad_prorroga_vinculo
from . import test_incapacidad_base_ibc
from . import test_incapacidad_variacion_ibc
from . import test_constantes_184
from . import test_ajustes_compania_mexicana
from . import test_documento_mixin_carga
from . import test_documento_merge
from . import test_documento_fusion_real
from . import test_liquidacion_sln_ibc
from . import test_redondeo_dias_xml
from . import test_incapacidad_tramo_prorroga
from . import test_tiempo_laborado_360
from . import test_dian_message
from . import test_documento_modelo
from . import test_fecha_pago
from . import test_documento_preparar
from . import test_documento_xml
from . import test_documento_reembolsos
from . import test_reembolso_botones
from . import test_reembolso_pagado
from . import test_pantallas_lote1
from . import test_documento_generar
from . import test_documento_generar_real
from . import test_dian_respuesta
from . import test_company_validar_config
from . import test_neutralize
from . import test_documento_enviar
from . import test_envio_ya_procesado
from . import test_envio_por_recibo_incierto
from . import test_codigos_dane_xml
from . import test_liquidacion_retiro_con_quincena
from . import test_habilitacion_set_aceptado
from . import test_nota_ajuste
from . import test_nota_ajuste_crear
from . import test_nota_ajuste_enviar
from . import test_documento_cune
from . import test_payslip_send_correo
from . import test_documento_cola
from . import test_documento_segmentos
from . import test_documento_reconsulta
from . import test_documento_asistente
from . import test_historia_habilitacion
from . import test_ciclo_recibo_produccion
from . import test_plazo_bloqueante
from . import test_hora_bogota
from . import test_flujo_usuario_real
from . import test_migracion_vistas_211
from . import test_neto_redondeo
from . import test_exchange_nombre_descarga
from . import test_salario_mes
from . import test_pagar_neto
from . import test_pagar_efectivo
from . import test_result_rules_lectura
from . import test_neto_entradas_multiples
from . import test_colilla_dias_pagados
from . import test_provisiones_periodo
from . import test_dias_por_asistencia
from . import test_novedades_recalculan_hoja
from . import test_e11_pieza_1a
from . import test_novedades_formulario
from . import test_hoja_al_dia
from . import test_e11_pieza_2a
from . import test_ajuste_concepto_recibo
from . import test_conceptos_de_pago
from . import test_colilla_conceptos
from . import test_calculo_del_salario
from . import test_diario_de_las_pruebas
from . import test_ausencia_por_fecha
from . import test_habitualidad_no_salarial
from . import test_pacto_desalarizacion
from . import test_consecutivos_proteccion
from . import test_crons_inactivos
from . import test_retefuente_mes             # R-2 (doc 108)
from . import test_liquidacion_aux_y_prestaciones_ajustables
from . import test_montos_truncado          # Q-10 (.332)
from . import test_periodo_nomina_xml       # Q-17 (.332)
from . import test_fecha_pago_neto_cero     # CC-08 (.332)
from . import test_tipo_trabajador_del_contrato   # H-F3-04 (.332)
from . import test_dias_prima_vacaciones          # Q-19 (.332)
from . import test_contrato_del_recibo             # Q-15 (.332)
from . import test_lote_volver_a_borrador       # .333
from . import test_retefuente_fecha_del_mes       # F2 (.334)
from . import test_pago_anulado       # .335 clase A
from . import test_pago_anulado_documento     # .335 clase A (QA P5, P9, N4 y N5)
from . import test_recibo_reportado       # Q-111 (.347)
from . import test_novedad_ausencia       # Q-112 (.348)
from . import test_prima_variable          # CC-12 (.350)
from . import test_correo_colilla          # Q-72 (.351)
from . import test_retencion_prima_retiro   # Q-127 y Q-125 (.354)
from . import test_medios_de_pago          # Q-120 (.356)
from . import test_cesantias_anuales      # Q-78 (.358)
from . import test_asiento_conservado      # Q-118 (.361)
from . import test_ausencia_aplazada        # Q-124 (.362)
from . import test_cesantias_pendientes     # Q-134 (.363)
from . import test_intereses_cesantias_pagados
from . import test_prima_tramos
from . import test_cierre_mes
from . import test_libranza_deshacer
from . import test_pila_redondeo
from . import test_embargo_saldo
from . import test_certificacion_y_ambiente
from . import test_demo_no_es_aceptado
from . import test_numeracion_habilitacion          # Q-114
from . import test_secuencias_al_instalar          # Q-114
from . import test_cadena_de_firma          # Q-147
from . import test_liquidacion_datos_externos
