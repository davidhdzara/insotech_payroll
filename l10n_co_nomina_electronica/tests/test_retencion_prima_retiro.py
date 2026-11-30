# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-127 y Q-125 (porte a v19): la prima y los pagos de retiro se retienen aparte de la retención del mes (E.T. arts. 385, 401-3 y 206 num. 10; DUR 1625/2016 art. 1.2.4.1.8). UVT 2026 = 52.374; sin calculos a mano de la tabla:
el oráculo es ``compute_retefuente`` con la base escrita en la prueba."""

from datetime import date
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests.common import tagged
from odoo.tools.misc import format_date

from .test_retefuente_mes import PREFIJO, MontajeRetencionMes

_UVT = 52374.0


@tagged('post_install', '-at_install')
class TestRetencionPrimaRetiro(MontajeRetencionMes):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.prima = cls.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_prima')

    def _mensual(self, salario=20000000.0, **extra):
        return self._contrato(salario=salario, periodicidad='monthly', **extra)

    def _mes(self, contrato, mes, novedades=(), hecho=False):
        fin = 30 if mes in (4, 6, 9, 11) else (28 if mes == 2 else 31)
        recibo = self._recibo(contrato, date(2026, mes, 1), date(2026, mes, fin), novedades=novedades)
        return self._hecho(recibo) if hecho else recibo

    def _nuevo_valor(self, valor, desde=date(2026, 9, 1)):
        parametro = self.env.ref(PREFIJO + 'rule_parameter_retefuente_base_mes')
        return self.env['hr.rule.parameter.value'].create({'rule_parameter_id': parametro.id, 'date_from': desde, 'parameter_value': repr(valor)})

    def _rete_prima(self, recibo, base):
        return self._oraculo(recibo, base, 0.0, fecha_mes=recibo.date_to, sin_aportes_voluntarios=True)

    def _retiro(self, recibo):
        return -self._total(recibo, 'CO_RETIRO_RETE')

    # ── prima ──
    def test_la_prima_retiene_lo_mismo_en_la_nomina_y_en_la_estructura_de_prima(self):
        en_prima = self._recibo(self._mensual(), date(2026, 7, 1), date(2026, 12, 31), estructura=self.prima)
        valor = self._total(en_prima, 'CO_PRIMA_VALOR')
        esperado = self._rete_prima(en_prima, valor)
        self.assertGreater(esperado, 0.0)
        self.assertAlmostEqual(-self._total(en_prima, 'CO_PRIMA_RETE'), esperado, delta=1.0)
        en_nomina = self._mes(self._mensual(), 12, novedades=[('CO_PRIMA', valor)])
        self.assertAlmostEqual(-self._total(en_nomina, 'CO_PRIMA_RETE'), esperado, delta=1.0)
        self.assertNotIn('CO_PRIMA', en_nomina._ne_rete_codigos_base(self.general.rule_ids), 'La prima no entra a la base del mes')

    def test_la_liquidacion_retiene_su_prima_aparte(self):
        contrato = self._mensual(salario=40000000.0, fin=date(2026, 9, 30))
        liquidacion = self._recibo(contrato, contrato.contract_date_start, date(2026, 9, 30), estructura=self.liquidacion)
        valor = self._total(liquidacion, 'CO_LIQ_PRIMA')
        esperado = self._rete_prima(liquidacion, valor)
        self.assertGreater(esperado, 0.0)
        self.assertAlmostEqual(-self._total(liquidacion, 'CO_PRIMA_RETE'), esperado, delta=1.0)

    def test_la_prima_en_dos_pagos_retiene_sobre_la_del_semestre(self):
        contrato = self._mensual()
        primero = self._mes(contrato, 7, novedades=[('CO_PRIMA', 6000000.0)], hecho=True)
        segundo = self._mes(contrato, 8, novedades=[('CO_PRIMA', 6000000.0)])
        total = -self._total(primero, 'CO_PRIMA_RETE') - self._total(segundo, 'CO_PRIMA_RETE')
        self.assertAlmostEqual(total, self._rete_prima(segundo, 12000000.0), delta=1.0)
        self.assertGreater(-self._total(segundo, 'CO_PRIMA_RETE'), -self._total(primero, 'CO_PRIMA_RETE'))

    def test_una_prima_confirmada_despues_deja_la_otra_desactualizada(self):
        contrato = self._mensual()
        septiembre = self._mes(contrato, 9, novedades=[('CO_PRIMA', 6000000.0)])
        julio = self._mes(contrato, 7, novedades=[('CO_PRIMA', 6000000.0)])
        septiembre._ne_validar_hoja_al_dia()
        self._hecho(julio)
        with self.assertRaisesRegex(UserError, 'la hoja de cálculo no está al día'):
            septiembre._ne_validar_hoja_al_dia()

    def test_dos_primas_del_semestre_no_se_confirman_a_la_vez(self):
        contrato = self._mensual()
        recibos = self._mes(contrato, 7, novedades=[('CO_PRIMA', 6000000.0)]) | self._mes(contrato, 8, novedades=[('CO_PRIMA', 6000000.0)])
        with self.assertRaisesRegex(UserError, 'la retención de la prima suma la del semestre'):
            recibos._ne_validar_prima_a_la_vez()

    def test_la_retencion_del_mes_no_dispone_de_lo_que_se_lleva_la_prima(self):
        recibo = self._mes(self._mensual(), 9, novedades=[('CO_PRIMA', 12000000.0)])
        devengado = sum(recibo.line_ids.filtered(lambda l: l.code in ('CO_BASICO', 'CO_PRIMA')).mapped('total'))
        descuentos = sum(self._total(recibo, c) for c in ('CO_SALUD_EMP', 'CO_PENSION_EMP', 'CO_FSP', 'CO_PRIMA_RETE'))
        self.assertLess(self._total(recibo, 'CO_PRIMA_RETE'), 0.0)
        self.assertAlmostEqual(recibo.l10n_co_ne_rete_disponible, devengado + descuentos, delta=1.0)

    # ── indemnización ──
    def test_la_indemnizacion_de_la_nomina_retiene_20_por_ciento_del_75_si_el_ingreso_del_mes_supera_el_umbral(self):
        recibo = self._mes(self._mensual(), 9, novedades=[('CO_INDEMNIZ', 10000000.0)])
        self.assertAlmostEqual(self._retiro(recibo), 1500000.0, delta=1.0)
        self.assertAlmostEqual(self._total(recibo, 'CO_RETEFUENTE_BASE_GROSS'), 20000000.0, delta=1.0, msg='La indemnización no entra a la base del mes')
        bajo = self._mes(self._mensual(salario=5000000.0), 9, novedades=[('CO_INDEMNIZ', 10000000.0)])
        self.assertEqual(self._retiro(bajo), 0.0)

    def test_en_el_umbral_justo_no_se_retiene(self):
        for ingreso, esperado in ((204 * _UVT, 0.0), (204 * _UVT + 1.0, 1500000.0)):
            with self.subTest(ingreso=ingreso), patch.object(type(self.env['hr.payslip']), '_ne_rete_ingreso_depurado_del_mes', lambda s, r, ingreso=ingreso: ingreso):
                recibo = self._mes(self._mensual(), 9, novedades=[('CO_INDEMNIZ', 10000000.0)])
                self.assertAlmostEqual(self._retiro(recibo), esperado, delta=1.0)

    def test_la_prima_pagada_en_el_mes_cuenta_para_el_umbral(self):
        sin_prima = self._mes(self._mensual(salario=12000000.0), 9, novedades=[('CO_INDEMNIZ', 10000000.0)])
        self.assertEqual(self._retiro(sin_prima), 0.0)
        con_prima = self._mes(self._mensual(salario=12000000.0), 9, novedades=[('CO_INDEMNIZ', 10000000.0), ('CO_PRIMA', 12000000.0)])
        self.assertAlmostEqual(self._retiro(con_prima), 1500000.0, delta=1.0)

    # ── bonificación por retiro ──
    def _esperado_bonificacion(self, recibo, bonificacion, promedio, **aportes):
        calculo = self.config.compute_retefuente(
            recibo.employee_id, promedio, promedio, promedio, self.company, contract=recibo.version_id, force_procedure='1', fecha_mes=recibo.date_to, **aportes)
        self.assertGreater(calculo['base_uvt'], 0.0)
        return round(bonificacion * 0.75 * calculo['retencion_uvt'] / calculo['base_uvt'], 0)

    def test_la_bonificacion_usa_la_tarifa_efectiva_del_promedio_de_los_meses_vinculados(self):
        contrato = self._mensual(salario=12000000.0, contract_date_start=date(2026, 6, 1), date_version=date(2026, 6, 1))
        previos = self.env['hr.payslip']
        for mes in (6, 7, 8):
            previos |= self._mes(contrato, mes, hecho=True)
        recibo = self._mes(contrato, 9, novedades=[('CO_BONIF_RET', 4000000.0)])
        aportes = {clave: valor / 3 for clave, valor in self._aportes(*previos).items()}
        esperado = self._esperado_bonificacion(recibo, 4000000.0, 12000000.0, **aportes)
        self.assertGreater(esperado, 0.0)
        self.assertAlmostEqual(self._retiro(recibo), esperado, delta=1.0)
        self.assertFalse(recibo.l10n_co_ne_oculta_pagina_novedades, 'La pestaña de entradas queda para la novedad del promedio')

    def test_con_meses_sin_nomina_se_detiene_y_la_novedad_del_promedio_la_calcula(self):
        contrato = self._mensual(salario=12000000.0, contract_date_start=date(2026, 6, 1), date_version=date(2026, 6, 1))
        self._mes(contrato, 8, hecho=True)
        recibo = self._recibo(contrato, date(2026, 9, 1), date(2026, 9, 30), novedades=[('CO_BONIF_RET', 4000000.0)], calculado=False)
        junio, julio = (format_date(self.env, date(2026, mes, 1), date_format='MMMM yyyy') for mes in (6, 7))
        with self.assertRaisesRegex(UserError, 'faltan los recibos de nómina confirmados de %s, %s' % (junio, julio)):
            recibo.compute_sheet()
        recibo.write({'input_line_ids': [(0, 0, {'input_type_id': self.env.ref('l10n_co_nomina_electronica.input_co_retiro_promedio').id, 'amount': 12000000.0})]})
        recibo.compute_sheet()
        # Sobre 12.000.000: salud 4 % = 480.000; pensión 4 % = 480.000 y fondo de solidaridad 1 % = 120.000.
        self.assertAlmostEqual(self._retiro(recibo), self._esperado_bonificacion(recibo, 4000000.0, 12000000.0, aporte_salud=480000.0, aporte_pension=600000.0), delta=1.0)

    def test_el_fondo_de_solidaridad_calculado_es_el_de_la_regla(self):
        for salario in (5000000.0, 12000000.0, 30000000.0, 40000000.0):
            with self.subTest(salario=salario):
                recibo = self._mes(self._mensual(salario=salario), 9)
                ibc = self._total(recibo, 'CO_IBC_SP')
                self.assertAlmostEqual(-self._total(recibo, 'CO_FSP'), ibc * recibo._ne_rete_fsp_pct(ibc) / 100.0, delta=1.0)

    def test_la_bonificacion_por_retiro_del_mes_cuenta_para_el_umbral_de_la_indemnizacion(self):
        with patch.object(type(self.env['hr.payslip']), '_ne_rete_tarifa_de_la_bonificacion', lambda s: 0.0):
            solo = self._mes(self._mensual(salario=12000000.0), 9, novedades=[('CO_INDEMNIZ', 10000000.0)])
            self.assertEqual(self._retiro(solo), 0.0)
            con_bonificacion = self._mes(self._mensual(salario=12000000.0), 9,
                                         novedades=[('CO_INDEMNIZ', 10000000.0), ('CO_BONIF_RET', 12000000.0), ('CO_RETIRO_PROMEDIO', 12000000.0)])          # sin meses anteriores cargados
            self.assertAlmostEqual(self._retiro(con_bonificacion), 1500000.0, delta=1.0)

    def test_una_estructura_sin_la_regla_que_retiene_no_lee_otros_recibos(self):
        regla = self.general.rule_ids.filtered(lambda r: r.code == 'CO_RETIRO_RETE')
        regla.active = False
        self.general.invalidate_recordset(['rule_ids'])
        recibo = self._mes(self._mensual(salario=12000000.0), 9, novedades=[('CO_BONIF_RET', 4000000.0)])
        self.assertFalse(recibo.line_ids.filtered(lambda l: l.code == 'CO_RETIRO_RETE'))
        self.assertIsNone(recibo._ne_rete_aparte_huella())

    def test_sin_cuenta_en_la_retencion_aparte_no_se_confirma(self):
        recibo = self._mes(self._mensual(), 9, novedades=[('CO_PRIMA', 12000000.0)])
        self.assertLess(self._total(recibo, 'CO_PRIMA_RETE'), 0.0)
        recibo._ne_validar_cuentas_retencion_aparte()          # sin contabilidad configurada en la estructura no se detiene
        cuenta = self.env['account.account'].sudo().create({'code': '237099', 'name': 'Cuenta de prueba Q-127', 'account_type': 'liability_current', 'company_ids': [(6, 0, self.company.ids)]})
        reglas = self.general.rule_ids.sudo().with_company(self.company)
        reglas.filtered(lambda r: r.code == 'CO_SALUD_EMP').account_debit = cuenta
        with self.assertRaisesRegex(UserError, 'ponga la cuenta por pagar de .*CO_PRIMA_RETE'):
            recibo._ne_validar_cuentas_retencion_aparte()
        reglas.filtered(lambda r: r.code == 'CO_PRIMA_RETE').account_debit = cuenta
        recibo._ne_validar_cuentas_retencion_aparte()

    # ── dónde queda ──
    def test_la_nomina_electronica_suma_las_tres_retenciones_y_la_dian_es_el_tercero(self):
        recibo = self._mes(self._mensual(), 9, novedades=[('CO_PRIMA', 12000000.0), ('CO_INDEMNIZ', 10000000.0)])
        total = -sum(self._total(recibo, c) for c in ('CO_RETEFUENTE', 'CO_PRIMA_RETE', 'CO_RETIRO_RETE'))
        self.assertGreater(min(-self._total(recibo, c) for c in ('CO_RETEFUENTE', 'CO_PRIMA_RETE', 'CO_RETIRO_RETE')), 0.0)
        deducciones = recibo._build_deducciones(recibo._group_lines_by_concept())
        self.assertAlmostEqual(float(deducciones['RetencionFuente']), total, delta=0.01)
        reglas = self.env['hr.salary.rule'].search([('code', 'in', ('CO_PRIMA_RETE', 'CO_RETIRO_RETE')), ('struct_id', 'in', (self.general | self.liquidacion | self.prima).ids)])
        self.assertEqual(len(reglas), 5)
        self.assertEqual(set(reglas.mapped('l10n_co_tercero_origen')), {'company_dian'})

    def test_un_valor_propio_del_parametro_que_deja_la_indemnizacion_en_la_base_detiene_el_calculo(self):
        self._nuevo_valor({'categorias': ['DEV_SAL', 'VAC', 'INC', 'DEV_NOSAL'], 'reglas_excluidas': ['CO_BONIF_RET'], 'reglas_adicionales_liquidacion': []})
        with self.assertRaisesRegex(UserError, 'se retendrían dos veces'):
            self._mes(self._mensual(), 9, novedades=[('CO_INDEMNIZ', 10000000.0)])
