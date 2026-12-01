# -*- coding: utf-8 -*-
"""Exoneración del art. 114-1 E.T.: una sola decisión por trabajador y mes para la nómina (salud empresa, SENA, ICBF) y la
PILA (campo 76, tarifas de salud, SENA e ICBF). Recibos calculados de verdad en septiembre de 2026; los salarios se dan en
SMMLV del parámetro. Cada caso comprueba que la nómina y la planilla deciden lo mismo.

Porte a v19 (v18 .366): el contrato es la versión y el recibo confirmado queda ``validated``. NO EJECUTADAS en Odoo en v19."""

from datetime import date

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests.common import tagged

from . import test_pila_cotizantes as base
from .common_version import confirmar_a_mano

CODIGOS = ('CO_SALUD_CIA', 'CO_SENA_CIA', 'CO_ICBF_CIA')
Q1, Q2 = (date(2026, 9, 1), date(2026, 9, 15)), (date(2026, 9, 16), date(2026, 9, 30))


@tagged('post_install', '-at_install')
class TestExoneracion1141(base.MontajePilaCotizantes):

    def setUp(self):
        super().setUp()
        self.company.l10n_co_ne_exoneration_1607 = True
        self.smmlv = self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_smmlv', date(2026, 9, 1))
        self.numero = 0

    def _trabajador(self, smmlv, desde=date(2024, 1, 1), **contrato):
        self.numero += 1
        return self._contrato('Exonera%d' % self.numero, '20000000%02d' % self.numero, desde=desde, salario=smmlv * self.smmlv, **contrato)

    def _recibo(self, contrato, periodo, confirmar=True, **novedades):
        recibo = self.env['hr.payslip'].create({
            'name': 'Recibo %s %s' % (contrato.employee_id.name, periodo[0]), 'employee_id': contrato.employee_id.id,
            'version_id': contrato.id, 'company_id': self.company.id, 'struct_id': self.nomina.id,
            'date_from': max(periodo[0], contrato.contract_date_start), 'date_to': periodo[1]})
        if novedades:
            recibo.write({'input_line_ids': [Command.create({
                'input_type_id': self.env.ref('l10n_co_nomina_electronica.input_%s' % codigo).id, 'amount': smmlv * self.smmlv})
                for codigo, smmlv in novedades.items()]})
        recibo.compute_sheet()
        if confirmar:
            confirmar_a_mano(recibo)
        return recibo

    def _aportes(self, recibo):
        return {c: sum(recibo.line_ids.filtered(lambda l: l.code == c).mapped('total')) for c in CODIGOS}

    def _pila(self, contrato):
        asistente = self.env['l10n.co.hr.pila.wizard.v2'].create({'company_id': self.company.id, 'year': '2026', 'month': '09', 'tipo_planilla': 'E'})
        recibos = asistente._get_period_payslips(self.company, 2026, 9).filtered(lambda r: r.employee_id == contrato.employee_id)
        linea, = asistente._ne_cotizantes_pila(recibos)
        return linea

    def _exige(self, contrato, recibos, exonerado):
        """Nómina y PILA deciden lo mismo, y los valores son los de esa decisión."""
        for recibo in recibos:
            aportes = self._aportes(recibo)
            with self.subTest(recibo=recibo.name):
                if exonerado:
                    self.assertEqual(aportes, dict.fromkeys(CODIGOS, 0.0))
                else:
                    self.assertTrue(all(aportes.values()), aportes)
        linea = self._pila(contrato)
        parametro = lambda codigo: self.env['hr.rule.parameter']._get_parameter_from_code(codigo, date(2026, 9, 1)) / 100
        empleado, patronal = parametro('l10n_co_pct_salud_empleado'), parametro('l10n_co_pct_salud_empleador')
        self.assertEqual(linea['exonerado_parafiscales'], 'S' if exonerado else 'N')
        self.assertAlmostEqual(linea['tarifa_salud'], empleado if exonerado else empleado + patronal, places=6)
        self.assertAlmostEqual(linea['tarifa_sena'], 0.0 if exonerado else parametro('l10n_co_pct_sena'), places=6)
        self.assertAlmostEqual(linea['tarifa_icbf'], 0.0 if exonerado else parametro('l10n_co_pct_icbf'), places=6)
        if exonerado:
            self.assertEqual((linea['aporte_sena'], linea['aporte_icbf']), (0, 0))
        else:
            self.assertGreater(linea['aporte_sena'], 0)
            self.assertGreater(linea['aporte_icbf'], 0)
        return linea

    def test_menos_de_diez_salarios_queda_exonerado_en_nomina_y_en_la_planilla(self):
        contrato = self._trabajador(2)
        recibos = [self._recibo(contrato, Q1), self._recibo(contrato, Q2)]
        linea = self._exige(contrato, recibos, True)
        parametro = self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_pct_salud_empleado', date(2026, 9, 1)) / 100
        self.assertAlmostEqual(linea['cotizacion_salud'], 2 * self.smmlv * parametro, delta=100)          # la PILA aproxima a la centena

    def test_la_compania_sin_la_exoneracion_paga_todo(self):
        self.company.l10n_co_ne_exoneration_1607 = False
        contrato = self._trabajador(2)
        self._exige(contrato, [self._recibo(contrato, Q1), self._recibo(contrato, Q2)], False)

    def test_el_salario_integral_nunca_se_exonera(self):
        contrato = self._trabajador(13, l10n_co_ne_integral_salary=True)
        self._exige(contrato, [self._recibo(contrato, Q1), self._recibo(contrato, Q2)], False)

    def test_con_pago_quincenal_doce_salarios_no_se_exonera_en_ninguna_quincena(self):
        contrato = self._trabajador(12)
        self._exige(contrato, [self._recibo(contrato, Q1), self._recibo(contrato, Q2)], False)

    def test_los_no_salariales_dentro_del_cuarenta_por_ciento_no_quitan_la_exoneracion(self):
        contrato = self._trabajador(8)
        recibos = [self._recibo(contrato, Q1, co_bonif_nosal=2), self._recibo(contrato, Q2, co_bonif_nosal=2)]          # 12 en total; 40 % = 4,8
        self._exige(contrato, recibos, True)

    def test_si_el_ingreso_base_de_salud_llega_al_tope_no_se_exonera_y_avisa(self):
        contrato = self._trabajador(8)
        primero = self._recibo(contrato, Q1, co_bonif_nosal=6)
        segundo = self._recibo(contrato, Q2, confirmar=False, co_bonif_nosal=6)          # 20 en total; 40 % = 8; IBC de salud = 8 + 4 = 12
        aviso = segundo.l10n_co_ne_aviso_exoneracion
        self.assertIn(contrato.employee_id.name, aviso)
        self.assertIn('40 %', aviso)
        self.assertIn(primero._ne_referencia(), aviso, 'El recibo anterior se calculó exonerado')
        self.assertTrue(all(self._aportes(segundo).values()))
        confirmar_a_mano(segundo)
        linea = self._pila(contrato)
        self.assertEqual(linea['exonerado_parafiscales'], 'N')
        self.assertGreater(linea['aporte_sena'], 0)

    def test_el_cruce_por_pagos_variables_avisa_del_recibo_anterior(self):
        contrato = self._trabajador(5)
        primero = self._recibo(contrato, Q1)
        self.assertEqual(self._aportes(primero), dict.fromkeys(CODIGOS, 0.0))
        self.assertFalse(primero.l10n_co_ne_aviso_exoneracion)
        segundo = self._recibo(contrato, Q2, confirmar=False, co_bonif_sal=6)
        self.assertTrue(all(self._aportes(segundo).values()))
        self.assertIn(primero._ne_referencia(), segundo.l10n_co_ne_aviso_exoneracion)
        confirmar_a_mano(segundo)
        self.assertEqual(self._pila(contrato)['exonerado_parafiscales'], 'N')

    def test_si_despues_de_calcular_se_confirma_otro_recibo_del_mes_se_pide_recalcular(self):
        contrato = self._trabajador(8)          # sueldo variable cerca del tope
        segundo = self._recibo(contrato, Q2, confirmar=False)          # calculado cuando el mes no tiene otros: exonerado
        self.assertEqual(self._aportes(segundo), dict.fromkeys(CODIGOS, 0.0))
        segundo._ne_validar_hoja_al_dia()
        self.assertIsNone(segundo._ne_exoneracion_huella())
        self._recibo(contrato, Q1, co_bonif_sal=4)          # 4 de sueldo + 4 de bonificación: con la 2ª quincena el mes llega a 12
        self.assertTrue(segundo._ne_exoneracion_huella(), 'La huella ve lo devengado del recibo recién confirmado, aparte de lo que lea la retención')
        with self.assertRaises(UserError) as error:
            segundo._ne_validar_hoja_al_dia()
        self.assertIn('no está al día', str(error.exception))
        segundo.compute_sheet()
        segundo._ne_validar_hoja_al_dia()
        self.assertTrue(all(self._aportes(segundo).values()))

    def test_con_ingreso_a_mitad_de_mes_cuenta_lo_devengado_sin_proyectar(self):
        contrato = self._trabajador(12, desde=date(2026, 9, 16))          # devenga la mitad: 6 salarios
        self._exige(contrato, [self._recibo(contrato, Q2)], True)
