# -*- coding: utf-8 -*-
"""H-013 (2026-10-08, QA Bloque 4, decisión de David): vacaciones, licencias (remunerada y
no remunerada) e incapacidades entraban como novedades manuales (inputs CO_VAC/CO_LIC_REM/
CO_LIC_NR/CO_INC_COMUN/CO_INC_LABORAL) y el básico (CO_BASICO) no descontaba esos días --
doble pago real (ej. vacaciones 15 días: básico de 30 días completo + vacaciones aparte).

David decidió que estas ausencias deben vivir en el módulo nativo de Ausencias (hr.leave) y
bajar de ahí a la nómina -- una sola fuente: hr.leave validada -> hr.work.entry (mecanismo
nativo hr_work_entry_holidays, confirmado instalado en Guapante) -> worked_days, que ya lee
_ne_dias_pagables() para el básico (vía _NOVEDAD_AUSENCIA_WORK_ENTRY_CODES) y ahora también
las 7 reglas de novedad (data/hr_payroll_structure_data.xml) vía HrPayslip._ne_dias_novedad().

Precondición operativa verificada contra el código fuente real de Odoo 18.0 community
(addons/hr_work_entry_holidays/models/hr_leave.py, addons/hr_work_entry_contract/models/
hr_contract.py), no asumida: hr.leave.action_approve(check_state=False) -> _action_validate() -> _validate_leave_request() ->
_cancel_work_entry_conflict() SOLO crea los hr.work.entry de la ausencia dentro de la
ventana [contract.date_generated_from, contract.date_generated_to]. En producción, el cron
nativo diario de Odoo (ir_cron_generate_missing_work_entries, parte de
hr_work_entry_contract, instalado y activo por defecto) mantiene esa ventana al día. En una
prueba, sin ese cron corriendo, hay que extender la ventana a mano con
contract.generate_work_entries(date_from, date_to) ANTES de validar la ausencia -- sin ese
paso, la ausencia no genera ningún work entry (esto es justamente lo que se observó en el
hallazgo de la corrección 2/H-009: validar una ausencia sin generar antes los work entries
del contrato no alcanza).

No reproduce números de pesos fijos asumiendo un calendario concreto (duda normativa de
cuántos "días hábiles" cuenta una ausencia según el calendario de cada compañía -- Art. 186
CST, Guapante usa un calendario martes a domingo -- la resuelve David, no se inventa regla
propia aquí, ver ajuste 5). En su lugar lee los días que el mecanismo nativo realmente
produjo (worked_days_line_ids) y verifica la invariante real del bug: básico + novedad debe
dar exactamente el sueldo del período, nunca más (doble pago) ni menos (pago perdido).

Diagnóstico real en servidor (Tech Lead, staging 39248541): la conversión nativa de
hr.leave a hr.work.entry filtra el resource.calendar.leaves generado por la compañía del
CONTRATO -- si el entorno de la prueba se queda en env.company (la compañía 1 por defecto)
mientras el empleado/contrato son de esta compañía dedicada, el calendar leave se crea con
la compañía equivocada y nunca se ve al generar los work entries. Confirmado que no es un
defecto del diseño ni de los datos de este módulo: el tipo nativo "Unpaid" de Odoo TAMPOCO
convierte bajo el mismo desajuste de compañía, y sí convierte (igual que CO_VAC) cuando
entorno y datos comparten compañía -- exactamente el caso real de producción (una sola
compañía). Por eso setUpClass fija cls.env con with_company(cls.company) antes de crear
ningún dato.
"""

from datetime import date, datetime
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged
from .common_dane import ciudad_con_dane
from .common_version import crear_contrato


@tagged('post_install', '-at_install')
class TestAusenciasNomina(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Compañía dedicada y descartable (ver AUD-DIAN-34 en test_dian_matching.py: la
        # build de Odoo.sh corre los tests sobre una COPIA de la BD real de Guapante).
        cls.company = cls.env['res.company'].create({'l10n_co_pila_tipo_aportante': '1', 'l10n_co_pila_forma_presentacion': 'U', 'country_id': cls.env.ref('base.co').id, 'l10n_co_pila_clase_riesgo': '1', 'l10n_co_ne_febrero_modo': 'real', 'l10n_co_ne_redondeo_dias': 'DOWN', 
            'name': 'Compañía de Prueba Ausencias',
        })
        # .167: sin configuración de retención del año el cálculo falla (antes se omitía); algunas
        # pruebas de este archivo usan enero de 2027, que los datos no traen.
        cls.env['l10n.co.retefuente.uvt'].create({
            'year': '2027', 'company_id': cls.company.id, 'procedure': '1'})
        # H-013 (2026-10-08, hallazgo de Tech Lead en servidor real): la conversión nativa
        # de hr.leave a hr.work.entry filtra el resource.calendar.leaves por la compañía
        # del CONTRATO -- si el entorno de la prueba sigue en env.company (compañía 1) y
        # el empleado/contrato son de esta compañía dedicada, el calendar leave se crea con
        # company_id=1 y nunca se ve al generar los work entries del contrato. No es un
        # defecto del diseño (confirmado con el tipo nativo "Unpaid": tampoco convierte en
        # ese mismo desajuste) -- es que el entorno de la prueba y los datos deben compartir
        # compañía, igual que en producción (una sola compañía). with_company() hace que
        # TODO lo creado desde cls.env/self.env en este archivo (empleado, contrato,
        # ausencia, nómina) quede en la misma compañía.
        cls.env = cls.company.with_company(cls.company).env
        co_country = cls.env['res.country'].search([('code', '=', 'CO')], limit=1)
        if not co_country:
            co_country = cls.env.ref('base.co')
        # H-018 (2026-10-11): _ne_lugar_trabajo_partner() exige país/departamento/
        # municipio en la Dirección de Trabajo del empleado (por defecto, la de la
        # compañía) para cualquier nómina que llegue a _collect_payslip_data() -- sin
        # esto, los tests test_xml_* fallan con el UserError nuevo, no por el defecto
        # que cada uno prueba.
        co_state = cls.env['res.country.state'].search(
            [('country_id', '=', co_country.id)], limit=1)
        if not co_state:
            co_state = cls.env['res.country.state'].create({
                'name': 'Departamento Prueba Ausencias',
                'code': 'PA',
                'country_id': co_country.id,
            })
        co_city = ciudad_con_dane(cls.env, co_state, 'Ciudad Prueba Ausencias')
        cls.company.partner_id.write({
            'country_id': co_country.id,
            'state_id': co_state.id,
            'city_id': co_city.id,
            'street': 'Calle Prueba Ausencias # 1-1',
        })
        cls.structure_type = cls.env['hr.payroll.structure.type'].create({
            'name': 'Prueba Estructura Ausencias',
            'country_id': co_country.id,
        })
        # Las 7 reglas de novedad viven en la estructura REAL (hr_payroll_structure_
        # co_nomina) -- igual que test_liquidacion_indemnizacion.py usa la estructura real
        # de liquidación en vez de reinventar la fórmula en una estructura de prueba.
        cls.structure = cls.env.ref(
            'l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        cls.leave_type_vac = cls.env.ref('l10n_co_nomina_electronica.hr_leave_type_co_vac')
        cls.leave_type_lic_rem = cls.env.ref(
            'l10n_co_nomina_electronica.hr_leave_type_co_lic_rem')
        cls.leave_type_lic_nr = cls.env.ref(
            'l10n_co_nomina_electronica.hr_leave_type_co_lic_nr')
        cls.leave_type_inc_comun = cls.env.ref(
            'l10n_co_nomina_electronica.hr_leave_type_co_inc_comun')
        cls.leave_type_inc_laboral = cls.env.ref(
            'l10n_co_nomina_electronica.hr_leave_type_co_inc_laboral')
        cls.leave_type_lic_mat = cls.env.ref(
            'l10n_co_nomina_electronica.hr_leave_type_co_lic_mat')
        cls.leave_type_lic_pat = cls.env.ref(
            'l10n_co_nomina_electronica.hr_leave_type_co_lic_pat')

    def _make_contract(self, name, wage=1800000.0, date_start=date(2024, 1, 1), calendar=None):
        employee = self.env['hr.employee'].create({'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00', 
            'name': name,
            'l10n_co_primer_nombre': 'Prueba',
            'l10n_co_primer_apellido': 'Fixture',
            'identification_id': '80' + str(self.env['hr.employee'].search_count([])),
            'company_id': self.company.id,
            # l10n_co_ne_payment_method default es '1' (Transferencia Bancaria), que exige
            # bank_account_id (UX-02) -- sin interés aquí, 'Efectivo' evita datos bancarios falsos.
            'l10n_co_ne_payment_method': '10',
        })
        # UX-02 (2026-10-11): _ne_tipo_documento() exige un tipo de documento con
        # equivalente DIAN en work_contact_id -- sin esto, los tests test_xml_* fallan
        # con ese UserError nuevo, no por el defecto que cada uno prueba.
        employee.l10n_co_ne_identification_type_id = self.env.ref(
            'l10n_co.national_citizen_id').id
        contract_vals = {
            'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01', 'l10n_co_pila_subtipo_cotizante': '00',
            'name': 'Contrato %s' % name,
            'employee_id': employee.id,
            'company_id': self.company.id,
            'structure_type_id': self.structure_type.id,
            'wage': wage,
            'date_start': date_start,
            'state': 'open',
        }
        if calendar is not None:
            contract_vals['resource_calendar_id'] = calendar.id
        contract = crear_contrato(self.env, contract_vals)
        return employee, contract

    def _make_calendar_martes_a_domingo(self):
        """Calendario Martes a Domingo (H-014, condición 7 de Tech Lead): el mismo patrón
        semanal real de Guapante ('Mar a Dom 42h') -- usado para confirmar que el conteo de
        días CALENDARIO corridos (CO_LIC_MAT/CO_LIC_PAT/CO_INC_COMUN/CO_INC_LABORAL) no
        depende del patrón semanal del calendario del contrato, a diferencia de CO_VAC/
        CO_LIC_REM/CO_LIC_NR (días hábiles vía worked_days, sí dependientes del calendario)."""
        return self.env['resource.calendar'].create({
            'name': 'Martes a Domingo (prueba)',
            'company_id': self.company.id,
            'attendance_ids': [
                (0, 0, {'name': dia, 'dayofweek': dow, 'hour_from': 8, 'hour_to': 16,
                        'day_period': 'morning'})
                for dow, dia in (
                    ('1', 'Martes'), ('2', 'Miércoles'), ('3', 'Jueves'),
                    ('4', 'Viernes'), ('5', 'Sábado'), ('6', 'Domingo'),
                )
            ],
        })

    def _make_payslip(self, employee, contract, date_from, date_to):
        return self.env['hr.payslip'].create({
            'name': 'Nómina %s' % employee.name,
            'employee_id': employee.id,
            'version_id': contract.id,
            'company_id': self.company.id,
            'struct_id': self.structure.id,
            'date_from': date_from,
            'date_to': date_to,
        })

    def _make_validated_leave(self, employee, contract, leave_type, date_from, date_to,
                               work_entries_from=None, work_entries_to=None):
        """Genera primero los work entries del contrato para el período (precondición
        operativa real, ver docstring del módulo) y luego crea y valida la ausencia --
        reproduce lo que el cron nativo diario de Odoo + el flujo normal de RRHH dejarían
        hecho en producción."""
        contract.generate_work_entries(
            work_entries_from or date_from, work_entries_to or date_to)
        leave = self.env['hr.leave'].create({
            'employee_id': employee.id,
            'holiday_status_id': leave_type.id,
            'request_date_from': date_from,
            'request_date_to': date_to,
        })
        leave.action_approve(check_state=False)
        self.assertEqual(leave.state, 'validate')
        return leave

    def _sueldo_basico(self, payslip):
        line = payslip.line_ids.filtered(lambda l: l.code == 'CO_BASICO')
        return line.total if line else 0.0

    def _novedad(self, payslip, code):
        line = payslip.line_ids.filtered(lambda l: l.code == code)
        return line.total if line else 0.0

    def _dias_worked(self, payslip, work_entry_code):
        wd = payslip.worked_days_line_ids.filtered(
            lambda w: w.work_entry_type_id.code == work_entry_code)
        return wd.number_of_days if wd else 0.0

    def _assert_sin_doble_pago(self, payslip, novedad_code, wage, dias_min=1, dias_max=None):
        """Invariante central del hallazgo: básico + novedad = sueldo del período, ni más
        (doble pago) ni menos (pago perdido) -- sin asumir cuántos días exactos cuenta el
        calendario, solo que el mecanismo nativo produjo AL MENOS uno (si diera 0, la
        prueba pasaría sin probar nada real)."""
        dias = self._dias_worked(payslip, novedad_code)
        self.assertGreaterEqual(
            dias, dias_min,
            'La ausencia validada no generó worked_days para %s (días=%s) -- revisar la '
            'precondición de contract.generate_work_entries() antes de validar, o si el '
            'calendario de la compañía de prueba realmente cubre el rango solicitado.'
            % (novedad_code, dias),
        )
        if dias_max is not None:
            self.assertLessEqual(dias, dias_max)
        basico = self._sueldo_basico(payslip)
        novedad = self._novedad(payslip, novedad_code)
        self.assertEqual(round(basico + novedad, 2), round(wage, 2))
        return dias, basico, novedad

    def test_vacaciones_sin_doble_pago(self):
        """15 días de vacaciones en septiembre -- básico + CO_VAC debe dar el sueldo
        completo del mes, nunca más (antes: básico de 30 días + vacaciones aparte)."""
        wage = 1800000.0
        employee, contract = self._make_contract('Vacaciones', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 9, 16), date(2026, 9, 30))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        self._assert_sin_doble_pago(payslip, 'CO_VAC', wage)

    def test_licencia_remunerada_sin_doble_pago(self):
        wage = 1800000.0
        employee, contract = self._make_contract('LicRem', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_rem, date(2026, 9, 1), date(2026, 9, 10))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        self._assert_sin_doble_pago(payslip, 'CO_LIC_REM', wage)

    def test_licencia_no_remunerada_descuenta_dia_y_paga_cero(self):
        """Licencia no remunerada: el día se descuenta del básico pero no se paga nada --
        ni por el básico ni por CO_LIC_NR. Aquí SÍ se pierde dinero a propósito (por ley),
        así que la invariante es distinta: básico < sueldo completo, novedad = 0."""
        wage = 1800000.0
        employee, contract = self._make_contract('LicNR', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_nr, date(2026, 9, 1), date(2026, 9, 5))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()

        dias = self._dias_worked(payslip, 'CO_LIC_NR')
        self.assertGreaterEqual(
            dias, 1,
            'La ausencia validada no generó worked_days para CO_LIC_NR -- revisar la '
            'precondición de generate_work_entries().',
        )
        basico = self._sueldo_basico(payslip)
        lic_nr = self._novedad(payslip, 'CO_LIC_NR')
        self.assertEqual(lic_nr, 0.0)
        self.assertLess(round(basico, 2), round(wage, 2))

    def test_incapacidad_comun_sin_doble_pago(self):
        """Incapacidad corta (2 días) -- H-013 paso 3 (2026-11-09; quien paga: Decreto 780/2016
        Art. 3.2.1.10 par. 1; porcentaje: CST Art. 227): los 2 primeros días los paga el empleador al 66.67% (antes 100%).
        Ya no rige "básico + novedad = sueldo" para este concepto: el 33.33% restante de
        esos días NO se paga. Lo que sí debe seguir cumpliéndose: sin doble pago (el básico
        descuenta exactamente los días de la incapacidad)."""
        # .163: con 3.000.000 el 66,67 % supera el piso de 1 SMMLV por dia (el piso se prueba en
        # test_incapacidad_piso_smmlv).
        wage = 3000000.0
        employee, contract = self._make_contract('IncComun', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_inc_comun, date(2026, 9, 1), date(2026, 9, 2))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        dias = self._dias_worked(payslip, 'CO_INC_COMUN')
        self.assertGreaterEqual(dias, 1)
        self.assertLessEqual(dias, 2)
        valor_dia = wage / 30.0
        self.assertAlmostEqual(
            self._sueldo_basico(payslip), wage - valor_dia * dias, delta=0.01)
        self.assertAlmostEqual(
            self._novedad(payslip, 'CO_INC_COMUN'), valor_dia * dias * 0.6667, delta=0.01)

    def _incapacidad_comun_pagada(self, nombre, ini, fin, wage=3000000.0):
        employee, contract = self._make_contract(nombre, wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_inc_comun, ini, fin)
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        return self._novedad(payslip, 'CO_INC_COMUN'), wage / 30.0

    def test_incapacidad_comun_dos_dias_empleador_al_6667(self):
        """H-013 paso 3: 2 días calendario (1-2 sep) = 2 * valor_dia * 66.67%."""
        pagado, valor_dia = self._incapacidad_comun_pagada(
            'IncEmp2', date(2026, 9, 1), date(2026, 9, 2))
        self.assertAlmostEqual(pagado, 2 * valor_dia * 0.6667, delta=0.01)

    def test_incapacidad_comun_un_dia_empleador_al_6667(self):
        pagado, valor_dia = self._incapacidad_comun_pagada(
            'IncEmp1', date(2026, 9, 1), date(2026, 9, 1))
        self.assertAlmostEqual(pagado, valor_dia * 0.6667, delta=0.01)

    def test_incapacidad_comun_cinco_dias_tramo_empleador_y_eps(self):
        """5 días: 2 del empleador + 3 de la EPS, ambos tramos al 66.67% -- el total no
        puede ser el de 5 días al 100% ni el de 2 días al 100% + 3 al 66.67% (pre-H-013 p3)."""
        pagado, valor_dia = self._incapacidad_comun_pagada(
            'IncEmp5', date(2026, 9, 1), date(2026, 9, 5))
        self.assertAlmostEqual(pagado, 5 * valor_dia * 0.6667, delta=0.01)
        self.assertLess(pagado, valor_dia * (2 + 3 * 0.6667) - 1)

    def test_incapacidad_comun_pct_empleador_sale_del_parametro(self):
        """El 66.67% de los días del empleador vive en l10n_co_pct_incapacidad_empleador
        (hr.rule.parameter), separado del de la EPS: cambiarlo cambia solo esos días."""
        valor = self.env.ref('l10n_co_nomina_electronica.rule_parameter_pct_incapacidad_empleador_2024')
        valor.parameter_value = '50'
        # 4.000.000: valor dia 133.333 x 50 % = 66.667 supera el piso (58.363,5 en 2026).
        pagado, valor_dia = self._incapacidad_comun_pagada(
            'IncEmpParam', date(2026, 9, 1), date(2026, 9, 4), wage=4000000.0)
        # 2 días del empleador al 50% + 2 días de la EPS al 66.67%
        self.assertAlmostEqual(
            pagado, valor_dia * (2 * 0.5 + 2 * 0.6667), delta=0.01)

    def test_incapacidad_laboral_sin_doble_pago(self):
        wage = 1800000.0
        employee, contract = self._make_contract('IncLaboral', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_inc_laboral,
            date(2026, 9, 1), date(2026, 9, 3))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        self._assert_sin_doble_pago(payslip, 'CO_INC_LABORAL', wage)

    def test_un_mes_completo_de_maternidad_arma_el_xml_con_basico_en_cero(self):
        """.339 (anexo NIE069/070; XSD sin mínimo; NO VERIFICADO ante la DIAN): sin días de sueldo, ``Basico`` va con 0 y 0.00. Antes: ``ValueError`` al armar el XML."""
        employee, contract = self._make_contract('LicMatMes', wage=1800000.0)
        self._make_validated_leave(employee, contract, self.leave_type_lic_mat, date(2026, 9, 1), date(2026, 9, 30))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        self.assertEqual(payslip._ne_dias_pagables(), 0)
        datos = payslip._collect_payslip_data()
        self.assertNotIn('Basico', datos['devengados'])          # los datos del recibo no cambian: en un mes con sueldo los días los suma la fusión
        payslip._ne_completar_basico(datos)
        self.assertEqual(datos['devengados']['Basico'], {'DiasTrabajados': '0', 'SueldoTrabajado': '0.00'})
        payslip._ne_corrida_en_seco()                            # arma el XML por recibo sin ValueError
        self.assertFalse(payslip.l10n_co_ne_consecutive)

    def test_licencia_maternidad_sin_doble_pago(self):
        wage = 1800000.0
        employee, contract = self._make_contract('LicMat', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_mat, date(2026, 9, 1), date(2026, 9, 10))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        self._assert_sin_doble_pago(payslip, 'CO_LIC_MAT', wage)

    def test_licencia_paternidad_sin_doble_pago(self):
        wage = 1800000.0
        employee, contract = self._make_contract('LicPat', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_pat, date(2026, 9, 1), date(2026, 9, 5))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        self._assert_sin_doble_pago(payslip, 'CO_LIC_PAT', wage)

    def test_input_manual_junto_con_ausencia_del_mismo_concepto_falla(self):
        """Si Ausencias YA tiene el dato y además alguien captura el input manual CO_VAC
        para la misma nómina -- nunca sumar ni elegir en silencio, UserError claro."""
        employee, contract = self._make_contract('InputYAusencia', wage=1800000.0)
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 9, 16), date(2026, 9, 30))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        self.assertGreater(
            self._dias_worked(payslip, 'CO_VAC'), 0,
            'La ausencia debe generar worked_days antes de poder probar el conflicto con '
            'el input manual.',
        )
        input_type = self.env.ref('l10n_co_nomina_electronica.input_co_vac')
        self.env['hr.payslip.input'].create({
            'payslip_id': payslip.id,
            'input_type_id': input_type.id,
            'code': 'CO_VAC',
            'amount': 15,
        })
        with self.assertRaises(UserError) as detenido:          # Q-112: la novedad de días de ausencia detiene el cálculo
            payslip.compute_sheet()
        self.assertIn('se toman solo de Ausencias', str(detenido.exception))
        with self.assertRaises(UserError):          # y la regla, sin esa parada, tampoco suma ni elige en silencio
            self._calcular_como_antes_de_q112(payslip)

    def test_ausencia_que_cruza_de_mes(self):
        """Vacaciones del 25 de agosto al 5 de septiembre -- solo el tramo de septiembre
        (como máximo 5 días calendario) debe aparecer en worked_days de LA NÓMINA DE
        SEPTIEMBRE; el resto perteneció a la nómina de agosto (no se crea aquí, no hace
        falta para probar el recorte). Básico + vacaciones sigue sin superar el sueldo del
        mes bajo la convención de mes comercial de 30 días (_ne_dias_pagables)."""
        wage = 1800000.0
        employee, contract = self._make_contract(
            'CruceDeMes', wage=wage, date_start=date(2024, 1, 1))
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 8, 25), date(2026, 9, 5),
            work_entries_from=date(2026, 8, 1), work_entries_to=date(2026, 9, 30),
        )
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        self._assert_sin_doble_pago(payslip, 'CO_VAC', wage, dias_max=5)

    # ──────────────────────────────────────────────────────────────────
    # H-014 (2026-10-08, QA Bloque 5): CO_LIC_MAT/CO_LIC_PAT/CO_INC_COMUN/CO_INC_LABORAL
    # cuentan días CALENDARIO corridos (_ne_ausencia_calendario), no worked_days -- por eso
    # estos tests llaman directo a _ne_ausencia_calendario() en vez de _dias_worked() (que
    # mide work entries, un eje distinto que ya no determina el pago de estos 4 conceptos).
    # ──────────────────────────────────────────────────────────────────

    def test_paternidad_14_dias_calendario_lv(self):
        """Paternidad corrida 1-14/12/2026 = 14 días calendario exactos bajo el calendario
        L-V por defecto de la compañía de prueba -- confirma que el conteo cruza los 2 fines
        de semana del rango sin descontarlos (a diferencia de CO_VAC/CO_LIC_REM/CO_LIC_NR)."""
        wage = 1800000.0
        employee, contract = self._make_contract('PatLV', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_pat, date(2026, 12, 1), date(2026, 12, 14))
        payslip = self._make_payslip(employee, contract, date(2026, 12, 1), date(2026, 12, 31))
        payslip.compute_sheet()
        dias, _detalle = payslip._ne_ausencia_calendario('CO_LIC_PAT')
        self.assertEqual(dias, 14)
        basico = self._sueldo_basico(payslip)
        novedad = self._novedad(payslip, 'CO_LIC_PAT')
        self.assertEqual(round(basico + novedad, 2), round(wage, 2))

    def test_paternidad_14_dias_calendario_martes_a_domingo(self):
        """Mismo rango 1-14/12/2026 bajo un calendario Martes a Domingo (patrón real de
        Guapante) -- debe dar el MISMO resultado (14/14) que bajo L-V: el conteo de días
        calendario corridos es independiente del patrón semanal del calendario del contrato,
        justo lo que motivó no usar worked_days para estos 4 conceptos (H-014)."""
        wage = 1800000.0
        calendar = self._make_calendar_martes_a_domingo()
        employee, contract = self._make_contract('PatMarDom', wage=wage, calendar=calendar)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_pat, date(2026, 12, 1), date(2026, 12, 14))
        payslip = self._make_payslip(employee, contract, date(2026, 12, 1), date(2026, 12, 31))
        payslip.compute_sheet()
        dias, _detalle = payslip._ne_ausencia_calendario('CO_LIC_PAT')
        self.assertEqual(dias, 14)
        basico = self._sueldo_basico(payslip)
        novedad = self._novedad(payslip, 'CO_LIC_PAT')
        self.assertEqual(round(basico + novedad, 2), round(wage, 2))

    def _make_calendar_nocturno_bogota(self):
        """Calendario de 7 días (L-D) con jornada hasta las 9pm hora de Bogotá (UTC-5) --
        aísla el bug de huso horario (Tech Lead, revisión .77) del patrón semanal (ya
        cubierto por test_paternidad_14_dias_calendario_martes_a_domingo): todos los días
        de la semana tienen asistencia, así que el único efecto bajo prueba es la
        conversión a UTC del fin de jornada nocturno."""
        return self.env['resource.calendar'].create({
            'name': 'Nocturno Bogotá (prueba)',
            'company_id': self.company.id,
            'tz': 'America/Bogota',
            'attendance_ids': [
                (0, 0, {'name': dia, 'dayofweek': dow, 'hour_from': 13, 'hour_to': 21,
                        'day_period': 'afternoon'})
                for dow, dia in (
                    ('0', 'Lunes'), ('1', 'Martes'), ('2', 'Miércoles'), ('3', 'Jueves'),
                    ('4', 'Viernes'), ('5', 'Sábado'), ('6', 'Domingo'),
                )
            ],
        })

    def test_paternidad_14_dias_sin_bug_de_huso_horario_nocturno(self):
        """Tech Lead (2026-10-08, revisión .77): hr.leave.date_from/date_to son datetimes
        en UTC -- una ausencia que termina de noche en Colombia (UTC-5, ej. jornada hasta
        las 9pm) cae en la madrugada del día siguiente en UTC, y el fix anterior a este
        (.date() sobre date_from/date_to) contaba 15 días en vez de 14 para 1-14/12/2026.
        _ne_ausencia_calendario() ahora usa request_date_from/request_date_to (fechas
        puras, sin conversión de huso horario) tanto en el dominio del search como en el
        recorte -- esta prueba falla si alguien vuelve a tocar date_from/date_to."""
        wage = 1800000.0
        calendar_nocturno = self._make_calendar_nocturno_bogota()
        employee, contract = self._make_contract(
            'PatNocturno', wage=wage, calendar=calendar_nocturno)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_pat, date(2026, 12, 1), date(2026, 12, 14))
        payslip = self._make_payslip(employee, contract, date(2026, 12, 1), date(2026, 12, 31))
        payslip.compute_sheet()
        dias, _detalle = payslip._ne_ausencia_calendario('CO_LIC_PAT')
        self.assertEqual(dias, 14)
        basico = self._sueldo_basico(payslip)
        novedad = self._novedad(payslip, 'CO_LIC_PAT')
        self.assertEqual(round(basico + novedad, 2), round(wage, 2))

    def test_maternidad_festivo_no_reduce_dias(self):
        """Un festivo (8 dic, Inmaculada Concepción) dentro del rango de licencia de
        maternidad no debe reducir el conteo de días calendario corridos -- estos 4
        conceptos cuentan TODOS los días calendario, festivos incluidos (CST Art. 236 mod.
        Ley 2114/2021), a diferencia de CO_VAC/CO_LIC_REM/CO_LIC_NR (días hábiles vía
        worked_days, que si descuentan festivos del calendario)."""
        wage = 1800000.0
        employee, contract = self._make_contract('MatFestivo', wage=wage)
        self.env['resource.calendar.leaves'].create({
            'name': 'Inmaculada Concepción (prueba)',
            'company_id': self.company.id,
            'calendar_id': False,
            'resource_id': False,
            'date_from': datetime(2026, 12, 8, 0, 0, 0),
            'date_to': datetime(2026, 12, 8, 23, 59, 59),
        })
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_mat, date(2026, 12, 1), date(2026, 12, 10))
        payslip = self._make_payslip(employee, contract, date(2026, 12, 1), date(2026, 12, 31))
        payslip.compute_sheet()
        dias, _detalle = payslip._ne_ausencia_calendario('CO_LIC_MAT')
        self.assertEqual(dias, 10)
        basico = self._sueldo_basico(payslip)
        novedad = self._novedad(payslip, 'CO_LIC_MAT')
        self.assertEqual(round(basico + novedad, 2), round(wage, 2))

    def test_maternidad_cruza_mes_dos_nominas(self):
        """Maternidad del 25 de agosto al 5 de septiembre de 2026 -- cada nómina (agosto y
        septiembre) recibe SOLO su tramo bajo la convención de mes comercial de 30 días
        (_ne_dia_comercial, la MISMA que usa _ne_dias_pagables() para el básico): el 31 de
        agosto, último día real del mes, mapea al día comercial 30. Básico + novedad debe
        dar el sueldo completo en AMBAS nóminas, no solo en una (ningún tramo se paga dos
        veces ni se pierde en el corte de mes)."""
        wage = 1800000.0
        employee, contract = self._make_contract(
            'MatCruzaMes', wage=wage, date_start=date(2024, 1, 1))
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_mat, date(2026, 8, 25), date(2026, 9, 5),
            work_entries_from=date(2026, 8, 1), work_entries_to=date(2026, 9, 30),
        )
        payslip_ago = self._make_payslip(employee, contract, date(2026, 8, 1), date(2026, 8, 31))
        payslip_ago.compute_sheet()
        payslip_sep = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip_sep.compute_sheet()

        dias_ago, _detalle_ago = payslip_ago._ne_ausencia_calendario('CO_LIC_MAT')
        dias_sep, _detalle_sep = payslip_sep._ne_ausencia_calendario('CO_LIC_MAT')
        self.assertEqual(dias_ago, 6)  # 25..31 ago -> comercial 25..30 = 6 días
        self.assertEqual(dias_sep, 5)  # 1..5 sep = 5 días

        for payslip in (payslip_ago, payslip_sep):
            basico = self._sueldo_basico(payslip)
            novedad = self._novedad(payslip, 'CO_LIC_MAT')
            self.assertEqual(round(basico + novedad, 2), round(wage, 2))

    def test_incapacidad_laboral_cruza_fin_de_mes_dos_nominas(self):
        """Incapacidad por accidente de trabajo del 28 de enero al 3 de febrero de 2026 --
        cruza fin de mes bajo la misma convención de mes comercial de 30 días. Se usa
        CO_INC_LABORAL (ARL paga 100% desde el día 1, sin tramos) para poder verificar la
        invariante básico + novedad = sueldo del período en ambas nóminas; CO_INC_COMUN sí
        tiene tramos escalonados (ver test_incapacidad_comun_sin_doble_pago, que se queda
        deliberadamente dentro del tramo "100% empleador" para no reproducir esa fórmula)."""
        wage = 1800000.0
        employee, contract = self._make_contract(
            'IncLaboralCruzaMes', wage=wage, date_start=date(2024, 1, 1))
        self._make_validated_leave(
            employee, contract, self.leave_type_inc_laboral, date(2026, 1, 28), date(2026, 2, 3),
            work_entries_from=date(2026, 1, 1), work_entries_to=date(2026, 2, 28),
        )
        payslip_ene = self._make_payslip(employee, contract, date(2026, 1, 1), date(2026, 1, 31))
        payslip_ene.compute_sheet()
        payslip_feb = self._make_payslip(employee, contract, date(2026, 2, 1), date(2026, 2, 28))
        payslip_feb.compute_sheet()

        dias_ene, _detalle_ene = payslip_ene._ne_ausencia_calendario('CO_INC_LABORAL')
        dias_feb, _detalle_feb = payslip_feb._ne_ausencia_calendario('CO_INC_LABORAL')
        self.assertEqual(dias_ene, 3)  # 28..31 ene -> comercial 28..30 = 3 días
        self.assertEqual(dias_feb, 3)  # 1..3 feb = 3 días

        for payslip in (payslip_ene, payslip_feb):
            basico = self._sueldo_basico(payslip)
            novedad = self._novedad(payslip, 'CO_INC_LABORAL')
            self.assertEqual(round(basico + novedad, 2), round(wage, 2))

    # ──────────────────────────────────────────────────────────────────
    # H-014 (2026-10-08, revisión .78, Tech Lead): nadie probaba el nodo XML de estas 5
    # novedades (_collect_payslip_data()/_dev_novedades()/_dev_prestaciones()) con los
    # tipos REALES de H-013 -- las pruebas de arriba solo verifican las reglas salariales
    # (básico + novedad = sueldo). _LEAVE_CODE_MAP se sincronizó en esta revisión con los
    # 7 códigos CO_ (hr_leave_ne.py); antes de eso, Vacaciones/LicenciaR/LicenciaNR habrían
    # caído en el mismo fallback silencioso de fechas de período completo que expuso Tech
    # Lead para Incapacidad/LicenciaMP.
    # ──────────────────────────────────────────────────────────────────

    def test_xml_vacaciones_fecha_y_pago(self):
        # H-016 (.83): Cantidad es DIAS HABILES, no calendario. Ausencia 16-30
        # sep/2026 bajo el calendario L-V por defecto de esta compania de
        # prueba (sin festivos cargados, es una compania aislada creada en
        # setUpClass): 16(mie) 17(jue) 18(vie) = 3; 19(sab)/20(dom) excluidos;
        # 21(lun) 22(mar) 23(mie) 24(jue) 25(vie) = 5; 26(sab)/27(dom)
        # excluidos; 28(lun) 29(mar) 30(mie) = 3. Total = 3+5+3 = 11 dias
        # habiles (no 15, que era el conteo calendario viejo).
        wage = 1800000.0
        employee, contract = self._make_contract('XmlVac', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 9, 16), date(2026, 9, 30))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        novedad = self._novedad(payslip, 'CO_VAC')
        xml_dict = payslip._collect_payslip_data()
        vacaciones = xml_dict['devengados'].get('Vacaciones', {}).get('VacacionesComunes', [])
        self.assertEqual(len(vacaciones), 1)
        self.assertEqual(vacaciones[0]['FechaInicio'], '2026-09-16')
        self.assertEqual(vacaciones[0]['FechaFin'], '2026-09-30')
        self.assertEqual(vacaciones[0]['Cantidad'], '11')
        self.assertEqual(vacaciones[0]['Pago'], '%.2f' % novedad)

    def test_xml_licencia_remunerada_fecha_y_pago(self):
        # H-016 (.82): CO_LIC_REM se paga por DIAS HABILES reales (work entries),
        # no por dias calendario -- la ausencia 1-10 sep/2026 cae bajo el
        # calendario L-V por defecto de este test:
        # sep 1(mar) 2(mie) 3(jue) 4(vie) = habiles
        # sep 5(sab) 6(dom) = fin de semana, excluidos
        # sep 7(lun) 8(mar) 9(mie) 10(jue) = habiles
        # No hay festivo colombiano en ese rango -> 4 + 4 = 8 dias habiles.
        wage = 1800000.0
        employee, contract = self._make_contract('XmlLicRem', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_rem, date(2026, 9, 1), date(2026, 9, 10))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        novedad = self._novedad(payslip, 'CO_LIC_REM')
        xml_dict = payslip._collect_payslip_data()
        licencias = xml_dict['devengados'].get('Licencias', {}).get('LicenciaR', [])
        self.assertEqual(len(licencias), 1)
        self.assertEqual(licencias[0]['FechaInicio'], '2026-09-01')
        self.assertEqual(licencias[0]['FechaFin'], '2026-09-10')
        self.assertEqual(licencias[0]['Cantidad'], '8')
        # El Pago ya es dinamico (se compara contra lo que la regla CO_LIC_REM
        # realmente calculo, 'novedad'), por lo que sigue correspondiendo a los
        # mismos 8 dias habiles sin necesidad de cambiar esta asercion.
        self.assertEqual(licencias[0]['Pago'], '%.2f' % novedad)

    def test_xml_licencia_no_remunerada_fecha_y_cantidad(self):
        """CO_LIC_NR nunca paga (0 pesos por diseño, ver amount_python_compute en data/
        hr_payroll_structure_data.xml) -- el nodo XML de LicenciaNR no lleva el campo
        'Pago' en absoluto (ver _dev_novedades()), no es que valga '0.00'.

        H-016 (.82): Cantidad sale de DIAS HABILES reales (work entries), no de
        dias calendario -- la ausencia 1-5 sep/2026 bajo el calendario L-V por
        defecto de este test: sep 1(mar) 2(mie) 3(jue) 4(vie) = habiles;
        sep 5(sab) = no laborable, excluido -> 4 dias habiles (no 5).
        """
        wage = 1800000.0
        employee, contract = self._make_contract('XmlLicNR', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_nr, date(2026, 9, 1), date(2026, 9, 5))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        xml_dict = payslip._collect_payslip_data()
        licencias = xml_dict['devengados'].get('Licencias', {}).get('LicenciaNR', [])
        self.assertEqual(len(licencias), 1)
        self.assertEqual(licencias[0]['FechaInicio'], '2026-09-01')
        self.assertEqual(licencias[0]['FechaFin'], '2026-09-05')
        self.assertEqual(licencias[0]['Cantidad'], '4')
        self.assertNotIn('Pago', licencias[0])

    def test_xml_incapacidad_fecha_y_pago(self):
        wage = 1800000.0
        employee, contract = self._make_contract('XmlInc', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_inc_comun, date(2026, 9, 1), date(2026, 9, 2))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        novedad = self._novedad(payslip, 'CO_INC_COMUN')
        xml_dict = payslip._collect_payslip_data()
        incapacidades = xml_dict['devengados'].get('Incapacidades', [])
        self.assertEqual(len(incapacidades), 1)
        self.assertEqual(incapacidades[0]['FechaInicio'], '2026-09-01')
        self.assertEqual(incapacidades[0]['FechaFin'], '2026-09-02')
        self.assertEqual(incapacidades[0]['Cantidad'], '2')
        self.assertEqual(incapacidades[0]['Pago'], '%.2f' % novedad)

    def test_xml_licencia_maternidad_fecha_y_pago(self):
        wage = 1800000.0
        employee, contract = self._make_contract('XmlLicMat', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_mat, date(2026, 9, 1), date(2026, 9, 10))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        novedad = self._novedad(payslip, 'CO_LIC_MAT')
        xml_dict = payslip._collect_payslip_data()
        licencias = xml_dict['devengados'].get('Licencias', {}).get('LicenciaMP', [])
        self.assertEqual(len(licencias), 1)
        self.assertEqual(licencias[0]['FechaInicio'], '2026-09-01')
        self.assertEqual(licencias[0]['FechaFin'], '2026-09-10')
        self.assertEqual(licencias[0]['Cantidad'], '10')
        self.assertEqual(licencias[0]['Pago'], '%.2f' % novedad)

    # ──────────────────────────────────────────────────────────────────
    # H-014 (2026-10-08, revisión .79, decisión de David): el input manual de respaldo sin
    # ninguna ausencia registrada no tiene fechas reales que reportar a la DIAN -- antes
    # _dev_novedades() inventaba las fechas del período completo en silencio; ahora se
    # detiene con UserError. Confirmado contra el XSD V1.0.6 de nómina individual:
    # Incapacidades/Licencias/LicenciaMP/LicenciaR/LicenciaNR son todos minOccurs=0 (sin
    # ausencia, el nodo simplemente no se emite).
    # ──────────────────────────────────────────────────────────────────

    def _solo_input_manual(self, payslip, input_xmlid, code, amount):
        """Carga el input manual de respaldo de un concepto SIN registrar ninguna
        ausencia -- el único camino que hoy puede dejar un pago sin fechas reales."""
        input_type = self.env.ref('l10n_co_nomina_electronica.%s' % input_xmlid)
        self.env['hr.payslip.input'].create({
            'payslip_id': payslip.id,
            'input_type_id': input_type.id,
            'code': code,
            'amount': amount,
        })

    def _calcular_como_antes_de_q112(self, payslip):
        """Q-112 detiene estos recibos al calcular; la parada del XML y la de la regla siguen cubriendo los calculados antes."""
        with patch.object(type(payslip), '_ne_validar_novedad_de_ausencia', lambda recibos: None):
            payslip.compute_sheet()

    def test_xml_vacaciones_sin_ausencia_levanta_usererror(self):
        employee, contract = self._make_contract('XmlVacSinAusencia', wage=1800000.0)
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        self._solo_input_manual(payslip, 'input_co_vac', 'CO_VAC', 15)
        self._calcular_como_antes_de_q112(payslip)
        with self.assertRaises(UserError):
            payslip._collect_payslip_data()

    def test_xml_incapacidad_sin_ausencia_levanta_usererror(self):
        """El UserError vive en _dev_novedades() (parte de _collect_payslip_data(), llamada
        al generar el XML) -- compute_sheet() por sí solo nunca lo dispara, solo calcula
        las líneas de la nómina."""
        employee, contract = self._make_contract('XmlIncSinAusencia', wage=1800000.0)
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        self._solo_input_manual(payslip, 'input_co_inc_comun', 'CO_INC_COMUN', 2)
        self._calcular_como_antes_de_q112(payslip)
        with self.assertRaises(UserError):
            payslip._collect_payslip_data()

    def test_xml_licencia_maternidad_sin_ausencia_levanta_usererror(self):
        employee, contract = self._make_contract('XmlLicMatSinAusencia', wage=1800000.0)
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        self._solo_input_manual(payslip, 'input_co_lic_mat', 'CO_LIC_MAT', 10)
        self._calcular_como_antes_de_q112(payslip)
        with self.assertRaises(UserError):
            payslip._collect_payslip_data()

    def test_xml_licencia_remunerada_sin_ausencia_levanta_usererror(self):
        employee, contract = self._make_contract('XmlLicRemSinAusencia', wage=1800000.0)
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        self._solo_input_manual(payslip, 'input_co_lic_rem', 'CO_LIC_REM', 5)
        self._calcular_como_antes_de_q112(payslip)
        with self.assertRaises(UserError):
            payslip._collect_payslip_data()

    def test_xml_licencia_no_remunerada_solo_input_no_emite_nodo_ni_error(self):
        """CO_LIC_NR es distinto a los otros 3: su amount_python_compute es SIEMPRE 0 (no
        genera pago, por diseño). _group_lines_by_concept() omite del concept_lines
        cualquier línea con total=0 -- así que, sin ausencia, la línea del input manual
        NUNCA llega al fallback (ni al UserError nuevo de los otros 3): el nodo
        'LicenciaNR' simplemente no se emite, igual que si no hubiera novedad. No hay
        fecha inventada ni dinero mal reportado a la DIAN, solo se pierde el detalle de
        cuántos días si nadie registra la ausencia -- reportado a Tech Lead, no se toca
        en esta revisión."""
        employee, contract = self._make_contract('XmlLicNRSinAusencia', wage=1800000.0)
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        self._solo_input_manual(payslip, 'input_co_lic_nr', 'CO_LIC_NR', 3)
        self._calcular_como_antes_de_q112(payslip)
        xml_dict = payslip._collect_payslip_data()
        self.assertNotIn('Licencias', xml_dict['devengados'])

    def test_xml_sin_novedades_no_trae_incapacidades_ni_licencias(self):
        """Una nómina estándar sin ninguna novedad de ausencia (ni input manual, ni
        hr.leave) nunca debe levantar el UserError -- los nodos simplemente no se emiten
        (minOccurs=0), que es distinto de "hay un pago sin fechas"."""
        employee, contract = self._make_contract('XmlSinNovedades', wage=1800000.0)
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        xml_dict = payslip._collect_payslip_data()
        self.assertNotIn('Incapacidades', xml_dict['devengados'])
        self.assertNotIn('Licencias', xml_dict['devengados'])

    # ──────────────────────────────────────────────────────────────────
    # H-016 (2026-10-08, revisión .80, QA en staging -- NE0000000099): Vacaciones/
    # LicenciaR/LicenciaNR ahora leen Cantidad/FechaInicio/FechaFin/Pago desde
    # _ne_ausencia_habil() (días HÁBILES vía worked_days/hr.work.entry) -- antes venían de
    # _get_overlapping_leaves_data() (días calendario puros), que no excluía un lunes no
    # laborable ni un festivo del calendario del contrato: una ausencia 5-11/ene/2027 bajo
    # calendario Martes-Domingo (el 11 es lunes, no laborable) mostraba Cantidad="7" junto
    # a un Pago de solo 6 días -- el mismo nodo contradiciéndose a sí mismo.
    # ──────────────────────────────────────────────────────────────────

    def test_xml_vacaciones_cruza_lunes_no_laborable(self):
        """Caso real de QA (NE0000000099): vacaciones 5-11/ene/2027 bajo calendario Martes
        a Domingo -- el 11 de enero es LUNES, no laborable en ese calendario. Cantidad debe
        ser 6 (coincidiendo con Pago, días hábiles), pero FechaInicio/FechaFin son las
        fechas REALES de la ausencia (5 y 11 -- lo que se pidió, no el último día con
        work entry) -- Tech Lead, revisión .81: a la DIAN va la fecha real de la ausencia,
        no la del primer/último día efectivamente pagado."""
        wage = 1800000.0
        calendar = self._make_calendar_martes_a_domingo()
        employee, contract = self._make_contract('XmlVacLunes', wage=wage, calendar=calendar)
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2027, 1, 5), date(2027, 1, 11))
        payslip = self._make_payslip(employee, contract, date(2027, 1, 1), date(2027, 1, 31))
        payslip.compute_sheet()
        novedad = self._novedad(payslip, 'CO_VAC')
        xml_dict = payslip._collect_payslip_data()
        vacaciones = xml_dict['devengados'].get('Vacaciones', {}).get('VacacionesComunes', [])
        self.assertEqual(len(vacaciones), 1)
        self.assertEqual(vacaciones[0]['Cantidad'], '6')
        self.assertEqual(vacaciones[0]['FechaInicio'], '2027-01-05')
        self.assertEqual(vacaciones[0]['FechaFin'], '2027-01-11')
        self.assertEqual(vacaciones[0]['Pago'], '%.2f' % novedad)

    def test_xml_licencia_remunerada_cruza_lunes_no_laborable(self):
        wage = 1800000.0
        calendar = self._make_calendar_martes_a_domingo()
        employee, contract = self._make_contract('XmlLicRemLunes', wage=wage, calendar=calendar)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_rem, date(2027, 1, 5), date(2027, 1, 11))
        payslip = self._make_payslip(employee, contract, date(2027, 1, 1), date(2027, 1, 31))
        payslip.compute_sheet()
        novedad = self._novedad(payslip, 'CO_LIC_REM')
        xml_dict = payslip._collect_payslip_data()
        licencias = xml_dict['devengados'].get('Licencias', {}).get('LicenciaR', [])
        self.assertEqual(len(licencias), 1)
        self.assertEqual(licencias[0]['Cantidad'], '6')
        self.assertEqual(licencias[0]['FechaInicio'], '2027-01-05')
        self.assertEqual(licencias[0]['FechaFin'], '2027-01-11')
        self.assertEqual(licencias[0]['Pago'], '%.2f' % novedad)

    def test_xml_licencia_no_remunerada_cruza_lunes_no_laborable(self):
        """CO_LIC_NR no lleva 'Pago' en el XML (ver test_xml_licencia_no_remunerada_fecha_
        y_cantidad) -- aquí solo se verifica Cantidad/fechas."""
        wage = 1800000.0
        calendar = self._make_calendar_martes_a_domingo()
        employee, contract = self._make_contract('XmlLicNRLunes', wage=wage, calendar=calendar)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_nr, date(2027, 1, 5), date(2027, 1, 11))
        payslip = self._make_payslip(employee, contract, date(2027, 1, 1), date(2027, 1, 31))
        payslip.compute_sheet()
        xml_dict = payslip._collect_payslip_data()
        licencias = xml_dict['devengados'].get('Licencias', {}).get('LicenciaNR', [])
        self.assertEqual(len(licencias), 1)
        self.assertEqual(licencias[0]['Cantidad'], '6')
        self.assertEqual(licencias[0]['FechaInicio'], '2027-01-05')
        self.assertEqual(licencias[0]['FechaFin'], '2027-01-11')
        self.assertNotIn('Pago', licencias[0])

    def test_xml_vacaciones_cantidad_coincide_con_worked_days(self):
        """Tech Lead (revisión .81): _ne_ausencia_habil() es una fuente paralela a
        worked_days_line_ids (cuenta fechas distintas con work entry, en vez de reusar la
        fórmula de number_of_days de hr_payroll, que es Enterprise/código cerrado) --
        esta prueba detecta de inmediato cualquier divergencia entre las dos para una
        ausencia de día completo (el único caso que existe en este módulo)."""
        wage = 1800000.0
        employee, contract = self._make_contract('XmlVacWorkedDays', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 9, 16), date(2026, 9, 30))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()
        dias_totales, _detalle = payslip._ne_ausencia_habil('CO_VAC')
        dias_worked = self._dias_worked(payslip, 'CO_VAC')
        self.assertGreater(dias_totales, 0)
        self.assertEqual(dias_totales, int(dias_worked))

    def test_una_regeneracion_forzada_de_las_entradas_no_duplica_los_dias_de_la_ausencia(self):
        """v19 (TL, 2026-11-22; lectura L-WE2 del consultor, PROVISIONAL, imagen docker): ``generate_work_entries(..., force=True)`` deja las entradas
        NO validadas del rango con ``active=False`` y ``state='cancelled'`` (no las borra) y crea entradas nuevas (``hr_work_entry/models/hr_version.py:461-466,
        487-495``; ``hr_work_entry.py:270-271``). Los días de la ausencia, medidos por entrada con ``duration``, son los mismos antes y después: las
        canceladas no cuentan doble. NO EJECUTADA en Odoo: depende de que las entradas nuevas lleven ``leave_id`` (``hr_work_entry_holidays/models/hr_version.py:20-27``)."""
        employee, contract = self._make_contract('XmlVacRegeneracion')
        self._make_validated_leave(employee, contract, self.leave_type_vac, date(2026, 9, 16), date(2026, 9, 30))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        antes, _detalle = payslip._ne_ausencia_habil('CO_VAC')
        self.assertGreater(antes, 0, 'Premisa: la ausencia generó entradas de trabajo')
        entradas = self.env['hr.work.entry'].with_context(active_test=False)
        dominio = [('employee_id', '=', employee.id), ('leave_id', '!=', False), ('date', '>=', date(2026, 9, 16)), ('date', '<=', date(2026, 9, 30))]
        previas = entradas.search(dominio)
        horas_antes = sum(previas.filtered('active').mapped('duration'))
        self.assertTrue(previas, 'Premisa: hay entradas de la ausencia')
        contract.generate_work_entries(date(2026, 9, 1), date(2026, 9, 30), force=True)
        despues, _detalle = payslip._ne_ausencia_habil('CO_VAC')
        self.assertEqual(despues, antes, 'Regenerar no cambia los días de la ausencia ni los duplica')
        self.assertTrue(previas.exists() == previas, 'Las entradas viejas no se borran')
        self.assertTrue(all(not entrada.active and entrada.state == 'cancelled' for entrada in previas),
                        'Las viejas quedan inactivas y canceladas')
        nuevas = entradas.search(dominio) - previas
        self.assertTrue(nuevas, 'Se crearon entradas nuevas con la ausencia')
        self.assertAlmostEqual(sum(nuevas.filtered('active').mapped('duration')), horas_antes, places=2)

    def _festivo_8_dic(self):
        return self.env['resource.calendar.leaves'].create({
            'name': 'Inmaculada Concepción (prueba)',
            'company_id': self.company.id,
            'calendar_id': False,
            'resource_id': False,
            'date_from': datetime(2026, 12, 8, 0, 0, 0),
            'date_to': datetime(2026, 12, 8, 23, 59, 59),
        })

    def test_xml_vacaciones_cruza_festivo_cantidad_coincide_con_pago(self):
        """Un festivo (8 dic, Inmaculada Concepción) dentro del rango de vacaciones no debe
        hacer que Cantidad (XML) y Pago (la misma regla) queden desacoplados. No se asume
        aquí un número fijo de días -- ver filosofía del archivo (duda normativa de cuántos
        días hábiles cuenta cada calendario, la resuelve David, no se inventa regla
        propia) -- se verifica que Cantidad coincida con lo que _ne_ausencia_habil() (la
        MISMA fuente que paga) realmente contó."""
        wage = 1800000.0
        employee, contract = self._make_contract('XmlVacFestivo', wage=wage)
        self._festivo_8_dic()
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 12, 1), date(2026, 12, 10))
        payslip = self._make_payslip(employee, contract, date(2026, 12, 1), date(2026, 12, 31))
        payslip.compute_sheet()
        dias_totales, _detalle = payslip._ne_ausencia_habil('CO_VAC')
        novedad = self._novedad(payslip, 'CO_VAC')
        xml_dict = payslip._collect_payslip_data()
        vacaciones = xml_dict['devengados'].get('Vacaciones', {}).get('VacacionesComunes', [])
        self.assertGreater(dias_totales, 0)
        self.assertEqual(len(vacaciones), 1)
        self.assertEqual(vacaciones[0]['Cantidad'], str(int(dias_totales)))
        self.assertEqual(vacaciones[0]['Pago'], '%.2f' % novedad)

    def test_xml_licencia_remunerada_cruza_festivo_cantidad_coincide_con_pago(self):
        wage = 1800000.0
        employee, contract = self._make_contract('XmlLicRemFestivo', wage=wage)
        self._festivo_8_dic()
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_rem, date(2026, 12, 1), date(2026, 12, 10))
        payslip = self._make_payslip(employee, contract, date(2026, 12, 1), date(2026, 12, 31))
        payslip.compute_sheet()
        dias_totales, _detalle = payslip._ne_ausencia_habil('CO_LIC_REM')
        novedad = self._novedad(payslip, 'CO_LIC_REM')
        xml_dict = payslip._collect_payslip_data()
        licencias = xml_dict['devengados'].get('Licencias', {}).get('LicenciaR', [])
        self.assertGreater(dias_totales, 0)
        self.assertEqual(len(licencias), 1)
        self.assertEqual(licencias[0]['Cantidad'], str(int(dias_totales)))
        self.assertEqual(licencias[0]['Pago'], '%.2f' % novedad)

    def test_xml_licencia_no_remunerada_cruza_festivo_cantidad_correcta(self):
        wage = 1800000.0
        employee, contract = self._make_contract('XmlLicNRFestivo', wage=wage)
        self._festivo_8_dic()
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_nr, date(2026, 12, 1), date(2026, 12, 10))
        payslip = self._make_payslip(employee, contract, date(2026, 12, 1), date(2026, 12, 31))
        payslip.compute_sheet()
        dias_totales, _detalle = payslip._ne_ausencia_habil('CO_LIC_NR')
        xml_dict = payslip._collect_payslip_data()
        licencias = xml_dict['devengados'].get('Licencias', {}).get('LicenciaNR', [])
        self.assertGreater(dias_totales, 0)
        self.assertEqual(len(licencias), 1)
        self.assertEqual(licencias[0]['Cantidad'], str(int(dias_totales)))

    def test_xml_vacaciones_cruza_periodo_dos_nominas(self):
        """Vacaciones del 25 de agosto al 5 de septiembre de 2026 -- cada nómina (agosto y
        septiembre) debe mostrar en el XML SOLO los días hábiles de su propio tramo
        (_ne_ausencia_habil() filtra por el date_from/date_to de CADA nómina), coincidiendo
        con lo que la regla realmente pagó en cada una -- ningún tramo se cuenta dos veces
        ni se pierde en el corte de período."""
        wage = 1800000.0
        employee, contract = self._make_contract(
            'XmlVacCruzaPeriodo', wage=wage, date_start=date(2024, 1, 1))
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 8, 25), date(2026, 9, 5),
            work_entries_from=date(2026, 8, 1), work_entries_to=date(2026, 9, 30),
        )
        payslip_ago = self._make_payslip(employee, contract, date(2026, 8, 1), date(2026, 8, 31))
        payslip_ago.compute_sheet()
        payslip_sep = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip_sep.compute_sheet()

        for payslip in (payslip_ago, payslip_sep):
            dias_totales, _detalle = payslip._ne_ausencia_habil('CO_VAC')
            novedad = self._novedad(payslip, 'CO_VAC')
            xml_dict = payslip._collect_payslip_data()
            vacaciones = xml_dict['devengados'].get('Vacaciones', {}).get('VacacionesComunes', [])
            self.assertGreater(dias_totales, 0)
            self.assertEqual(len(vacaciones), 1)
            self.assertEqual(vacaciones[0]['Cantidad'], str(int(dias_totales)))
            self.assertEqual(vacaciones[0]['Pago'], '%.2f' % novedad)

    # ──────────────────────────────────────────────────────────────────
    # H-017a (2026-10-11, decisión de David + Tech Lead): la base de salud/pensión del
    # empleado (CO_SALUD_EMP/CO_PENSION_EMP/CO_FSP) incluía solo categories['DEV_SAL']
    # (básico trabajado), excluyendo vacaciones, licencia remunerada ordinaria y licencia
    # de maternidad/paternidad (CO_VAC/CO_LIC_REM/CO_LIC_MAT/CO_LIC_PAT tienen categoría
    # VAC/INC, parent DEV, no DEV_SAL) -- ver _ne_ibc_seguridad_social() en hr_payslip.py.
    # Alcance de H-017a: solo estas 3 reglas de empleado. Las 6 reglas patronales (CIA),
    # PILA y UGPP quedan para H-017b (decisión de Tech Lead, no se tocan aquí). Las
    # incapacidades (CO_INC_COMUN/CO_INC_LABORAL) tampoco entran a esta base todavía --
    # quedan para el paso 3 de incapacidad.
    # ──────────────────────────────────────────────────────────────────

    def test_ibc_ss_vacaciones_ejemplo_david(self):
        """Ejemplo exacto de David: 20 días trabajados + 10 de vacaciones, salario
        3.000.000, primera nómina del contrato (sin historial -> fallback a
        contract.wage como "último IBC anterior"). Vacaciones 14-25 sep/2026 bajo el
        calendario L-V de la compañía de prueba (sin festivos): 14-18(lun-vie)=5,
        19-20(fin de semana)=excluidos, 21-25(lun-vie)=5 -> 10 días hábiles exactos,
        20 días trabajados restantes. IBC = básico(20 días) + base_vac(10 días) =
        (3.000.000/30)x20 + (3.000.000/30)x10 = 2.000.000 + 1.000.000 = 3.000.000.
        Salud y pensión 4% = 120.000 cada una."""
        wage = 3000000.0
        employee, contract = self._make_contract('IbcVacDavid', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 9, 14), date(2026, 9, 25))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()

        dias_vac = self._dias_worked(payslip, 'CO_VAC')
        self.assertEqual(dias_vac, 10)
        basico = self._sueldo_basico(payslip)
        self.assertEqual(round(basico, 2), 2000000.0)

        salud = self._novedad(payslip, 'CO_SALUD_EMP')
        pension = self._novedad(payslip, 'CO_PENSION_EMP')
        self.assertEqual(round(abs(salud), 2), 120000.0)
        self.assertEqual(round(abs(pension), 2), 120000.0)

    def test_ibc_ss_paternidad_14_dias_qa_y_orden_de_reglas(self):
        """Caso QA: paternidad 14 días calendario, salario 1.800.000. CO_LIC_PAT
        (secuencia 56, corre antes que CO_SALUD_EMP en 100) paga 100% del salario de
        esos 14 días calendario ((wage/30)x14=840.000); el básico cubre los 16 días
        restantes ((wage/30)x16=960.000). IBC = 960.000+840.000 = 1.800.000 (el
        salario completo). Salud y pensión 4% = 72.000 cada una. También prueba
        explícitamente el orden: si CO_SALUD_EMP solo leyera el básico, saldría 4%
        de 960.000 (38.400), no de 1.800.000 (72.000)."""
        wage = 1800000.0
        employee, contract = self._make_contract('IbcPatQA', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_pat, date(2026, 12, 1), date(2026, 12, 14))
        payslip = self._make_payslip(employee, contract, date(2026, 12, 1), date(2026, 12, 31))
        payslip.compute_sheet()

        dias, _detalle = payslip._ne_ausencia_calendario('CO_LIC_PAT')
        self.assertEqual(dias, 14)
        basico = self._sueldo_basico(payslip)
        lic_pat = self._novedad(payslip, 'CO_LIC_PAT')
        salud = self._novedad(payslip, 'CO_SALUD_EMP')
        pension = self._novedad(payslip, 'CO_PENSION_EMP')

        self.assertEqual(round(abs(salud), 2), 72000.0)
        self.assertEqual(round(abs(pension), 2), 72000.0)
        # Prueba explícita del orden de las reglas (Tech Lead, 2026-10-11): la base
        # real es básico + licencia, nunca solo el básico.
        self.assertEqual(round(abs(salud), 2), round((basico + lic_pat) * 0.04, 2))
        self.assertNotEqual(round(abs(salud), 2), round(basico * 0.04, 2))

    def test_ibc_ss_licencia_remunerada_3_dias_ibc_completo(self):
        """Licencia remunerada ordinaria de 3 días hábiles (1-3 sep/2026, mar-jue, sin
        fin de semana de por medio), salario 1.800.000, primera nómina (sin historial
        -> fallback a contract.wage). Con salario fijo, básico + base especial
        coinciden exactamente con el salario completo (punto 2 del diseño de David:
        "con salario fijo coinciden") -- salud y pensión 4% = 72.000 cada una, sin
        importar cuántos días exactos cuente la licencia."""
        wage = 1800000.0
        employee, contract = self._make_contract('IbcLicRem3Dias', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_lic_rem, date(2026, 9, 1), date(2026, 9, 3))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()

        dias_lic = self._dias_worked(payslip, 'CO_LIC_REM')
        self.assertEqual(dias_lic, 3)
        salud = self._novedad(payslip, 'CO_SALUD_EMP')
        pension = self._novedad(payslip, 'CO_PENSION_EMP')
        self.assertEqual(round(abs(salud), 2), 72000.0)
        self.assertEqual(round(abs(pension), 2), 72000.0)

    def test_ibc_ss_usa_el_ibc_del_mes_anterior_no_salario_actual(self):
        """Punto (a) del diseño: con historial, la base es el IBC del mes anterior (H-F1-11: la suma de CO_SS_BASE_IBC de los recibos 'done' de ese
        mes, escalada a 30 días; hasta .305 era la del último recibo), NO el salario actual -- lectura literal de la regla de David, confirmada por Tech Lead incluso con cambio
        salarial reciente entre el mes anterior y el de la novedad."""
        employee, contract = self._make_contract(
            'IbcHistorial', wage=2500000.0, date_start=date(2024, 1, 1))

        payslip_anterior = self._make_payslip(
            employee, contract, date(2026, 8, 1), date(2026, 8, 31))
        payslip_anterior.compute_sheet()
        payslip_anterior.write({'state': 'validated', 'done_date': fields.Datetime.now()})   # v19: 'done' no existe; el nativo fija done_date al validar (hr_payslip.py:638)
        linea_ibc_anterior = payslip_anterior.line_ids.filtered(
            lambda l: l.code == 'CO_SS_BASE_IBC')
        self.assertTrue(linea_ibc_anterior)
        self.assertEqual(round(linea_ibc_anterior.total, 2), 2500000.0)

        # Cambio salarial real entre meses -- la lectura es literal: se usa el IBC
        # del mes anterior tal cual, no el salario nuevo.
        contract.write({'wage': 1800000.0})

        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 9, 1), date(2026, 9, 3))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()

        ultimo_ibc = payslip._ne_ibc_mes_anterior(contract)
        self.assertEqual(ultimo_ibc, 2500000.0)
        self.assertNotEqual(ultimo_ibc, contract.wage)

    def test_ibc_ss_salario_integral_no_cambia(self):
        """Punto (b.v) del diseño: salario integral sigue igual que antes (factor 70%
        del salario, Art. 132 CST) -- una ausencia de vacaciones no debe alterarlo;
        _ne_ibc_seguridad_social() devuelve ese valor directo sin pasar por DEV_SAL ni
        por la base especial de vacaciones/licencias."""
        wage = 20000000.0  # integral: piso 13 SMMLV (2024: 16.900.000), validado al marcarlo
        employee, contract = self._make_contract('IbcIntegral', wage=wage)
        contract.write({'l10n_co_ne_integral_salary': True})
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 9, 14), date(2026, 9, 25))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()

        salud = self._novedad(payslip, 'CO_SALUD_EMP')
        ibc_esperado = wage * 0.70
        self.assertEqual(round(abs(salud), 2), round(ibc_esperado * 0.04, 2))

    def test_incapacidad_suma_dias_y_base_a_salud_pension_pero_no_a_arl(self):
        """H-017b (2026-11-10) SUPERA la limitacion temporal de H-017a ("las incapacidades
        no entran a la base todavia"), por decision de David: la incapacidad (IGE) cuenta
        como DIAS cotizados de salud y pension (CO_DIAS_SP = 30, no ARL: CO_DIAS_ARL = 28)
        y su BASE es el auxilio pagado (Decreto 780/2016 Art. 3.2.5.1): IBC = basico de los
        dias trabajados + CO_INC_COMUN. El descuento al empleado es el normal (4%) sobre ese
        IBC -- a diferencia de SLN, el empleador no lo asume."""
        wage = 1800000.0
        employee, contract = self._make_contract('IbcIncapacidad', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_inc_comun, date(2026, 9, 1), date(2026, 9, 2))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()

        basico = self._sueldo_basico(payslip)
        inc = self._novedad(payslip, 'CO_INC_COMUN')
        self.assertGreater(inc, 0)
        self.assertEqual(round(self._novedad(payslip, 'CO_DIAS_SP'), 2), 30.0)
        self.assertEqual(round(self._novedad(payslip, 'CO_DIAS_ARL'), 2), 28.0)
        smmlv = payslip._rule_parameter('l10n_co_smmlv', payslip.date_from)
        esperado = max(basico + inc, smmlv)   # piso de 30 dias
        ibc_sp = self._novedad(payslip, 'CO_IBC_SP')
        self.assertEqual(round(ibc_sp, 2), round(esperado, 2))
        self.assertGreater(ibc_sp, basico)    # la base de la incapacidad SI entra
        salud = self._novedad(payslip, 'CO_SALUD_EMP')
        self.assertEqual(round(abs(salud), 2), round(ibc_sp * 0.04, 2))
        # La base que lee el mes siguiente para vacaciones/licencia remunerada NO incluye el
        # auxilio de incapacidad (no es salario, CST Art. 192): solo salario ordinario.
        self.assertEqual(round(self._novedad(payslip, 'CO_SS_BASE_IBC'), 2), round(basico, 2))

    def test_co_ss_base_ibc_no_aparece_ni_afecta_totales(self):
        """Punto (d): el acumulador CO_SS_BASE_IBC es invisible (appears_on_payslip=
        False) y su categoría (ACUM_INT) no tiene parent_id -- no debe aparecer en el
        recibo ni afectar los totales de devengados (CO_BRUTO = categories['DEV']).
        Salario por encima de 2 SMMLV (2026: 1.750.905 x2=3.501.810) a propósito, para
        que CO_AUX_TRANS no entre y la comparación bruto == básico+vacaciones quede
        limpia, sin sumarle otro concepto no salarial a la cuenta."""
        wage = 4000000.0
        employee, contract = self._make_contract('IbcInvisible', wage=wage)
        self._make_validated_leave(
            employee, contract, self.leave_type_vac, date(2026, 9, 14), date(2026, 9, 25))
        payslip = self._make_payslip(employee, contract, date(2026, 9, 1), date(2026, 9, 30))
        payslip.compute_sheet()

        linea_ibc = payslip.line_ids.filtered(lambda l: l.code == 'CO_SS_BASE_IBC')
        self.assertTrue(linea_ibc)
        self.assertFalse(linea_ibc.salary_rule_id.appears_on_payslip)
        self.assertFalse(linea_ibc.salary_rule_id.category_id.parent_id)

        basico = self._sueldo_basico(payslip)
        vac = self._novedad(payslip, 'CO_VAC')
        bruto = self._novedad(payslip, 'CO_BRUTO')
        self.assertEqual(round(bruto, 2), round(basico + vac, 2))
