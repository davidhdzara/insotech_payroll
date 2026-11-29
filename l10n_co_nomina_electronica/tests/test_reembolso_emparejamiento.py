# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-96 (porte a v19 de v18 .340 y .341): qué anula un reembolso confirmado. Odoo 19 lo liga con su original; sin ese vínculo, o con otras líneas, no se adivina. El reembolso se hace como lo hace Odoo."""

from datetime import date

from odoo.tests.common import TransactionCase, tagged

from .common_documento import DocumentoFixture
from .common_version import confirmar_a_mano
from .common_reembolso import linea, otro_recibo, reembolsar


@tagged('post_install', '-at_install')
class TestReembolsoEmparejamiento(DocumentoFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._fixture_documento('Compañía Emparejar Reembolsos')

    def _recibo(self, valor=1500000.0):
        recibo = self._documento(date(2024, 3, 1), pagos=((15, 15),)).payslip_ids
        linea(self.env, recibo, valor)
        return recibo

    def _resultado(self, recibos):
        anulados, dudas = recibos._ne_reembolsos()
        return anulados, ' '.join(dudas)

    def test_el_reembolso_confirmado_con_las_lineas_en_contrario_anula_su_recibo(self):
        recibo = self._recibo()
        reembolso = reembolsar(recibo)
        self.assertEqual(reembolso.origin_payslip_id, recibo, 'Premisa: Odoo liga el reembolso con su original')
        self.assertEqual(reembolso._ne_huella_de_lineas(-1), recibo._ne_huella_de_lineas(), 'Premisa: el reembolso nativo niega las líneas del original')
        self.assertEqual(recibo._ne_reembolsos(), (recibo, []))
        self.assertEqual(reembolso._ne_reembolsos(), (reembolso.browse(), []))

    def test_un_reembolso_sin_confirmar_no_anula_nada(self):
        recibo = self._recibo()
        reembolsar(recibo, confirmar=False)
        self.assertEqual(recibo._ne_reembolsos(), (recibo.browse(), []))

    def test_un_reembolso_con_otras_lineas_es_una_duda_que_nombra_los_dos(self):
        recibo = self._recibo()
        reembolso = reembolsar(recibo, confirmar=False)
        reembolso.line_ids.write({'amount': -700000.0, 'total': -700000.0})          # devolución parcial digitada a mano
        confirmar_a_mano(reembolso)
        anulados, duda = self._resultado(recibo)
        self.assertFalse(anulados)
        for texto in ('no son exactamente las contrarias', 'id %s)' % recibo.id, 'id %s)' % reembolso.id, 'En este orden: 1) cancele'):
            self.assertIn(texto, duda)

    def test_un_reembolso_sin_vinculo_del_mismo_pago_es_una_duda(self):
        recibo = self._recibo()
        reembolso = reembolsar(recibo)
        reembolso.origin_payslip_id = False                       # como uno hecho a mano o anterior a Odoo 19
        anulados, duda = self._resultado(recibo)
        self.assertFalse(anulados)
        for texto in ('no está ligado a ningún recibo original', 'id %s)' % recibo.id, 'id %s)' % reembolso.id, 'En este orden: 1) cancele'):
            self.assertIn(texto, duda)

    def test_un_reembolso_sin_vinculo_de_otras_fechas_no_afecta(self):
        recibo = self._recibo()
        otro = otro_recibo(recibo, 900000.0, date_from=date(2026, 3, 16), date_to=date(2026, 3, 31))
        reembolsar(otro).origin_payslip_id = False
        self.assertEqual(recibo._ne_reembolsos(), (recibo.browse(), []))

    def test_el_corregido_va_ligado_pero_no_anula_y_una_correccion_se_puede_corregir(self):
        original = self._recibo()
        reembolsar(original)
        primera = otro_recibo(original, 1400000.0, origin_payslip_id=original.id, paid_date=date(2026, 3, 16))
        self.assertEqual((original | primera)._ne_reembolsos(), (original, []))
        reembolsar(primera)
        segunda = otro_recibo(original, 1300000.0, origin_payslip_id=primera.id, paid_date=date(2026, 3, 17))
        self.assertEqual((original | primera | segunda)._ne_reembolsos(), (original | primera, []))

    def test_un_recibo_pagado_y_reembolsado_no_se_saca_y_dice_las_dos_salidas(self):
        recibo = self._recibo()
        reembolso = reembolsar(recibo, quitar_pago=False)
        anulados, duda = self._resultado(recibo)
        self.assertFalse(anulados)
        for texto in ('figura pagado', 'Si NO se pagó: pulse «Sin pagar»', 'Reintegro', 'En este orden: 1) cancele', 'id %s)' % recibo.id, 'id %s)' % reembolso.id):
            self.assertIn(texto, duda)
        recibo.action_payslip_unpaid()                            # la salida «no se pagó»
        self.assertEqual(recibo._ne_reembolsos(), (recibo, []))
