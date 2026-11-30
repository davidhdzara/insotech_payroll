# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-112 (porte a v19 de v18 .348): los días de ausencia se toman solo de Ausencias. Un recibo con la novedad manual de días de ausencia no se calcula ni se confirma; un periodo ya pagado se corrige cancelando primero el recibo y registrando
después la ausencia."""

from datetime import date
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from . import test_retefuente_mes

CODIGOS = ('CO_VAC', 'CO_LIC_REM', 'CO_LIC_NR', 'CO_INC_COMUN', 'CO_INC_LABORAL', 'CO_LIC_MAT', 'CO_LIC_PAT')
SOLO_AUSENCIAS = 'se toman solo de Ausencias'
INICIO, FIN = date(2026, 9, 1), date(2026, 9, 30)


@tagged('post_install', '-at_install')
class TestNovedadAusencia(test_retefuente_mes.MontajeRetencionMes):

    # ── apoyo ────────────────────────────────────────────────────────
    def _mensual(self, novedades=(), calculado=True, contrato=None, estructura=None, desde=INICIO, **extra):
        contrato = contrato or self._contrato(1800000.0, 'monthly')
        return self._recibo(contrato, desde, FIN, estructura=estructura, novedades=novedades, calculado=calculado, **extra)

    def _calculado_antes(self, novedades, **extra):
        """Un recibo calculado antes de Q-112: con la novedad y la hoja hecha."""
        recibo = self._mensual(novedades, calculado=False, **extra)
        with patch.object(type(recibo), '_ne_validar_novedad_de_ausencia', lambda recibos: None):
            recibo.compute_sheet()
        return recibo

    def _confirmar(self, recibo):
        """Confirma como el botón; solo se sustituyen comprobaciones ajenas a la ausencia (cuentas, pacto, afiliación) y el asiento."""
        for nombre in ('_ne_validar_cuenta_neto', '_ne_validar_pacto_no_salarial', '_ne_validar_afiliaciones', '_ne_validar_cuentas_reintegro', '_action_create_account_move'):
            self.patch(type(recibo), nombre, lambda recibos, *a, **k: None)
        recibo.action_payslip_done()

    def _registrar(self, contrato):
        """Cinco días de vacaciones, del 14 al 18 de septiembre, aprobados."""
        ausencia = self.env['hr.leave'].create({
            'employee_id': contrato.employee_id.id, 'holiday_status_id': self.env.ref('l10n_co_nomina_electronica.hr_leave_type_co_vac').id,
            'request_date_from': date(2026, 9, 14), 'request_date_to': date(2026, 9, 18)})
        ausencia.action_approve(check_state=False)
        self.assertEqual(ausencia.state, 'validate')
        return ausencia

    def _pagado_con_novedad(self):
        """Un recibo de antes de Q-112: calculado y confirmado con la novedad, y pagado."""
        original = self._calculado_antes([('CO_VAC', 5)])
        with patch.object(type(original), '_ne_validar_novedad_de_ausencia', lambda recibos: None):
            self._confirmar(original)
        original.write({'state': 'paid', 'paid_date': FIN})
        self.assertAlmostEqual(self._total(original, 'CO_BASICO'), 1800000.0, delta=0.01, msg='Premisa (el defecto): con la novedad se paga el sueldo completo')
        return original

    def _comprobar_corregido(self, recibo):
        self.assertAlmostEqual(self._total(recibo, 'CO_BASICO'), 1500000.0, delta=0.01)
        self.assertEqual(sum(recibo.worked_days_line_ids.filtered(lambda w: w.work_entry_type_id.code == 'CO_VAC').mapped('number_of_days')), 5.0)
        self.assertGreater(self._total(recibo, 'CO_VAC'), 0.0)
        self._confirmar(recibo)
        self.assertEqual(recibo.state, 'validated')

    # ── la parada ────────────────────────────────────────────────────
    def test_cada_novedad_de_dias_de_ausencia_detiene_el_calculo(self):
        for codigo in CODIGOS:
            with self.subTest(codigo):
                recibo = self._mensual([(codigo, 3)], calculado=False)
                with self.assertRaises(UserError) as detenido:
                    recibo.compute_sheet()
                texto = str(detenido.exception)
                self.assertIn(SOLO_AUSENCIAS, texto)
                self.assertIn('«%s» por 3 día(s)' % recibo.input_line_ids.input_type_id.name, texto)
                self.assertIn('quita primero el pago de ese recibo (botón «Sin pagar») y luego lo cancela (sin reembolso)', texto)
                self.assertIn('permiso de Contabilidad', texto)
                self.assertFalse(recibo.line_ids)

    def test_la_liquidacion_tambien_se_detiene(self):
        recibo = self._mensual([('CO_VAC', 5)], calculado=False, estructura=self.liquidacion, desde=date(2024, 1, 1))
        with self.assertRaises(UserError) as detenido:
            recibo.compute_sheet()
        self.assertIn(SOLO_AUSENCIAS, str(detenido.exception))

    def test_un_borrador_calculado_antes_se_detiene_al_confirmar(self):
        recibo = self._calculado_antes([('CO_VAC', 5)])
        with self.assertRaises(UserError) as detenido:
            recibo.action_payslip_done()
        self.assertIn(SOLO_AUSENCIAS, str(detenido.exception))
        self.assertEqual(recibo.state, 'draft')

    def test_en_cero_y_en_un_reembolso_no_se_detiene(self):
        self.assertTrue(self._mensual([('CO_VAC', 0)]).line_ids)
        self.assertTrue(self._mensual([('CO_VAC', 5)], credit_note=True).line_ids)

    def test_un_recibo_ya_confirmado_con_la_novedad_no_se_toca(self):
        recibo = self._hecho(self._calculado_antes([('CO_VAC', 5)]))
        recibo.action_payslip_paid()
        self.assertEqual((recibo.state, recibo.input_line_ids.mapped('amount')), ('paid', [5.0]))

    # ── corregir un periodo ya pagado ────────────────────────────────
    def test_cancelar_el_recibo_pagado_registrar_la_ausencia_y_hacer_uno_nuevo(self):
        original = self._pagado_con_novedad()
        original.action_payslip_unpaid()          # v19: un recibo pagado no se cancela sin quitar antes el pago
        original.action_payslip_cancel()
        self._registrar(original.version_id)
        self._comprobar_corregido(self._mensual(contrato=original.version_id))

    def test_la_ausencia_registrada_antes_de_cancelar_se_rechaza_y_se_registra_de_nuevo(self):
        original = self._pagado_con_novedad()
        contrato = original.version_id
        bloqueada = self._registrar(contrato)
        self.assertEqual(bloqueada.payslip_state, 'blocked', 'Premisa: registrada sobre un periodo pagado')
        bloqueada.action_refuse()
        original.action_payslip_unpaid()
        original.action_payslip_cancel()
        self.assertEqual(self._registrar(contrato).payslip_state, 'normal')
        self._comprobar_corregido(self._mensual(contrato=contrato))
