# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-118: un recibo que conserva su asiento (reversado al cancelar con periodo cerrado o diario inalterable) no vuelve a borrador ni se confirma otra vez, porque el nativo no crearía un asiento nuevo. La salida es un recibo nuevo."""

from datetime import date
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from .test_reembolso_botones import FixtureBotones

_MENSAJE = 'Un recibo que conserva su asiento no se vuelve a borrador'


@tagged('post_install', '-at_install')
class TestAsientoConservado(FixtureBotones, TransactionCase):

    def _cancelado_con_reversion(self, contrato):
        """El caso reproducido por QA: asiento publicado, periodo cerrado y «Cancelar»: el nativo reversa y el recibo sigue ligado al asiento."""
        recibo = self._confirmado(contrato)
        asiento = recibo.move_id
        asiento.action_post()
        self.company.sudo().fiscalyear_lock_date = date(2026, 5, 31)
        self._como(recibo).action_payslip_cancel()
        self.assertEqual((recibo.state, recibo.move_id), ('cancel', asiento), 'Premisa: el nativo conserva el enlace')
        self.assertTrue(asiento.reversal_move_ids, 'Premisa: el asiento quedó reversado')
        return recibo

    def _lote(self, recibos):
        lote = self.env['hr.payslip.run'].create({'name': 'Lote Q-118 %s' % self.n, 'company_id': self.company.id, 'date_start': date(2026, 5, 1), 'date_end': date(2026, 5, 31)})
        recibos.write({'payslip_run_id': lote.id})
        return lote

    def test_no_vuelve_a_borrador_ni_por_el_boton_ni_por_escritura_y_el_recibo_nuevo_si_contabiliza(self):
        contrato = self._contrato()
        recibo = self._cancelado_con_reversion(contrato)
        asiento = recibo.move_id
        for nombre, camino in (('botón', self._como(recibo).action_payslip_draft), ('escritura a borrador', lambda: self._como(recibo).write({'state': 'draft'})),
                               ('escritura en espera', lambda: self._como(recibo).write({'state': 'verify'}))):
            with self.subTest(camino=nombre), self.assertRaises(UserError) as error:
                camino()
            for texto in (_MENSAJE, contrato.employee_id.name, asiento.display_name, 'recibo nuevo'):
                self.assertIn(texto, error.exception.args[0])
        self.assertEqual(recibo.state, 'cancel')
        self.company.sudo().fiscalyear_lock_date = False
        nuevo = self._confirmado(contrato)
        self.assertTrue(nuevo.move_id)
        self.assertNotEqual(nuevo.move_id, asiento)

    def test_sin_bloqueo_el_asiento_se_borra_y_el_mismo_recibo_se_rehace(self):
        recibo = self._confirmado(self._contrato())
        self._como(recibo).action_payslip_cancel()
        self.assertFalse(recibo.move_id, 'Premisa: sin periodo cerrado el nativo no conserva el enlace')
        self._como(recibo).action_payslip_draft()
        recibo.compute_sheet()
        self._como(recibo).action_payslip_done()
        self.assertTrue(recibo.move_id)

    def test_un_confirmado_con_asiento_se_cancela_antes(self):
        recibo = self._confirmado(self._contrato())
        with self.assertRaisesRegex(UserError, 'Cancélelo primero'):
            self._como(recibo).write({'state': 'draft'})
        self.assertEqual(recibo.state, 'done')

    def test_un_borrador_que_ya_conservaba_el_asiento_no_se_confirma(self):
        """Datos de antes de esta versión: el recibo volvió a borrador con el asiento reversado."""
        recibo = self._cancelado_con_reversion(self._contrato())
        self.env.flush_all()
        self.env.cr.execute('UPDATE hr_payslip SET state = %s WHERE id = %s', ('verify', recibo.id))
        recibo.invalidate_recordset(['state'])
        self.company.sudo().fiscalyear_lock_date = False
        with self.assertRaisesRegex(UserError, 'No lo confirme'):
            self._como(recibo).action_payslip_done()
        self.assertEqual(recibo.state, 'verify')

    def test_el_lote_no_vuelve_a_borrador_ni_reabre_al_generar_o_confirmar(self):
        recibo = self._cancelado_con_reversion(self._contrato())
        self.company.sudo().fiscalyear_lock_date = False
        otro = self._calculado(self._contrato())
        lote = self._lote(recibo | otro)
        with self.assertRaisesRegex(UserError, 'recibo nuevo'):
            self._como(lote).action_draft()
        self._como(recibo | otro).with_context(ne_lote_conserva_reembolsados=True).write({'state': 'verify'})          # lo que escriben «Confirmar» y generar en el lote
        self.assertEqual((recibo.state, otro.state), ('cancel', 'verify'))

    def test_una_compania_de_otro_pais_conserva_el_nativo(self):
        recibo = self._cancelado_con_reversion(self._contrato())
        with patch.object(type(self.company), '_ne_es_colombia', lambda s: False):
            self._como(recibo).action_payslip_draft()
        self.assertEqual(recibo.state, 'draft')
