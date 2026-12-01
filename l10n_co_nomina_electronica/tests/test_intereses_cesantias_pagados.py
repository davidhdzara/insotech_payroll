# -*- coding: utf-8 -*-
"""Intereses de cesantías ya pagados en el año (nómina ``CO_INT_CES`` o fuera del sistema): el recibo anual y la liquidación pagan solo el saldo (Ley 52/1975: son los del año; pagarlos dos veces no es debido).

Sueldo 4.000.000 sin auxilio, año comercial: cada mes provisiona 40.000 de intereses; el año causa 480.000 y al 30 de junio (180 días: cesantías 2.000.000) se causan 120.000.

Porte a v19 (v18 .368): el contrato es la versión, los estados son ``validated``/``paid`` y el reembolso es el de ``common_reembolso``. NO EJECUTADAS en Odoo en v19."""

import calendar
from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import tagged
from odoo.tools.misc import format_date

from ..services import documento_merge
from . import test_cesantias_anuales
from .common_reembolso import reembolsar

_PAGO, _ANTERIORES, _EXTERNO = 'CO_INT_CES', 'CO_INT_CES_ANT', 'CO_INT_CES_PAG_EXT'


@tagged('post_install', '-at_install')
class TestInteresesCesantiasPagados(test_cesantias_anuales.MontajeCesantiasAnuales):

    def _nomina(self, contrato, mes, novedad=None, valor=0.0, hecho=True):
        recibo = self._recibo(contrato, date(2026, mes, 1), date(2026, mes, calendar.monthrange(2026, mes)[1]), novedades=[(novedad, valor)] if novedad else [])
        return self._hecho(recibo) if hecho else recibo

    def _anio(self, contrato, pagos=0.0, meses_con_pago=range(1, 13)):
        return [self._nomina(contrato, mes, _PAGO if pagos and mes in meses_con_pago else None, pagos) for mes in range(1, 13)]

    def _liquidacion(self, contrato, **extra):
        return self._recibo(contrato, date(2026, 1, 1), date(2026, 6, 30), estructura=self.liquidacion, **extra)

    def _saldo(self, recibo, intereses, ajuste):
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_INT'), intereses, delta=1.0)
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_INT_AJUSTE'), ajuste, delta=1.0)
        self.assertAlmostEqual(recibo.net_wage, intereses, delta=1.0)

    # ── recibo anual ──
    def test_pagados_todos_cada_mes_el_anual_no_los_vuelve_a_pagar(self):
        contrato = self._trabajador()
        meses = self._anio(contrato, 40000.0)
        anual = self._cesantias(contrato)
        self._saldo(anual, 0.0, 0.0)
        aviso = self._aviso(anual)
        self.assertIn('ya pagados en el año', aviso)
        self.assertIn(meses[0]._ne_referencia(), aviso)
        self.assertNotIn('de más', aviso)
        self.assertIn('Intereses ya pagados en el año (se restan)', anual.l10n_co_calculo_ids.mapped('name'))
        self._hecho(anual)
        self.assertNotIn(anual, self.env['hr.payslip']._ne_cesantias_por_atender(date(2027, 1, 15))[0], 'Sin saldo no queda interés por pagar')

    def test_el_aviso_dice_el_plazo_y_se_apaga_al_pagarlos_como_anios_anteriores(self):
        contrato = self._trabajador()
        self._anio(contrato)
        anual = self._hecho(self._cesantias(contrato))
        Recibo = self.env['hr.payslip']
        interes = self._total(anual, 'CO_CES_INT')
        self.assertIn(anual, Recibo._ne_cesantias_por_atender(date(2027, 1, 15))[0])
        a_tiempo, vencido = (Recibo._ne_titulo_plazo_intereses(anual, hoy) for hoy in (date(2027, 1, 31), date(2027, 2, 1)))
        self.assertIn(format_date(self.env, date(2027, 1, 31)), a_tiempo)
        self.assertNotIn('VENCIDOS', a_tiempo)
        self.assertIn('VENCIDOS', vencido)
        self.env['l10n.co.retefuente.uvt'].create({'year': '2027', 'company_id': self.company.id, 'procedure': '1'})
        self._pago_de_anios_anteriores(contrato, 1, interes - 1000.0)
        self.assertIn(anual, Recibo._ne_cesantias_por_atender(date(2027, 1, 20))[0], 'Con saldo sigue avisando')
        segundo = self._pago_de_anios_anteriores(contrato, 2, 1000.0)
        self.assertNotIn(anual, Recibo._ne_cesantias_por_atender(date(2027, 2, 28))[0])
        segundo.action_payslip_cancel()
        self.assertIn(anual, Recibo._ne_cesantias_por_atender(date(2027, 2, 28))[0])

    def _pago_de_anios_anteriores(self, contrato, mes, valor):
        recibo = self._recibo(contrato, date(2027, mes, 1), date(2027, mes, calendar.monthrange(2027, mes)[1]), novedades=[('CO_INT_CES_ANT', valor)])
        return self._hecho(recibo)

    def test_pagada_una_parte_el_anual_paga_el_saldo(self):
        contrato = self._trabajador()
        self._anio(contrato, 40000.0, range(1, 7))
        self._saldo(self._cesantias(contrato), 240000.0, 0.0)

    def test_pagado_de_mas_no_se_descuenta_y_se_avisa(self):
        contrato = self._trabajador()
        self._anio(contrato, 50000.0)
        anual = self._cesantias(contrato)
        self._saldo(anual, 0.0, 120000.0)
        self.assertIn('de más', self._aviso(anual))
        self.assertIn('artículo 149', self._aviso(anual))

    def test_lo_pagado_fuera_del_sistema_tambien_se_resta_y_no_es_negativo(self):
        contrato = self._trabajador()
        self._anio(contrato, 40000.0, range(1, 4))
        anual = self._cesantias(contrato, novedades=[(_EXTERNO, 100000.0)])
        self._saldo(anual, 260000.0, 0.0)
        self.assertIn('fuera del sistema', self._aviso(anual))
        with self.assertRaisesRegex(UserError, 'no puede ser negativa'):
            self._cesantias(contrato, novedades=[(_EXTERNO, -1.0)])

    def test_los_de_anios_anteriores_no_se_restan_y_van_a_la_nomina_electronica(self):
        contrato = self._trabajador()
        enero = self._nomina(contrato, 1, _ANTERIORES, 300000.0)
        self.assertEqual((self._total(enero, _ANTERIORES), self._total(enero, _PAGO)), (300000.0, 0.0))
        self.assertEqual(enero._map_salary_rules_to_xml()[0]['Cesantias']['PagoIntereses'], '300000.00')
        for mes in range(2, 13):
            self._nomina(contrato, mes)
        anual = self._cesantias(contrato)
        self._saldo(anual, 480000.0, 0.0)
        self.assertNotIn('ya pagados', self._aviso(anual))

    def test_un_pago_reembolsado_no_se_resta(self):
        contrato = self._trabajador()
        meses = self._anio(contrato, 40000.0, (3,))
        reembolsar(meses[2])
        self.assertEqual(self._cesantias(contrato)._ne_intereses_pagados(), 0.0)

    def test_un_pago_confirmado_despues_de_calcular_exige_recalcular(self):
        contrato = self._trabajador()
        for mes in range(1, 12):
            self._nomina(contrato, mes)
        diciembre = self._nomina(contrato, 12, _PAGO, 40000.0, hecho=False)
        anual = self._cesantias(contrato)
        antes, sin_pago = anual._ne_huella_calculo(), anual._ne_cesantias_huella()
        self._hecho(diciembre)
        self.assertEqual(anual._ne_cesantias_huella()[len(sin_pago):], [40000.0], 'Lo pagado entra en la huella, aparte de lo provisionado')
        self.assertNotEqual(anual._ne_huella_calculo(), antes)

    # ── el documento electrónico del mes ──
    def _cesantias_del_mes(self, *recibos):
        return documento_merge.fusionar_devengados([{'devengados': r._map_salary_rules_to_xml()[0]} for r in recibos])['Cesantias']

    def test_el_anual_sin_saldo_se_fusiona_con_la_nomina_que_pago_los_intereses(self):
        contrato = self._trabajador()
        meses = self._anio(contrato, 40000.0)
        anual = self._cesantias(contrato)
        solo = anual._map_salary_rules_to_xml()[0]['Cesantias']
        self.assertEqual((solo['Porcentaje'], solo['PagoIntereses']), ('0.00', '0.00'))
        for recibos in ((meses[11], anual), (anual, meses[11])):
            nodo = self._cesantias_del_mes(*recibos)
            self.assertEqual((nodo['Porcentaje'], nodo['PagoIntereses']), ('12.00', '40000.00'))
            self.assertEqual(nodo['Pago'], solo['Pago'])

    def test_la_liquidacion_sin_saldo_se_fusiona_con_la_nomina_que_pago_los_intereses(self):
        contrato = self._trabajador(date_start=date(2026, 1, 1))
        meses = [self._nomina(contrato, mes, _PAGO, 40000.0) for mes in range(1, 7)]
        liquidacion = self._liquidacion(contrato)
        self.assertEqual(self._total(liquidacion, 'CO_LIQ_INT_CES'), 0.0)
        nodo = self._cesantias_del_mes(meses[5], liquidacion)
        self.assertEqual((nodo['Porcentaje'], nodo['PagoIntereses']), ('12.00', '40000.00'))

    def test_en_un_retiro_a_mitad_de_mes_se_resta_lo_pagado_en_la_nomina_de_ese_mes(self):
        contrato = self._trabajador(date_start=date(2026, 1, 1))
        self._nomina(contrato, 6, _PAGO, 40000.0)
        liquidacion = self._recibo(contrato, date(2026, 1, 1), date(2026, 6, 15), estructura=self.liquidacion, calculado=False)
        self.assertEqual(liquidacion._ne_intereses_pagados(), 40000.0)

    def test_el_pago_de_anios_anteriores_necesita_su_cuenta(self):
        contrato = self._trabajador()
        recibo = self._nomina(contrato, 1, _ANTERIORES, 300000.0, hecho=False)
        recibo._ne_validar_cuenta_intereses_pagados()          # la estructura no contabiliza
        cuentas = self._cuentas()[0]
        reglas = {r.code: r for r in self.general.rule_ids}
        reglas['CO_PROV_INT_CES'].write({'account_debit': cuentas['gasto'].id, 'account_credit': cuentas['prov_int'].id})
        with self.assertRaisesRegex(UserError, 'Cuenta de débito'):
            recibo.action_payslip_done()
        reglas[_ANTERIORES].account_debit = cuentas['prov_int']
        recibo._ne_validar_cuenta_intereses_pagados()

    # ── liquidación ──
    def test_la_liquidacion_paga_el_saldo(self):
        contrato = self._trabajador(date_start=date(2026, 1, 1))
        for mes in range(1, 6):
            self._nomina(contrato, mes, _PAGO if mes <= 2 else None, 40000.0)
        liquidacion = self._liquidacion(contrato)
        self.assertAlmostEqual(self._total(liquidacion, 'CO_LIQ_INT_CES'), 40000.0, delta=1.0)
        self.assertEqual(liquidacion.line_ids.filtered(lambda l: l.code == 'CO_LIQ_INT_CES').quantity, 180.0)
        self.assertIn('ya pagados en el año', self._aviso(liquidacion))
        liquidacion.action_payslip_cancel()          # otro recibo sin confirmar del mes detendría el cálculo del siguiente
        con_externo = self._liquidacion(contrato, novedades=[(_EXTERNO, 40000.0)])
        self.assertAlmostEqual(self._total(con_externo, 'CO_LIQ_INT_CES'), 0.0, delta=0.01)

    def test_la_liquidacion_con_mas_pagado_que_causado_queda_en_cero_y_avisa(self):
        contrato = self._trabajador(date_start=date(2026, 1, 1))
        for mes in range(1, 6):
            self._nomina(contrato, mes, _PAGO, 40000.0)
        liquidacion = self._liquidacion(contrato)
        self.assertEqual(self._total(liquidacion, 'CO_LIQ_INT_CES'), 0.0)
        self.assertIn('de más', self._aviso(liquidacion))

    # ── asiento ──
    def test_el_pago_en_la_nomina_debe_descargar_la_provision(self):
        contrato = self._trabajador()
        recibo = self._nomina(contrato, 1, _PAGO, 40000.0, hecho=False)
        cuentas = self._cuentas()[0]
        reglas = {r.code: r for r in self.general.rule_ids}
        recibo._ne_validar_cuenta_intereses_pagados()          # la provisión sin cuenta: nada que descargar
        reglas['CO_PROV_INT_CES'].write({'account_debit': cuentas['gasto'].id, 'account_credit': cuentas['prov_int'].id})
        for debito, credito in ((False, False), (cuentas['gasto'], False), (cuentas['prov_int'], cuentas['neto'])):
            reglas[_PAGO].write({'account_debit': debito and debito.id, 'account_credit': credito and credito.id})
            with self.subTest(debito=debito and debito.code, credito=credito and credito.code), self.assertRaises(UserError) as error:
                recibo.action_payslip_done()
            self.assertIn(cuentas['prov_int'].code, str(error.exception))
        reglas[_PAGO].write({'account_debit': cuentas['prov_int'].id, 'account_credit': False})
        recibo._ne_validar_cuenta_intereses_pagados()
