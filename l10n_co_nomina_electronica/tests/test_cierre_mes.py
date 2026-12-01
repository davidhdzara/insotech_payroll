# -*- coding: utf-8 -*-
"""Cierre del mes (CC-01, CC-02, CC-03 y Q-43) en la nómina quincenal: lo mensual se completa en el recibo que cierra el mes. SMMLV 2026."""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .test_retefuente_mes import TestRetefuenteMes


@tagged('post_install', '-at_install')
class TestCierreMes(TestRetefuenteMes):

    def _q1(self, contrato, hecho=True, **extra):
        recibo = self._primera(contrato, **extra)
        return self._hecho(recibo) if hecho else recibo

    def test_el_cierre_exige_confirmada_la_quincena_anterior(self):
        contrato = self._contrato(salario=3000000.0)
        contrato.l10n_co_ne_retention_procedure = '2'          # sin retención del mes: la exigencia es la del cierre
        self._q1(contrato, hecho=False)
        with self.assertRaisesRegex(UserError, 'sin confirmar'):
            self._segunda(contrato)

    def test_no_se_cancela_la_quincena_que_el_cierre_completo(self):
        contrato = self._contrato(salario=3000000.0)
        primera = self._q1(contrato)
        segunda = self._hecho(self._segunda(contrato))
        self.assertIn(primera, segunda.l10n_co_ne_rete_sumados_ids)
        with self.assertRaisesRegex(UserError, 'lo tuvo en cuenta'):
            primera.action_payslip_cancel()

    # ── CC-02: fondo de solidaridad por mes ──
    def test_fsp_30_millones_quincenal_completa_el_mes_al_cierre(self):
        contrato = self._contrato(salario=30000000.0)
        primera = self._q1(contrato)
        segunda = self._segunda(contrato)
        self.assertAlmostEqual(self._total(primera, 'CO_FSP'), -150000.0, delta=1.0)
        self.assertAlmostEqual(self._total(segunda, 'CO_FSP'), -270000.0, delta=1.0)
        linea = segunda.line_ids.filtered(lambda l: l.code == 'CO_FSP')
        self.assertAlmostEqual(linea.rate, 1.4)

    def test_fsp_que_solo_supera_el_umbral_en_el_mes_y_mensual_igual(self):
        contrato = self._contrato(salario=10000000.0)
        primera = self._q1(contrato)
        segunda = self._segunda(contrato)
        self.assertFalse(primera.line_ids.filtered(lambda l: l.code == 'CO_FSP'))
        self.assertAlmostEqual(self._total(segunda, 'CO_FSP'), -100000.0, delta=1.0)
        mensual = self._recibo(self._contrato(salario=30000000.0, periodicidad='monthly'), date(2026, 9, 1), date(2026, 9, 30))
        self.assertAlmostEqual(self._total(mensual, 'CO_FSP'), -420000.0, delta=1.0)
