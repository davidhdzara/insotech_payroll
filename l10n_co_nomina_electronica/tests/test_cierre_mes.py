# -*- coding: utf-8 -*-
"""Cierre del mes (CC-01, CC-02, CC-03 y Q-43) en la nómina quincenal: lo mensual se completa en el recibo que cierra el mes. SMMLV 2026."""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .test_retefuente_mes import TestRetefuenteMes


@tagged('post_install', '-at_install')
class TestCierreMes(TestRetefuenteMes):

    def _q1(self, contrato, hecho=True, **extra):
        recibo = self._primera(contrato, **extra)
        return self._hecho(recibo) if hecho else recibo

    def test_el_cierre_exige_confirmada_la_quincena_anterior(self):
        contrato = self._contrato(salario=3000000.0)
        contrato.l10n_co_ne_retention_procedure = '2'          # sin retención del mes: la exigencia es la del cierre
        self.env['l10n.co.retefuente.procedure2'].create({'contract_id': contrato.id, 'semester_start': date(2026, 7, 1), 'fixed_percentage': 10.0, 'months_considered': 12})
        self._q1(contrato, hecho=False)
        with self.assertRaisesRegex(UserError, 'sin confirmar'):
            self._segunda(contrato)

    def test_no_se_cancela_la_quincena_que_el_cierre_completo(self):
        contrato = self._contrato(salario=3000000.0)
        primera = self._q1(contrato)
        segunda = self._hecho(self._segunda(contrato))
        self.assertIn(primera, segunda.l10n_co_ne_rete_sumados_ids)
        with self.assertRaisesRegex(UserError, 'lo tuvo en cuenta'):
            primera.action_payslip_cancel()

    # ── CC-02: fondo de solidaridad por mes ──
    def test_fsp_30_millones_quincenal_completa_el_mes_al_cierre(self):
        contrato = self._contrato(salario=30000000.0)
        primera = self._q1(contrato)
        segunda = self._segunda(contrato)
        self.assertAlmostEqual(self._total(primera, 'CO_FSP'), -150000.0, delta=1.0)
        self.assertAlmostEqual(self._total(segunda, 'CO_FSP'), -270000.0, delta=1.0)
        linea = segunda.line_ids.filtered(lambda l: l.code == 'CO_FSP')
        self.assertAlmostEqual(linea.rate, 1.4)

    def test_fsp_que_solo_supera_el_umbral_en_el_mes_y_mensual_igual(self):
        contrato = self._contrato(salario=10000000.0)
        primera = self._q1(contrato)
        segunda = self._segunda(contrato)
        self.assertFalse(primera.line_ids.filtered(lambda l: l.code == 'CO_FSP'))
        self.assertAlmostEqual(self._total(segunda, 'CO_FSP'), -100000.0, delta=1.0)
        mensual = self._recibo(self._contrato(salario=30000000.0, periodicidad='monthly'), date(2026, 9, 1), date(2026, 9, 30))
        self.assertAlmostEqual(self._total(mensual, 'CO_FSP'), -420000.0, delta=1.0)

    # ── CC-03: exoneración 114-1 que el mes pierde ──
    def test_el_variable_que_pasa_el_mes_de_10_smmlv_cobra_los_aportes_de_las_dos_quincenas(self):
        self.company.l10n_co_ne_exoneration_1607 = True
        contrato = self._contrato(salario=12000000.0)
        primera = self._q1(contrato)
        self.assertEqual([self._total(primera, c) for c in ('CO_SALUD_CIA', 'CO_SENA_CIA', 'CO_ICBF_CIA')], [0.0, 0.0, 0.0])
        segunda = self._segunda(contrato, novedades=[('CO_COMISIONES', 8000000.0)])
        for codigo, valor in (('CO_SALUD_CIA', 1700000.0), ('CO_SENA_CIA', 400000.0), ('CO_ICBF_CIA', 600000.0)):
            self.assertAlmostEqual(self._total(segunda, codigo), valor, delta=2.0, msg=codigo)

    def test_exonerado_todo_el_mes_no_aporta_y_no_exonerado_no_repite(self):
        self.company.l10n_co_ne_exoneration_1607 = True
        bajo = self._contrato(salario=3000000.0)
        self._q1(bajo)
        self.assertFalse(self._segunda(bajo).line_ids.filtered(lambda l: l.code in ('CO_SALUD_CIA', 'CO_SENA_CIA', 'CO_ICBF_CIA') and l.total))
        alto = self._contrato(salario=30000000.0)
        primera = self._q1(alto)
        segunda = self._segunda(alto)
        for codigo in ('CO_SALUD_CIA', 'CO_SENA_CIA', 'CO_ICBF_CIA'):
            self.assertAlmostEqual(self._total(segunda, codigo), self._total(primera, codigo), delta=1.0, msg=codigo)

    # ── CC-01: descuentos mensuales del contrato ──
    def test_el_sindicato_de_50000_se_descuenta_en_dos_mitades_y_el_mensual_completo(self):
        contrato = self._contrato(salario=3000000.0, l10n_co_ne_sindicato=50000.0, l10n_co_ne_sindicato_partner_id=self.entidad.id)
        primera = self._q1(contrato)
        self.assertAlmostEqual(self._total(primera, 'CO_SINDICATO'), -25000.0)
        self.assertAlmostEqual(self._total(self._segunda(contrato), 'CO_SINDICATO'), -25000.0)
        mensual = self._contrato(salario=3000000.0, periodicidad='monthly', l10n_co_ne_sindicato=50000.0, l10n_co_ne_sindicato_partner_id=self.entidad.id)
        self.assertAlmostEqual(self._total(self._recibo(mensual, date(2026, 9, 1), date(2026, 9, 30)), 'CO_SINDICATO'), -50000.0)

    def test_la_novedad_cuenta_contra_el_mes(self):
        for novedad, resto in ((40000.0, -10000.0), (60000.0, 0.0)):
            with self.subTest(novedad=novedad):
                contrato = self._contrato(salario=3000000.0, l10n_co_ne_cooperativa=50000.0, l10n_co_ne_cooperativa_partner_id=self.entidad.id)
                primera = self._q1(contrato, novedades=[('CO_COOPERATIVA', novedad)])
                self.assertAlmostEqual(self._total(primera, 'CO_COOPERATIVA'), -novedad)
                self.assertAlmostEqual(self._total(self._segunda(contrato), 'CO_COOPERATIVA'), resto)

    def test_la_liquidacion_avisa_lo_pendiente_y_no_lo_cobra(self):
        contrato = self._contrato(salario=3000000.0, l10n_co_ne_sindicato=50000.0, l10n_co_ne_sindicato_partner_id=self.entidad.id)
        self._q1(contrato)
        liquidacion = self._recibo(contrato, date(2026, 1, 1), date(2026, 9, 30), estructura=self.liquidacion, calculado=False)
        textos = ' '.join(liquidacion._ne_textos_cierre_mes())
        self.assertIn('no cobra los descuentos mensuales', textos)
        self.assertIn('25', textos)

    # ── Q-43: un descuento con la cuenta solo en el crédito ──
    def test_un_descuento_con_solo_cuenta_de_credito_no_se_confirma(self):
        pasivo = self.env['account.account'].create({'code': '237996', 'name': 'Salud por pagar Q43', 'account_type': 'liability_current', 'company_ids': [(6, 0, [self.company.id])]})
        regla = self.general.rule_ids.filtered(lambda r: r.code == 'CO_SALUD_EMP')
        recibo = self._primera(self._contrato(salario=3000000.0))
        recibo._ne_validar_cuentas_de_descuentos()          # sin cuentas: nada que exigir
        regla.with_company(self.company).write({'account_debit': False, 'account_credit': pasivo.id})
        with self.assertRaisesRegex(UserError, 'solo en «Cuenta de crédito»'):
            recibo._ne_validar_cuentas_de_descuentos()
        regla.with_company(self.company).write({'account_debit': pasivo.id, 'account_credit': False})
        recibo._ne_validar_cuentas_de_descuentos()

    # ── libranza: la cuota es por pago (campo nativo); solo se avisa ──
    def test_la_libranza_avisa_que_la_cuota_va_en_cada_pago_solo_si_hay_varios_al_mes(self):
        tipo = self.env.ref('l10n_co_nomina_electronica.input_l10n_co_libranza')
        for periodicidad, avisa in (('semi-monthly', True), ('weekly', True), ('monthly', False)):
            with self.subTest(periodicidad=periodicidad):
                contrato = self._contrato(salario=3000000.0, periodicidad=periodicidad)
                asignacion = self.env['hr.salary.attachment'].create({
                    'employee_ids': [(6, 0, contrato.employee_id.ids)], 'company_id': self.company.id, 'description': 'Libranza aviso', 'other_input_type_id': tipo.id,
                    'monthly_amount': 300000.0, 'no_end_date': True, 'date_start': date(2026, 9, 1), 'l10n_co_partner_id': self.entidad.id})
                self.assertEqual(contrato.employee_id.contract_id, contrato, 'Premisa: el contrato vigente de la ficha')
                texto = asignacion.l10n_co_aviso_cuota or ''
                self.assertEqual('en cada pago' in texto, avisa, texto)
                if avisa:
                    self.assertIn(contrato.employee_id.name, texto)

