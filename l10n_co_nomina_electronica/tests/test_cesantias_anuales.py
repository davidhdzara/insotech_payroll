# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-78 (porte a v19): cesantías anuales (Ley 50/1990 art. 99; CST art. 253), el mismo método en la liquidación, el aviso del documento de diciembre, el listado para consignar, los avisos de plazo y la parada de la novedad.

Valores a mano con año comercial de 360 días (compañía en «Mes de 30 días») y sueldo 4.000.000 (> 2 SMMLV de 2026: sin auxilio de transporte). Cesantías = base × días / 360; intereses = cesantías × 12 % × días / 360."""

import calendar
from datetime import date

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import tagged
from odoo.tools.safe_eval import safe_eval
from odoo.tools.misc import format_date

from .common_version import confirmar_a_mano, crear_aumento, crear_empleado_con_contrato
from .test_retefuente_mes import INGRESO, MontajeRetencionMes

_SUELDO = 4000000.0
_ANUAL = 'l10n_co_nomina_electronica.hr_payroll_structure_co_cesantias'
_NOVEDAD = 'CO_VAR_PRIMA_CES'
_EXTERNAS = ('CO_CES_PROV_EXT', 'CO_INT_CES_PROV_EXT')


class MontajeCesantiasAnuales(MontajeRetencionMes):
    """Montaje compartido (sin pruebas propias): contratos, meses, recibo anual y cuentas."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company.l10n_co_ne_febrero_modo = '30'
        cls.anual = cls.env.ref(_ANUAL)
        cls.fondo = cls.env['res.partner'].create({'name': 'Fondo de Cesantías Q78', 'l10n_co_entity_type': 'cesantias'})

    # ── montaje ──
    def _contrato(self, salario=12000000.0, periodicidad='monthly', date_start=INGRESO, date_end=None, **extra):
        """La versión del contrato, con su inicio y su fin (v19: ``contract_date_start`` / ``contract_date_end``)."""
        type(self).n += 1
        integral = extra.pop('l10n_co_ne_integral_salary', False)
        _empleado, version = crear_empleado_con_contrato(
            self.env, self.company, salario, date_start, self.tipo, nombre='Empleado Cesantías %s' % self.n, fin=date_end, integral=integral, schedule_pay=periodicidad, **extra)
        return version

    def _aumento(self, contrato, desde, sueldo):
        """v19: un cambio de sueldo es otra versión del mismo contrato."""
        return crear_aumento(self.env, contrato.employee_id, contrato, desde, sueldo)

    def _trabajador(self, salario=_SUELDO, **extra):
        contrato = self._contrato(salario=salario, periodicidad='monthly', **extra)
        contrato.employee_id.l10n_co_fondo_cesantias_id = self.fondo
        return contrato

    def _mes(self, contrato, mes, comision=0.0, hecho=True):
        ultimo = calendar.monthrange(2026, mes)[1]
        desde = max(date(2026, mes, 1), contrato.contract_date_start)
        recibo = self._recibo(contrato, desde, date(2026, mes, ultimo), novedades=[('CO_COMISIONES', comision)] if comision else [])
        return self._hecho(recibo) if hecho else recibo

    def _meses(self, contrato, meses, comision=0.0):
        return [self._mes(contrato, mes, comision=comision) for mes in meses]

    def _cesantias(self, contrato, desde=date(2026, 1, 1), hasta=date(2026, 12, 31), **extra):
        return self._recibo(contrato, max(desde, contrato.contract_date_start), hasta, estructura=self.anual, **extra)

    def _comprobar(self, recibo, cesantias, intereses, dias=360):
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_VALOR'), cesantias, delta=1.0)
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_INT'), intereses, delta=1.0)
        self.assertEqual(recibo.line_ids.filtered(lambda l: l.code in ('CO_CES_VALOR', 'CO_CES_INT')).mapped('quantity'), [float(dias)] * 2)
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_NETO'), self._total(recibo, 'CO_CES_INT'), delta=0.01, msg='El neto son solo los intereses')
        self.assertAlmostEqual(recibo.net_wage, self._total(recibo, 'CO_CES_INT'), delta=0.01)

    def _provisionado(self, contrato, codigo):
        recibos = self.env['hr.payslip'].search([('employee_id', '=', contrato.employee_id.id), ('version_id.contract_date_start', '=', contrato.contract_date_start), ('struct_id', '=', self.general.id), ('state', '=', 'validated')])
        return sum(recibos.line_ids.filtered(lambda l: l.code == codigo).mapped('total'))

    def _aviso(self, recibo):
        recibo.invalidate_recordset(['l10n_co_ne_aviso_variables'])
        return recibo.l10n_co_ne_aviso_variables or ''

    def _cuentas(self):
        def cuenta(codigo, nombre, tipo):
            return self.env['account.account'].create({'code': codigo, 'name': nombre, 'account_type': tipo, 'company_ids': [Command.set(self.company.ids)]})
        cuentas = {
            'prov_ces': cuenta('261005', 'Provisión cesantías', 'liability_current'), 'prov_int': cuenta('261505', 'Provisión intereses', 'liability_current'),
            'fondo': cuenta('237010', 'Cesantías por pagar al fondo', 'liability_current'), 'gasto': cuenta('510530', 'Gasto cesantías', 'expense'),
            'neto': cuenta('250599', 'Intereses por pagar', 'liability_payable')}
        reglas = {r.code: r for r in self.anual.rule_ids}
        reglas['CO_CES_VALOR'].write({'account_debit': cuentas['prov_ces'].id, 'account_credit': cuentas['fondo'].id})
        reglas['CO_CES_INT'].write({'account_debit': cuentas['prov_int'].id})
        reglas['CO_CES_AJUSTE'].write({'account_debit': cuentas['gasto'].id, 'account_credit': cuentas['prov_ces'].id})
        reglas['CO_CES_INT_AJUSTE'].write({'account_debit': cuentas['gasto'].id, 'account_credit': cuentas['prov_int'].id})
        reglas['NET'].write({'account_credit': cuentas['neto'].id})
        return cuentas, reglas


@tagged('post_install', '-at_install')
class TestCesantiasAnuales(MontajeCesantiasAnuales):

    # ── el cálculo ──
    def test_anio_completo_cesantias_intereses_y_neto(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 13))
        recibo = self._cesantias(contrato)
        self._comprobar(recibo, 4000000.0, 480000.0)
        self.assertFalse(self._aviso(recibo))
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_AJUSTE'), 4000000.0 - self._provisionado(contrato, 'CO_PROV_CESANTIAS'), delta=0.01)
        self.assertLess(abs(self._total(recibo, 'CO_CES_AJUSTE')), 1.0, 'Con sueldo fijo la provisión cubre lo liquidado')
        self.assertLess(abs(self._total(recibo, 'CO_CES_INT_AJUSTE')), 1.0)
        desglose = recibo._ne_desglose()
        self.assertAlmostEqual(desglose['consignado'], 4000000.0, delta=1.0)
        self.assertAlmostEqual(desglose['diferencia'], 0.0, delta=0.01)
        colilla = recibo._ne_colilla()
        self.assertAlmostEqual(colilla['consignado'], desglose['consignado'], delta=0.01)
        self.assertEqual(colilla['diferencia'], 0.0)
        self.assertAlmostEqual(colilla['total_devengado'], 4480000.0, delta=1.0)
        self.assertFalse(recibo.line_ids.filtered(lambda l: l.salary_rule_id.l10n_co_ne_dian_concept == 'RetencionFuente'), 'Sin retención')

    def test_con_febrero_en_dias_reales_se_cuentan_358(self):
        self.company.l10n_co_ne_febrero_modo = 'real'
        contrato = self._trabajador()
        self._meses(contrato, range(1, 13))
        recibo = self._cesantias(contrato)
        self._comprobar(recibo, 4000000.0 * 358 / 360, 4000000.0 * 358 / 360 * 0.12 * 358 / 360, dias=358)

    def test_ingreso_a_mitad_de_anio(self):
        contrato = self._trabajador(date_start=date(2026, 7, 1))
        self._meses(contrato, range(7, 13))
        self._comprobar(self._cesantias(contrato), 2000000.0, 120000.0, dias=180)

    def test_con_auxilio_de_transporte(self):
        contrato = self._trabajador(salario=2000000.0)
        self._meses(contrato, range(1, 13))
        base = 2000000.0 + self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_aux_transporte', date(2026, 1, 1))
        self._comprobar(self._cesantias(contrato), base, base * 0.12)

    def test_salario_variable_suma_el_promedio_del_anio(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 13), comision=600000.0)
        recibo = self._cesantias(contrato)
        self._comprobar(recibo, 4600000.0, 552000.0)
        nombres = recibo.l10n_co_calculo_ids.mapped('name')
        for esperado in ('Base de las cesantías (CST, artículo 253)', 'Salario variable promediado para las cesantías', 'Cesantías provisionadas en el año'):
            self.assertIn(esperado, nombres)

    def test_aumento_dentro_de_los_tres_ultimos_meses_promedia_el_sueldo_del_anio(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 11))
        self._meses(self._aumento(contrato, date(2026, 11, 1), 5000000.0), (11, 12))
        recibo = self._cesantias(contrato)
        base = (10 * 4000000.0 + 2 * 5000000.0) / 12
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_VALOR'), base, delta=1.0)
        self.assertTrue(recibo.l10n_co_calculo_ids.filtered(lambda f: (f.name or '').startswith('Salario promedio del último año')))

    def test_aumento_con_tres_meses_estable_usa_el_ultimo_sueldo_y_ajusta_lo_que_falta_de_provision(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 10))
        self._meses(self._aumento(contrato, date(2026, 10, 1), 5000000.0), (10, 11, 12))
        recibo = self._cesantias(contrato)
        self.assertEqual(recibo.version_id, contrato, 'Premisa v19: el recibo anual toma la versión del inicio; el sueldo es el de la vigente el 31 de diciembre')
        self._comprobar(recibo, 5000000.0, 600000.0)
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_AJUSTE'), 750000.0, delta=1.0)          # 5.000.000 - (9 x 4.000.000 + 3 x 5.000.000) / 12
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_INT_AJUSTE'), 90000.0, delta=1.0)

    def test_rebaja_de_sueldo_deja_provision_de_mas_y_el_ajuste_es_negativo(self):
        contrato = self._trabajador(salario=5000000.0)
        self._meses(contrato, range(1, 10))
        self._meses(self._aumento(contrato, date(2026, 10, 1), _SUELDO), (10, 11, 12))
        recibo = self._cesantias(contrato)
        self._comprobar(recibo, 4000000.0, 480000.0)
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_AJUSTE'), -750000.0, delta=1.0)
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_INT_AJUSTE'), -90000.0, delta=1.0)

    def test_meses_sin_recibo_avisan_y_la_compania_puede_exigirlos(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 11))
        recibo = self._cesantias(contrato)
        for mes in (11, 12):
            self.assertIn(format_date(self.env, date(2026, mes, 1), date_format='MMMM yyyy'), self._aviso(recibo))
        self.company.l10n_co_ne_exigir_meses_variable = True
        with self.assertRaisesRegex(UserError, 'exige completos los meses'):
            recibo.action_payslip_done()
        solo_variable = self._cesantias(contrato, novedades=[(_NOVEDAD, 0.0)])
        self.assertIn('provisionado fuera de él', self._aviso(solo_variable))
        self.assertNotIn('le faltan en el sistema', self._aviso(solo_variable))
        completo = self._cesantias(contrato, novedades=[(_NOVEDAD, 0.0)] + [(codigo, 0.0) for codigo in _EXTERNAS])
        self.assertFalse(self._aviso(completo))

    # ── paradas ──
    def test_sin_fondo_de_cesantias_no_calcula_y_nombra_al_empleado(self):
        contrato = self._contrato(salario=_SUELDO, periodicidad='monthly')
        with self.assertRaises(UserError) as error:
            self._cesantias(contrato)
        self.assertIn(contrato.employee_id.name, error.exception.args[0])
        self.assertIn('Fondo de cesantías', error.exception.args[0])

    def test_salario_integral_aprendiz_lectivo_y_contrato_anterior_a_la_ley_50_no_se_liquidan(self):
        smmlv = self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_smmlv', date(2026, 1, 1))
        casos = (
            ('integral', {'salario': 25000000.0, 'l10n_co_ne_integral_salary': True}, 'salario integral'),
            ('lectiva', {'salario': smmlv, 'l10n_co_pila_tipo_cotizante': '19', 'l10n_co_ne_contract_type': '4'}, 'no causa prestaciones'),
            ('anterior', {'date_start': date(1989, 5, 2)}, 'Ley 50 de 1990'))
        for nombre, datos, motivo in casos:
            with self.subTest(caso=nombre):
                contrato = self._contrato(periodicidad='monthly', **datos)          # sin fondo: tampoco se le pide
                recibo = self._cesantias(contrato)
                self.assertFalse(recibo.line_ids.filtered(lambda l: l.code.startswith('CO_CES') and l.code != 'CO_CES_NETO' and l.total))
                self.assertEqual(self._total(recibo, 'CO_CES_NETO'), 0.0)
                self.assertIn(motivo, self._aviso(recibo))
                with self.assertRaisesRegex(UserError, motivo):
                    recibo.action_payslip_done()

    def test_el_periodo_es_el_anio_y_un_contrato_terminado_va_por_liquidacion(self):
        contrato = self._trabajador()
        with self.assertRaisesRegex(UserError, '31 de diciembre'):
            self._cesantias(contrato, hasta=date(2026, 11, 30))
        with self.assertRaisesRegex(UserError, '31 de diciembre'):
            self._cesantias(contrato, desde=date(2025, 12, 1))
        terminado = self._trabajador(date_end=date(2026, 9, 30))
        with self.assertRaisesRegex(UserError, 'liquidación del contrato'):
            self._cesantias(terminado)

    def test_primero_la_nomina_del_anio_y_despues_las_cesantias(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 11))
        pendiente = self._mes(contrato, 11, hecho=False)
        recibo = self._cesantias(contrato)
        with self.assertRaisesRegex(UserError, 'de ese año sin confirmar'):
            recibo.action_payslip_done()
        pendiente.action_payslip_cancel()
        self._hecho(recibo)
        with self.assertRaisesRegex(UserError, 'ya están liquidadas'):
            self._mes(contrato, 12, hecho=False)

    # ── la liquidación: mismo método y sin pagar dos veces ──
    def _liquidacion(self, contrato, retiro):
        return self._recibo(contrato, contrato.contract_date_start, retiro, estructura=self.liquidacion)

    def test_la_liquidacion_usa_la_misma_base(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 6), comision=600000.0)
        liquidacion = self._liquidacion(contrato, date(2026, 6, 30))
        self.assertAlmostEqual(self._total(liquidacion, 'CO_LIQ_CESANTIAS'), 4600000.0 * 180 / 360, delta=1.0)
        self.assertAlmostEqual(self._total(liquidacion, 'CO_LIQ_INT_CES'), 2300000.0 * 0.12 * 180 / 360, delta=1.0)
        self.assertIn('Salario variable promediado para las cesantías', liquidacion.l10n_co_calculo_ids.mapped('name'))

    def test_la_liquidacion_sin_cambios_da_lo_de_siempre(self):
        contrato = self._trabajador(date_start=date(2026, 1, 1))
        self._meses(contrato, range(1, 6))
        liquidacion = self._liquidacion(contrato, date(2026, 6, 30))
        self.assertAlmostEqual(self._total(liquidacion, 'CO_LIQ_CESANTIAS'), 2000000.0, delta=1.0)
        self.assertFalse(liquidacion.l10n_co_calculo_ids.filtered(lambda f: (f.name or '').startswith('Base de las cesantías')))

    def test_la_liquidacion_confirmada_impide_el_recibo_anual_y_viceversa(self):
        retirado = self._trabajador()
        self._meses(retirado, range(1, 6))
        self._hecho(self._liquidacion(retirado, date(2026, 6, 30)))
        with self.assertRaisesRegex(UserError, 'pagó las cesantías del año'):
            self._cesantias(retirado)
        contrato = self._trabajador()
        self._meses(contrato, range(1, 12))
        self._hecho(self._cesantias(contrato))
        with self.assertRaisesRegex(UserError, 'recibo de cesantías anuales confirmado'):
            self._liquidacion(contrato, date(2026, 12, 20))

    # ── fecha de devengo ──
    def test_la_fecha_es_el_31_de_diciembre_con_las_dos_fuentes_y_va_solo_en_su_comprobante(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 12))
        diciembre = self._mes(contrato, 12, hecho=False)
        confirmar_a_mano(diciembre, paid_date=date(2026, 12, 31))
        recibo = self._hecho(self._cesantias(contrato))
        Documento = self.env['l10n.co.ne.documento']
        for fuente in ('recibo', 'contabilidad'):
            with self.subTest(fuente=fuente):
                self.company.l10n_co_ne_fuente_fecha_pago = fuente
                self.assertEqual(recibo._ne_fechas_pago(), [date(2026, 12, 31)])
                self.assertIn(recibo, Documento._ne_recibos_del_mes(self.company, contrato.employee_id, date(2026, 12, 1)))
                self.assertNotIn(recibo, Documento._ne_recibos_del_mes(self.company, contrato.employee_id, date(2027, 1, 1)))
        self.company.l10n_co_ne_fuente_fecha_pago = 'recibo'
        recibo.write({'paid_date': date(2027, 1, 20)})          # el pago real queda aparte
        self.assertEqual(recibo._ne_fechas_pago(), [date(2026, 12, 31)])
        self.assertNotIn(recibo, Documento._ne_recibos_del_mes(self.company, contrato.employee_id, date(2027, 1, 1)))
        self.assertEqual(recibo._ne_grupo_de_pago(), recibo)
        self.assertEqual(diciembre._ne_grupo_de_pago(), diciembre)
        self.assertEqual(len(self.env['hr.payslip']._ne_comprobantes(recibo | diciembre)['grupos']), 2)

    # ── asiento ──
    def _asiento(self, recibo):
        saldos = {}
        for linea in recibo._prepare_slip_lines(recibo.date_to, []):
            debito, credito = saldos.get((linea['account_id'], linea['partner_id']), (0.0, 0.0))
            saldos[(linea['account_id'], linea['partner_id'])] = (debito + linea['debit'], credito + linea['credit'])
        self.assertAlmostEqual(sum(d for d, _c in saldos.values()), sum(c for _d, c in saldos.values()), delta=0.01, msg='El asiento cuadra sin línea de ajuste del diario')
        return saldos

    def _movimiento(self, saldos, cuenta):
        propios = [(socio, valores) for (cuenta_id, socio), valores in saldos.items() if cuenta_id == cuenta.id]
        return sum(v[0] for _s, v in propios), sum(v[1] for _s, v in propios), {s for s, _v in propios}

    def test_asiento_con_provision_de_menos_y_de_mas(self):
        cuentas, reglas = self._cuentas()
        self.assertEqual(reglas['CO_CES_VALOR'].l10n_co_tercero_origen, 'employee_cesantias')
        casos = (('de menos', _SUELDO, 5000000.0, 5000000.0, 750000.0, 90000.0), ('de más', 5000000.0, _SUELDO, 4000000.0, -750000.0, -90000.0))
        for nombre, inicial, final, cesantias, ajuste, ajuste_int in casos:
            with self.subTest(provision=nombre):
                contrato = self._trabajador(salario=inicial)
                self._meses(contrato, range(1, 10))
                self._meses(self._aumento(contrato, date(2026, 10, 1), final), (10, 11, 12))
                recibo = self._cesantias(contrato)
                recibo._ne_validar_cuentas_de_cesantias()
                saldos = self._asiento(recibo)
                intereses = cesantias * 0.12
                debito, credito, socios = self._movimiento(saldos, cuentas['fondo'])
                self.assertAlmostEqual(credito, cesantias, delta=1.0)
                self.assertEqual((debito, socios), (0.0, {self.fondo.id}))
                debito, credito, _socios = self._movimiento(saldos, cuentas['neto'])
                self.assertAlmostEqual(credito - debito, intereses, delta=1.0)
                debito, credito, _socios = self._movimiento(saldos, cuentas['prov_ces'])
                self.assertAlmostEqual(debito - credito, cesantias - ajuste, delta=1.0, msg='La provisión queda consumida por lo provisionado')
                debito, credito, _socios = self._movimiento(saldos, cuentas['prov_int'])
                self.assertAlmostEqual(debito - credito, intereses - ajuste_int, delta=1.0)
                debito, credito, _socios = self._movimiento(saldos, cuentas['gasto'])
                self.assertAlmostEqual(debito - credito, ajuste + ajuste_int, delta=1.0)

    def test_sin_las_cuentas_no_se_contabiliza_a_medias(self):
        cuentas, reglas = self._cuentas()
        contrato = self._trabajador()
        self._meses(contrato, range(1, 13))
        recibo = self._cesantias(contrato)
        for codigo, campo in (('CO_CES_VALOR', 'account_credit'), ('CO_CES_INT', 'account_debit'), ('NET', 'account_credit')):
            with self.subTest(regla=codigo):
                anterior = reglas[codigo][campo]
                reglas[codigo][campo] = False
                with self.assertRaisesRegex(UserError, reglas[codigo].code):
                    recibo._ne_validar_cuentas_de_cesantias()
                reglas[codigo][campo] = anterior
        recibo._ne_validar_cuentas_de_cesantias()

    def test_el_campo_del_empleado_solo_admite_fondos_de_cesantias(self):
        self.assertEqual(self.env['hr.employee']._fields['l10n_co_fondo_cesantias_id'].domain, [('l10n_co_entity_type', '=', 'cesantias')])
        self.assertEqual(sorted(self.anual.input_line_type_ids.mapped('code')), sorted((_NOVEDAD, 'CO_INT_CES_PAG_EXT') + _EXTERNAS))          # .368: intereses pagados fuera del sistema
        self.assertIn(_NOVEDAD, self.liquidacion.input_line_type_ids.mapped('code'))

    # ── la novedad de la nómina general se detiene ──
    def test_la_novedad_cesantias_de_la_nomina_general_se_detiene_y_remite(self):
        contrato = self._trabajador()
        with self.assertRaises(UserError) as error:
            self._recibo(contrato, date(2026, 12, 1), date(2026, 12, 31), novedades=[('CO_CESANTIAS', 4000000.0)])
        for texto in (contrato.employee_id.name, 'Cesantías Anuales', 'liquidación'):
            self.assertIn(texto, error.exception.args[0])
        recibo = self._mes(contrato, 11, hecho=False)
        recibo.with_context(ne_sin_recalculo_hoja=True).write({'input_line_ids': [Command.create({
            'input_type_id': self.env.ref('l10n_co_nomina_electronica.input_co_cesantias').id, 'amount': 1000.0})]})
        with self.assertRaisesRegex(UserError, 'Cesantías Anuales'):
            recibo.action_payslip_done()

    def test_el_contrato_anterior_a_la_ley_50_conserva_la_novedad_y_los_intereses_siguen(self):
        antiguo = self._contrato(salario=_SUELDO, periodicidad='monthly', date_start=date(1989, 5, 2))
        recibo = self._recibo(antiguo, date(2026, 9, 1), date(2026, 9, 30), novedades=[('CO_CESANTIAS', 1000000.0)])
        self.assertEqual(self._total(recibo, 'CO_CESANTIAS'), 1000000.0)
        actual = self._trabajador()
        con_intereses = self._recibo(actual, date(2026, 9, 1), date(2026, 9, 30), novedades=[('CO_INT_CES', 50000.0)])
        self.assertEqual(self._total(con_intereses, 'CO_INT_CES'), 50000.0)

    # ── el documento de diciembre ──
    def _documento(self, contrato, mes):
        return self.env['l10n.co.ne.documento'].create({
            'company_id': self.company.id, 'employee_id': contrato.employee_id.id, 'version_id': contrato.id, 'period': date(2026, mes, 1)})

    def test_el_documento_de_diciembre_avisa_si_falta_el_recibo_anual(self):
        contrato = self._trabajador()
        diciembre = self._documento(contrato, 12)
        self.assertIn(contrato.employee_id.name, diciembre._ne_alerta_cesantias())
        diciembre._ne_validar()
        aviso = [a for a in diciembre.alertas if a['key'] == 'cesantias_sin_recibo']
        self.assertEqual([(a['level'], bool(a.get('confirmable'))) for a in aviso], [('warning', False)])
        self.assertFalse(self._documento(contrato, 11)._ne_alerta_cesantias())
        self._meses(contrato, range(1, 13))
        recibo = self._cesantias(contrato)
        self.assertTrue(diciembre._ne_alerta_cesantias(), 'Calculado sin confirmar todavía falta')
        self._hecho(recibo)
        self.assertFalse(diciembre._ne_alerta_cesantias())

    def test_no_avisa_a_quien_no_las_causa_ni_al_que_se_retiro_antes_del_31(self):
        casos = (
            ('integral', {'salario': 25000000.0, 'l10n_co_ne_integral_salary': True}), ('anterior', {'date_start': date(1989, 5, 2)}),
            ('retirado', {'date_end': date(2026, 12, 15)}), ('ingresa después', {'date_start': date(2027, 1, 4)}))
        for nombre, datos in casos:
            with self.subTest(caso=nombre):
                contrato = self._contrato(periodicidad='monthly', **datos)
                self.assertEqual(self._documento(contrato, 12)._ne_alerta_cesantias(), '')

    # ── consignación y plazos ──
    def test_listado_por_fondo_con_documento_dias_base_y_valor(self):
        otro_fondo = self.env['res.partner'].create({'name': 'Otro Fondo Q78', 'l10n_co_entity_type': 'cesantias'})
        uno, dos = self._trabajador(), self._trabajador(date_start=date(2026, 7, 1))
        uno.employee_id.identification_id = '80123456'
        dos.employee_id.l10n_co_fondo_cesantias_id = otro_fondo
        self._meses(uno, range(1, 13))
        self._meses(dos, range(7, 13))
        confirmados = self._hecho(self._cesantias(uno)) | self._hecho(self._cesantias(dos))
        tercero = self._trabajador()
        borrador = self._cesantias(tercero)
        accion = self.env['hr.payslip']._ne_accion_consignacion_cesantias()
        listados = self.env['hr.payslip'].search(accion['domain'])
        self.assertEqual(listados & (confirmados | borrador), confirmados)
        self.assertEqual(confirmados.mapped('l10n_co_ne_ces_fondo_id'), self.fondo | otro_fondo)
        primero = confirmados.filtered(lambda r: r.version_id == uno)
        self.assertEqual((primero.l10n_co_ne_ces_documento, primero.l10n_co_ne_ces_dias), ('80123456', 360.0))
        self.assertAlmostEqual(primero.l10n_co_ne_ces_base, _SUELDO, delta=1.0)
        self.assertAlmostEqual(primero.l10n_co_ne_ces_valor, _SUELDO, delta=1.0)
        vista = self.env['hr.payslip'].get_view(accion['views'][0][0], 'list')['arch']
        self.assertIn('l10n_co_ne_ces_valor', vista)

    def test_el_listado_conserva_el_fondo_con_que_se_calculo_y_pide_recalcular_si_cambia(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 13))
        recibo = self._cesantias(contrato)
        huella = recibo._ne_huella_calculo()
        contrato.employee_id.l10n_co_fondo_cesantias_id = self.env['res.partner'].create({'name': 'Fondo Nuevo Q78', 'l10n_co_entity_type': 'cesantias'})
        self.assertNotEqual(recibo._ne_huella_calculo(), huella)
        recibo.compute_sheet()
        self.assertEqual(recibo.l10n_co_ne_ces_fondo_id.name, 'Fondo Nuevo Q78')

    def test_avisos_de_intereses_y_de_consignacion_segun_la_fecha(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 13))
        recibo = self._hecho(self._cesantias(contrato))
        Recibo = self.env['hr.payslip']

        def atender(hoy):
            intereses, consignar = Recibo._ne_cesantias_por_atender(hoy)
            return recibo in intereses, recibo in consignar
        self.assertEqual(atender(date(2026, 12, 31)), (True, True))
        self.assertEqual(atender(date(2027, 2, 14)), (True, True))
        self.assertEqual(atender(date(2027, 2, 15)), (True, False))
        confirmar_a_mano(recibo, 'paid')
        self.assertEqual(atender(date(2027, 1, 20)), (False, True))

    def test_los_avisos_del_panel_se_evaluan_y_abren_el_listado(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 13))
        recibo = self._hecho(self._cesantias(contrato))

        class FechaFija:
            @staticmethod
            def today():
                return date(2027, 1, 10)

            def __call__(self, *args):
                return date(*args)

        for xmlid in ('hr_payroll_dashboard_warning_co_cesantias_intereses', 'hr_payroll_dashboard_warning_co_cesantias_consignacion'):
            with self.subTest(aviso=xmlid):
                # v19: ``safe_eval`` ya no tiene ``nocopy``; el nativo pasa UN solo diccionario con ``warning_count`` en 0 y lee de él el resultado (``hr_payroll`` ``get_dashboard_warnings``).
                contexto = {'self': self.env['hr.payslip'], 'date': FechaFija(), 'warning_count': 0}
                safe_eval(self.env.ref('l10n_co_nomina_electronica.%s' % xmlid).evaluation_code, contexto, mode='exec')
                self.assertGreaterEqual(contexto['warning_count'], 1)
                self.assertIn(recibo, self.env['hr.payslip'].search(contexto['warning_action']['domain']))

    def test_ajustar_las_cesantias_arrastra_intereses_ajuste_de_provision_y_listado(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 13))
        recibo = self._cesantias(contrato)
        provisionado = self._provisionado(contrato, 'CO_PROV_CESANTIAS')
        self.env['l10n.co.payslip.ajuste'].create({
            'slip_id': recibo.id, 'salary_rule_id': self.anual.rule_ids.filtered(lambda r: r.code == 'CO_CES_VALOR').id, 'quantity': 360.0, 'rate': 100.0, 'amount': 10000.0})
        recibo.compute_sheet()
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_VALOR'), 3600000.0, delta=1.0)
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_INT'), 3600000.0 * 0.12, delta=1.0)
        self.assertAlmostEqual(self._total(recibo, 'CO_CES_AJUSTE'), 3600000.0 - provisionado, delta=0.01)
        self.assertAlmostEqual(recibo.l10n_co_ne_ces_valor, 3600000.0, delta=1.0)

    # ── lo provisionado fuera del sistema ──
    def test_lo_provisionado_fuera_del_sistema_se_resta_del_ajuste(self):
        contrato = self._trabajador()
        self._meses(contrato, range(7, 13))          # enero a junio se pagaron y provisionaron en otro sistema
        sin = self._cesantias(contrato, novedades=[(_NOVEDAD, 0.0)])
        self.assertAlmostEqual(self._total(sin, 'CO_CES_AJUSTE'), 4000000.0 - self._provisionado(contrato, 'CO_PROV_CESANTIAS'), delta=0.01)
        self.assertIn('provisionado fuera de él', self._aviso(sin))
        con = self._cesantias(contrato, novedades=[(_NOVEDAD, 0.0), ('CO_CES_PROV_EXT', 2000000.0), ('CO_INT_CES_PROV_EXT', 240000.0)])
        self._comprobar(con, 4000000.0, 480000.0)
        self.assertLess(abs(self._total(con, 'CO_CES_AJUSTE')), 1.0)
        self.assertLess(abs(self._total(con, 'CO_CES_INT_AJUSTE')), 1.0)
        self.assertFalse(self._aviso(con))
        nombres = con.l10n_co_calculo_ids.mapped('name')
        self.assertIn('Cesantías provisionadas fuera del sistema (novedad)', nombres)
        with self.assertRaisesRegex(UserError, 'no puede ser negativa'):
            self._cesantias(contrato, novedades=[('CO_CES_PROV_EXT', -1.0)])

    # ── la bonificación salarial cambia la base ──
    def _bonificacion(self, contrato, **extra):
        return self._recibo(contrato, date(2026, 12, 1), date(2026, 12, 31), estructura=self.bonificacion, novedades=[('CO_BON_VALOR', 600000.0)], **extra)

    def test_una_bonificacion_salarial_despues_de_las_cesantias_se_detiene_y_la_no_salarial_no(self):
        contrato = self._trabajador()
        self._meses(contrato, range(1, 13))
        antes = self._bonificacion(contrato, l10n_co_ne_is_salarial=True)
        recibo = self._cesantias(contrato)
        with self.assertRaisesRegex(UserError, 'bonificaciones salariales de ese año sin confirmar'):
            recibo.action_payslip_done()
        antes.action_payslip_cancel()
        self._hecho(recibo)
        with self.assertRaises(UserError) as error:          # con punto de salvado: el intento no deja un borrador que quede pendiente en el mes
            self._bonificacion(contrato, l10n_co_ne_is_salarial=True)
        self.assertIn('hace parte de su base', error.exception.args[0])
        self.assertTrue(self._total(self._bonificacion(contrato, l10n_co_ne_is_salarial=False), 'CO_BON_VALOR'))

    def test_el_aprendiz_que_causa_cesantias_tambien_avisa_de_la_provision_externa(self):
        smmlv = self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_smmlv', date(2026, 1, 1))
        practica = self._trabajador(salario=smmlv, l10n_co_pila_tipo_cotizante='01', l10n_co_ne_contract_type='4')
        recibo = self._cesantias(practica)
        self.assertTrue(self._total(recibo, 'CO_CES_VALOR'), 'Premisa: la práctica causa cesantías')
        self.assertIn('provisionado fuera de él', self._aviso(recibo))
        con = self._cesantias(practica, novedades=[(codigo, 0.0) for codigo in _EXTERNAS])
        self.assertFalse(self._aviso(con))

