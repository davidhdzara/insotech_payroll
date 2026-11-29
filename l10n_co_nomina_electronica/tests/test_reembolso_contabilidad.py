# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-96 (porte a v19 de las pruebas contables de v18 .341): reembolsos con los botones reales sobre recibos calculados por las reglas y con su asiento (Procedimiento 2: así un recibo abierto del mes no frena el
cálculo de otro). La salida que dan los mensajes (cancelar el reembolso) funciona con el asiento en borrador, publicado, pagado, conciliado o en un periodo bloqueado.

Nativo v19: ``hr_payroll_account`` reversa el asiento al cancelar con ``sudo`` (``models/hr_payslip.py:38-41``), pero Contabilidad revisa al usuario real antes de volver a borrador un asiento publicado: sin
bloqueo hace falta además el rol «Contador» (``account.group_account_user``; visto en la N1 del host el 29-nov). Con el asiento en borrador o el periodo bloqueado (se revierte) basta el administrador de nómina.
Decisión del TL del 29-nov: se deja como el nativo y los mensajes lo dicen."""

from datetime import date

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from .common_version import crear_empleado_con_contrato

PREFIJO = 'l10n_co_nomina_electronica.'


class MontajeConAsiento(TransactionCase):
    """Montaje compartido (sin pruebas propias): compañía con contabilidad, un administrador de nómina real y recibos calculados por las reglas."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env['res.company'].create({
            'l10n_co_pila_tipo_aportante': '1', 'l10n_co_pila_forma_presentacion': 'U', 'country_id': cls.env.ref('base.co').id, 'l10n_co_pila_clase_riesgo': '1',
            'l10n_co_ne_febrero_modo': 'real', 'l10n_co_ne_redondeo_dias': 'DOWN', 'name': 'Compañía Reembolso con Asiento'})
        cls.env = cls.company.with_company(cls.company).env
        cls.env.user.group_ids = [Command.link(cls.env.ref('hr_payroll.group_hr_payroll_manager').id)]
        cls.env['l10n.co.retefuente.uvt'].create({'year': '2026', 'company_id': cls.company.id, 'procedure': '1'})
        cls.gasto = cls._cuenta('510506', 'expense')
        cls.neto = cls._cuenta('250520', 'liability_payable')
        diario = cls.env['account.journal'].create({
            'name': 'Salarios reembolso', 'code': 'SLRA', 'type': 'general', 'company_id': cls.company.id, 'default_account_id': cls._cuenta('519520', 'expense').id})
        cls.general = cls.env.ref(PREFIJO + 'hr_payroll_structure_co_nomina')
        cls.general.journal_id = diario
        Regla = cls.env['hr.salary.rule']
        Regla.search([('code', '=', 'NET'), ('struct_id', '=', cls.general.id)]).account_credit = cls.neto
        Regla.search([('code', '=', 'CO_BASICO'), ('struct_id', '=', cls.general.id)]).account_debit = cls.gasto
        cls.tipo = cls.env['hr.payroll.structure.type'].create({'name': 'Reembolso con Asiento', 'country_id': cls.env.ref('base.co').id})

        def usuario(login, *grupos):
            return cls.env['res.users'].with_context(no_reset_password=True).create({
                'name': login, 'login': login, 'email': '%s@ejemplo.test' % login, 'company_id': cls.company.id, 'company_ids': [(6, 0, [cls.company.id])],
                'group_ids': [(6, 0, [cls.env.ref(grupo).id for grupo in ('base.group_user', 'hr_payroll.group_hr_payroll_manager') + grupos])]})
        cls.administrador = usuario('ne_admin_reembolso', 'account.group_account_invoice', 'account.group_account_user')
        cls.solo_nomina = usuario('ne_solo_nomina_reembolso')
        cls.n = 0

    @classmethod
    def _cuenta(cls, code, tipo, **extra):
        return cls.env['account.account'].create(dict({'code': code, 'name': 'Reembolso %s' % code, 'account_type': tipo, 'company_ids': [(6, 0, [cls.company.id])]}, **extra))

    def setUp(self):
        super().setUp()
        for nombre in ('_ne_validar_pacto_no_salarial', '_ne_validar_afiliaciones'):          # ajenas a lo que se prueba
            self.patch(type(self.env['hr.payslip']), nombre, lambda s: None)

    # ── utilidades: todo por los botones, con el rol que los usa ─────
    def _contrato(self):
        type(self).n += 1
        _empleado, version = crear_empleado_con_contrato(
            self.env, self.company, 3000000.0, date(2026, 1, 1), self.tipo, nombre='Reembolsado con Asiento %s' % self.n)
        version.flush_recordset()          # el procedimiento se fija por SQL: por ORM solo se cambia en junio o diciembre
        self.env.cr.execute('UPDATE hr_version SET l10n_co_ne_retention_procedure = %s WHERE id = %s', ('2', version.id))
        version.invalidate_recordset(['l10n_co_ne_retention_procedure'])
        self.env['l10n.co.retefuente.procedure2'].create({'employee_id': version.employee_id.id, 'semester_start': date(2026, 1, 1), 'fixed_percentage': 1.0, 'months_considered': 12})
        version.generate_work_entries(date(2026, 5, 1), date(2026, 5, 31))
        return version

    def _calculado(self, contrato, novedades=()):
        type(self).n += 1
        entradas = [Command.create({'input_type_id': self.env.ref(PREFIJO + xmlid).id, 'amount': valor}) for xmlid, valor in novedades]
        recibo = self.env['hr.payslip'].create({
            'name': 'Recibo con Asiento %s' % self.n, 'employee_id': contrato.employee_id.id, 'version_id': contrato.id, 'company_id': self.company.id, 'struct_id': self.general.id,
            'date_from': date(2026, 5, 1), 'date_to': date(2026, 5, 31), 'input_line_ids': entradas})
        recibo.compute_sheet()
        return recibo

    def _como(self, recibos, usuario=None):
        return recibos.with_user(usuario or self.administrador).with_company(self.company)

    def _confirmado(self, contrato):
        recibo = self._calculado(contrato)
        self._como(recibo).action_payslip_done()
        return recibo

    def _reembolsar(self, recibo):
        self._como(recibo).refund_sheet()
        reembolso = self.env['hr.payslip'].search([('origin_payslip_id', '=', recibo.id), ('credit_note', '=', True), ('state', '=', 'draft')])
        reembolso.ensure_one()
        self._como(reembolso).action_payslip_done()
        return reembolso

    def _saldo(self, cuenta):
        return sum(self.env['account.move.line'].search([('account_id', '=', cuenta.id), ('parent_state', '=', 'posted')]).mapped('balance'))

    def _falla(self, accion, *textos):
        with self.assertRaises(UserError) as error:
            accion()
        for texto in textos:
            self.assertIn(texto, error.exception.args[0])


@tagged('post_install', '-at_install')
class TestReembolsoContabilidad(MontajeConAsiento):

    def test_el_administrador_cancela_el_reembolso_aunque_este_publicado_pagado_o_en_periodo_bloqueado(self):
        casos = (('asiento en borrador', False, False, False), ('publicado', True, False, False), ('publicado y pagado', True, True, False), ('periodo bloqueado', True, False, True))
        for nombre, publicado, pagado, bloqueado in casos:
            with self.subTest(nombre):
                recibo = self._confirmado(self._contrato())
                recibo.move_id.action_post()
                antes = self._saldo(self.gasto)
                reembolso = self._reembolsar(recibo)
                asiento = reembolso.move_id
                self.assertTrue(asiento, 'Premisa: el reembolso confirmado tiene su asiento')
                if publicado:
                    asiento.action_post()
                    self.assertNotAlmostEqual(self._saldo(self.gasto), antes, delta=0.01)
                if pagado:
                    self._como(reembolso).action_payslip_paid()
                    with self.assertRaisesRegex(UserError, r'(?s)1\) quite el pago de .*id %s\) con su botón «Sin pagar».*2\) cancele ' % reembolso.id):
                        self._como(recibo).write({'state': 'draft'})
                    arch = self.env['hr.payslip'].with_user(self.administrador).get_view(self.env.ref('hr_payroll.view_hr_payslip_form').id, 'form')['arch']
                    for boton in ('action_payslip_unpaid', 'action_payslip_cancel'):          # los dos botones existen para ese rol
                        self.assertIn('name="%s"' % boton, arch)
                    self._como(reembolso).action_payslip_unpaid()
                    self.assertEqual(reembolso.state, 'validated')
                if bloqueado:
                    self.company.sudo().fiscalyear_lock_date = date(2026, 5, 31)
                self._como(reembolso).action_payslip_cancel()
                self.assertEqual(reembolso.state, 'cancel')
                self.assertAlmostEqual(self._saldo(self.gasto), antes, delta=0.01)
                self.assertEqual(recibo._ne_reembolsos(), (recibo.browse(), []))
                self.company.sudo().fiscalyear_lock_date = False

    def test_un_administrador_de_nomina_sin_contabilidad_cancela_como_el_nativo_y_sigue_frenado_en_el_original(self):
        for nombre, bloqueado in (('sin bloqueo: se lo niega el nativo y lo cancela quien además es contador', False), ('periodo bloqueado: el asiento se revierte', True)):
            with self.subTest(nombre):
                recibo = self._confirmado(self._contrato())
                recibo.move_id.action_post()
                antes = self._saldo(self.gasto)
                reembolso = self._reembolsar(recibo)
                asiento = reembolso.move_id
                asiento.action_post()
                self._falla(self._como(recibo, self.solo_nomina).action_payslip_cancel, 'No se puede cancelar', 'id %s)' % reembolso.id, '(administrador de nómina)', 'permiso de Contabilidad (rol «Contador»)')
                self.assertEqual((recibo.state, recibo.move_id.state), ('validated', 'posted'))
                if bloqueado:
                    self.company.sudo().fiscalyear_lock_date = date(2026, 5, 31)
                    self._como(reembolso, self.solo_nomina).action_payslip_cancel()
                else:
                    with self.assertRaises(ValidationError):          # nativo: sin el rol contable no vuelve a borrador un asiento publicado
                        self._como(reembolso, self.solo_nomina).action_payslip_cancel()
                    self.assertEqual((reembolso.state, asiento.state), ('validated', 'posted'))
                    self._como(reembolso).action_payslip_cancel()
                self.assertEqual(reembolso.state, 'cancel')
                if bloqueado:
                    reversa = self.env['account.move'].search([('reversed_entry_id', '=', asiento.id)])
                    self.assertEqual((asiento.state, len(reversa), reversa.state), ('posted', 1, 'posted'))
                else:
                    self.assertFalse(asiento.exists())
                self.assertAlmostEqual(self._saldo(self.gasto), antes, delta=0.01)
                self.company.sudo().fiscalyear_lock_date = False

    # ── pagos de Contabilidad ────────────────────────────────────────
    def _banco(self, codigo, prefijo, metodo):
        valores = {'name': 'Banco %s' % codigo, 'code': codigo, 'type': 'bank', 'company_id': self.company.id, 'default_account_id': self._cuenta(prefijo + '40', 'asset_cash').id}
        if 'suspense_account_id' in self.env['account.journal']._fields:
            valores['suspense_account_id'] = self._cuenta(prefijo + '45', 'asset_current', reconcile=True).id
        banco = self.env['account.journal'].create(valores)
        banco[metodo].write({'payment_account_id': self._cuenta(prefijo + '50', 'asset_current', reconcile=True).id})
        return banco

    def _linea_del_neto(self, recibo):
        return recibo.move_id.line_ids.filtered(lambda l: l.account_id == self.neto)

    def _conciliar_pago(self, banco, tipo, linea, monto):
        pago = self.env['account.payment'].create({
            'payment_type': tipo, 'partner_type': 'supplier', 'partner_id': linea.partner_id.id, 'amount': monto, 'date': date(2026, 5, 31), 'journal_id': banco.id,
            'destination_account_id': self.neto.id})
        pago.action_post()
        (pago.move_id.line_ids.filtered(lambda l: l.account_id == self.neto) + linea).reconcile()
        return pago

    def test_con_un_pago_contable_conciliado_la_salida_tambien_funciona(self):
        banco = self._banco('BNRB', '1110', 'inbound_payment_method_line_ids')
        recibo = self._confirmado(self._contrato())
        recibo.move_id.action_post()
        antes = self._saldo(self.gasto)
        reembolso = self._reembolsar(recibo)
        reembolso.move_id.action_post()
        linea = self._linea_del_neto(reembolso)
        self.assertTrue(linea.debit, 'Premisa: el reembolso deja el neto por cobrar al empleado')
        pago = self._conciliar_pago(banco, 'inbound', linea, linea.debit)
        self.assertTrue(linea.reconciled, 'Premisa: hay un pago conciliado')
        self._como(reembolso).action_payslip_paid()
        self._como(reembolso).action_payslip_unpaid()
        self._como(reembolso).action_payslip_cancel()
        self.assertEqual(reembolso.state, 'cancel')
        self.assertAlmostEqual(self._saldo(self.gasto), antes, delta=0.01)
        self.assertTrue(pago.exists())          # el pago queda en Contabilidad, sin conciliar: no se borra
        self.assertEqual(recibo._ne_reembolsos(), (recibo.browse(), []))

    def test_el_pago_conciliado_detiene_y_el_cruce_contra_el_reembolso_no_es_un_pago(self):
        self.company.l10n_co_ne_fuente_fecha_pago = 'contabilidad'
        cruzado = self._confirmado(self._contrato())
        cruzado.move_id.action_post()
        reembolso = self._reembolsar(cruzado)
        reembolso.move_id.action_post()
        (self._linea_del_neto(cruzado) + self._linea_del_neto(reembolso)).reconcile()
        self.assertEqual(cruzado._ne_reembolsos(), (cruzado, []))          # excluido: no hay pago
        pagado = self._confirmado(self._contrato())
        pagado.move_id.action_post()
        reembolso = self._reembolsar(pagado)
        banco = self._banco('BNPG', '1120', 'outbound_payment_method_line_ids')
        linea = self._linea_del_neto(pagado)
        self._conciliar_pago(banco, 'outbound', linea, linea.credit)
        anulados, dudas = pagado._ne_reembolsos()
        self.assertFalse(anulados)
        for texto in ('figura pagado', 'rompa la conciliación', 'Reintegro', 'id %s' % reembolso.id):
            self.assertIn(texto, ' '.join(dudas))

    # ── «Reintegro» en el asiento ────────────────────────────────────
    def test_el_reintegro_sin_cuenta_no_se_confirma_y_con_ella_el_asiento_lleva_cada_valor_a_su_cuenta(self):
        por_pagar, por_cobrar = self._cuenta('519560', 'expense'), self._cuenta('136560', 'asset_current')
        ajuste = self.general.with_company(self.company).journal_id.default_account_id
        reglas = {r.code: r.with_company(self.company) for r in self.general.rule_ids if r.code.startswith('CO_REINTEGRO')}
        base = self._confirmado(self._contrato())
        con = self._calculado(self._contrato(), novedades=(('input_co_reintegro_dev', 120000.0), ('input_co_reintegro_ded', 45000.0)))
        self._falla(self._como(con).action_payslip_done, 'Cuenta de débito')
        reglas['CO_REINTEGRO_DEV'].account_debit = por_pagar
        reglas['CO_REINTEGRO_DED'].account_credit = por_cobrar          # en un descuento, la de crédito descuadraría
        self._falla(self._como(con).action_payslip_done, 'CO_REINTEGRO_DED')
        reglas['CO_REINTEGRO_DED'].write({'account_credit': False, 'account_debit': por_cobrar.id})
        self._como(con).action_payslip_done()
        asiento = con.move_id

        def saldo(movimiento, cuenta):
            return sum(movimiento.line_ids.filtered(lambda l: l.account_id == cuenta).mapped('balance'))
        self.assertAlmostEqual(sum(asiento.line_ids.mapped('balance')), 0.0, delta=0.01)
        self.assertAlmostEqual(saldo(asiento, por_pagar), 120000.0, delta=0.01)
        self.assertAlmostEqual(saldo(asiento, por_cobrar), -45000.0, delta=0.01)
        self.assertAlmostEqual(saldo(asiento, ajuste), saldo(base.move_id, ajuste), delta=0.01)          # nada del reintegro cae en la cuenta de ajuste
        self.assertAlmostEqual(saldo(asiento, self.neto) - saldo(base.move_id, self.neto), -75000.0, delta=0.01)
