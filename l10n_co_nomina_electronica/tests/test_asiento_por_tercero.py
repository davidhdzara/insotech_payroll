# -*- coding: utf-8 -*-
"""Q-45: tercero en TODAS las líneas del asiento de nómina. Empleado en lo que se le paga o se le provisiona y en su neto;
entidad en los aportes (gasto y por pagar). Con cuentas de débito y de crédito, cada lado tiene su tercero en la regla. Se arman
recibos calculados de verdad sobre la estructura general, con cuentas creadas aquí, y se revisan las líneas que arma el nativo."""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

MODULO = 'l10n_co_nomina_electronica'
DEVENGOS = ('CO_BASICO', 'CO_AUX_TRANS')
DEDUCCIONES = ('CO_SALUD_EMP', 'CO_PENSION_EMP')
APORTES = ('CO_SALUD_CIA', 'CO_PENSION_CIA', 'CO_ARL_CIA', 'CO_CCF_CIA')
PROVISIONES = ('CO_PROV_PRIMA', 'CO_PROV_CESANTIAS', 'CO_PROV_INT_CES', 'CO_PROV_VACACIONES')


@tagged('post_install', '-at_install')
class TestAsientoPorTercero(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Partner = cls.env['res.partner']
        cls.eps = Partner.create({'name': 'EPS Por Tercero', 'l10n_co_entity_type': 'eps', 'l10n_co_pila_entity_code': 'EPS555'})
        cls.afp = Partner.create({'name': 'AFP Por Tercero', 'l10n_co_entity_type': 'afp', 'l10n_co_pila_entity_code': 'AFP555'})
        cls.ccf = Partner.create({'name': 'CCF Por Tercero', 'l10n_co_entity_type': 'ccf', 'l10n_co_pila_entity_code': 'CCF555'})
        cls.arl = Partner.create({'name': 'ARL Por Tercero', 'l10n_co_entity_type': 'arl', 'l10n_co_pila_entity_code': '14-55'})
        cls.sena = Partner.create({'name': 'SENA Por Tercero'})
        cls.icbf = Partner.create({'name': 'ICBF Por Tercero'})
        cls.company = cls.env['res.company'].create({
            'l10n_co_pila_tipo_aportante': '1', 'l10n_co_pila_forma_presentacion': 'U', 'country_id': cls.env.ref('base.co').id,
            'l10n_co_pila_clase_riesgo': '1', 'l10n_co_ne_febrero_modo': 'real', 'l10n_co_ne_redondeo_dias': 'DOWN',
            'name': 'Compañía Asiento Por Tercero', 'l10n_co_pila_ccf_por_empleado': True, 'l10n_co_pila_arl_id': cls.arl.id,
            'l10n_co_sena_partner_id': cls.sena.id, 'l10n_co_icbf_partner_id': cls.icbf.id})
        cls.env = cls.company.with_company(cls.company).env
        Account = cls.env['account.account']

        def cuenta(code, name, tipo, **extra):
            return Account.create(dict({'code': code, 'name': name, 'account_type': tipo,
                                        'company_ids': [(6, 0, [cls.company.id])]}, **extra))
        cls.gasto = cuenta('510601', 'Gasto de sueldos', 'expense')
        cls.gasto_aportes = cuenta('510602', 'Gasto de aportes', 'expense')
        cls.gasto_prov = cuenta('510603', 'Gasto de provisiones', 'expense')
        cls.aportes_por_pagar = cuenta('238601', 'Aportes por pagar', 'liability_current')
        cls.provision = cuenta('261601', 'Provisiones', 'liability_current')
        cls.neto = cuenta('250601', 'Salarios por pagar', 'liability_payable', reconcile=True)
        cls.structure = cls.env.ref('%s.hr_payroll_structure_co_nomina' % MODULO)
        cls.structure_type = cls.env['hr.payroll.structure.type'].create({
            'name': 'Prueba Asiento Por Tercero', 'country_id': cls.env.ref('base.co').id})
        cls.reglas = {r.code: r for r in cls.structure.rule_ids}
        for codigo in DEVENGOS:
            cls.reglas[codigo].write({'account_debit': cls.gasto.id, 'account_credit': False})
        for codigo in DEDUCCIONES:
            cls.reglas[codigo].write({'account_debit': cls.aportes_por_pagar.id, 'account_credit': False})
        for codigo in APORTES:
            cls.reglas[codigo].write({'account_debit': cls.gasto_aportes.id, 'account_credit': cls.aportes_por_pagar.id})
        for codigo in PROVISIONES:
            cls.reglas[codigo].write({'account_debit': cls.gasto_prov.id, 'account_credit': cls.provision.id})
        cls.reglas['NET'].write({'account_debit': False, 'account_credit': cls.neto.id})

    def _recibo(self, nombre):
        empleado = self.env['hr.employee'].create({
            'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00', 'name': nombre, 'company_id': self.company.id,
            'l10n_co_ne_payment_method': '10', 'l10n_co_pila_eps_id': self.eps.id, 'l10n_co_pila_afp_id': self.afp.id,
            'l10n_co_pila_ccf_id': self.ccf.id})
        contrato = self.env['hr.contract'].create({
            'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01', 'l10n_co_pila_subtipo_cotizante': '00',
            'name': 'Contrato %s' % nombre, 'employee_id': empleado.id, 'company_id': self.company.id,
            'structure_type_id': self.structure_type.id, 'wage': 2000000.0, 'date_start': date(2024, 1, 1), 'state': 'open'})
        recibo = self.env['hr.payslip'].create({
            'name': 'Recibo %s' % nombre, 'employee_id': empleado.id, 'contract_id': contrato.id, 'company_id': self.company.id,
            'struct_id': self.structure.id, 'date_from': date(2026, 3, 1), 'date_to': date(2026, 3, 31)})
        recibo.compute_sheet()
        return recibo

    def _de(self, entradas, codigo, cuenta):
        return [e for e in entradas if e['name'] == self.reglas[codigo].name and e['account_id'] == cuenta.id]

    def _valor(self, recibo, codigo):
        return abs(sum(recibo.line_ids.filtered(lambda l: l.code == codigo).mapped('total')))

    # ── el tercero de cada línea ─────────────────────────────────────
    def test_cada_linea_lleva_su_tercero_y_los_importes_son_los_de_la_hoja(self):
        recibo = self._recibo('Por Tercero Uno')
        empleado = recibo.employee_id.work_contact_id
        entradas = recibo._prepare_slip_lines(recibo.date_to, [])
        self.assertEqual([e['name'] for e in entradas if not e.get('partner_id')], [], 'Ninguna línea sale sin tercero')
        self.assertFalse([e for e in entradas if '_ne_reparto' in e])
        esperadas = [(codigo, self.gasto, empleado) for codigo in DEVENGOS]
        esperadas += [('CO_SALUD_EMP', self.aportes_por_pagar, self.eps), ('CO_PENSION_EMP', self.aportes_por_pagar, self.afp)]
        for codigo, entidad in zip(APORTES, (self.eps, self.afp, self.arl, self.ccf)):
            if self._valor(recibo, codigo):          # la exoneración puede dejar algún aporte en cero
                esperadas += [(codigo, self.gasto_aportes, entidad), (codigo, self.aportes_por_pagar, entidad)]
        for codigo in PROVISIONES:
            esperadas += [(codigo, self.gasto_prov, empleado), (codigo, self.provision, empleado)]
        for codigo, cuenta, tercero in esperadas:
            with self.subTest(regla=codigo, cuenta=cuenta.code):
                lineas = self._de(entradas, codigo, cuenta)
                self.assertEqual(len(lineas), 1)
                self.assertEqual(lineas[0]['partner_id'], tercero.id)
                self.assertAlmostEqual(lineas[0]['debit'] + lineas[0]['credit'], self._valor(recibo, codigo), places=2)
        neto = [e for e in entradas if e['account_id'] == self.neto.id]
        self.assertEqual([e['partner_id'] for e in neto], [empleado.id])
        self.assertGreater(len([c for c in APORTES if self._valor(recibo, c)]), 1, 'Premisa: hay aportes patronales')

    def test_el_tercero_de_la_cuenta_debito_se_cambia_en_la_regla(self):
        self.reglas['CO_ARL_CIA'].l10n_co_tercero_origen_debito = False
        self.reglas['CO_CCF_CIA'].l10n_co_tercero_origen_debito = 'employee'
        recibo = self._recibo('Por Tercero Dos')
        entradas = recibo._prepare_slip_lines(recibo.date_to, [])
        self.assertFalse(self._de(entradas, 'CO_ARL_CIA', self.gasto_aportes)[0]['partner_id'])
        self.assertEqual(self._de(entradas, 'CO_ARL_CIA', self.aportes_por_pagar)[0]['partner_id'], self.arl.id)
        self.assertEqual(self._de(entradas, 'CO_CCF_CIA', self.gasto_aportes)[0]['partner_id'], recibo.employee_id.work_contact_id.id)
        self.assertEqual(self._de(entradas, 'CO_CCF_CIA', self.aportes_por_pagar)[0]['partner_id'], self.ccf.id)

    def test_agrupando_por_lote_suma_por_entidad_y_separa_por_empleado(self):
        self.company.batch_payroll_move_lines = True
        recibos = self._recibo('Lote Uno') + self._recibo('Lote Dos')
        entradas = []
        for recibo in recibos:          # como el nativo: cada recibo suma sobre lo ya armado del lote
            entradas.extend(recibo._prepare_slip_lines(date(2026, 3, 31), entradas))
        eps = self._de(entradas, 'CO_SALUD_EMP', self.aportes_por_pagar)
        self.assertEqual([e['partner_id'] for e in eps], [self.eps.id])
        self.assertAlmostEqual(eps[0]['credit'], sum(self._valor(r, 'CO_SALUD_EMP') for r in recibos), places=2)
        contactos = set(recibos.employee_id.work_contact_id.ids)
        for codigo, cuenta in (('CO_BASICO', self.gasto), ('CO_PROV_PRIMA', self.provision)):
            lineas = self._de(entradas, codigo, cuenta)
            self.assertEqual(len(lineas), 2)
            self.assertEqual({e['partner_id'] for e in lineas}, contactos)
        neto = [e for e in entradas if e['account_id'] == self.neto.id]
        self.assertEqual(len(neto), 2)
        self.assertEqual({e['partner_id'] for e in neto}, contactos)

    # ── paradas ──────────────────────────────────────────────────────
    def test_sin_contacto_de_trabajo_se_detiene_y_nombra_al_empleado(self):
        recibo = self._recibo('Sin Contacto')
        recibo.employee_id.work_contact_id = False
        with self.assertRaises(UserError) as error:
            recibo._prepare_slip_lines(recibo.date_to, [])
        self.assertIn('Sin Contacto', str(error.exception))
        self.assertIn('contacto de trabajo', str(error.exception))

    def test_otra_regla_no_puede_usar_la_cuenta_del_neto(self):
        self.reglas['CO_BASICO'].write({'account_credit': self.neto.id})
        recibo = self._recibo('Cuenta Del Neto')
        with self.assertRaises(UserError) as error:
            recibo._prepare_slip_lines(recibo.date_to, [])
        self.assertIn('La cuenta del neto', str(error.exception))
        self.assertIn('CO_BASICO', str(error.exception))

    # ── el cargador ──────────────────────────────────────────────────
    def test_toda_regla_del_modulo_tiene_los_dos_origenes(self):
        datos = self.env['ir.model.data'].sudo().search([('module', '=', MODULO), ('model', '=', 'hr.salary.rule')])
        reglas = self.env['hr.salary.rule'].with_context(active_test=False).browse(datos.mapped('res_id')).exists()
        sin_apunte = reglas.filtered(lambda r: r.code == 'CO_BRUTO' or (r.category_id.get_external_id()[r.category_id.id] or '').endswith('acumuladores_internos'))
        faltan = (reglas - sin_apunte).filtered(lambda r: not r.l10n_co_tercero_origen or not r.l10n_co_tercero_origen_debito)
        self.assertEqual(sorted(set(faltan.mapped('code'))), [])
        self.assertGreater(len(reglas - sin_apunte), 80, 'Premisa: se revisaron las reglas del módulo')

    def test_el_cargador_no_pisa_lo_configurado(self):
        regla = self.reglas['CO_ARL_CIA']
        regla.write({'l10n_co_tercero_origen': 'company_dian', 'l10n_co_tercero_origen_debito': 'employee'})
        otra = self.reglas['CO_CCF_CIA']
        otra.l10n_co_tercero_origen_debito = False
        self.env['hr.salary.rule']._l10n_co_cargar_origen_tercero()
        self.assertEqual((regla.l10n_co_tercero_origen, regla.l10n_co_tercero_origen_debito), ('company_dian', 'employee'))
        self.assertEqual(otra.l10n_co_tercero_origen_debito, 'employee_ccf')
