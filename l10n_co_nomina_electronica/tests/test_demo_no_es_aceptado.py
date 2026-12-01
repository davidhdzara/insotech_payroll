# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-44: lo validado en modo demo queda «Validado en demo (no enviado)»: no cuenta como aceptado y se envía de verdad al apagar el demo. Todo con *mock*: nada llama a la DIAN."""

import base64
from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from . import test_documento_enviar
from .common_documento import DocumentoFixture
from .test_documento_enviar import ACEPTADA, CONEXION


@tagged('post_install', '-at_install')
class TestDemoNoEsAceptado(DocumentoFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        test_documento_enviar.TestDocumentoEnviar._preparar_compania(cls, 'Compañía Demo')

    def setUp(self):
        super().setUp()
        test_documento_enviar.TestDocumentoEnviar._simular_dian(self)
        self.doc = self._documento(date(2024, 3, 1))
        self.doc._ne_validar()
        self.doc.action_generar_xml()
        self.company.l10n_co_ne_demo_mode = True
        self.demo = self.doc._ne_enviar_uno()
        self.company.l10n_co_ne_demo_mode = False

    def _filas(self):
        self.env.flush_all()
        return self.env['l10n.co.ne.consecutivo'].sudo().search([('documento_id', '=', self.doc.id)])

    def test_no_cuenta_como_aceptado(self):
        self.assertEqual(self.doc.state, 'invoice_demo')
        self.assertFalse(self.doc._ne_ultimo_aceptado())
        self.assertFalse(self.doc._ne_envios_sin_rechazo())
        self.assertTrue(self.doc._ne_se_compone())
        self.assertFalse(self._filas(), 'Un número validado en demo no viajó')
        for recibo in self.doc.payslip_ids:
            self.assertFalse(recibo._ne_ya_reportado())
        with self.assertRaisesRegex(UserError, 'aceptados por la DIAN'), self.env.cr.savepoint():
            self.doc.action_crear_ajuste('2')
        with self.assertRaisesRegex(UserError, 'no se ha enviado'):
            self.doc._ne_precondiciones_consulta()

    def test_al_apagar_el_demo_se_envia_de_verdad_el_mismo_xml(self):
        self.soap.return_value = ACEPTADA
        intento = self.doc._ne_enviar_uno()
        self.soap.assert_called_once()
        self.consulta_cune.assert_not_called()
        self.assertEqual((intento.state, self.doc.state, intento.numero), ('invoice_accepted', 'invoice_accepted', self.demo.numero))

    def test_se_puede_generar_otra_vez_con_el_mismo_numero(self):
        numero = self.doc.consecutive
        self.hora = '10:05:00-05:00'
        self.doc.action_generar_xml()
        self.assertEqual((self.doc.consecutive, self.doc.state), (numero, False))

    def test_se_puede_encolar_para_el_envio_real(self):
        self.doc._ne_encolar()
        self.assertTrue(self.doc.is_being_sent)

    def test_un_envio_fallido_despues_del_demo_manda(self):
        self.soap.return_value = CONEXION
        self.doc._ne_enviar_uno()
        self.company.l10n_co_ne_demo_mode = True
        self.doc._ne_enviar_uno()
        self.assertEqual(self.doc.state, 'invoice_sending_failed')


@tagged('post_install', '-at_install')
class TestDemoPorRecibo(DocumentoFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._fixture_documento('Compañía Demo por Recibo')

    def setUp(self):
        super().setUp()
        test_documento_enviar.TestDocumentoEnviar._simular_dian(self)
        self.company.write({'l10n_co_ne_environment': '2', 'l10n_co_ne_certification_process': False})
        self.slip = self._documento(date(2024, 3, 1)).payslip_ids[:1]
        self.slip.write({'l10n_co_ne_documento_id': False})
        adjunto = self.env['ir.attachment'].create({'name': 'ne.xml', 'datas': base64.b64encode(b'<NominaIndividual/>'), 'res_model': 'hr.payslip', 'res_id': self.slip.id})
        self.slip.write({'l10n_co_ne_state': 'generated', 'l10n_co_ne_consecutive': 'NE00009001', 'l10n_co_ne_cune': 'ab' * 48, 'l10n_co_ne_xml_attachment_id': adjunto.id})

    def test_el_recibo_queda_en_demo_y_despues_se_envia(self):
        self.company.l10n_co_ne_demo_mode = True
        self.slip.action_send_ne_dian()
        self.soap.assert_not_called()
        self.assertEqual(self.slip.l10n_co_ne_state, 'demo')
        self.assertFalse(self.slip._ne_ya_reportado())
        self.company.l10n_co_ne_demo_mode = False
        self.soap.return_value = ACEPTADA
        self.slip.action_send_ne_dian()
        self.soap.assert_called_once()
        self.assertEqual((self.slip.l10n_co_ne_state, self.slip.l10n_co_ne_consecutive), ('accepted', 'NE00009001'))
