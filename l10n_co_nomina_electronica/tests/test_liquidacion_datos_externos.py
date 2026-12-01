# -*- coding: utf-8 -*-
"""Liquidación de un contrato con meses sin nómina en el sistema: se declara lo que falta o no se confirma."""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .test_retefuente_mes import TestRetefuenteMes


@tagged('post_install', '-at_install')
class TestLiquidacionDatosExternos(TestRetefuenteMes):

    def _viejo(self, salario=3000000.0, ingreso=date(2025, 1, 1), **extra):
        contrato = self._contrato(salario=salario, periodicidad='monthly', date_start=ingreso, **extra)
        contrato.employee_id.l10n_co_fondo_cesantias_id = self.env['res.partner'].create({'name': 'Fondo Liquidación Externa', 'l10n_co_entity_type': 'cesantias'})
        return contrato

    def _liq(self, contrato, retiro=date(2026, 9, 30), novedades=(), **extra):
        return self._recibo(contrato, contrato.date_start, retiro, estructura=self.liquidacion, novedades=novedades, l10n_co_ne_liq_ces_fuera=True, **extra)

    def test_sin_declarar_las_vacaciones_de_fuera_no_se_confirma_y_declaradas_se_restan(self):
        contrato = self._viejo()
        sin = self._liq(contrato)
        with self.assertRaisesRegex(UserError, 'Vacaciones'):
            sin._ne_liq_validar_datos()
        causadas = sin._ne_liq_vacaciones_dias()['causados']
        sin.action_payslip_cancel()
        con = self._liq(contrato, novedades=[('CO_LIQ_VAC_EXT', 10.0)])
        detalle = con._ne_liq_vacaciones_dias()
        self.assertAlmostEqual(detalle['pendientes'], causadas - 10.0)
        self.assertAlmostEqual(self._total(con, 'CO_LIQ_VACACIONES'), (causadas - 10.0) * 100000.0, delta=1.0)
        self.assertNotIn('Vacaciones:', ' '.join(con._ne_textos_liq_datos()))

    def test_con_meses_recientes_sin_nomina_las_cesantias_piden_el_sueldo_y_lo_promedian(self):
        contrato = self._viejo()
        sin = self._liq(contrato, novedades=[('CO_LIQ_VAC_EXT', 0.0)])
        with self.assertRaisesRegex(UserError, 'Cesantías'):
            sin._ne_liq_validar_datos()
        sin.action_payslip_cancel()
        igual = self._liq(contrato, novedades=[('CO_LIQ_VAC_EXT', 0.0), ('CO_LIQ_CES_SUELDO', 3000000.0)])
        self.assertAlmostEqual(igual._ne_cesantias_datos()['salario'], 3000000.0, delta=1.0)
        self.assertFalse(igual._ne_liq_faltantes())
        igual.l10n_co_ne_liq_datos_revisados = True
        igual._ne_liq_validar_datos()
        igual.action_payslip_cancel()
        antes = self._liq(contrato, novedades=[('CO_LIQ_VAC_EXT', 0.0), ('CO_LIQ_CES_SUELDO', 2000000.0)])
        salario = antes._ne_cesantias_datos()['salario']
        self.assertTrue(2000000.0 <= salario < 2200000.0, salario)          # 11 meses sin nómina a 2.000.000 y el mes del retiro fuera de la ponderación

    def test_la_prima_de_la_liquidacion_suma_lo_variable_del_semestre(self):
        contrato = self._viejo(ingreso=date(2026, 7, 1))
        for mes in (7, 8):
            contrato.generate_work_entries(date(2026, mes, 1), date(2026, mes, 31))
            self._hecho(self._recibo(contrato, date(2026, mes, 1), date(2026, mes, 31), novedades=[('CO_COMISIONES', 600000.0)]))
        liquidacion = self._liq(contrato, retiro=date(2026, 8, 31))
        self.assertAlmostEqual(liquidacion._ne_promedio_prima()['promedio'], 600000.0, delta=1.0)
        aux = self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_aux_transporte', date(2026, 8, 31))
        self.assertAlmostEqual(self._total(liquidacion, 'CO_LIQ_PRIMA'), (3000000.0 + aux + 600000.0) * 60 / 360, delta=1.0)

    def test_la_indemnizacion_con_variable_avisa_la_base_usada(self):
        contrato = self._viejo(ingreso=date(2026, 1, 1))
        con = self._liq(contrato, novedades=[('CO_VAR_PRIMA_CES', 900000.0)], l10n_co_ne_liquidacion_cause='sin_justa_causa')
        self.assertIn('no entra en esa base', ' '.join(con._ne_textos_liq_indemnizacion()))
        con.action_payslip_cancel()
        sin = self._liq(contrato, l10n_co_ne_liquidacion_cause='sin_justa_causa')
        self.assertFalse(sin._ne_textos_liq_indemnizacion())

    def test_confirmar_exige_la_revision_y_recalcular_la_quita(self):
        contrato = self._viejo()
        liquidacion = self._liq(contrato, novedades=[('CO_LIQ_VAC_EXT', 0.0), ('CO_LIQ_CES_SUELDO', 3000000.0)])
        with self.assertRaisesRegex(UserError, 'Datos fuera del sistema'):
            liquidacion._ne_liq_validar_datos()
        liquidacion.l10n_co_ne_liq_datos_revisados = True
        self.assertEqual(liquidacion.l10n_co_ne_liq_revisado_por, self.env.user)
        liquidacion._ne_liq_validar_datos()
        liquidacion.compute_sheet()
        self.assertFalse(liquidacion.l10n_co_ne_liq_datos_revisados)

    def test_el_vencimiento_del_plazo_no_indemniza(self):
        contrato = self._viejo(ingreso=date(2026, 1, 1))
        contrato.l10n_co_ne_contract_type = '1'
        liquidacion = self._liq(contrato, l10n_co_ne_liquidacion_cause='vencimiento_plazo')
        self.assertFalse(liquidacion.line_ids.filtered(lambda l: l.code == 'CO_LIQ_INDEMNIZACION'))
