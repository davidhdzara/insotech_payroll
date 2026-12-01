# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-44: al quitar el ambiente de pruebas se apaga el proceso de certificación, y la casilla no se oculta mientras esté activa."""

from lxml import etree

from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCertificacionYAmbiente(TransactionCase):

    def setUp(self):
        super().setUp()
        self.company = self.env['res.company'].create({'name': 'Certificación y Ambiente', 'country_id': self.env.ref('base.co').id})
        self.company.write({'l10n_co_ne_environment': '2', 'l10n_co_ne_certification_process': True})

    def _ajustes(self):
        return self.env['res.config.settings'].with_company(self.company)

    def test_quitar_el_ambiente_de_pruebas_apaga_la_certificacion(self):
        self.company.l10n_co_ne_test_environment = False
        self.assertEqual(self.company.l10n_co_ne_environment, '1')
        self.assertFalse(self.company.l10n_co_ne_certification_process)
        self.assertTrue(self.company._ne_en_produccion())

    def test_desde_ajustes_tambien_se_apaga(self):
        self._ajustes().create({'company_id': self.company.id, 'l10n_co_ne_test_environment': False, 'l10n_co_ne_certification_process': True}).execute()
        self.assertEqual(self.company.l10n_co_ne_environment, '1')
        self.assertFalse(self.company.l10n_co_ne_certification_process)

    def test_en_el_formulario_la_casilla_se_desmarca_a_la_vista(self):
        ajustes = self._ajustes().new({'company_id': self.company.id, 'l10n_co_ne_test_environment': False, 'l10n_co_ne_certification_process': True})
        ajustes._onchange_l10n_co_ne_test_environment()
        self.assertFalse(ajustes.l10n_co_ne_certification_process)

    def test_marcar_el_ambiente_de_pruebas_no_enciende_la_certificacion(self):
        self.company.l10n_co_ne_test_environment = False
        self.company.l10n_co_ne_test_environment = True
        self.assertFalse(self.company.l10n_co_ne_certification_process)

    def test_la_casilla_se_ve_mientras_este_activa(self):
        arch = etree.fromstring(self._ajustes().get_view(self.env.ref('hr_payroll.res_config_settings_view_form').id, 'form')['arch'])
        campo = arch.xpath("//field[@name='l10n_co_ne_certification_process']")[0]
        ajuste = campo.xpath('ancestor::setting')[-1]
        self.assertEqual(ajuste.get('invisible'), 'not l10n_co_ne_test_environment and not l10n_co_ne_certification_process')
