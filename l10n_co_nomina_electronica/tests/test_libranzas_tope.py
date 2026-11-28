# -*- coding: utf-8 -*-
"""Libranzas por asignacion salarial con tope de la Ley 1527/2012.

cupo = 50% x neto de ley - embargos; atrasado primero (mas antiguo), luego la
cuota del periodo; lo que no cabe queda como saldo pendiente. Nivel de
verificacion: metodo de calculo y aplicacion/reversion sobre asignaciones
reales; la regla salarial completa se prueba al correr -u + suite en servidor.
"""

import importlib.util
import os

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestLibranzasTope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls.env['hr.employee'].create({'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00', 'name': 'Empleado Libranzas'})
        cls.contract = cls.env['hr.contract'].create({'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01', 'l10n_co_pila_subtipo_cotizante': '00', 
            'name': 'Contrato Libranzas', 'employee_id': cls.employee.id,
            'wage': 5000000, 'date_start': '2026-01-01', 'state': 'draft'})
        cls.slip = cls.env['hr.payslip'].create({
            'name': 'Nomina Libranzas', 'employee_id': cls.employee.id,
            'contract_id': cls.contract.id,
            'struct_id': cls.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina').id,
            'date_from': '2026-03-01', 'date_to': '2026-03-31'})
        cls.tipo = cls.env.ref('l10n_co_nomina_electronica.input_l10n_co_libranza')
        cls.entidad1 = cls.env['res.partner'].create({'name': 'Banco Uno'})
        cls.entidad2 = cls.env['res.partner'].create({'name': 'Banco Dos'})

    def _libranza(self, cuota, entidad, inicio='2026-01-01', saldo=0.0):
        return self.env['hr.salary.attachment'].create({
            'description': 'Libranza %s' % entidad.name,
            'employee_ids': [(6, 0, [self.employee.id])],
            'other_input_type_id': self.tipo.id, 'monthly_amount': cuota,
            'date_start': inicio, 'no_end_date': True,
            'l10n_co_partner_id': entidad.id, 'l10n_co_saldo_pendiente': saldo})

    def _filas(self):
        return {r.attachment_id: r for r in self.env['l10n.co.payslip.tercero'].search(
            [('slip_id', '=', self.slip.id), ('rule_code', '=', 'CO_LIBRANZAS')])}

    def test_tope_sobre_la_suma_y_cupo_con_embargo(self):
        # neto de ley 4.600.000, embargo 1.000.000 -> cupo 1.300.000
        a1 = self._libranza(800000, self.entidad1, '2026-01-01')
        a2 = self._libranza(700000, self.entidad2, '2026-02-01')
        total = self.slip._ne_libranzas_calcular(4600000.0, 1000000.0)
        self.assertAlmostEqual(total, 1300000.0)
        filas = self._filas()
        self.assertAlmostEqual(filas[a1].amount, 800000.0)
        self.assertAlmostEqual(filas[a2].amount, 500000.0)
        self.assertAlmostEqual(filas[a2].deferred, 200000.0)
        self.assertEqual(filas[a2].partner_id, self.entidad2)

    def test_sin_embargo_ejemplo_de_david(self):
        # neto de ley 4.600.000 -> maximo descontable 2.300.000
        self._libranza(1500000, self.entidad1)
        self._libranza(1500000, self.entidad2, '2026-02-01')
        self.assertAlmostEqual(self.slip._ne_libranzas_calcular(4600000.0, 0.0), 2300000.0)

    def test_atrasado_primero_y_luego_cuota(self):
        a1 = self._libranza(500000, self.entidad1, '2026-01-01', saldo=300000)
        a2 = self._libranza(500000, self.entidad2, '2026-02-01')
        # cupo 600.000: atraso 300.000 de a1, luego cuota a1 300.000 y a2 0
        total = self.slip._ne_libranzas_calcular(1200000.0, 0.0)
        self.assertAlmostEqual(total, 600000.0)
        filas = self._filas()
        self.assertAlmostEqual(filas[a1].arrears_paid, 300000.0)
        self.assertAlmostEqual(filas[a1].amount, 600000.0)
        self.assertAlmostEqual(filas[a1].deferred, 200000.0)
        self.assertAlmostEqual(filas[a2].amount, 0.0)
        self.assertAlmostEqual(filas[a2].deferred, 500000.0)

    def test_aplicar_y_revertir_saldo_pendiente(self):
        a1 = self._libranza(500000, self.entidad1, '2026-01-01', saldo=300000)
        self.slip._ne_libranzas_calcular(1200000.0, 0.0)
        self.slip._ne_aplicar_libranzas()
        self.assertAlmostEqual(a1.l10n_co_saldo_pendiente, 200000.0)  # 300-300+200
        self.assertAlmostEqual(a1.paid_amount, 600000.0)
        self.slip._ne_aplicar_libranzas(revertir=True)
        self.assertAlmostEqual(a1.l10n_co_saldo_pendiente, 300000.0)
        self.assertAlmostEqual(a1.paid_amount, 0.0)

    def test_libranza_sin_entidad_da_error_claro(self):
        a = self._libranza(100000, self.entidad1)
        a.l10n_co_partner_id = False
        with self.assertRaises(UserError) as e:
            self.slip._ne_libranzas_calcular(4600000.0, 0.0)
        self.assertIn('Juzgado / Entidad', str(e.exception))

    def test_secuencia_embargo_antes_que_libranzas(self):
        reglas = self.env['hr.salary.rule']
        emb = reglas.search([('code', '=', 'CO_EMBARGO'), ('struct_id', '=', self.slip.struct_id.id)])
        lib = reglas.search([('code', '=', 'CO_LIBRANZAS'), ('struct_id', '=', self.slip.struct_id.id)])
        self.assertEqual(len(lib), 1)
        self.assertLess(emb.sequence, lib.sequence)
        for codigo in ('CO_SINDICATO', 'CO_AFC', 'CO_PENSION_VOL', 'CO_COOPERATIVA'):
            r = reglas.search([('code', '=', codigo), ('struct_id', '=', self.slip.struct_id.id)])
            self.assertLess(lib.sequence, r.sequence)


@tagged('post_install', '-at_install')
class TestLibranzasNominaReal(TransactionCase):
    """compute_sheet() sobre una nomina real: ejercita el amount_python_compute
    de CO_LIBRANZAS (caso mas frecuente: libranza SIN embargo) y el orden
    embargo -> libranza con ambos."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env['res.company'].create({'l10n_co_pila_tipo_aportante': '1', 'l10n_co_pila_forma_presentacion': 'U', 'country_id': cls.env.ref('base.co').id, 'l10n_co_pila_clase_riesgo': '1', 'l10n_co_ne_febrero_modo': 'real', 'l10n_co_ne_redondeo_dias': 'DOWN', 'name': 'Compañía Prueba Libranzas Nómina'})
        cls.env = cls.company.with_company(cls.company).env
        cls.structure_type = cls.env['hr.payroll.structure.type'].create({
            'name': 'Prueba Estructura Libranzas',
            'country_id': cls.env.ref('base.co').id,
        })
        cls.structure = cls.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        cls.tipo_lib = cls.env.ref('l10n_co_nomina_electronica.input_l10n_co_libranza')
        cls.tipo_emb = cls.env.ref('l10n_co_nomina_electronica.input_l10n_co_embargo_civil')
        cls.entidad = cls.env['res.partner'].create({'name': 'Banco Nómina'})
        cls.juzgado = cls.env['res.partner'].create({'name': 'Juzgado Nómina'})

    def _payslip(self, name, wage=5000000.0):
        employee = self.env['hr.employee'].create({'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00', 
            'name': name, 'company_id': self.company.id,
            'l10n_co_ne_payment_method': '10'})
        contract = self.env['hr.contract'].create({'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01', 'l10n_co_pila_subtipo_cotizante': '00', 
            'name': 'Contrato %s' % name, 'employee_id': employee.id,
            'company_id': self.company.id, 'structure_type_id': self.structure_type.id,
            'wage': wage, 'date_start': '2024-01-01', 'state': 'open'})
        return self.env['hr.payslip'].create({
            'name': 'Nómina %s' % name, 'employee_id': employee.id,
            'contract_id': contract.id, 'company_id': self.company.id,
            'struct_id': self.structure.id,
            'date_from': '2026-09-01', 'date_to': '2026-09-30'})

    def _asignacion(self, slip, tipo, monto, partner, **extra):
        vals = {
            'description': 'Asignación %s' % tipo.code,
            'employee_ids': [(6, 0, [slip.employee_id.id])],
            'company_id': self.company.id, 'other_input_type_id': tipo.id,
            'monthly_amount': monto, 'date_start': '2026-01-01',
            'no_end_date': True, 'l10n_co_partner_id': partner.id}
        vals.update(extra)
        return self.env['hr.salary.attachment'].create(vals)

    def _linea(self, slip, code):
        return slip.line_ids.filtered(lambda l: l.code == code)

    def test_la_novedad_libranzas_no_se_ofrece_y_con_valor_detiene_el_recibo(self):
        """H-F5-11: ninguna regla lee la novedad «Libranzas»; la libranza se descuenta desde la asignación salarial."""
        tipo = self.env.ref('l10n_co_nomina_electronica.input_co_libranzas')
        self.assertFalse(tipo.active)
        self.assertFalse(self.env.ref('l10n_co_nomina_electronica.hr_salary_rule_co_libranzas').l10n_co_ne_alimentada_por_novedad, '«Conceptos de pago» no la ofrece')
        self.assertFalse(self.env['hr.payslip.input.type'].search([('code', '=', 'CO_LIBRANZAS')]))
        slip = self._payslip('NovedadLibranza')
        slip.write({'input_line_ids': [(0, 0, {'input_type_id': tipo.id, 'amount': 200000.0})]})
        with self.assertRaisesRegex(UserError, 'asignación salarial'):
            slip.compute_sheet()
        with self.assertRaisesRegex(UserError, 'asignación salarial'):
            slip.action_payslip_done()
        slip.input_line_ids.amount = 0.0          # sin valor no hay descuento que se pierda
        slip.compute_sheet()
        self.assertFalse(self._linea(slip, 'CO_LIBRANZAS'))

    def test_una_regla_propia_que_lee_la_novedad_libranzas_sigue_descontando(self):
        tipo = self.env.ref('l10n_co_nomina_electronica.input_co_libranzas')
        regla = self.env['hr.salary.rule'].create({
            'name': 'Libranza Propia', 'code': 'X_LIBRANZA_PROPIA', 'struct_id': self.structure.id, 'sequence': 119,
            'category_id': self.env.ref('l10n_co_nomina_electronica.hr_salary_rule_category_deducciones').id,
            'condition_select': 'python', 'condition_python': "result = 'CO_LIBRANZAS' in inputs and inputs['CO_LIBRANZAS'].amount > 0",
            'amount_select': 'code', 'amount_python_compute': "result = -inputs['CO_LIBRANZAS'].amount"})
        self.assertTrue(regla._ne_alguna_lee_la_novedad('CO_LIBRANZAS'))
        self.assertFalse(regla._ne_alguna_lee_la_novedad('CO_LIBRAN'))
        slip = self._payslip('ReglaPropia')
        slip.write({'input_line_ids': [(0, 0, {'input_type_id': tipo.id, 'amount': 200000.0})]})
        slip.compute_sheet()
        self.assertAlmostEqual(self._linea(slip, 'X_LIBRANZA_PROPIA').total, -200000.0, delta=0.01)

    def test_la_novedad_libranzas_se_reconoce_en_cualquier_expresion_de_la_regla(self):
        """H-F5-11: una regla propia por porcentaje, por rango o con la cantidad tomada de la novedad también la lee."""
        base = {'struct_id': self.structure.id, 'sequence': 119, 'category_id': self.env.ref('l10n_co_nomina_electronica.hr_salary_rule_category_deducciones').id, 'condition_select': 'none'}
        entrada = "inputs['CO_LIBRANZAS'].amount"
        casos = {
            'X_LIB_PCT': {'amount_select': 'percentage', 'amount_percentage': -100.0, 'amount_percentage_base': entrada},
            'X_LIB_CANT': {'amount_select': 'fix', 'amount_fix': -1.0, 'quantity': entrada},
            'X_LIB_RANGO': {'condition_select': 'range', 'condition_range': entrada, 'condition_range_min': 1.0, 'condition_range_max': 1000000000.0, 'amount_select': 'fix', 'amount_fix': -1.0},
            'X_LIB_NADA': {'amount_select': 'fix', 'amount_fix': -1.0}}
        reglas = {codigo: self.env['hr.salary.rule'].create(dict(base, name=codigo, code=codigo, **extra)) for codigo, extra in casos.items()}
        self.assertEqual({codigo: regla._ne_alguna_lee_la_novedad('CO_LIBRANZAS') for codigo, regla in reglas.items()},
                         {'X_LIB_PCT': True, 'X_LIB_CANT': True, 'X_LIB_RANGO': True, 'X_LIB_NADA': False})
        slip = self._payslip('ReglaPorcentaje')
        slip.write({'input_line_ids': [(0, 0, {'input_type_id': self.env.ref('l10n_co_nomina_electronica.input_co_libranzas').id, 'amount': 200000.0})]})
        slip.compute_sheet()          # no se detiene: la novedad sí se descuenta
        self.assertAlmostEqual(self._linea(slip, 'X_LIB_PCT').total, -200000.0, delta=0.01)

    def _tipo_libranzas_ofrecido(self):
        """La novedad «Libranzas» como puede estar en una base anterior a .343: activa y elegible en asignaciones salariales."""
        tipo = self.env.ref('l10n_co_nomina_electronica.input_co_libranzas')
        tipo.write({'active': True, 'available_in_attachments': True})
        return tipo

    def _migrar_343(self):
        ruta = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'migrations', '18.0.3.0.343', 'post-migrate.py')
        spec = importlib.util.spec_from_file_location('postmigrate_343', ruta)
        modulo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(modulo)
        modulo.migrate(self.env.cr, '18.0.3.0.342')
        self.env.invalidate_all()

    def test_la_migracion_archiva_la_novedad_libranzas_sin_asignacion_en_curso(self):
        """H-F5-11: las asignaciones cerradas o canceladas no impiden archivar."""
        tipo = self._tipo_libranzas_ofrecido()
        slip = self._payslip('AsignacionTerminada')
        for estado in ('close', 'cancel'):
            self._asignacion(slip, tipo, 200000.0, self.entidad).write({'state': estado})
        self._migrar_343()
        self.assertFalse(tipo.active)

    def test_con_una_asignacion_en_curso_la_migracion_no_archiva_y_el_recibo_pide_cerrarla(self):
        """H-F5-11: el nativo no deja archivar un tipo con una asignación en curso (la actualización fallaría) y, mientras siga en curso, la novedad vuelve a cada recibo."""
        tipo = self._tipo_libranzas_ofrecido()
        base = self._payslip('AsignacionEnCurso')
        asignacion = self._asignacion(base, tipo, 200000.0, self.entidad)
        with self.assertLogs('postmigrate_343', 'WARNING') as avisos:
            self._migrar_343()
        self.assertTrue(tipo.active)
        self.assertIn('tiene 1 ajuste(s) salarial(es) en curso', avisos.output[0])

        def recibo(desde, hasta):
            return self.env['hr.payslip'].create({
                'name': 'Nómina %s' % desde, 'employee_id': base.employee_id.id, 'contract_id': base.contract_id.id, 'company_id': self.company.id,
                'struct_id': self.structure.id, 'date_from': desde, 'date_to': hasta})

        def novedad(slip):
            return slip.input_line_ids.filtered(lambda e: e.input_type_id == tipo)

        octubre = recibo('2026-10-01', '2026-10-31')
        self.assertAlmostEqual(novedad(octubre).amount, 200000.0)
        with self.assertRaisesRegex(UserError, 'ciérrela también'):
            octubre.compute_sheet()
        novedad(octubre).unlink()          # quitarla del recibo no basta: el siguiente la trae de nuevo
        self.assertAlmostEqual(novedad(recibo('2026-11-01', '2026-11-30')).amount, 200000.0)
        asignacion.write({'state': 'close'})
        self.assertFalse(novedad(recibo('2026-12-01', '2026-12-31')))
        self._migrar_343()
        self.assertFalse(tipo.active)

    def test_libranza_sin_embargo_calcula_la_nomina(self):
        slip = self._payslip('SoloLibranza')
        att = self._asignacion(slip, self.tipo_lib, 300000.0, self.entidad)
        slip.compute_sheet()
        self.assertFalse(self._linea(slip, 'CO_EMBARGO'))
        lib = self._linea(slip, 'CO_LIBRANZAS')
        self.assertEqual(len(lib), 1)
        self.assertAlmostEqual(lib.total, -300000.0, delta=0.01)
        fila = self.env['l10n.co.payslip.tercero'].search([('slip_id', '=', slip.id)])
        self.assertEqual(fila.attachment_id, att)
        self.assertEqual(fila.partner_id, self.entidad)

    def test_libranza_mayor_al_cupo_se_recorta_y_queda_saldo(self):
        slip = self._payslip('LibranzaGrande')
        att = self._asignacion(slip, self.tipo_lib, 4000000.0, self.entidad)
        slip.compute_sheet()
        lib = self._linea(slip, 'CO_LIBRANZAS')
        fila = self.env['l10n.co.payslip.tercero'].search([('slip_id', '=', slip.id)])
        self.assertAlmostEqual(-lib.total, fila.amount, delta=0.01)
        self.assertLess(-lib.total, 4000000.0)
        self.assertAlmostEqual(fila.amount + fila.deferred, 4000000.0, delta=0.01)
        slip._ne_aplicar_libranzas()
        self.assertAlmostEqual(att.l10n_co_saldo_pendiente, fila.deferred, delta=0.01)

    def test_con_embargo_y_libranza_respeta_orden_y_tope(self):
        slip = self._payslip('EmbargoYLibranza')
        self._asignacion(slip, self.tipo_emb, 500000.0, self.juzgado)
        self._asignacion(slip, self.tipo_lib, 4000000.0, self.entidad)
        slip.compute_sheet()
        emb = self._linea(slip, 'CO_EMBARGO')
        lib = self._linea(slip, 'CO_LIBRANZAS')
        self.assertTrue(emb and lib)
        self.assertLess(emb.salary_rule_id.sequence, lib.salary_rule_id.sequence)
        pct = slip._rule_parameter('l10n_co_pct_tope_libranzas', slip.date_from)
        fila = self.env['l10n.co.payslip.tercero'].search(
            [('slip_id', '=', slip.id), ('rule_code', '=', 'CO_LIBRANZAS')])
        self.assertAlmostEqual(-lib.total, fila.amount, delta=0.01)
        cupo = pct / 100.0 * self._neto_ley(slip, emb) - (-emb.total)
        self.assertGreater(cupo, 0.0)
        # la cuota (4.000.000) excede el cupo: el descuento es exactamente el cupo
        self.assertAlmostEqual(-lib.total, cupo, delta=1.0)

    def _neto_ley(self, slip, emb):
        """Neto despues de descuentos de ley, antes de embargos y libranzas:
        lo que ven categories['DEV'] + categories['DEDU'] (incluye hijas) al
        correr CO_LIBRANZAS, mas el embargo ya descontado."""
        def en(line, codigo):
            cat = line.category_id
            return cat.code == codigo or cat.parent_id.code == codigo
        previas = slip.line_ids.filtered(lambda l: l.salary_rule_id.sequence < 119)
        return sum(l.total for l in previas if en(l, 'DEV') or en(l, 'DEDU')) - emb.total
