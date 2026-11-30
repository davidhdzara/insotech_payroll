# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-134 (porte a v19): retiro con cesantías de años anteriores sin consignar (Ley 50/1990 art. 99 num. 4).

Contrato desde 2024-01-01 con sueldo 4.000.000 (sin auxilio); recibo anual de 2025 confirmado. Liquidaciones en 2026: antes y después del plazo de consignación (14 de febrero)."""

from datetime import date, timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests.common import tagged

from . import test_cesantias_anuales
from .common_version import confirmar_a_mano
from .test_retefuente_mes import MontajeRetencionMes

_Q78 = test_cesantias_anuales.TestCesantiasAnuales          # solo sus ayudas: heredar la clase correría otra vez sus pruebas
_LINEA = 'CO_LIQ_CES_ANT'


@tagged('post_install', '-at_install')
class TestCesantiasPendientes(MontajeRetencionMes):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company.l10n_co_ne_febrero_modo = '30'
        cls.anual = cls.env.ref(test_cesantias_anuales._ANUAL)
        cls.fondo = cls.env['res.partner'].create({'name': 'Fondo de Cesantías Q134', 'l10n_co_entity_type': 'cesantias'})

    _contrato = _Q78._contrato
    _trabajador = _Q78._trabajador
    _cesantias = _Q78._cesantias
    _aviso = _Q78._aviso
    _cuentas = _Q78._cuentas

    # ── montaje ──
    def _anual(self, contrato, anio=2025, pagado=False):
        recibo = self._recibo(contrato, date(anio, 1, 1), date(anio, 12, 31), estructura=self.anual)
        self._hecho(recibo)
        if pagado:
            confirmar_a_mano(recibo, 'paid')
        return recibo

    def _liq(self, contrato, retiro=date(2026, 6, 30), **extra):
        return self._recibo(contrato, contrato.contract_date_start, retiro, estructura=self.liquidacion, **extra)

    def _sin_calcular(self, contrato, retiro=date(2026, 6, 30), **extra):
        return self._recibo(contrato, contrato.contract_date_start, retiro, estructura=self.liquidacion, calculado=False, **extra)

    # ── (a) recibo anual sin fecha ──
    def test_sin_fecha_de_consignacion_detiene_y_marcada_la_paga_en_el_neto(self):
        contrato = self._trabajador()
        anual = self._anual(contrato)
        liquidacion = self._sin_calcular(contrato)
        with self.assertRaises(UserError) as error:
            liquidacion.compute_sheet()
        for texto in (contrato.employee_id.name, '2025', 'Fecha de consignación al fondo', 'Pagar al trabajador las cesantías sin consignar'):
            self.assertIn(texto, error.exception.args[0])
        liquidacion.l10n_co_ne_liq_pagar_ces = True
        liquidacion.compute_sheet()
        linea = liquidacion.line_ids.filtered(lambda l: l.code == _LINEA)
        self.assertAlmostEqual(linea.total, anual.l10n_co_ne_ces_valor, delta=0.01)
        self.assertAlmostEqual(linea.total, 4000000.0, delta=1.0)
        self.assertFalse(linea.salary_rule_id.l10n_co_ne_dian_concept)
        self.assertEqual((linea.category_id.code, linea.salary_rule_id.l10n_co_liq_tratamiento), ('CES_PAGO_ANT', 'prestacion'))
        self.assertEqual(liquidacion.l10n_co_ne_liq_ces_ids, anual)
        desglose = liquidacion._ne_desglose()
        self.assertAlmostEqual(desglose['anterior'], linea.total, delta=0.01)
        self.assertAlmostEqual(desglose['diferencia'], 0.0, delta=0.01)
        self.assertEqual(liquidacion.net_wage, self._total(liquidacion, 'CO_LIQ_NETO'))
        con_pago, retencion = liquidacion.net_wage, self._total(liquidacion, 'CO_LIQ_RETE')
        anual.l10n_co_ne_ces_consignada_el = date(2026, 2, 10)
        liquidacion.compute_sheet()
        self.assertAlmostEqual(con_pago - liquidacion.net_wage, anual.l10n_co_ne_ces_valor, delta=0.02, msg='La línea se suma al neto y nada más')
        self.assertAlmostEqual(self._total(liquidacion, 'CO_LIQ_RETE'), retencion, delta=0.01, msg='Sin retención sobre lo no consignado')
        anual.l10n_co_ne_ces_consignada_el = False
        liquidacion.compute_sheet()
        linea = liquidacion.line_ids.filtered(lambda l: l.code == _LINEA)
        aviso = self._aviso(liquidacion)
        self.assertIn('pendientes de pagar en el recibo', aviso)
        self.assertIn('sanción por mora', aviso)
        self.assertIn('Cesantías de años anteriores', liquidacion.l10n_co_calculo_ids.mapped('name'))

    def test_con_los_intereses_pagados_lo_dice_y_con_fecha_no_paga_nada(self):
        contrato = self._trabajador()
        anual = self._anual(contrato, pagado=True)
        liquidacion = self._liq(contrato, l10n_co_ne_liq_pagar_ces=True)
        self.assertIn('ya figuran pagados', self._aviso(liquidacion))
        anual.l10n_co_ne_ces_consignada_el = date(2026, 2, 10)
        liquidacion.compute_sheet()
        self.assertFalse(liquidacion.line_ids.filtered(lambda l: l.code == _LINEA))
        self.assertFalse(liquidacion.l10n_co_ne_liq_ces_ids)
        self.assertIn('consignadas al fondo', self._aviso(liquidacion))

    def test_dos_anios_sin_consignar_se_pagan_juntos(self):
        contrato = self._trabajador()
        anuales = self._anual(contrato, 2024) | self._anual(contrato, 2025)
        liquidacion = self._liq(contrato, l10n_co_ne_liq_pagar_ces=True)
        self.assertAlmostEqual(self._total(liquidacion, _LINEA), sum(anuales.mapped('l10n_co_ne_ces_valor')), delta=0.01)
        self.assertEqual(liquidacion.l10n_co_ne_liq_ces_ids, anuales)

    # ── (b) sin recibo anual ──
    def test_sin_recibo_anual_hasta_el_plazo_pide_generarlo_o_decir_que_fue_fuera(self):
        contrato = self._trabajador()
        for retiro in (date(2026, 1, 20), date(2026, 2, 14)):
            with self.subTest(retiro=retiro):
                with self.assertRaises(UserError) as error:          # con punto de salvado: el intento no deja un borrador pendiente en el mes
                    self._liq(contrato, retiro)
                self.assertIn('faltan las cesantías anuales de 2025', error.exception.args[0])
        liquidacion = self._liq(contrato, date(2026, 1, 20), l10n_co_ne_liq_ces_fuera=True)
        self.assertFalse(liquidacion.line_ids.filtered(lambda l: l.code == _LINEA))

    def test_sin_recibo_anual_despues_del_plazo_depende_de_si_hubo_nominas(self):
        sin_nominas = self._trabajador()
        liquidacion = self._liq(sin_nominas)
        self.assertIn('No hay recibo de cesantías anuales ni nóminas de 2025', self._aviso(liquidacion))
        con_nominas = self._trabajador()
        self._hecho(self._recibo(con_nominas, date(2025, 12, 1), date(2025, 12, 31), calculado=False))
        with self.assertRaisesRegex(UserError, 'faltan las cesantías anuales de 2025'):
            self._liq(con_nominas)

    def test_quien_entro_en_el_anio_del_retiro_o_no_causa_no_se_detiene(self):
        self.assertTrue(self._liq(self._trabajador(date_start=date(2026, 1, 5)), date(2026, 1, 31)).line_ids)
        integral = self._trabajador(salario=25000000.0, l10n_co_ne_integral_salary=True)
        self.assertTrue(self._liq(integral, date(2026, 1, 31)).line_ids)

    # ── el recibo anual que la liquidación pagó ──
    def test_confirmada_la_liquidacion_el_anual_no_se_toca_y_sale_del_listado(self):
        contrato = self._trabajador()
        anual = self._anual(contrato)
        liquidacion = self._hecho(self._liq(contrato, l10n_co_ne_liq_pagar_ces=True))
        for nombre, camino in (('cancelar', anual.action_payslip_cancel), ('reembolsar', anual.refund_sheet),
                               ('consignación', lambda: anual.write({'l10n_co_ne_ces_consignada_el': date(2026, 2, 10)}))):
            with self.subTest(nombre), self.assertRaisesRegex(UserError, 'las pagó la liquidación'):
                camino()
        Recibo = self.env['hr.payslip']
        self.assertNotIn(anual, Recibo.search(Recibo._ne_accion_consignacion_cesantias()['domain']))
        intereses, consignar = Recibo._ne_cesantias_por_atender(date(2026, 1, 15))
        self.assertEqual((anual in intereses, anual in consignar), (True, False))
        liquidacion.action_payslip_cancel()
        self.assertIn(anual, Recibo.search(Recibo._ne_accion_consignacion_cesantias()['domain']))
        anual.l10n_co_ne_ces_consignada_el = date(2026, 2, 10)

    def test_si_otra_liquidacion_se_confirma_antes_hay_que_recalcular(self):
        contrato = self._trabajador()
        anual = self._anual(contrato)
        liquidacion = self._liq(contrato, l10n_co_ne_liq_pagar_ces=True)
        huella = liquidacion._ne_huella_calculo()
        anual.l10n_co_ne_ces_consignada_el = date(2026, 2, 10)
        self.assertNotEqual(liquidacion._ne_huella_calculo(), huella)

    def test_la_fecha_de_consignacion_solo_en_el_anual_confirmado_y_no_futura_y_en_varios(self):
        uno, dos = self._trabajador(), self._trabajador()
        anuales = self._anual(uno) | self._anual(dos)
        with self.assertRaisesRegex(UserError, 'no puede ser futura'):
            anuales.write({'l10n_co_ne_ces_consignada_el': fields.Date.context_today(anuales) + timedelta(days=1)})
        borrador = self._cesantias(self._trabajador())
        with self.assertRaisesRegex(UserError, 'solo se registra'):
            borrador.write({'l10n_co_ne_ces_consignada_el': date(2026, 2, 10)})
        anuales.write({'l10n_co_ne_ces_consignada_el': date(2026, 2, 10)})
        self.assertEqual(anuales.mapped('l10n_co_ne_ces_consignada_el'), [date(2026, 2, 10)] * 2)
        consignar = self.env['hr.payslip']._ne_cesantias_por_atender(date(2026, 1, 15))[1]
        self.assertFalse(anuales & consignar)

    # ── asiento ──
    def test_el_asiento_reclasifica_del_fondo_al_empleado_y_exige_la_misma_cuenta(self):
        cuentas, reglas = self._cuentas()
        regla = self.liquidacion.rule_ids.filtered(lambda r: r.code == _LINEA)
        neto = self.liquidacion.rule_ids.filtered(lambda r: r.code == 'NET')
        neto.account_credit = cuentas['neto']
        self.assertEqual(regla.l10n_co_tercero_origen, 'liquidation_cesantias')
        contrato = self._trabajador()
        anual = self._anual(contrato)
        liquidacion = self._liq(contrato, l10n_co_ne_liq_pagar_ces=True)
        for debito, credito in ((False, False), (cuentas['gasto'], False), (cuentas['fondo'], cuentas['neto'])):
            with self.subTest(debito=debito, credito=credito):
                regla.write({'account_debit': debito and debito.id, 'account_credit': credito and credito.id})
                with self.assertRaisesRegex(UserError, 'misma cuenta de crédito'):
                    liquidacion._ne_validar_cuentas_de_cesantias_anteriores()
        regla.write({'account_debit': cuentas['fondo'].id, 'account_credit': False})
        liquidacion._ne_validar_cuentas_de_cesantias_anteriores()
        contrato.employee_id.l10n_co_fondo_cesantias_id = self.env['res.partner'].create({'name': 'Fondo Posterior', 'l10n_co_entity_type': 'cesantias'})
        lineas = [l for l in liquidacion._prepare_slip_lines(liquidacion.date_to, []) if l['account_id'] == cuentas['fondo'].id]
        self.assertEqual([(l['partner_id'], round(l['debit'] - l['credit'], 2)) for l in lineas], [(self.fondo.id, round(anual.l10n_co_ne_ces_valor, 2))])
