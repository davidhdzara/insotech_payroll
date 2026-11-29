# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""«Reintegro» (porte a v19 de v18 .341, Q-96): entra al neto, a los totales y al asiento; no toca ninguna otra línea (IBC, retención, aportes, provisiones)."""

from datetime import date

from lxml import etree

from odoo.exceptions import UserError
from odoo.tests.common import tagged
from odoo.tools import file_path

from .test_retefuente_mes import PREFIJO, MontajeRetencionMes

_AMBOS = (('CO_REINTEGRO_DEV', 120000.0), ('CO_REINTEGRO_DED', 45000.0))
_PROPIAS = ('CO_REINTEGRO_DEV', 'CO_REINTEGRO_DED', 'CO_BRUTO', 'CO_NETO', 'CO_LIQ_NETO', 'NET', 'GROSS')


@tagged('post_install', '-at_install')
class TestReintegro(MontajeRetencionMes):

    def _mensual(self, novedades=()):
        return self._recibo(self._contrato(periodicidad='monthly'), date(2026, 9, 1), date(2026, 9, 30), novedades=novedades)

    def _liquidado(self, novedades=()):
        contrato = self._contrato(periodicidad='monthly')
        return self._recibo(contrato, contrato.contract_date_start, date(2026, 9, 30), estructura=self.liquidacion, novedades=novedades)

    def _otras_lineas(self, recibo):
        return {l.code: round(l.total, 2) for l in recibo.line_ids if l.code not in _PROPIAS}

    def test_el_reintegro_no_cambia_ninguna_otra_linea_y_entra_en_neto_y_totales(self):
        base = self._mensual()
        con = self._mensual(_AMBOS)
        self.assertEqual((self._total(con, 'CO_REINTEGRO_DEV'), self._total(con, 'CO_REINTEGRO_DED')), (120000.0, -45000.0))
        self.assertTrue(self._total(base, 'CO_RETEFUENTE') and self._total(base, 'CO_IBC_SP'), 'Premisa: hay retención e IBC que comparar')
        self.assertEqual(self._otras_lineas(con), self._otras_lineas(base))          # IBC, 40 %, parafiscales, retención y su base, aportes y provisiones: idénticos
        for codigo, diferencia in (('CO_BRUTO', 120000.0), ('CO_NETO', 75000.0)):
            self.assertAlmostEqual(self._total(con, codigo) - self._total(base, codigo), diferencia, delta=0.01, msg=codigo)
        for campo, diferencia in (('gross_wage', 120000.0), ('net_wage', 75000.0), ('l10n_co_total_devengado', 120000.0)):
            self.assertAlmostEqual(con[campo] - base[campo], diferencia, delta=0.01, msg=campo)

    def test_en_la_liquidacion_tambien_entra_al_neto(self):
        base = self._liquidado()
        con = self._liquidado(_AMBOS)
        self.assertEqual(self._otras_lineas(con), self._otras_lineas(base))
        self.assertAlmostEqual(self._total(con, 'CO_LIQ_NETO') - self._total(base, 'CO_LIQ_NETO'), 75000.0, delta=0.01)

    def test_la_categoria_trae_su_pais_y_la_actualizacion_no_depende_de_la_compania_que_actualiza(self):
        """Una categoría sin país toma el de la compañía del entorno y el nativo rechaza en ella reglas de otro país: el ``-u`` fallaría si lo corre una compañía no colombiana."""
        colombia, mexico = self.env.ref('base.co'), self.env.ref('base.mx')
        self.assertEqual(self.env.ref(PREFIJO + 'hr_salary_rule_category_reintegros').country_id, colombia)
        datos = etree.parse(file_path('l10n_co_nomina_electronica/data/l10n_co_reintegro_data.xml'))
        categorias = datos.findall('.//record[@model="hr.salary.rule.category"]')
        self.assertTrue(categorias)
        for registro in categorias:
            self.assertEqual(registro.find('field[@name="country_id"]').get('ref'), 'base.co', registro.get('id'))
        otra = self.env['res.company'].create({'name': 'Compañía de Otro País Reintegro', 'country_id': mexico.id})
        sin_pais = self.env['hr.salary.rule.category'].with_company(otra).create({'name': 'Sin país', 'code': 'PRUEBA_PAIS'})
        self.assertEqual(sin_pais.country_id, mexico, 'Premisa: sin declararlo, el país sale de la compañía de quien carga')

    def test_las_reglas_van_despues_de_los_devengados_y_sin_cuentas(self):
        bruto = self.env.ref(PREFIJO + 'hr_salary_rule_co_bruto')
        self.assertEqual(bruto.sequence, 195)
        for estructura in (self.general, self.liquidacion):
            reglas = estructura.rule_ids.filtered(lambda r: r.code in ('CO_REINTEGRO_DEV', 'CO_REINTEGRO_DED'))
            self.assertEqual((sorted(reglas.mapped('code')), set(reglas.mapped('sequence'))), (['CO_REINTEGRO_DED', 'CO_REINTEGRO_DEV'], {190}))
            self.assertFalse(reglas.with_company(self.company).account_debit | reglas.with_company(self.company).account_credit)

    def test_sin_cuenta_de_debito_no_se_contabiliza_y_con_ella_cada_valor_va_a_su_cuenta(self):
        def cuenta(code, tipo):
            return self.env['account.account'].create({'code': code, 'name': 'Reintegro %s' % code, 'account_type': tipo, 'company_ids': [(6, 0, [self.company.id])]})
        gasto, por_pagar, por_cobrar = cuenta('510507', 'expense'), cuenta('519560', 'expense'), cuenta('136560', 'asset_current')
        reglas = {r.code: r.with_company(self.company) for r in self.general.rule_ids if r.code in ('CO_BASICO', 'CO_REINTEGRO_DEV', 'CO_REINTEGRO_DED')}
        recibo = self._mensual(_AMBOS)
        recibo._ne_validar_cuentas_reintegro()          # la estructura no contabiliza: no se mira
        reglas['CO_BASICO'].account_debit = gasto
        with self.assertRaises(UserError) as error:
            recibo._ne_validar_cuentas_reintegro()
        for texto in ('Cuenta de débito', 'CO_REINTEGRO_DEV', 'CO_REINTEGRO_DED'):
            self.assertIn(texto, error.exception.args[0])
        reglas['CO_REINTEGRO_DEV'].account_debit = por_pagar
        reglas['CO_REINTEGRO_DED'].account_credit = por_cobrar          # en un descuento, la de crédito descuadraría
        with self.assertRaises(UserError) as error:
            recibo._ne_validar_cuentas_reintegro()
        self.assertIn('CO_REINTEGRO_DED', error.exception.args[0])
        self.assertNotIn('CO_REINTEGRO_DEV)', error.exception.args[0])
        reglas['CO_REINTEGRO_DED'].write({'account_credit': False, 'account_debit': por_cobrar.id})
        recibo._ne_validar_cuentas_reintegro()
        entradas = recibo._prepare_slip_lines(recibo.date_to, [])

        def saldo(cual):
            return sum(e['debit'] - e['credit'] for e in entradas if e['account_id'] == cual.id)
        self.assertAlmostEqual(saldo(por_pagar), 120000.0, delta=0.01)
        self.assertAlmostEqual(saldo(por_cobrar), -45000.0, delta=0.01)
