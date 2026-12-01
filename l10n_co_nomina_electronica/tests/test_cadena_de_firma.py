# -*- coding: utf-8 -*-
"""Q-147: no se envía a la DIAN una firma sin la cadena completa (hoja, intermedio y raíz)."""

from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCadenaDeFirma(TransactionCase):

    def setUp(self):
        super().setUp()
        self.company = self.env['res.company'].create({'name': 'Cadena de Firma', 'country_id': self.env.ref('base.co').id})
        parche = patch.object(type(self.company), '_get_ne_certificate', lambda compania: compania)          # solo se usa su nombre en el mensaje
        parche.start()
        self.addCleanup(parche.stop)

    def test_con_menos_de_tres_certificados_no_se_envia_y_dice_cuantos_hay(self):
        for cadena, hay in (([object()], '1 de 3'), ([object(), object()], '2 de 3')):
            with self.subTest(hay=hay), self.assertRaisesRegex(UserError, hay):
                self.company._ne_exigir_cadena_completa(cadena)

    def test_con_la_cadena_completa_pasa(self):
        self.company._ne_exigir_cadena_completa([object(), object(), object()])
