# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.

from . import res_company
from . import l10n_co_ne_operation_mode
from . import res_config_settings
from . import hr_employee
from . import l10n_latam_identification_type
from . import res_partner
from . import hr_contract
from . import hr_salary_rule
from . import account_move                 # Q-40: asiento de nómina editable sin cambiar importes
from . import l10n_co_ne_documento_mixin
from . import hr_payslip
from . import l10n_co_ne_documento_intento
from . import l10n_co_ne_documento
from . import l10n_co_ne_documento_send
from . import l10n_co_ne_habilitacion
from . import l10n_co_ne_exchange
from . import l10n_co_nomina_ugpp
from . import l10n_co_ugpp_oficio_report
from . import hr_retefuente
from . import hr_leave_ne
from . import hr_salary_attachment
from . import hr_contract_deductions
from . import hr_contract_retefuente
from . import l10n_co_pila_ciiu
from . import l10n_co_payslip_tercero
from . import l10n_co_pila_planilla
from . import l10n_co_ibc_mensual
from . import ir_sequence
from . import report_payslip_ne
from . import report_comprobante_pago
from . import report_representacion_grafica
from . import hr_leave_aplazada          # Q-124: no se reporta una ausencia al mes siguiente
from . import hr_leave_prorroga
from . import hr_payslip_run
from . import ir_actions_report
from . import hr_payroll_structure
from . import hr_payslip_neto
from . import hr_payslip_input
from . import hr_salary_rule_category
from . import hr_payslip_input_type
from . import l10n_co_payslip_ajuste
from . import l10n_co_payslip_concepto
from . import l10n_co_payslip_calculo
from . import l10n_co_adjunto_vinculado       # H-F1-07: el mixin va antes de los modelos que lo heredan
from . import l10n_co_employee_pacto
from . import l10n_co_employee_descanso
from . import hr_payslip_retencion       # R-2: después de hr_payslip (sus create/write protegen las cifras de la retención)
from . import hr_payslip_retencion_aparte # Q-127: retención de la prima y de los pagos de retiro
from . import hr_payslip_cesantias      # Q-78: cesantías anuales y base única (CST art. 253)
from . import hr_payslip_cesantias_pendientes          # Q-134: cesantías de años anteriores sin consignar
from . import hr_payslip_promedio        # CC-12: promedio del salario variable en la prima
from . import hr_payslip_prima_tramos        # prima con cambio de sueldo fijo: promedio proporcional por tramos
from . import hr_payslip_cierre_mes          # cierre del mes: aportes y descuentos que son mensuales
from . import hr_payslip_liq_datos           # liquidación: datos que no están en el sistema
from . import hr_payslip_correo          # Q-72: correo automático de la colilla
from . import mail_mail                  # Q-72: el comprobante una sola vez
from . import l10n_co_ne_consecutivo      # .304: después de l10n_co_ne_exchange y de l10n_co_ne_documento (la vista SQL lee sus tablas)
from . import hr_work_entry
