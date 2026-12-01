# -*- coding: utf-8 -*-
"""Q-32 y Q-33: redondeo de la planilla (D. 780/2016 art. 3.2.1.5) y fondo de solidaridad repartido entre los campos 51 y 52."""

from datetime import date

from odoo.tests.common import tagged

from ..services import pila_generator_v2
from .test_retefuente_mes import TestRetefuenteMes


@tagged('post_install', '-at_install')
class TestPilaRedondeo(TestRetefuenteMes):

    def _asistente(self):
        return self.env['l10n.co.hr.pila.wizard.v2'].new({'company_id': self.company.id, 'year': '2026', 'month': '09'})

    def test_un_exacto_no_sube_y_una_fraccion_sube(self):
        asistente = self._asistente()
        self.assertEqual([asistente._ne_pila_aporte(v) for v in (280144.8, 80000.000000000015, 0.0, 70036.2)], [280200, 80000, 0, 70100])
        self.assertEqual([asistente._ne_pila_ibc(v) for v in (1750905.0, 1750905.01, 1750905.0000000002)], [1750905, 1750906, 1750905])

    def test_el_fondo_se_reparte_por_tramo_y_solo_si_se_desconto(self):
        asistente = self._asistente()
        recibo = self._recibo(self._contrato(salario=30000000.0, periodicidad='monthly'), date(2026, 9, 1), date(2026, 9, 30))
        self.assertEqual(asistente._ne_pila_fsp(recibo, 8000000, 80000.0), (40000, 40000))          # tramo 1 %
        self.assertEqual(asistente._ne_pila_fsp(recibo, 30000000, 420000.0), (150000, 270000))          # tramo 1,4 %
        self.assertEqual(asistente._ne_pila_fsp(recibo, 8000000, 0.0), (0, 0))
        self.assertEqual(asistente._ne_pila_fsp(recibo, 5000000, 30050.0), (30100, 0))          # descontado con un mes bajo el umbral

    def test_el_resumen_suma_el_fondo_en_el_total_general(self):
        resumen = pila_generator_v2.compute_summary([{'cotizacion_pension': 100, 'aporte_fsp_subcuenta': 40000, 'aporte_fsp_subsistencia': 40000}])
        self.assertEqual((resumen['total_aporte_pension'], resumen['total_aporte_fsp'], resumen['total_general']), (100.0, 80000.0, 80100.0))

    def test_la_planilla_muestra_la_diferencia_y_no_toca_los_recibos(self):
        asistente = self._asistente()
        texto = asistente._ne_pila_diferencias([{'cotizacion_salud': 218900, '_recibos': {'CO_SALUD_EMP': 70036.2, 'CO_SALUD_CIA': 148826.9}}])
        self.assertIn('Salud', texto)
        self.assertNotIn('SENA', texto)
