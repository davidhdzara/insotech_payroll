# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""CC-12, primera entrega: la prima de servicios promedia el salario variable de los recibos confirmados (CST arts. 127, 253 y 306; CSJ SL1659-2025).

Valores a mano con sueldo 4.000.000 (> 2 SMMLV de 2026: sin auxilio de transporte). Base = sueldo + promedio; prima = base × días del semestre / 360. Segundo semestre completo: 180 días en los dos modos de
febrero. El promedio es la suma de lo variable / días servidos (mes comercial) × 30."""

import calendar
from datetime import date
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests.common import tagged
from odoo.tools.misc import format_date

from .test_retefuente_mes import TestRetefuenteMes

_SUELDO = 4000000.0
_VARIABLES = {'CO_HED', 'CO_HEN', 'CO_HRN', 'CO_HEDDF', 'CO_HENDF', 'CO_HRDDF', 'CO_HRNDF', 'CO_COMISIONES', 'CO_BONIF_SAL', 'CO_VIATICOS_SAL', 'CO_BON_VALOR'}
_NOVEDAD = 'CO_VAR_PRIMA_CES'
_FALTAN = 'le faltan en el sistema los recibos confirmados'
_NO_SE_CONFIRMA = 'la compañía exige completos los meses'


@tagged('post_install', '-at_install')
class TestPrimaVariable(TestRetefuenteMes):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.prima = cls.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_prima')

    # ── montaje ──
    def _mes(self, contrato, mes, comision=0.0, novedades=(), desde=None, hecho=True):
        ultimo = calendar.monthrange(2026, mes)[1]
        todas = list(novedades) + ([('CO_COMISIONES', comision)] if comision else [])
        recibo = self._recibo(contrato, desde or date(2026, mes, 1), date(2026, mes, ultimo), novedades=todas)
        return self._hecho(recibo) if hecho else recibo

    def _de_prima(self, contrato, novedades=(), desde=date(2026, 7, 1), hasta=date(2026, 12, 31)):
        return self._recibo(contrato, desde, hasta, estructura=self.prima, novedades=novedades)

    def _contrato_mensual(self, salario=_SUELDO, **extra):
        return self._contrato(salario=salario, periodicidad='monthly', **extra)

    def _comprobar(self, prima, promedio, valor=None):
        self.assertAlmostEqual(self._total(prima, 'CO_PRIMA_BASE'), _SUELDO + promedio, delta=0.01)
        if valor is not None:
            self.assertAlmostEqual(self._total(prima, 'CO_PRIMA_VALOR'), valor, delta=0.01)

    def _aviso(self, prima):
        prima.invalidate_recordset(['l10n_co_ne_aviso_variables'])
        return prima.l10n_co_ne_aviso_variables or ''

    def _mes_y_anio(self, mes):
        return format_date(self.env, date(2026, mes, 1), date_format='MMMM yyyy')

    def _filas(self, prima, inicio):
        return prima.l10n_co_calculo_ids.filtered(lambda f: (f.name or '').startswith(inicio))

    # ── el promedio ──
    def test_comisiones_de_6_millones_en_el_semestre_dan_prima_de_2_500_000(self):
        contrato = self._contrato_mensual()
        for mes in range(7, 13):
            self._mes(contrato, mes, comision=1000000.0)
        prima = self._de_prima(contrato)
        self._comprobar(prima, 1000000.0, 2500000.0)
        self.assertFalse(self._aviso(prima))
        devengados = {}
        prima._dev_prestaciones(prima._group_lines_by_concept(), devengados)
        self.assertEqual((devengados['Primas']['Cantidad'], devengados['Primas']['Pago']), ('180', '2500000.00'))

    def test_sin_variables_la_base_es_el_sueldo(self):
        contrato = self._contrato_mensual()
        for mes in range(7, 13):
            self._mes(contrato, mes)
        prima = self._de_prima(contrato)
        self._comprobar(prima, 0.0, 2000000.0)
        self.assertFalse(prima.l10n_co_calculo_ids.filtered(lambda f: f.name == 'Salario variable promediado para la prima'), 'Sin nada que explicar no hay sección')

    def test_la_misma_comision_cada_mes_da_ese_promedio_con_febrero_en_los_dos_modos(self):
        contrato = self._contrato_mensual()
        for mes in range(1, 7):
            self._mes(contrato, mes, comision=500000.0)
        prima = self._de_prima(contrato, desde=date(2026, 1, 1), hasta=date(2026, 6, 30))
        for modo, dias in (('real', 178), ('30', 180)):
            with self.subTest(modo=modo):
                self.company.l10n_co_ne_febrero_modo = modo
                prima.compute_sheet()
                self._comprobar(prima, 500000.0, 4500000.0 * dias / 360)

    def test_la_retencion_de_la_prima_sale_del_valor_con_lo_variable(self):
        contrato = self._contrato_mensual(salario=20000000.0)
        for mes in range(7, 13):
            self._mes(contrato, mes, comision=2000000.0)
        prima = self._de_prima(contrato)
        valor = self._total(prima, 'CO_PRIMA_VALOR')
        self.assertAlmostEqual(valor, 11000000.0, delta=0.01)
        esperado = self._oraculo(prima, valor, 0.0, fecha_mes=date(2026, 12, 31), sin_aportes_voluntarios=True)
        self.assertGreater(esperado, 0.0)
        self.assertAlmostEqual(-self._total(prima, 'CO_PRIMA_RETE'), esperado, delta=1.0)

    def test_entran_horas_extras_y_bonificacion_salarial_y_no_lo_no_salarial(self):
        contrato = self._contrato_mensual()
        for mes in (7, 8, 9, 12):
            self._mes(contrato, mes)
        octubre = self._mes(contrato, 10, novedades=[('CO_BONIF_NOSAL', 300000.0)])
        noviembre = self._mes(contrato, 11, novedades=[('CO_HED', 10.0)])
        self.assertGreater(self._total(octubre, 'CO_BONIF_NOSAL'), 0.0, 'Premisa: el pago no salarial está en el recibo')
        extras = self._total(noviembre, 'CO_HED')
        self.assertGreater(extras, 0.0)
        self._hecho(self._recibo(contrato, date(2026, 8, 1), date(2026, 8, 31), estructura=self.bonificacion, novedades=[('CO_BON_VALOR', 600000.0)]))
        no_salarial = self._hecho(self._recibo(
            contrato, date(2026, 9, 1), date(2026, 9, 30), estructura=self.bonificacion, novedades=[('CO_BON_VALOR', 900000.0)], l10n_co_ne_is_salarial=False))
        self.assertGreater(self._total(no_salarial, 'CO_BON_VALOR'), 0.0)
        prima = self._de_prima(contrato)
        self._comprobar(prima, (600000.0 + extras) / 180 * 30)

    def test_licencia_no_remunerada_e_incapacidad_salen_del_divisor(self):
        contrato = self._contrato_mensual()
        self._ausencia(contrato, 'hr_leave_type_co_lic_nr', date(2026, 8, 3), date(2026, 8, 12))
        self._ausencia(contrato, 'hr_leave_type_co_inc_comun', date(2026, 9, 7), date(2026, 9, 11))
        for mes in range(7, 13):
            self._mes(contrato, mes, comision=1100000.0)
        prima = self._de_prima(contrato)
        self._comprobar(prima, 6600000.0 / 165 * 30)
        dias = self._filas(prima, 'Días promediados')
        self.assertEqual((dias.quantity, dias.unidad, dias.total), (165.0, 'dias', 0.0), 'Los días van en la cantidad, no en la columna de valor')
        self.assertTrue(prima.l10n_co_calculo_ids.filtered(lambda f: f.display_type == 'line_note' and f.name.startswith('No se cuentan')))

    def test_los_dias_de_una_novedad_manual_de_un_recibo_anterior_tambien_salen_del_divisor(self):
        contrato = self._contrato_mensual()
        julio = self._mes(contrato, 7, comision=870000.0, hecho=False)
        with patch.object(type(julio), '_ne_validar_novedad_de_ausencia'):          # Q-112 detiene hoy este recibo; así quedaron los calculados antes
            julio.write({'input_line_ids': [(0, 0, {'input_type_id': self.env.ref('l10n_co_nomina_electronica.input_co_lic_nr').id, 'amount': 6.0})]})
            julio.compute_sheet()
        self._hecho(julio)
        for mes in range(8, 13):
            self._mes(contrato, mes, comision=870000.0)
        self._comprobar(self._de_prima(contrato), 870000.0 * 6 / 174 * 30)

    def test_ingreso_a_mitad_de_semestre(self):
        contrato = self._contrato_mensual(date_start=date(2026, 8, 16))
        self._mes(contrato, 8, comision=540000.0, desde=date(2026, 8, 16))
        for mes in range(9, 13):
            self._mes(contrato, mes, comision=540000.0)
        prima = self._de_prima(contrato)
        self._comprobar(prima, 540000.0 * 5 / 135 * 30)
        self.assertFalse(self._aviso(prima), 'Julio y la primera quincena de agosto son anteriores al ingreso')

    def test_un_recibo_reembolsado_y_uno_en_borrador_no_entran(self):
        contrato = self._contrato_mensual()
        julio = self._mes(contrato, 7, comision=3000000.0)
        julio.refund_sheet()
        reembolso = self.env['hr.payslip'].search([('contract_id', '=', contrato.id), ('credit_note', '=', True)])
        self._hecho(reembolso)
        self._mes(contrato, 8, comision=900000.0)
        self._mes(contrato, 9, comision=5000000.0, hecho=False)
        prima = self._de_prima(contrato)
        self._comprobar(prima, 900000.0)
        aviso = self._aviso(prima)
        self.assertIn(self._mes_y_anio(7), aviso)
        self.assertIn(self._mes_y_anio(9), aviso)
        self.assertNotIn(self._mes_y_anio(8), aviso)

    # ── meses que faltan ──
    def test_con_meses_sin_recibo_avisa_promedia_los_dias_cubiertos_y_confirma(self):
        contrato = self._contrato_mensual()
        for mes in (9, 10, 11):
            self._mes(contrato, mes, comision=900000.0)
        prima = self._de_prima(contrato)
        self._comprobar(prima, 900000.0)
        aviso = self._aviso(prima)
        self.assertIn(_FALTAN, aviso)
        self.assertIn(contrato.employee_id.name, aviso)
        self.assertIn(self._mes_y_anio(7), aviso)
        self.assertIn(self._mes_y_anio(8), aviso)
        self.assertNotIn(self._mes_y_anio(12), aviso, 'El mes del propio recibo no cuenta')
        self.assertAlmostEqual(self._filas(prima, 'Días promediados').quantity, 90.0)
        self.assertAlmostEqual(self._filas(prima, 'Total variable promediado').total, 2700000.0)
        self.assertAlmostEqual(self._filas(prima, 'Promedio mensual').total, 900000.0)
        self.assertEqual(len(self._filas(prima, 'Variable de ')), 3)
        self.assertTrue(self._filas(prima, 'Meses sin recibos confirmados completos'))
        self.assertTrue(self._confirmar(prima).called)

    def test_con_la_exigencia_de_la_compania_no_confirma_hasta_completar(self):
        self.company.l10n_co_ne_exigir_meses_variable = True
        contrato = self._contrato_mensual()
        for mes in (9, 10, 11):
            self._mes(contrato, mes, comision=900000.0)
        prima = self._de_prima(contrato)
        with self.assertRaisesRegex(UserError, _NO_SE_CONFIRMA):
            self._confirmar(prima)
        for mes in (7, 8):
            self._mes(contrato, mes, comision=900000.0)
        prima.compute_sheet()
        self.assertTrue(self._confirmar(prima).called)

    def test_sin_ningun_mes_cargado_la_base_queda_como_antes(self):
        contrato = self._contrato_mensual()
        prima = self._de_prima(contrato)
        self._comprobar(prima, 0.0, 2000000.0)
        aviso = self._aviso(prima)
        for mes in range(7, 12):
            self.assertIn(self._mes_y_anio(mes), aviso)

    def test_la_novedad_en_cero_quita_el_aviso_y_cuenta_todos_los_dias_servidos(self):
        self.company.l10n_co_ne_exigir_meses_variable = True
        contrato = self._contrato_mensual()
        for mes in (9, 10, 11):
            self._mes(contrato, mes, comision=900000.0)
        # julio y agosto sin nómina: su sueldo fijo también se declara (prima por tramos); con las dos novedades no queda ningún aviso
        prima = self._de_prima(contrato, novedades=[(_NOVEDAD, 0.0), ('CO_PRIMA_SUELDO_EXT', _SUELDO)])
        self._comprobar(prima, 2700000.0 / 150 * 30)
        self.assertFalse(self._aviso(prima))
        self.assertTrue(self._confirmar(prima).called)

    def test_la_novedad_con_valor_suma_lo_pagado_fuera(self):
        contrato = self._contrato_mensual()
        for mes in (9, 10, 11):
            self._mes(contrato, mes, comision=900000.0)
        prima = self._de_prima(contrato, novedades=[(_NOVEDAD, 1800000.0)])
        self._comprobar(prima, 4500000.0 / 150 * 30)
        self.assertAlmostEqual(self._filas(prima, 'Variables no registradas').total, 1800000.0)

    def test_una_bonificacion_de_un_mes_sin_nomina_solo_cuenta_con_la_novedad(self):
        contrato = self._contrato_mensual()
        self._hecho(self._recibo(contrato, date(2026, 8, 1), date(2026, 8, 31), estructura=self.bonificacion, novedades=[('CO_BON_VALOR', 1000000.0)]))
        for mes in (9, 10, 11):
            self._mes(contrato, mes, comision=900000.0)
        prima = self._de_prima(contrato)
        self._comprobar(prima, 900000.0)
        self.assertEqual(len(self._filas(prima, 'Variable de ')), 3, 'Agosto no está cargado: su bonificación inflaría los tres meses que sí')
        prima.write({'input_line_ids': [(0, 0, {'input_type_id': self.env.ref('l10n_co_nomina_electronica.input_co_var_prima_ces').id, 'amount': 0.0})]})
        prima.compute_sheet()
        self._comprobar(prima, 3700000.0 / 150 * 30)

    def test_la_novedad_sin_ningun_recibo_usa_los_meses_anteriores_al_del_recibo(self):
        prima = self._de_prima(self._contrato_mensual(), novedades=[(_NOVEDAD, 1500000.0)])
        self._comprobar(prima, 1500000.0 / 150 * 30)

    # ── a quién no aplica ──
    def test_salario_integral_sin_promedio_ni_aviso(self):
        contrato = self._contrato_mensual(salario=30000000.0, l10n_co_ne_integral_salary=True)
        prima = self._de_prima(contrato)
        self.assertEqual(self._total(prima, 'CO_PRIMA_BASE'), 0.0)
        self.assertFalse(self._aviso(prima))
        self.assertFalse(self._filas(prima, 'Promedio mensual'))

    def test_un_recibo_de_nomina_no_tiene_aviso(self):
        recibo = self._mes(self._contrato_mensual(), 9, hecho=False)
        self.assertFalse(self._aviso(recibo))
        self.assertIsNone(recibo._ne_promedio_huella())

    # ── hoja al día ──
    def test_un_recibo_confirmado_despues_deja_la_prima_desactualizada_y_sin_detalle_ajeno(self):
        contrato = self._contrato_mensual()
        for mes in (7, 8, 9, 10):
            self._mes(contrato, mes, comision=900000.0)
        noviembre = self._mes(contrato, 11, comision=1900000.0, hecho=False)
        prima = self._de_prima(contrato)
        self._comprobar(prima, 900000.0)
        prima._ne_validar_hoja_al_dia()
        self._hecho(noviembre)
        with self.assertRaisesRegex(UserError, 'la hoja de cálculo no está al día'):
            prima._ne_validar_hoja_al_dia()
        prima._ne_regenerar_conceptos()
        self.assertFalse(self._filas(prima, 'Promedio mensual'), 'Fuera del cálculo no se muestra un promedio que no está en las líneas')
        prima.compute_sheet()
        self._comprobar(prima, 5500000.0 / 150 * 30)
        prima._ne_validar_hoja_al_dia()
        prima._ne_regenerar_conceptos()
        self.assertAlmostEqual(self._filas(prima, 'Promedio mensual').total, 1100000.0)

    # ── la marca ──
    def test_la_siembra_marca_solo_lo_variable_y_solo_el_administrador_la_cambia(self):
        datos = self.env['ir.model.data'].search([('module', '=', 'l10n_co_nomina_electronica'), ('model', '=', 'hr.salary.rule')])
        reglas = self.env['hr.salary.rule'].with_context(active_test=False).browse(datos.mapped('res_id')).exists()
        marcadas = reglas.filtered('l10n_co_ne_promedia_variable')
        self.assertEqual(set(marcadas.mapped('code')), _VARIABLES)
        self.assertFalse(marcadas.filtered(lambda r: not r.l10n_co_ne_base_prima_cesantias), 'Todo lo que se promedia es base de prima y cesantías')
        gerente = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'gerente_promedia', 'login': 'gerente_promedia', 'email': 'gerente_promedia@example.com', 'company_id': self.company.id, 'company_ids': [(6, 0, self.company.ids)],
            'groups_id': [(6, 0, [self.env.ref(g).id for g in ('hr_payroll.group_hr_payroll_manager', 'base.group_user')])]})
        with self.assertRaisesRegex(AccessError, 'administrador del sistema'):
            marcadas[:1].with_user(gerente).write({'l10n_co_ne_promedia_variable': False})
