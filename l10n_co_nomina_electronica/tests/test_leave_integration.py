# -*- coding: utf-8 -*-
from odoo.tests.common import TransactionCase, tagged
from odoo import fields
from datetime import datetime, date
from .common_dane import ciudad_con_dane
from .common_version import crear_contrato


@tagged('post_install', '-at_install')
class TestHrPayslipLeaveIntegration(TransactionCase):
    """Test unitario para la integración de ausencias y novedades de nómina electrónica."""

    def setUp(self):
        super(TestHrPayslipLeaveIntegration, self).setUp()
        self.company = self.env.company
        # La compania activa debe ser colombiana: la logica del modulo solo corre para Colombia.
        self.company.partner_id.country_id = self.env.ref('base.co')
        # H-F3-06: el XML exige códigos DANE en la dirección de la compañía (también es la de trabajo del empleado).
        departamento = self.env['res.country.state'].search([('country_id', '=', self.env.ref('base.co').id)], limit=1)
        self.company.partner_id.write({'state_id': departamento.id, 'city_id': ciudad_con_dane(self.env, departamento, 'Ciudad Prueba Ausencias XML').id,
                                       'street': 'Calle Prueba Ausencias # 1-1'})

        # En Odoo 18, busquemos el país Colombia de forma robusta
        co_country = self.env['res.country'].search([('code', '=', 'CO')], limit=1)
        if not co_country:
            co_country = self.env.ref('base.co')

        self.employee = self.env['hr.employee'].create({'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00', 
            'name': 'Juan Pérez Gómez',
            'l10n_co_primer_nombre': 'Prueba',
            'l10n_co_primer_apellido': 'Fixture',
            'identification_id': '10203040',
            'l10n_co_ne_worker_type': '01',
            'l10n_co_ne_worker_subtype': '00',
            # UX-02 (b, .91, hallazgo de Tech Lead en staging): Efectivo aquí,
            # no Transferencia -- bank_account_id no puede ir en este mismo
            # create() (work_contact_id recién existe DESPUÉS de que create()
            # termina), y _check_bank_account_for_transfer() ya exige la
            # cuenta en el momento en que el método es Transferencia. Se
            # cambia a Transferencia junto con la cuenta en un solo write()
            # más abajo, nunca en 2 pasos sueltos.
            'l10n_co_ne_payment_method': '10',
        })
        # UX-02 (2026-10-11): el tipo de documento ya no se fija al crear el
        # empleado -- work_contact_id (el partner que lo guarda) recién existe
        # DESPUÉS de este create() (hr nativo lo crea en _create_work_contacts()).
        self.employee.l10n_co_ne_identification_type_id = self.env.ref(
            'l10n_co.national_citizen_id').id
        # UX-02 (2026-10-11): Banco/NumeroCuenta salen de la Cuenta Bancaria
        # nativa (bank_account_id, res.partner.bank). El método de pago pasa a
        # Transferencia EN LA MISMA escritura que bank_account_id -- el
        # constraint mira ambos campos juntos al final del write(), igual que
        # al final de create().
        bank_account = self.env['res.partner.bank'].create({
            'acc_number': '1234567890',
            'partner_id': self.employee.work_contact_id.id,
            'bank_id': self.env['res.bank'].create({'name': 'Bancolombia'}).id,
        })
        self.employee.write({
            'l10n_co_ne_payment_method': '47',  # 47 = Transferencia Débito Bancaria (Q-120)
            'bank_account_ids': [(6, 0, [bank_account.id])],
        })
        self.structure_type = self.env['hr.payroll.structure.type'].create({
            'name': 'Prueba Estructura',
            'country_id': co_country.id,
        })
        self.structure = self.env['hr.payroll.structure'].create({
            'name': 'Nómina Regular',
            'type_id': self.structure_type.id,
        })
        self.contract = crear_contrato(self.env, {'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01', 'l10n_co_pila_subtipo_cotizante': '00', 
            'name': 'Contrato Juan Pérez',
            'employee_id': self.employee.id,
            'structure_type_id': self.structure_type.id,
            'wage': 2000000.0,
            'date_start': date(2026, 6, 1),
            'state': 'open',
        })
        # H-014 (revisión .78, Tech Lead): usar los tipos de ausencia REALES de H-013
        # (data/l10n_co_ausencias_data.xml) en vez de tipos inventados con códigos propios
        # (INC_COMUN, VACACIONES) -- ese código inventado nunca pasa por el camino real del
        # usuario desde H-013/H-014 (ni para el pago, que exige CO_INC_COMUN exacto, ni
        # para el resumen de action_detect_leaves()/_LEAVE_CODE_MAP).
        self.leave_type_sick = self.env.ref(
            'l10n_co_nomina_electronica.hr_leave_type_co_inc_comun')
        self.leave_type_vac = self.env.ref(
            'l10n_co_nomina_electronica.hr_leave_type_co_vac')
        # v19 (N1 de G2): la prueba cuenta 8 dias habiles porque el lunes 15-jun-2026 es el festivo «Sagrado Corazon» del calendario de la compañia (ver el comentario de la regla ad hoc mas abajo). La base de v18
        # de la que sale la prueba ya traia el festivo en el calendario; la base de pruebas de v19 no (dio 9). Se crea aqui como festivo GLOBAL (``resource.calendar.leaves`` sin recurso) con una ventana que cubre ese
        # dia completo en cualquier zona horaria de UTC-5 a UTC: no cambia ningun valor esperado ni el modulo.
        calendario = self.employee.resource_calendar_id or self.company.resource_calendar_id
        self.env['resource.calendar.leaves'].create({
            'name': 'Sagrado Corazón (festivo de la prueba)', 'calendar_id': calendario.id, 'company_id': self.company.id,
            'date_from': datetime(2026, 6, 15, 0, 0, 0), 'date_to': datetime(2026, 6, 16, 4, 59, 59)})
        self.rule_category = self.env['hr.salary.rule.category'].search([('code', '=', 'ALW')], limit=1)
        if not self.rule_category:
            self.rule_category = self.env['hr.salary.rule.category'].create({
                'name': 'Allowances',
                'code': 'ALW',
            })

    def test_payslip_leave_autodetection_and_xml_mapping(self):
        """Prueba que el compute_sheet() detecta automáticamente las ausencias y
        que el XML prepara las fechas recortadas de novedades y vacaciones.
        """
        # Crear incapacidad del 5 al 8 de junio de 2026 (4 días)
        inc_leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'holiday_status_id': self.leave_type_sick.id,
            'request_date_from': date(2026, 6, 5),
            'request_date_to': date(2026, 6, 8),
            'date_from': datetime(2026, 6, 5, 8, 0, 0),
            'date_to': datetime(2026, 6, 8, 17, 0, 0),
            'number_of_days': 4.0,
        })
        # Validar la ausencia
        inc_leave.action_approve(check_state=False)
        self.assertEqual(inc_leave.state, 'validate')

        # Crear vacaciones del 15 al 25 de junio de 2026 (11 días)
        vac_leave = self.env['hr.leave'].create({
            'employee_id': self.employee.id,
            'holiday_status_id': self.leave_type_vac.id,
            'request_date_from': date(2026, 6, 15),
            'request_date_to': date(2026, 6, 25),
            'date_from': datetime(2026, 6, 15, 8, 0, 0),
            'date_to': datetime(2026, 6, 25, 17, 0, 0),
            'number_of_days': 11.0,
        })
        vac_leave.action_approve(check_state=False)
        self.assertEqual(vac_leave.state, 'validate')

        # Crear payslip del 1 al 30 de junio de 2026
        payslip = self.env['hr.payslip'].create({
            'employee_id': self.employee.id,
            'version_id': self.contract.id,
            'struct_id': self.structure.id,
            'date_from': date(2026, 6, 1),
            'date_to': date(2026, 6, 30),
            'name': 'Nómina Junio Juan',
        })

        # Al calcular la nómina, se debe disparar automáticamente action_detect_leaves()
        payslip.compute_sheet()

        # Verificar contadores automáticos
        self.assertEqual(payslip.l10n_co_ne_dias_incapacidad, 4)
        self.assertEqual(payslip.l10n_co_ne_dias_vacaciones, 11)
        # H-014 (.78): el nombre entre paréntesis es leave.holiday_status_id.name del tipo
        # REAL de H-013 (data/l10n_co_ausencias_data.xml) -- "Incapacidad Enfermedad
        # General"/"Vacaciones Disfrutadas", no el nombre inventado que tenía este test
        # antes de usar los tipos reales.
        self.assertIn(
            'Incapacidad: 4 días (Incapacidad Enfermedad General)',
            payslip.l10n_co_ne_leave_summary)
        self.assertIn(
            'Vacaciones: 11 días (Vacaciones Disfrutadas)', payslip.l10n_co_ne_leave_summary)

        # Probar la preparación del XML: llamar a _collect_payslip_data()
        # Mockear las lineas de la nomina requeridas para simular los pagos de las reglas
        rule_inc = self.env['hr.salary.rule'].create({
            'name': 'Incapacidad Pago',
            'code': 'INC_PAGO',
            'l10n_co_ne_dian_concept': 'Incapacidad',
            'l10n_co_ne_is_deduction': False,
            'struct_id': self.structure.id,
            'category_id': self.rule_category.id,
        })
        self.env['hr.payslip.line'].create({
            'slip_id': payslip.id,
            'employee_id': self.employee.id,
            'version_id': self.contract.id,
            'salary_rule_id': rule_inc.id,
            'code': 'INC_PAGO',
            'name': 'Incapacidad Pago',
            'total': 400000.0,
            'quantity': 4,
            'rate': 100,
        })

        rule_vac = self.env['hr.salary.rule'].create({
            'name': 'Vacaciones Comunes Pago',
            'code': 'VAC_PAGO',
            'l10n_co_ne_dian_concept': 'VacacionesComunes',
            'l10n_co_ne_is_deduction': False,
            'struct_id': self.structure.id,
            'category_id': self.rule_category.id,
        })
        # H-016 (.82): la ausencia de vacaciones (15-25 jun/2026) se paga por
        # DIAS HABILES reales, no por dias calendario. Bajo el calendario L-V
        # por defecto de este test, con jun 15 (lunes) festivo "Sagrado
        # Corazon": 15(festivo,excluido) 16 17 18 19(habiles) 20 21(fin de
        # semana,excluidos) 22 23 24 25(habiles) = 8 dias habiles.
        # La regla ad hoc de este test paga a 100.000/dia -> total = 800.000.
        self.env['hr.payslip.line'].create({
            'slip_id': payslip.id,
            'employee_id': self.employee.id,
            'version_id': self.contract.id,
            'salary_rule_id': rule_vac.id,
            'code': 'VAC_PAGO',
            'name': 'Vacaciones Comunes Pago',
            'total': 800000.0,
            'quantity': 8,
            'rate': 100,
        })

        # Ejecutar recolección de datos XML
        xml_dict = payslip._collect_payslip_data()

        # Verificar incapacidades en el XML
        incapacidades = xml_dict['devengados'].get('Incapacidades', [])
        self.assertEqual(len(incapacidades), 1)
        self.assertEqual(incapacidades[0]['FechaInicio'], '2026-06-05')
        self.assertEqual(incapacidades[0]['FechaFin'], '2026-06-08')
        self.assertEqual(incapacidades[0]['Cantidad'], '4')
        self.assertEqual(incapacidades[0]['Pago'], '400000.00')

        # Verificar vacaciones comunes en el XML
        vacaciones = xml_dict['devengados'].get('Vacaciones', {}).get('VacacionesComunes', [])
        self.assertEqual(len(vacaciones), 1)
        self.assertEqual(vacaciones[0]['FechaInicio'], '2026-06-15')
        self.assertEqual(vacaciones[0]['FechaFin'], '2026-06-25')
        # H-016 (.83): Cantidad/Pago del XML son dias HABILES (8, ver comentario
        # de la regla ad hoc arriba), no los 11 dias CALENDARIO que sigue
        # mostrando correctamente l10n_co_ne_dias_vacaciones (linea 108) -- ese
        # contador es un mecanismo distinto (_compute_leave_days_in_period(),
        # resumen de accion_detect_leaves(), siempre calendario) y no cambia.
        self.assertEqual(vacaciones[0]['Cantidad'], '8')
        self.assertEqual(vacaciones[0]['Pago'], '800000.00')
