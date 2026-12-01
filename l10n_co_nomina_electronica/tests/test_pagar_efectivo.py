# -*- coding: utf-8 -*-
"""«Pagar» sin cuenta bancaria: en efectivo o cheque se abre el registro de pagos nativo con las líneas del neto, sin pedir
la cuenta; el diario de efectivo se propone solo si la compañía lo eligió. Con transferencia, el botón es el nativo.

Porte a v19 (v18 .367): el contrato es la versión, el recibo confirmado queda ``validated`` y en efectivo no se pasa ``payment_consider_partner``. NO EJECUTADAS en Odoo en v19."""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from . import test_pagar_neto as base
from .common_version import confirmar_a_mano, crear_contrato

BOTON = {'dont_redirect_to_payments': True, 'hr_payroll_payment_register': True}          # el contexto del botón «Pagar»


@tagged('post_install', '-at_install')
class TestPagarEfectivo(base.MontajePagarNeto):

    def setUp(self):
        super().setUp()
        self._cuenta_del_neto(self.regla_net, self.neto_por_pagar)
        self.empleado.write({'l10n_co_ne_payment_method': '10', 'bank_account_ids': [(5, 0, 0)]})
        self.caja = self.env['account.journal'].create({
            'name': 'Caja prueba', 'code': 'CJAT', 'type': 'cash', 'company_id': self.company.id, 'default_account_id': self.liquidez.id})
        self.asiento = self._asiento_publicado()
        confirmar_a_mano(self.recibo)

    def _pagar(self, recibos=None):
        return (recibos or self.recibo).with_context(**BOTON).action_register_payment()

    def _neta(self):
        return self._linea_de(self.asiento, self.neto_por_pagar)

    def _crear_pago(self, accion, fecha):
        asistente = self.env['account.payment.register'].with_context(**dict(accion['context'], **BOTON)).create({'payment_date': fecha})
        self.caja.outbound_payment_method_line_ids.write({'payment_account_id': self.pagos_pendientes.id})          # con cuenta de pagos pendientes el pago tiene asiento y concilia
        asistente.action_create_payments()
        return asistente

    def test_en_efectivo_sin_cuenta_abre_el_registro_con_la_linea_del_neto_y_sin_diario_propuesto(self):
        accion = self._pagar()
        self.assertEqual(accion['res_model'], 'account.payment.register')
        self.assertEqual(accion['context']['active_ids'], self._neta().ids, 'Solo la línea del neto: ni la EPS ni otras cuentas por pagar')
        self.assertEqual(accion['context']['default_partner_id'], self.empleado.work_contact_id.id)
        self.assertNotIn('default_journal_id', accion['context'], 'Sin valor de fábrica: el diario lo elige el usuario')
        self.assertNotIn('payment_consider_partner', accion['context'], 'A un pago en efectivo no se le pone cuenta bancaria')

    def test_con_el_diario_de_efectivo_elegido_lo_propone_y_el_pago_concilia_el_neto(self):
        self.company.l10n_co_ne_diario_pago_efectivo_id = self.caja
        accion = self._pagar()
        self.assertEqual(accion['context']['default_journal_id'], self.caja.id)
        self.assertEqual(self._crear_pago(accion, date(2026, 4, 5)).journal_id, self.caja)
        self.assertTrue(self._neta().reconciled)
        self.company.l10n_co_ne_fuente_fecha_pago = 'contabilidad'
        self.assertEqual(self.recibo._ne_fechas_pago(), [date(2026, 4, 5)])
        with self.assertRaises(UserError) as error:
            self._pagar()
        self.assertTrue('Pagados' in str(error.exception) or 'No queda neto' in str(error.exception), str(error.exception))

    def test_al_pagar_todo_el_neto_el_recibo_queda_pagado_y_la_fecha_sale_con_las_dos_fuentes(self):
        self.asiento = self._asiento_publicado(neto=1000000.0, eps=0.0)          # sin otra cuenta por pagar pendiente en el asiento
        self.company.l10n_co_ne_diario_pago_efectivo_id = self.caja
        self._crear_pago(self._pagar(), date(2026, 4, 5))
        self.assertEqual((self.recibo.state, self.recibo.paid_date), ('paid', date(2026, 4, 5)))
        for fuente in ('recibo', 'contabilidad'):
            with self.subTest(fuente=fuente):
                self.company.l10n_co_ne_fuente_fecha_pago = fuente
                self.assertEqual(self.recibo._ne_fechas_pago(), [date(2026, 4, 5)])

    def test_el_cheque_no_pide_cuenta_ni_propone_la_caja(self):
        self.company.l10n_co_ne_diario_pago_efectivo_id = self.caja
        self.empleado.l10n_co_ne_payment_method = '20'
        accion = self._pagar()
        self.assertEqual(accion['context']['active_ids'], self._neta().ids)
        self.assertNotIn('default_journal_id', accion['context'])

    def test_con_transferencia_sin_cuenta_de_confianza_sigue_el_error_nativo(self):
        cuenta = self.env['res.partner.bank'].create({'acc_number': '987654321', 'partner_id': self.empleado.work_contact_id.id, 'allow_out_payment': False})
        self.empleado.write({'bank_account_ids': [(6, 0, [cuenta.id])], 'l10n_co_ne_payment_method': '47'})
        with self.assertRaisesRegex(UserError, 'untrusted'):
            self._pagar()

    def test_con_transferencia_sin_ninguna_cuenta_se_detiene_y_dice_que_completar(self):
        self.empleado.l10n_co_ne_payment_method = '47'
        self.assertFalse(self.empleado.bank_account_ids, 'Premisa: sin cuentas')
        with self.assertRaises(UserError) as error:
            self._pagar()
        for dato in (self.empleado.name, 'no tiene cuenta bancaria', 'Cuentas bancarias'):
            self.assertIn(dato, str(error.exception))

    def test_mezclar_efectivo_y_cuenta_bancaria_se_detiene(self):
        otro = self.env['hr.employee'].create({
            'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00', 'name': 'Empleado Con Cuenta',
            'company_id': self.company.id, 'l10n_co_ne_payment_method': '47'})
        contrato = crear_contrato(self.env, {
            'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01', 'l10n_co_pila_subtipo_cotizante': '00',
            'name': 'Contrato Con Cuenta', 'employee_id': otro.id, 'company_id': self.company.id, 'wage': 3000000,
            'date_start': '2026-01-01', 'state': 'draft'})
        segundo = self.env['hr.payslip'].create({
            'name': 'Recibo Con Cuenta', 'employee_id': otro.id, 'version_id': contrato.id, 'company_id': self.company.id,
            'struct_id': self.estructura.id, 'date_from': '2026-03-01', 'date_to': '2026-03-31'})
        with self.assertRaises(UserError) as error:
            self._pagar(self.recibo | segundo)
        self.assertIn('por separado', str(error.exception))
        self.assertIn(self.recibo.display_name, str(error.exception))

    def test_las_demas_condiciones_del_boton_se_mantienen(self):
        casos = (
            ('sin publicar', lambda: self.recibo.write({'move_id': self.asiento.copy().id}), 'Publique'),          # la copia nace en borrador
            ('pagado', lambda: confirmar_a_mano(self.recibo, 'paid'), 'Pagados'),
            ('cuenta no conciliable', lambda: self._cuenta_del_neto(self.regla_net, self.neto_pasivo), 'conciliable'),
        )
        for nombre, preparar, esperado in casos:
            with self.subTest(caso=nombre):
                with self.assertRaises(UserError) as error:
                    preparar()
                    self._pagar()
                self.assertIn(esperado, str(error.exception))
