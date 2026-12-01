# -*- coding: utf-8 -*-
"""Q-40: el asiento de nómina en borrador deja cambiar cuenta, tercero y analítica; con la opción de la compañía no cambian
importes ni líneas, y la línea del neto conserva cuenta y tercero. El asiento se genera con el método nativo.

Porte a v19 (v18 .365): el recibo confirmado queda ``validated``. NO EJECUTADAS en Odoo en v19."""

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import new_test_user, tagged

from . import test_asiento_por_tercero as base
from .common_diario import fijar_diario_de_salarios
from .common_version import confirmar_a_mano


@tagged('post_install', '-at_install')
class TestAsientoImportesFijos(base.MontajeAsientoPorTercero):

    def setUp(self):
        super().setUp()
        fijar_diario_de_salarios(self.env, self.structure)
        self.recibo = self._recibo('Importes Fijos')
        confirmar_a_mano(self.recibo)
        self.recibo._action_create_account_move()
        self.asiento = self.recibo.move_id
        self.assertEqual(self.asiento.state, 'draft', 'Premisa: el asiento nace en borrador')

    def _linea(self, cuenta, regla=None):
        lineas = self.asiento.line_ids.filtered(lambda l: l.account_id == cuenta and (not regla or l.name == self.reglas[regla].name))
        self.assertEqual(len(lineas), 1)
        return lineas

    def _otra_cuenta(self):
        return self.env['account.account'].create({
            'code': '510699', 'name': 'Otro gasto', 'account_type': 'expense', 'company_ids': [Command.set(self.company.ids)]})

    def _subir_un_peso(self):
        debito, credito = self._linea(self.gasto, 'CO_BASICO'), self._linea(self.neto)
        self.asiento.write({'line_ids': [
            Command.update(debito.id, {'debit': debito.debit + 1.0}), Command.update(credito.id, {'credit': credito.credit + 1.0})]})

    def test_se_cambian_cuenta_y_tercero_de_una_linea_antes_de_publicar(self):
        linea, cuenta = self._linea(self.gasto, 'CO_BASICO'), self._otra_cuenta()
        tercero = self.env['res.partner'].create({'name': 'Tercero Elegido'})
        self.asiento.write({'line_ids': [Command.update(linea.id, {'account_id': cuenta.id, 'partner_id': tercero.id})]})
        self.assertEqual((linea.account_id, linea.partner_id), (cuenta, tercero))
        self.asiento.action_post()
        self.assertEqual(self.asiento.state, 'posted')

    def test_no_se_cambian_importes_ni_se_agregan_o_quitan_lineas(self):
        antes = sorted((l.id, l.debit, l.credit) for l in self.asiento.line_ids)
        gasto, neto = self._linea(self.gasto, 'CO_BASICO'), self._linea(self.neto)
        casos = {
            'importe': self._subir_un_peso,
            'agregar': lambda: self.asiento.write({'line_ids': [
                Command.create({'account_id': self.gasto.id, 'debit': 5.0, 'credit': 0.0}),
                Command.create({'account_id': self.provision.id, 'debit': 0.0, 'credit': 5.0})]}),
            'quitar': lambda: self.asiento.write({'line_ids': [Command.delete(gasto.id), Command.delete(neto.id)]}),
        }
        for nombre, accion in casos.items():
            with self.subTest(caso=nombre):
                with self.assertRaises(UserError) as error:
                    accion()
                self.assertIn('es de nómina', str(error.exception))
                self.env.invalidate_all()
                self.assertEqual(sorted((l.id, l.debit, l.credit) for l in self.asiento.line_ids), antes)

    def test_la_linea_del_neto_conserva_cuenta_y_tercero_y_ninguna_otra_pasa_a_su_cuenta(self):
        neto, gasto = self._linea(self.neto), self._linea(self.gasto, 'CO_BASICO')
        tercero = self.env['res.partner'].create({'name': 'Otro Beneficiario'})
        otra = self.env['account.account'].create({
            'code': '250699', 'name': 'Otra por pagar', 'account_type': 'liability_payable', 'reconcile': True,
            'company_ids': [Command.set(self.company.ids)]})
        for nombre, linea, valores in (('tercero del neto', neto, {'partner_id': tercero.id}), ('cuenta del neto', neto, {'account_id': otra.id}),
                                       ('otra a la cuenta del neto', gasto, {'account_id': self.neto.id})):
            with self.subTest(caso=nombre):
                with self.assertRaises(UserError) as error:
                    linea.write(valores)
                self.assertIn('línea del neto', str(error.exception))
        self.asiento.action_post()
        with self.assertRaises(UserError):          # publicado: el nativo dejaría cambiar el tercero
            neto.write({'partner_id': tercero.id})
        gasto.write({'partner_id': tercero.id})
        self.assertEqual(gasto.partner_id, tercero)

    def test_sin_la_opcion_el_asiento_es_el_nativo(self):
        self.company.l10n_co_ne_asiento_importes_fijos = False
        total = self.asiento.amount_total
        self._subir_un_peso()
        self.assertAlmostEqual(self.asiento.amount_total, total + 1.0, places=2)

    def test_el_asiento_se_borra_entero_con_su_recibo(self):
        self.asiento._unlink_or_reverse()
        self.assertFalse(self.asiento.exists())
        self.assertFalse(self.recibo.move_id)

    def test_un_asiento_que_no_es_de_nomina_no_cambia(self):
        suelto = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': self.asiento.journal_id.id, 'line_ids': [
                Command.create({'account_id': self.gasto.id, 'debit': 10.0, 'credit': 0.0}),
                Command.create({'account_id': self.provision.id, 'debit': 0.0, 'credit': 10.0})]})
        a, b = suelto.line_ids.sorted('debit', reverse=True)
        suelto.write({'line_ids': [Command.update(a.id, {'debit': 20.0}), Command.update(b.id, {'credit': 20.0})]})
        self.assertAlmostEqual(suelto.amount_total, 20.0, places=2)

    def test_quien_factura_cambia_el_tercero_pero_no_el_importe(self):
        usuario = new_test_user(self.env, login='contador_q40', groups='account.group_account_invoice',
                                company_id=self.company.id, company_ids=[Command.set(self.company.ids)])
        asiento = self.asiento.with_user(usuario)
        linea = self._linea(self.gasto, 'CO_BASICO').with_user(usuario)
        tercero = self.env['res.partner'].create({'name': 'Tercero Del Contador'})
        asiento.write({'line_ids': [Command.update(linea.id, {'partner_id': tercero.id})]})
        self.assertEqual(linea.partner_id, tercero)
        with self.assertRaises(UserError) as error:
            linea.write({'debit': linea.debit + 1.0})
        self.assertIn('es de nómina', str(error.exception))
