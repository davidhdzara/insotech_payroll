{
    'name': 'Colombia - Nómina',
    'version': '19.0.1.0.26',
    'category': 'Human Resources/Payroll',
    'countries': ['co'],
    'summary': 'Generación y envío de Nómina Electrónica a la DIAN (Resolución 000013 de 2021)',
    'description': """
Nómina Electrónica Colombia - DIAN
===================================

Módulo completo para la generación y transmisión de la Nómina Electrónica
Individual y Notas de Ajuste ante la DIAN, conforme a la Resolución 000013
de 2021.

Funcionalidades principales:
- Generación de XML UBL 2.1 para Nómina Individual Electrónica
- Generación de Notas de Ajuste (Reemplazar / Eliminar)
- Firma digital XAdES-BES con certificado .p12
- Envío al WebService de la DIAN (habilitación y producción)
- Cálculo de CUNE (Código Único de Nómina Electrónica)
- Reportes UGPP (Unidad de Gestión Pensional y Parafiscales)
- Cálculo automático de Retención en la Fuente (Procedimiento 1 y 2)
- Provisiones automáticas (Prima, Cesantías, Intereses, Vacaciones) vía reglas invisibles
- Liquidación de contrato (cálculo automático)
- Integración con módulo de ausencias (hr.leave)
- Representación gráfica (PDF) con QR
- 40+ reglas salariales preconfiguradas
    """,
    'author': 'InSoTech - Infinity Solutions Technology S.A.S',
    'website': 'https://insotech.it',
    'license': 'LGPL-3',
    'depends': [
        'hr_payroll',
        'hr_payroll_account',
        'account',
        'l10n_co',
        'l10n_latam_base',
        'hr_holidays',
        'hr_payroll_holidays',          # Q-124: la ausencia «por aplazar» (se instala sola con nómina y ausencias)
        'hr_work_entry_holidays',
        'certificate',
    ],
    'external_dependencies': {
        'python': [
            'cryptography',
            'lxml',
            'requests',
            'openpyxl',
        ],
    },
    'data': [
        # Security
        'security/ir.model.access.csv',
        'security/l10n_co_ne_exchange_security.xml',
        'security/l10n_co_company_security.xml',
        'security/l10n_co_ne_documento_security.xml',
        'security/l10n_co_payslip_ajuste_security.xml',
        'security/l10n_co_payslip_concepto_security.xml',
        'security/l10n_co_payslip_calculo_security.xml',
        'security/l10n_co_employee_pacto_security.xml',
        'security/l10n_co_employee_descanso_security.xml',
        'security/l10n_co_ne_consecutivo_security.xml',
        # Data
        'data/ir_sequence_data.xml',
        'data/l10n_co_rule_parameters_data.xml',
        'data/l10n_co_pila_ciiu.xml',
        'data/hr_payroll_dashboard_warning_data.xml',
        'data/hr_payroll_structure_data.xml',
        'data/l10n_co_embargo_input_types_data.xml',
        'data/l10n_co_horas_extra_input_types_data.xml',
        'data/l10n_co_novedades_input_types_data.xml',
        'data/l10n_co_ausencias_data.xml',
        'data/l10n_co_work_entry_types_dias_data.xml',
        'data/hr_payroll_structure_special_data.xml',
        'data/l10n_co_reintegro_data.xml',
        'data/hr_salary_rule_alinear_nativas.xml',
        'data/hr_salary_rule_auto_deductions.xml',
        'data/hr_salary_rule_tercero_origen.xml',
        'data/hr_payslip_input_type_unidad.xml',
        'data/hr_payslip_conceptos_pendientes.xml',
        'data/l10n_co_ne_consecutivos_pendientes.xml',
        'data/hr_retefuente_data.xml',
        'data/ir_cron_habilitacion.xml',
        'data/ir_cron_dian_status_recheck.xml',
        'data/ir_cron_documento_send.xml',
        'data/mail_template_representacion_grafica.xml',
        'data/ir_config_parameter_dian_data.xml',
        'data/l10n_latam_identification_type_dian_code_data.xml',
        'data/hr_payroll_open_modules_domain_data.xml',
        # Views
        'wizard/hr_payslip_send_views.xml',
        'wizard/hr_payslip_registrar_pago_views.xml',
        'wizard/hr_payslip_dias_prestaciones_views.xml',
        'wizard/l10n_co_ne_certification_wizard_views.xml',
        'views/l10n_co_ne_operation_mode_views.xml',
        # AUD-DIAN-34 (2026-10-04): hr_retefuente_views.xml debe cargar
        # ANTES de hr_salary_rule_views.xml -- define el menu
        # menu_l10n_co_nomina_colombia_config que hr_salary_rule_views.xml
        # usa como parent. Orden anterior rompia -i en instalacion
        # limpia (nunca se detecto porque siempre se probo sobre un
        # modulo ya instalado, -u en vez de -i).
        'views/hr_retefuente_views.xml',
        'views/hr_salary_rule_views.xml',
        'views/hr_payslip_input_type_views.xml',
        'views/hr_salary_rule_category_views.xml',
        'views/hr_payroll_structure_views.xml',
        # res_config_settings_views.xml debe cargar DESPUES de
        # hr_salary_rule_views.xml -- su boton "Abrir Cuentas
        # Contables" referencia action_hr_salary_rule_account_ne,
        # definida ahi.
        'views/res_partner_views.xml',
        'views/res_config_settings_views.xml',
        'views/hr_employee_views.xml',
        # v19 (H-V19-14, bloque 2): los campos del contrato viven en hr.version y se editan en la ficha del
        # empleado (grupos propios en la pestaña nativa «Nómina»); van DESPUES de hr_employee_views.xml.
        'views/hr_contract_views.xml',
        'views/hr_contract_deductions_views.xml',
        'views/hr_contract_retefuente_views.xml',
        'views/hr_leave_prorroga_views.xml',
        'views/hr_payslip_views.xml',
        'views/hr_payslip_conceptos_views.xml',
        'views/hr_payslip_calculo_views.xml',
        'views/l10n_co_ne_consecutivo_views.xml',
        'views/l10n_co_ne_exchange_views.xml',
        'views/l10n_co_nomina_ugpp_views.xml',
        'views/l10n_co_cesantias_views.xml',
        # Despues de ugpp_views: usa su menu menu_l10n_co_nomina_reportes.
        'views/l10n_co_ne_documento_views.xml',
        'views/hr_salary_attachment_views.xml',
        # Reports
        'report/hr_payslip_ne_report.xml',
        'data/mail_template_comprobante_colombia.xml',      # Q-72: después del informe que adjunta
        'report/comprobante_pago_report.xml',
        'report/representacion_grafica_report.xml',
        'report/ugpp_oficio_report.xml',
        # Wizards
        'wizard/l10n_co_nomina_ugpp_wizard_views.xml',
        'wizard/hr_liquidacion_wizard_views.xml',
        'views/l10n_co_pila_ciiu_views.xml',
        'wizard/l10n_co_ne_status_cune_wizard_views.xml',
        'wizard/hr_pila_wizard_v2_views.xml',
        'views/l10n_co_pila_planilla_views.xml',
    ],
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': True,
    'auto_install': False,
}
