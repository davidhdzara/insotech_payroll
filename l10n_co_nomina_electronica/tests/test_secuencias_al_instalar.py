# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-114: instalar el módulo sobre compañías que ya existen les crea las secuencias que falten."""

from odoo.tests.common import TransactionCase, tagged

from ..hooks import post_init_hook

_PRUEBAS = ('l10n_co_nomina.hab_electronica', 'l10n_co_nomina.hab_ajuste')


@tagged('post_install', '-at_install')
class TestSecuenciasAlInstalar(TransactionCase):

    def _compania(self, nombre, pais='base.co'):
        return self.env['res.company'].create({'name': nombre, 'country_id': self.env.ref(pais).id})

    def _secuencias(self, compania):
        return self.env['ir.sequence'].sudo().with_context(active_test=False).search([('code', '=like', 'l10n_co_nomina.%'), ('company_id', '=', compania.id)])

    def _como_antes_de_instalar(self, compania):
        for campo, _xmlid in compania._NE_SECUENCIAS:
            if campo:
                compania.sudo()[campo] = False
        self._secuencias(compania).unlink()

    def test_el_manifiesto_declara_el_gancho(self):
        modulo = self.env['ir.module.module']
        self.assertEqual(modulo.get_module_info('l10n_co_nomina_electronica').get('post_init_hook'), 'post_init_hook')

    def test_una_compania_existente_recibe_las_propias_y_las_de_pruebas_una_sola_vez(self):
        compania = self._compania('Instalar Secuencias')
        esperadas = sorted(self._secuencias(compania).mapped('code') + list(_PRUEBAS))
        self._como_antes_de_instalar(compania)
        self.assertFalse(self._secuencias(compania), 'Premisa: sin ninguna secuencia')
        post_init_hook(self.env)
        creadas = self._secuencias(compania)
        self.assertEqual(sorted(set(creadas.mapped('code'))), sorted(set(esperadas)))
        self.assertEqual(len(creadas), len(set(creadas.mapped('code'))))
        for campo, _xmlid in compania._NE_SECUENCIAS:
            if campo:
                self.assertEqual(compania[campo].company_id, compania)
        post_init_hook(self.env)
        self.assertEqual(self._secuencias(compania), creadas)

    def test_una_compania_archivada_tambien_las_recibe(self):
        compania = self._compania('Instalar Secuencias Archivada')
        compania.active = False
        self._como_antes_de_instalar(compania)
        post_init_hook(self.env)
        self.assertTrue(set(_PRUEBAS) <= set(self._secuencias(compania).mapped('code')))

    def test_una_compania_de_otro_pais_no_recibe_nada(self):
        compania = self._compania('Instalar Secuencias México', 'base.mx')
        post_init_hook(self.env)
        self.assertFalse(self._secuencias(compania))
