# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""R-2 (doc 108, opción C; David, 25-nov): la retención del Procedimiento 1 se calcula sobre los pagos gravables del MES y se descuenta completa en el recibo que cierra el mes. Los anteriores no
retienen y no hay reintegros. Qué entra en la base sale del parámetro ``l10n_co_retefuente_base_mes``. Si la retención no cabe en el recibo de cierre se retiene lo disponible y confirmar exige la
autorización del administrador de nómina; ningún recibo colombiano se confirma con neto negativo. Valores a mano con la UVT 2026 (52.374): 12.000.000 mensuales retienen 642.432."""

import re
from datetime import date, timedelta
from unittest.mock import patch

from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

NATIVO = 'odoo.addons.hr_payroll.models.hr_payslip.HrPayslip.action_payslip_done'
PARAMETRO = 'l10n_co_retefuente_base_mes'
BASE_APROBADA = {
    'categorias': ['DEV_SAL', 'VAC', 'INC', 'DEV_NOSAL'],
    # Q-125 y Q-127: el auxilio de alimentación entra (E.T. arts. 206 y 387-1), las cesantías no se retienen en la liquidación (DUR 1625 art. 1.2.4.1.11) y la indemnización se retiene aparte.
    'reglas_excluidas': ['CO_AUX_TRANS', 'CO_VIATICOS_NOSAL', 'CO_DOTACION', 'CO_TELETRABAJO', 'CO_BONIF_RET', 'CO_INDEMNIZ', 'CO_LIQ_INDEMNIZACION'],
    'reglas_adicionales_liquidacion': [],
}
# CC-02: el mes en dos quincenas de 6.000.000 paga el fondo de solidaridad en el cierre (el mes pasa de 4 SMMLV aunque cada quincena no): la misma cifra del mensual de abajo.
RETENCION_12M = 617232.0
# Q-125: un mensual de 12.000.000 paga fondo de solidaridad (1 % = 120.000) y se resta con la pensión: 8.190.000 = 156,3753 UVT; (156,3753 - 150) x 28 % + 10 = 11,7851 UVT x 52.374 = 617.232.
RETENCION_12M_MENSUAL = 617232.0


@tagged('post_install', '-at_install')
class TestRetefuenteMes(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env['res.company'].create({
            'l10n_co_pila_tipo_aportante': '1', 'l10n_co_pila_forma_presentacion': 'U', 'country_id': cls.env.ref('base.co').id, 'l10n_co_pila_clase_riesgo': '1',
            'l10n_co_ne_febrero_modo': 'real', 'l10n_co_ne_redondeo_dias': 'DOWN', 'name': 'Compañía Retención del Mes'})
        cls.env = cls.company.with_company(cls.company).env
        cls.env.user.groups_id = [Command.link(cls.env.ref('hr_payroll.group_hr_payroll_manager').id)]          # cancelar un recibo confirmado lo exige
        cls.config = cls.env['l10n.co.retefuente.uvt'].create({'year': '2026', 'company_id': cls.company.id, 'procedure': '1'})
        cls.tipos = {
            periodicidad: cls.env['hr.payroll.structure.type'].create({
                'name': 'Retención Mes %s' % periodicidad, 'country_id': cls.env.ref('base.co').id, 'default_schedule_pay': periodicidad})
            for periodicidad in ('monthly', 'semi-monthly', 'bi-weekly', 'weekly')}
        cls.general = cls.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        cls.bonificacion = cls.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_bonificacion')
        cls.liquidacion = cls.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_liquidacion')
        cls.entidad = cls.env['res.partner'].create({'name': 'Entidad Retención del Mes', 'l10n_co_entity_type': 'other'})
        cls.n = 0

    # ── fixtures ─────────────────────────────────────────────────────
    def _contrato(self, salario=12000000.0, periodicidad='semi-monthly', **extra):
        type(self).n += 1
        empleado = self.env['hr.employee'].create({
            'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00', 'name': 'Empleado Retención %s' % self.n,
            'company_id': self.company.id, 'l10n_co_ne_payment_method': '10'})
        contrato = self.env['hr.contract'].create(dict({
            'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01', 'l10n_co_pila_subtipo_cotizante': '00',
            'name': 'Contrato Retención %s' % self.n, 'employee_id': empleado.id, 'company_id': self.company.id,
            'structure_type_id': self.tipos[periodicidad].id, 'wage': salario, 'date_start': date(2024, 1, 1), 'state': 'open'}, **extra))
        contrato.generate_work_entries(date(2026, 8, 1), date(2026, 10, 31))
        return contrato

    def _recibo(self, contrato, desde, hasta, estructura=None, novedades=(), calculado=True, **extra):
        type(self).n += 1
        entradas = [Command.create({
            'input_type_id': self.env.ref('l10n_co_nomina_electronica.input_%s' % codigo.lower()).id, 'code': codigo, 'amount': monto}) for codigo, monto in novedades]
        recibo = self.env['hr.payslip'].create(dict({
            'name': 'Recibo Retención %s' % self.n, 'employee_id': contrato.employee_id.id, 'contract_id': contrato.id, 'company_id': self.company.id,
            'struct_id': (estructura or self.general).id, 'date_from': desde, 'date_to': hasta, 'input_line_ids': entradas}, **extra))
        if calculado:
            recibo.compute_sheet()
        return recibo

    def _primera(self, contrato, **extra):
        return self._recibo(contrato, date(2026, 9, 1), date(2026, 9, 15), **extra)

    def _segunda(self, contrato, **extra):
        return self._recibo(contrato, date(2026, 9, 16), date(2026, 9, 30), **extra)

    def _hecho(self, recibo):
        recibo.write({'state': 'done'})
        return recibo

    def _total(self, recibo, codigo):
        return sum(recibo.line_ids.filtered(lambda l: l.code == codigo).mapped('total'))

    def _oraculo(self, recibo, base, ibc, **extra):
        """La depuración y la tabla de siempre (``compute_retefuente``) sobre una base escrita a mano en la prueba; sin ``aporte_salud``/``aporte_pension``, los aportes salen de ``ibc``."""
        return self.config.compute_retefuente(
            recibo.employee_id, base, ibc, ibc, self.company, contract=recibo.contract_id, payslip=recibo, **extra)['retencion_pesos']

    def _aportes(self, *recibos):
        """Salud y pensión del trabajador efectivamente descontadas en ``recibos`` (códigos de la nómina, escritos a mano)."""
        # Q-125: el fondo de solidaridad pensional se resta junto con la pensión (E.T. art. 55).
        return {'aporte_salud': -sum(self._total(r, 'CO_SALUD_EMP') for r in recibos), 'aporte_pension': -sum(self._total(r, 'CO_PENSION_EMP') + self._total(r, 'CO_FSP') for r in recibos)}

    def _ausencia(self, contrato, xmlid, desde, hasta):
        ausencia = self.env['hr.leave'].create({
            'employee_id': contrato.employee_id.id, 'holiday_status_id': self.env.ref('l10n_co_nomina_electronica.%s' % xmlid).id,
            'request_date_from': desde, 'request_date_to': hasta})
        ausencia.action_validate()
        self.assertEqual(ausencia.state, 'validate')

    def _comprobar_mes_con_aportes_reales(self, primera, segunda):
        """La retención del cierre resta los aportes descontados de verdad, mayores que los que saldrían de la base salarial."""
        base, ibc = (self._total(primera, c) + self._total(segunda, c) for c in ('CO_RETEFUENTE_BASE_GROSS', 'CO_RETEFUENTE_BASE_IBC'))
        reales = self._aportes(primera, segunda)
        self.assertGreater(reales['aporte_salud'], ibc * 0.04 + 1.0, 'Premisa: se cotizó sobre más que la base salarial')
        esperado = self._oraculo(segunda, base, ibc, fecha_mes=date(2026, 9, 30), **reales)
        self.assertGreater(esperado, 0.0)
        self.assertAlmostEqual(-self._total(segunda, 'CO_RETEFUENTE'), esperado, delta=1.0)
        # Discrimina: con los aportes calculados sobre la base salarial saldría otro valor. No siempre mayor: en 150 UVT la tabla del art. 383 baja de 10,45 a 10 UVT.
        self.assertNotAlmostEqual(esperado, self._oraculo(segunda, base, ibc, fecha_mes=date(2026, 9, 30)), delta=1.0)

    def _nuevo_valor(self, valor, desde=date(2026, 9, 1)):
        parametro = self.env.ref('l10n_co_nomina_electronica.rule_parameter_retefuente_base_mes')
        return self.env['hr.rule.parameter.value'].create({'rule_parameter_id': parametro.id, 'date_from': desde, 'parameter_value': repr(valor)})

    def _confirmar(self, recibos):
        """Confirma con lo ajeno a la retención parchado; devuelve el parche del nativo (llamado = pasaron las comprobaciones)."""
        parches = [patch.object(type(recibos), nombre) for nombre in (
            '_ne_validar_duracion_periodo', '_ne_validar_sin_solape', '_ne_validar_cuenta_neto', '_ne_validar_pacto_no_salarial', '_ne_validar_afiliaciones',
            '_ne_aplicar_libranzas', '_ne_refrescar_ibc_mensual', '_action_create_account_move')]
        for parche in parches:
            parche.start()
        try:
            with patch(NATIVO, return_value=True) as nativo:
                recibos.action_payslip_done()
        finally:
            for parche in parches:
                parche.stop()
        return nativo

    def _usuario(self, grupo):
        type(self).n += 1
        return self.env['res.users'].create({
            'name': 'Usuario Retención %s' % self.n, 'login': 'retencion_mes_%s' % self.n, 'email': 'retencion_mes_%s@example.com' % self.n, 'company_id': self.company.id, 'company_ids': [Command.set(self.company.ids)],
            'groups_id': [Command.set([self.env.ref('base.group_user').id, self.env.ref(grupo).id])]})

    # ── qué recibo cierra el mes ─────────────────────────────────────
    def test_cierra_el_mes_segun_la_periodicidad_y_el_fin_del_contrato(self):
        casos = {
            'monthly': ((date(2026, 9, 1), date(2026, 9, 30), True),),
            'semi-monthly': ((date(2026, 9, 1), date(2026, 9, 15), False), (date(2026, 9, 16), date(2026, 9, 30), True),
                             (date(2026, 8, 21), date(2026, 9, 5), False), (date(2026, 9, 6), date(2026, 9, 20), True)),
            'weekly': ((date(2026, 9, 15), date(2026, 9, 21), False), (date(2026, 9, 22), date(2026, 9, 28), True)),
            'bi-weekly': ((date(2026, 8, 29), date(2026, 9, 11), False), (date(2026, 9, 12), date(2026, 9, 25), True)),
        }
        for periodicidad, periodos in casos.items():
            contrato = self._contrato(periodicidad=periodicidad)
            for desde, hasta, cierra in periodos:
                with self.subTest(periodicidad=periodicidad, hasta=hasta):
                    self.assertEqual(self._recibo(contrato, desde, hasta, calculado=False)._ne_rete_es_cierre(), cierra)
        retirado = self._contrato(date_end=date(2026, 9, 10))
        self.assertTrue(self._primera(retirado, calculado=False)._ne_rete_es_cierre(), 'El contrato termina dentro del periodo: ese recibo cierra')

    # ── el cálculo del mes ───────────────────────────────────────────
    def test_mensual_retiene_el_mes_completo(self):
        recibo = self._recibo(self._contrato(periodicidad='monthly'), date(2026, 9, 1), date(2026, 9, 30))
        self.assertAlmostEqual(self._total(recibo, 'CO_RETEFUENTE'), -RETENCION_12M_MENSUAL, delta=1.0)
        self.assertAlmostEqual(self._total(recibo, 'CO_RETEFUENTE_BASE_GROSS'), 12000000.0, delta=1.0)
        self.assertEqual(recibo.l10n_co_ne_rete_faltante, 0.0)

    def test_quincenal_la_primera_no_retiene_y_la_de_cierre_retiene_el_mes(self):
        contrato = self._contrato()
        primera = self._primera(contrato)
        self.assertFalse(primera.line_ids.filtered(lambda l: l.code == 'CO_RETEFUENTE'), 'D4: el recibo que no cierra no lleva línea')
        self.assertAlmostEqual(self._total(primera, 'CO_RETEFUENTE_BASE_GROSS'), 6000000.0, delta=1.0)
        self.assertAlmostEqual(self._total(primera, 'CO_RETEFUENTE_BASE_IBC'), 6000000.0, delta=1.0)
        self._hecho(primera)
        segunda = self._segunda(contrato)
        self.assertAlmostEqual(self._total(segunda, 'CO_RETEFUENTE'), -RETENCION_12M, delta=1.0)
        self.assertAlmostEqual(self._total(segunda, 'CO_RETEFUENTE_BASE_GROSS'), 6000000.0, delta=1.0, msg='La base guardada es la del propio recibo')

    def test_el_cierre_con_un_anterior_sin_confirmar_es_un_error_que_lo_nombra(self):
        contrato = self._contrato()
        primera = self._primera(contrato)
        segunda = self._segunda(contrato, calculado=False)
        with self.assertRaisesRegex(UserError, primera.number):
            segunda.compute_sheet()
        self.assertFalse(segunda.line_ids)

    def test_lo_ya_retenido_en_el_mes_se_resta_y_nunca_sale_negativo(self):
        for retenido, esperado in ((200000.0, RETENCION_12M - 200000.0), (900000.0, 0.0)):
            contrato = self._contrato()
            primera = self._hecho(self._primera(contrato))
            regla = self.general.rule_ids.filtered(lambda r: r.code == 'CO_RETEFUENTE')
            self.env['hr.payslip.line'].create({
                'slip_id': primera.id, 'salary_rule_id': regla.id, 'code': 'CO_RETEFUENTE', 'name': regla.name, 'contract_id': contrato.id,
                'employee_id': contrato.employee_id.id, 'quantity': 1.0, 'rate': 100.0, 'amount': -retenido, 'total': -retenido})
            self.assertAlmostEqual(self._total(self._segunda(contrato), 'CO_RETEFUENTE'), -esperado, delta=1.0)

    def test_las_comisiones_de_la_segunda_quincena_entran_en_el_mes(self):
        contrato = self._contrato()
        primera = self._hecho(self._primera(contrato))
        segunda = self._segunda(contrato, novedades=[('CO_COMISIONES', 3000000.0)])
        aportes = self._aportes(primera, segunda)
        # Q-125 y CC-02: el mes (15.000.000, sobre 4 SMMLV) paga fondo de solidaridad del 1 % = 150.000 en el cierre, que se resta con la pensión.
        self.assertAlmostEqual(aportes['aporte_pension'], 15000000.0 * 0.04 + 150000.0, delta=1.0)
        self.assertAlmostEqual(-self._total(segunda, 'CO_RETEFUENTE'), self._oraculo(segunda, 15000000.0, 15000000.0, **aportes), delta=1.0)

    def test_procedimiento_2_retiene_en_cada_recibo_sobre_sus_propios_pagos(self):
        contrato = self._contrato(l10n_co_ne_retention_procedure='2')
        self.env['l10n.co.retefuente.procedure2'].create({
            'contract_id': contrato.id, 'semester_start': date(2026, 7, 1), 'fixed_percentage': 10.0, 'months_considered': 12})
        primera = self._primera(contrato)
        esperado = self._oraculo(primera, 6000000.0, 6000000.0)
        self.assertGreater(esperado, 0.0)
        self.assertAlmostEqual(-self._total(primera, 'CO_RETEFUENTE'), esperado, delta=1.0)
        # CC-02 y CC-03: la que cierra el mes completa aportes mensuales, así que exige confirmada la primera en cualquier procedimiento; su retención resta el fondo de solidaridad del mes (120.000)
        segunda = self._segunda(contrato, calculado=False)
        with self.assertRaisesRegex(UserError, primera.number):
            segunda.compute_sheet()
        self._hecho(primera)
        segunda.compute_sheet()
        self.assertAlmostEqual(-self._total(segunda, 'CO_RETEFUENTE'), self._oraculo(segunda, 6000000.0, 6000000.0, aporte_salud=240000.0, aporte_pension=360000.0), delta=1.0)

    # ── la depuración resta los aportes efectivamente descontados ────
    def test_vacaciones_disfrutadas_en_el_mes_restan_sus_aportes(self):
        contrato = self._contrato()
        self._ausencia(contrato, 'hr_leave_type_co_vac', date(2026, 9, 7), date(2026, 9, 11))
        primera = self._hecho(self._primera(contrato))
        self.assertGreater(self._total(primera, 'CO_VAC'), 0.0, 'Premisa: la quincena paga vacaciones')
        self._comprobar_mes_con_aportes_reales(primera, self._segunda(contrato))

    def test_la_incapacidad_en_el_mes_resta_sus_aportes(self):
        contrato = self._contrato()
        self._ausencia(contrato, 'hr_leave_type_co_inc_comun', date(2026, 9, 7), date(2026, 9, 11))
        primera = self._hecho(self._primera(contrato))
        self.assertGreater(self._total(primera, 'CO_INC_COMUN'), 0.0, 'Premisa: la quincena paga incapacidad')
        segunda = self._segunda(contrato)
        self._comprobar_mes_con_aportes_reales(primera, segunda)
        # A mano (UVT 52.374): básico 4.000.000 + incapacidad 1.333.400 (5 días x 400.000 x 66,67 %) + segunda quincena 6.000.000 = 11.333.400; salud y pensión 453.336 + 453.336 y fondo de solidaridad del mes 113.334
        # (CC-02); 25 % de 10.313.394 = 2.578.349; base 7.735.045 = 147,6887 UVT; (147,6887 - 95) x 19 % = 10,0108 UVT = 524.308. Con aportes sobre los 10.000.000 salariales: base 7.900.050 = 150,8392 UVT = 10 + 0,8392 x 28 % = 536.046 (salto en 150).
        self.assertAlmostEqual(-self._total(segunda, 'CO_RETEFUENTE'), 524308.0, delta=1.0)

    def test_el_exceso_del_40_por_ciento_resta_sus_aportes(self):
        recibo = self._recibo(self._contrato(periodicidad='monthly'), date(2026, 9, 1), date(2026, 9, 30), novedades=[('CO_BONIF_NOSAL', 20000000.0)])
        reales = self._aportes(recibo)
        self.assertGreater(reales['aporte_salud'], 480000.0 + 1.0, 'Premisa: el exceso del 40 % sumó a los aportes')
        self.assertAlmostEqual(-self._total(recibo, 'CO_RETEFUENTE'), self._oraculo(recibo, 32000000.0, 12000000.0, **reales), delta=1.0)

    def _de_un_mes(self, mes, periodicidad='semi-monthly', **extra):
        """Q-101: el cálculo mira los 12 meses ANTERIORES; un vínculo de un solo mes (``mes`` de 2026) con su porcentaje del semestre ya cargado para poder calcular sus recibos."""
        fin = date(2026, mes + 1, 1) - timedelta(days=1)
        contrato = self._contrato(periodicidad=periodicidad, l10n_co_ne_retention_procedure='2', date_start=date(2026, mes, 1), date_end=fin, **extra)
        contrato.generate_work_entries(date(2026, mes, 1), fin)
        self.env['l10n.co.retefuente.procedure2'].create({
            'contract_id': contrato.id, 'semester_start': date(2026, 1 if mes <= 6 else 7, 1), 'fixed_percentage': 0.0, 'months_considered': 1})
        return contrato

    def test_el_porcentaje_fijo_promedia_meses_con_los_aportes_descontados(self):
        contrato = self._de_un_mes(5)
        recibos = [self._hecho(self._recibo(contrato, date(2026, 5, 1), date(2026, 5, 15), novedades=[('CO_BONIF_NOSAL', 20000000.0)])),
                   self._hecho(self._recibo(contrato, date(2026, 5, 16), date(2026, 5, 31)))]
        base, ibc = (sum(self._total(r, c) for r in recibos) for c in ('CO_RETEFUENTE_BASE_GROSS', 'CO_RETEFUENTE_BASE_IBC'))
        with freeze_time('2026-06-15'):
            contrato.action_calculate_retention_procedure2()
        calculo = self.config.compute_retefuente(
            contrato.employee_id, base, ibc, ibc, self.company, contract=contrato, force_procedure='1', **self._aportes(*recibos))
        semestre = self.env['l10n.co.retefuente.procedure2'].search([('contract_id', '=', contrato.id), ('semester_start', '=', date(2026, 7, 1))])
        self.assertEqual(semestre.months_considered, 1)
        self.assertAlmostEqual(semestre.average_gross, base, delta=1.0)
        self.assertAlmostEqual(semestre.fixed_percentage, calculo['retencion_uvt'] / calculo['base_uvt'] * 100, places=2)

    def test_el_porcentaje_fijo_usa_la_tabla_vigente_el_dia_del_calculo(self):
        """.334: en diciembre se calcula el semestre siguiente con la tabla vigente ese día, no con la que ya esté cargada para el 1 de enero. Tablas planas: el porcentaje es el de la tabla."""
        contrato = self._de_un_mes(9)
        self._hecho(self._primera(contrato, novedades=[('CO_BONIF_NOSAL', 20000000.0)]))
        self._hecho(self._segunda(contrato))
        tabla = self.env.ref('l10n_co_nomina_electronica.rule_parameter_tabla_retencion_art383')
        for desde, tarifa in ((date(2026, 12, 1), '0.20'), (date(2027, 1, 1), '0.30')):
            self.env['hr.rule.parameter.value'].create({'rule_parameter_id': tabla.id, 'date_from': desde, 'parameter_value': '[(0, None, %s, 0)]' % tarifa})
        with freeze_time('2026-12-10'):
            contrato.action_calculate_retention_procedure2()
        semestre = self.env['l10n.co.retefuente.procedure2'].search([('contract_id', '=', contrato.id), ('semester_start', '=', date(2027, 1, 1))])
        self.assertAlmostEqual(semestre.fixed_percentage, 20.0, places=2)

    def test_el_porcentaje_fijo_se_divide_por_la_uvt_del_anio_del_calculo(self):
        """Q-23 (Decreto 1625/2016, art. 1.2.4.1.4, parágrafo): en diciembre de 2026 se usa la UVT de 2026 aunque la de 2027 ya esté cargada y aunque no exista la configuración de 2027; en junio, igual que antes."""
        contrato = self._de_un_mes(5, periodicidad='monthly')
        Semestres = self.env['l10n.co.retefuente.procedure2']
        self._hecho(self._recibo(contrato, date(2026, 5, 1), date(2026, 5, 31)))
        uvt = self.env.ref('l10n_co_nomina_electronica.rule_parameter_uvt')
        self.env['hr.rule.parameter.value'].create({'rule_parameter_id': uvt.id, 'date_from': date(2027, 1, 1), 'parameter_value': '100000'})
        self.env['l10n.co.retefuente.uvt'].search([('year', '=', '2027')]).unlink()
        # A mano con la UVT 2026 (52.374): de 12.000.000, menos salud (480.000), pensión (480.000) y fondo de solidaridad (120.000, Q-125) y el 25 %, queda una base de 8.190.000 = 156,3753 UVT;
        # (156,3753 - 150) x 28 % + 10 = 11,7851 UVT, el 7,5364 %. Con una UVT de 100.000 la base serían 81,9 UVT: 0 %.
        for hoy, inicio in (('2026-06-15', date(2026, 7, 1)), ('2026-12-10', date(2027, 1, 1))):
            with self.subTest(hoy=hoy):
                with freeze_time(hoy):
                    contrato.action_calculate_retention_procedure2()
                semestre = Semestres.search([('contract_id', '=', contrato.id), ('semester_start', '=', inicio)])
                self.assertAlmostEqual(semestre.fixed_percentage, 7.5364, places=2)

    def test_sin_nominas_de_la_ventana_no_se_calcula_y_se_puede_registrar_a_mano(self):
        """Q-101: ventana de 12 meses anteriores; si faltan nóminas, error que nombra los meses y ofrece registrar el porcentaje a mano."""
        contrato = self._contrato(periodicidad='monthly', l10n_co_ne_retention_procedure='2')          # ingreso en 2024: el vínculo cubre los 12 meses
        with freeze_time('2026-12-10'), self.assertRaisesRegex(UserError, 'a mano'):
            contrato.action_calculate_retention_procedure2()
        Semestres = self.env['l10n.co.retefuente.procedure2']
        self.assertEqual(Semestres.create({'contract_id': contrato.id, 'semester_start': date(2027, 1, 1), 'fixed_percentage': 3.5}).fixed_percentage, 3.5)
        with self.assertRaisesRegex(ValidationError, '1 de enero o el 1 de julio'):
            Semestres.create({'contract_id': contrato.id, 'semester_start': date(2027, 3, 1), 'fixed_percentage': 3.5})

    def test_el_recibo_que_cruza_de_anio_o_de_semestre_retiene_con_el_hasta(self):
        """Q-24: configuración y porcentaje del semestre del «Hasta», el mes en que se retiene."""
        contrato = self._contrato(periodicidad='weekly', l10n_co_ne_retention_procedure='2')
        cruza_anio = self.env['hr.payslip'].new({'employee_id': contrato.employee_id.id, 'contract_id': contrato.id, 'company_id': self.company.id,
                                                 'struct_id': self.general.id, 'date_from': date(2025, 12, 29), 'date_to': date(2026, 1, 4)})
        self.assertEqual(cruza_anio._ne_retefuente_config().year, '2026')
        Semestres = self.env['l10n.co.retefuente.procedure2']
        Semestres.create({'contract_id': contrato.id, 'semester_start': date(2026, 7, 1), 'fixed_percentage': 10.0})
        contrato.generate_work_entries(date(2026, 6, 29), date(2026, 7, 5))
        recibo = self._recibo(contrato, date(2026, 6, 29), date(2026, 7, 5))          # sin porcentaje del primer semestre: usa el del «Hasta»
        self.assertAlmostEqual(-self._total(recibo, 'CO_RETEFUENTE'), self._oraculo(recibo, self._total(recibo, 'CO_RETEFUENTE_BASE_GROSS'), self._total(recibo, 'CO_RETEFUENTE_BASE_IBC'), **self._aportes(recibo)), delta=1.0)

    def test_la_prima_en_procedimiento_2_usa_el_porcentaje_del_contrato(self):
        contrato = self._contrato(salario=20000000.0, l10n_co_ne_retention_procedure='2')
        self.env['l10n.co.retefuente.procedure2'].create({
            'contract_id': contrato.id, 'semester_start': date(2026, 7, 1), 'fixed_percentage': 10.0, 'months_considered': 12})
        prima = self._recibo(contrato, date(2026, 7, 1), date(2026, 12, 31), estructura=self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_prima'))
        valor = self._total(prima, 'CO_PRIMA_VALOR')
        extra = {'fecha_mes': date(2026, 12, 31), 'sin_aportes_voluntarios': True}
        esperado = self._oraculo(prima, valor, 0.0, **extra)
        self.assertGreater(esperado, 0.0)
        self.assertNotAlmostEqual(esperado, self._oraculo(prima, valor, 0.0, force_procedure='1', **extra), delta=1.0)
        self.assertAlmostEqual(-self._total(prima, 'CO_PRIMA_RETE'), esperado, delta=1.0)

    # ── reembolsos ───────────────────────────────────────────────────
    def test_un_reembolso_confirmado_deja_en_cero_la_base_y_la_retencion_del_recibo(self):
        contrato = self._contrato(periodicidad='monthly')
        original = self._hecho(self._recibo(contrato, date(2026, 9, 1), date(2026, 9, 30)))
        original.refund_sheet()
        reembolso = self.env['hr.payslip'].search([('contract_id', '=', contrato.id), ('credit_note', '=', True)])
        self.assertEqual((len(reembolso), reembolso.state), (1, 'verify'))
        self.assertAlmostEqual(self._total(reembolso, 'CO_RETEFUENTE'), RETENCION_12M_MENSUAL, delta=1.0)
        nuevo = self._recibo(contrato, date(2026, 9, 1), date(2026, 9, 30), calculado=False)
        with self.assertRaisesRegex(UserError, re.escape(reembolso.number or reembolso.name)):
            nuevo.compute_sheet()
        self._hecho(reembolso)
        for indice, cifras in enumerate(zip(nuevo._ne_rete_cifras_de(original), nuevo._ne_rete_cifras_de(reembolso))):
            with self.subTest(cifra=indice):
                self.assertAlmostEqual(sum(cifras), 0.0, delta=0.01)
        nuevo.compute_sheet()
        self.assertAlmostEqual(-self._total(nuevo, 'CO_RETEFUENTE'), RETENCION_12M_MENSUAL, delta=1.0)

    # ── un devengado calculado después de la retención ───────────────
    def test_un_concepto_calculado_despues_de_la_retencion_detiene_el_calculo(self):
        self.env['hr.salary.rule'].create({
            'name': 'Bono Tardío de la Empresa', 'code': 'X_BONO_TARDIO', 'struct_id': self.general.id, 'sequence': 115,
            'category_id': self.env.ref('l10n_co_nomina_electronica.hr_salary_rule_category_devengados_no_salariales').id,
            'condition_select': 'none', 'amount_select': 'fix', 'amount_fix': 1.0, 'quantity': '1.0', 'l10n_co_pila_origen_no_salarial': 'naturaleza'})
        recibo = self._primera(self._contrato(), calculado=False)
        with self.assertRaisesRegex(UserError, 'X_BONO_TARDIO'):
            recibo.compute_sheet()

    # ── bonificaciones (D1) ──────────────────────────────────────────
    def _bono(self, contrato, dia=20, monto=2000000.0, **extra):
        return self._recibo(contrato, date(2026, 9, dia), date(2026, 9, dia), estructura=self.bonificacion, novedades=[('CO_BON_VALOR', monto)],
                            l10n_co_ne_is_salarial=True, **extra)

    def test_bonificacion_antes_del_cierre_no_retiene_y_el_cierre_la_incluye(self):
        contrato = self._contrato()
        self._hecho(self._primera(contrato))
        bono = self._bono(contrato)
        self.assertFalse(bono.line_ids.filtered(lambda l: l.code == 'CO_BON_RETE'))
        segunda = self._segunda(contrato, calculado=False)
        with self.assertRaisesRegex(UserError, bono.number):
            segunda.compute_sheet()
        self._hecho(bono)
        segunda.compute_sheet()
        # CC-02: el cierre completa el fondo de solidaridad del mes de las dos quincenas (120.000), que se resta con la pensión
        self.assertAlmostEqual(-self._total(segunda, 'CO_RETEFUENTE'), self._oraculo(segunda, 14000000.0, 14000000.0, aporte_salud=560000.0, aporte_pension=680000.0), delta=1.0)

    def test_bonificacion_despues_del_cierre_retiene_el_saldo_en_5_y_20(self):
        contrato = self._contrato()
        primera = self._hecho(self._recibo(contrato, date(2026, 8, 21), date(2026, 9, 5)))
        cierre = self._hecho(self._recibo(contrato, date(2026, 9, 6), date(2026, 9, 20)))
        retenido = -self._total(cierre, 'CO_RETEFUENTE')
        self.assertGreater(retenido, 0.0)
        base, ibc = (self._total(primera, c) + self._total(cierre, c) for c in ('CO_RETEFUENTE_BASE_GROSS', 'CO_RETEFUENTE_BASE_IBC'))
        bono = self._bono(contrato, dia=28)
        aportes = {'aporte_salud': (ibc + 2000000.0) * 0.04, 'aporte_pension': (ibc + 2000000.0) * 0.04 - self._total(cierre, 'CO_FSP')}          # CC-02: con el fondo de solidaridad que completó el cierre
        self.assertLess(self._total(cierre, 'CO_FSP'), 0.0)
        self.assertAlmostEqual(-self._total(bono, 'CO_BON_RETE'), self._oraculo(bono, base + 2000000.0, ibc + 2000000.0, fecha_mes=date(2026, 9, 28), **aportes) - retenido, delta=1.0)

    def test_no_se_confirman_juntos_dos_recibos_del_mes_si_uno_retiene_por_el_mes(self):
        contrato = self._contrato()
        self._hecho(self._primera(contrato))
        cierre = self._segunda(contrato)
        bono = self._bono(contrato)
        with self.assertRaisesRegex(UserError, 'uno por uno'):
            self._confirmar(cierre | bono)

    # ── CC-15: la nómina calculada después de confirmar el cierre ────
    def _tardia(self, **extra):
        """El cierre (2.ª quincena) se calcula y confirma primero; después se crea la 1.ª."""
        contrato = self._contrato(**extra)
        cierre = self._hecho(self._segunda(contrato))
        return contrato, cierre, self._primera(contrato)

    def test_la_quincena_calculada_despues_del_cierre_retiene_lo_que_falta_del_mes(self):
        _contrato, cierre, tardia = self._tardia()
        # A mano: el cierre solo vio sus 6.000.000 (base 4.140.000 = 79,05 UVT, bajo 95): 0. El mes son 12.000.000: salud 480.000, pensión 480.000 y fondo de solidaridad 120.000 (CC-02: lo completa la tardía),
        # 25 % de 10.920.000 = 2.730.000; base 8.190.000 = 156,3753 UVT; (156,3753 - 150) x 28 % + 10 = 11,7851 UVT x 52.374 = 617.232.
        self.assertEqual(self._total(cierre, 'CO_RETEFUENTE'), 0.0)
        self.assertAlmostEqual(-self._total(tardia, 'CO_RETEFUENTE'), RETENCION_12M, delta=1.0)
        self.assertEqual(tardia.l10n_co_ne_rete_sumados_ids, cierre)
        self.assertAlmostEqual(self._total(tardia, 'CO_RETEFUENTE_BASE_GROSS'), 6000000.0, delta=1.0, msg='La base guardada es la del propio recibo')

    def test_calculada_antes_de_confirmar_el_cierre_pide_calcular_de_nuevo(self):
        contrato = self._contrato()
        cierre = self._segunda(contrato)
        primera = self._primera(contrato)
        self.assertFalse(primera.line_ids.filtered(lambda l: l.code == 'CO_RETEFUENTE'), 'Sin cierre confirmado no retiene')
        self.assertFalse(primera.l10n_co_ne_rete_sumados_ids)
        self.assertEqual(primera.l10n_co_ne_huella_calculo, primera._ne_huella_calculo())
        self._hecho(cierre)
        self.assertNotEqual(primera.l10n_co_ne_huella_calculo, primera._ne_huella_calculo())
        primera.compute_sheet()
        self.assertAlmostEqual(-self._total(primera, 'CO_RETEFUENTE'), RETENCION_12M, delta=1.0)

    def test_dos_semanas_tardias_se_confirman_en_orden_y_el_mes_queda_completo(self):
        contrato = self._contrato(salario=30000000.0, periodicidad='weekly')
        cierre = self._hecho(self._recibo(contrato, date(2026, 9, 22), date(2026, 9, 28)))
        una = self._recibo(contrato, date(2026, 9, 8), date(2026, 9, 14))
        dos = self._recibo(contrato, date(2026, 9, 15), date(2026, 9, 21), calculado=False)
        with self.assertRaisesRegex(UserError, re.escape(una.number)):
            dos.compute_sheet()
        self._hecho(una)
        dos.compute_sheet()
        recibos = cierre | una | dos
        base, ibc = (sum(self._total(r, c) for r in recibos) for c in ('CO_RETEFUENTE_BASE_GROSS', 'CO_RETEFUENTE_BASE_IBC'))
        esperado = self._oraculo(dos, base, ibc, fecha_mes=dos.date_to, **self._aportes(*recibos))
        self.assertGreater(esperado, 0.0)
        self.assertAlmostEqual(-sum(self._total(r, 'CO_RETEFUENTE') for r in recibos), esperado, delta=2.0)
        self.assertEqual(dos.l10n_co_ne_rete_sumados_ids, cierre | una)

    def test_se_deshace_en_orden_la_tardia_su_corregida_y_el_cierre(self):
        contrato, cierre, tardia = self._tardia()
        self._hecho(tardia)
        self._no_se_anula(cierre, tardia)
        tardia.write({'state': 'paid'})
        self._no_se_anula(cierre, tardia)
        tardia.refund_sheet()
        self._no_se_anula(cierre, tardia)          # el reembolso sin confirmar todavía no la anula
        self._hecho(self._reembolso_de(tardia))
        corregida = self._primera(contrato)
        self.assertAlmostEqual(-self._total(corregida, 'CO_RETEFUENTE'), RETENCION_12M, delta=1.0, msg='lo devuelto por el reembolso se cobra otra vez')
        self._hecho(corregida)
        with self.assertRaisesRegex(UserError, 'lo tuvo en cuenta'):          # con la corregida confirmada el cierre vuelve a estar sumado
            cierre.action_payslip_cancel()
        corregida.action_payslip_cancel()
        cierre.action_payslip_cancel()
        self.assertEqual((corregida | cierre).mapped('state'), ['cancel', 'cancel'])

    def test_tardia_con_el_cierre_incompleto_cobra_lo_que_falto_y_pide_autorizacion(self):
        contrato = self._contrato()
        self._hecho(self._bono(contrato, dia=10, monto=40000000.0))
        cierre = self._segunda(contrato)
        self.assertGreater(cierre.l10n_co_ne_rete_faltante, 0.0, 'Premisa: la retención del mes no cabe en el cierre')
        with self.assertRaisesRegex(UserError, 'no pasa al mes siguiente'):
            self._confirmar(cierre)
        cierre.l10n_co_ne_rete_autorizada = True
        self._hecho(cierre)
        tardia = self._primera(contrato)
        self.assertGreater(tardia.l10n_co_ne_rete_a_descontar, cierre.l10n_co_ne_rete_faltante, 'Lo que faltó más lo de su propio pago')
        self.assertGreater(tardia.l10n_co_ne_rete_faltante, 0.0)
        with self.assertRaisesRegex(UserError, 'retención incompleta'):
            self._confirmar(tardia)
        tardia.l10n_co_ne_rete_autorizada = True
        self.assertTrue(self._confirmar(tardia).called)

    def test_reingreso_en_el_mes_la_quincena_anterior_a_su_cierre_no_retiene(self):
        retirado = self._contrato(date_end=date(2026, 9, 5))
        cierre = self._hecho(self._recibo(retirado, date(2026, 9, 1), date(2026, 9, 5)))
        nuevo = self.env['hr.contract'].create({
            'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01', 'l10n_co_pila_subtipo_cotizante': '00', 'name': 'Reingreso Retención', 'employee_id': retirado.employee_id.id,
            'company_id': self.company.id, 'structure_type_id': retirado.structure_type_id.id, 'wage': 12000000.0, 'date_start': date(2026, 9, 6), 'state': 'open'})
        nuevo.generate_work_entries(date(2026, 9, 1), date(2026, 9, 30))
        quincena = self._recibo(nuevo, date(2026, 9, 6), date(2026, 9, 15))
        self.assertLess(cierre.date_to, quincena.date_to, 'Premisa: el cierre confirmado es anterior')
        self.assertFalse(quincena.line_ids.filtered(lambda l: l.code == 'CO_RETEFUENTE'))
        self.assertFalse(quincena.l10n_co_ne_rete_sumados_ids)

    def test_la_liquidacion_posterior_suma_la_tardia_y_la_protege(self):
        contrato, cierre, tardia = self._tardia(date_end=date(2026, 9, 30))
        self._hecho(tardia)
        liquidacion = self._recibo(contrato, contrato.date_start, date(2026, 9, 30), estructura=self.liquidacion)
        recibos = cierre | tardia
        propia = sum(self._total(liquidacion, c) for c in liquidacion._ne_rete_codigos_base(self.liquidacion.rule_ids))
        salarial = sum(liquidacion.line_ids.filtered(lambda l: l.category_id.code in ('DEV_SAL', 'HEX')).mapped('total'))
        reales = self._aportes(*recibos)
        reales['aporte_salud'] -= self._total(liquidacion, 'CO_LIQ_SALUD')
        reales['aporte_pension'] -= self._total(liquidacion, 'CO_LIQ_PENSION')
        del_mes = self._oraculo(liquidacion, propia + sum(self._total(r, 'CO_RETEFUENTE_BASE_GROSS') for r in recibos),
                                salarial + sum(self._total(r, 'CO_RETEFUENTE_BASE_IBC') for r in recibos), fecha_mes=date(2026, 9, 30), **reales)
        self.assertGreater(del_mes, RETENCION_12M)
        self.assertAlmostEqual(liquidacion.l10n_co_ne_rete_a_descontar, del_mes - RETENCION_12M, delta=2.0, msg='lo que ya retuvo la tardía se resta')
        self.assertTrue(recibos <= liquidacion.l10n_co_ne_rete_sumados_ids)
        self._hecho(liquidacion)
        self._no_se_anula(tardia, liquidacion)

    def test_en_procedimiento_2_la_quincena_tardia_no_cambia(self):
        contrato = self._contrato(l10n_co_ne_retention_procedure='2')
        self.env['l10n.co.retefuente.procedure2'].create({'contract_id': contrato.id, 'semester_start': date(2026, 7, 1), 'fixed_percentage': 10.0, 'months_considered': 12})
        self._hecho(self._segunda(contrato))
        primera = self._primera(contrato)
        # el porcentaje es el de sus propios pagos; CC-02: la tardía completa el fondo de solidaridad del mes (120.000) y por eso guarda la quincena que sumó
        self.assertAlmostEqual(-self._total(primera, 'CO_RETEFUENTE'), self._oraculo(primera, 6000000.0, 6000000.0, aporte_salud=240000.0, aporte_pension=360000.0), delta=1.0)
        self.assertEqual(primera.l10n_co_ne_rete_sumados_ids.date_from, date(2026, 9, 16))

    # ── un cierre confirmado no deja anular lo que sumó ──────────────
    def _mes_cerrado(self):
        contrato = self._contrato()
        return self._hecho(self._primera(contrato)), self._hecho(self._segunda(contrato))

    def _reembolso_de(self, recibo):
        return self.env['hr.payslip'].search([
            ('contract_id', '=', recibo.contract_id.id), ('struct_id', '=', recibo.struct_id.id), ('date_from', '=', recibo.date_from), ('date_to', '=', recibo.date_to), ('credit_note', '=', True)])

    def _no_se_anula(self, recibo, cierre):
        """Ni cancelar ni reembolsar: error que nombra el cierre, y el recibo queda como estaba."""
        estado = recibo.state
        for operacion in ('action_payslip_cancel', 'refund_sheet'):
            with self.subTest(operacion=operacion), self.assertRaisesRegex(UserError, re.escape(cierre.number)):
                getattr(recibo, operacion)()
        self.assertEqual(recibo.state, estado)
        self.assertFalse(self._reembolso_de(recibo))

    def test_el_cierre_guarda_los_recibos_que_sumo_y_nadie_los_escribe_por_fuera(self):
        primera, segunda = self._mes_cerrado()
        self.assertEqual(segunda.l10n_co_ne_rete_sumados_ids, primera)
        self.assertFalse(primera.l10n_co_ne_rete_sumados_ids)
        with self.assertRaises(UserError):
            segunda.write({'l10n_co_ne_rete_sumados_ids': [Command.clear()]})

    def test_no_se_cancela_ni_se_reembolsa_un_recibo_que_el_cierre_confirmado_sumo(self):
        primera, segunda = self._mes_cerrado()
        self._no_se_anula(primera, segunda)

    def test_el_cierre_pagado_tambien_bloquea(self):
        primera, segunda = self._mes_cerrado()
        segunda.write({'state': 'paid'})
        self._no_se_anula(primera, segunda)

    def test_el_cierre_en_borrador_no_bloquea(self):
        contrato = self._contrato()
        primera = self._hecho(self._primera(contrato))
        self._segunda(contrato)
        primera.action_payslip_cancel()
        self.assertEqual(primera.state, 'cancel')

    def test_la_bonificacion_que_el_cierre_sumo_no_se_anula_y_la_posterior_si(self):
        contrato = self._contrato()
        self._hecho(self._primera(contrato))
        antes = self._hecho(self._bono(contrato))
        segunda = self._hecho(self._segunda(contrato))
        despues = self._hecho(self._bono(contrato, dia=25))
        self._no_se_anula(antes, segunda)
        despues.action_payslip_cancel()
        self.assertEqual(despues.state, 'cancel')

    def test_la_bonificacion_posterior_al_cierre_guarda_lo_que_sumo_y_lo_protege(self):
        """CC-15: su retención se calcula sobre el cierre; sin esto el cierre se anulaba y quedaba la retención calculada sobre él."""
        primera, segunda = self._mes_cerrado()
        bono = self._hecho(self._bono(primera.contract_id, dia=25))
        self.assertEqual(bono.l10n_co_ne_rete_sumados_ids, primera | segunda)
        self._no_se_anula(segunda, bono)
        bono.action_payslip_cancel()
        segunda.action_payslip_cancel()
        self.assertEqual(segunda.state, 'cancel')

    def test_el_propio_cierre_se_cancela_y_despues_lo_que_sumo(self):
        primera, segunda = self._mes_cerrado()
        segunda.action_payslip_cancel()
        primera.action_payslip_cancel()
        self.assertEqual((primera | segunda).mapped('state'), ['cancel', 'cancel'])

    def test_con_el_cierre_reembolsado_se_permite(self):
        primera, segunda = self._mes_cerrado()
        segunda.refund_sheet()
        self._no_se_anula(primera, segunda)          # el reembolso del cierre sin confirmar todavía no lo anula
        self._hecho(self._reembolso_de(segunda))
        primera.refund_sheet()
        self.assertTrue(self._reembolso_de(primera))
        primera.action_payslip_cancel()
        self.assertEqual(primera.state, 'cancel')

    def test_la_misma_operacion_que_incluye_el_cierre_no_se_bloquea(self):
        primera, segunda = self._mes_cerrado()
        (primera | segunda).refund_sheet()
        self.assertTrue(self._reembolso_de(primera) and self._reembolso_de(segunda))
        primera, segunda = self._mes_cerrado()
        (primera | segunda).action_payslip_cancel()
        self.assertEqual((primera | segunda).mapped('state'), ['cancel', 'cancel'])

    def test_un_reembolso_creado_antes_del_cierre_no_se_confirma_sin_el_del_cierre(self):
        contrato = self._contrato()
        primera = self._hecho(self._primera(contrato))
        segunda = self._segunda(contrato)
        primera.refund_sheet()                       # el cierre aún no está confirmado
        self._hecho(segunda)
        reembolso = self._reembolso_de(primera)
        with self.assertRaisesRegex(UserError, re.escape(segunda.number)):
            self._confirmar(reembolso)
        segunda.refund_sheet()
        self.assertTrue(self._confirmar(reembolso | self._reembolso_de(segunda)).called)

    def test_en_procedimiento_2_el_cierre_protege_lo_que_completo(self):
        contrato = self._contrato(l10n_co_ne_retention_procedure='2')
        self.env['l10n.co.retefuente.procedure2'].create({
            'contract_id': contrato.id, 'semester_start': date(2026, 7, 1), 'fixed_percentage': 10.0, 'months_considered': 12})
        primera = self._hecho(self._primera(contrato))
        segunda = self._hecho(self._segunda(contrato))
        self.assertEqual(segunda.l10n_co_ne_rete_sumados_ids, primera)          # CC-02/CC-03: completó aportes del mes con ella
        with self.assertRaisesRegex(UserError, 'lo tuvo en cuenta'):
            primera.action_payslip_cancel()

    def test_en_una_compania_no_colombiana_no_se_bloquea(self):
        primera, _segunda = self._mes_cerrado()
        with patch.object(type(self.company), '_ne_es_colombia', lambda compania: False):
            primera.action_payslip_cancel()
        self.assertEqual(primera.state, 'cancel')

    # ── huella (C-24) ────────────────────────────────────────────────
    def test_cancelar_un_recibo_anterior_deja_el_cierre_desactualizado(self):
        contrato = self._contrato()
        primera = self._hecho(self._primera(contrato))
        segunda = self._segunda(contrato)
        self.assertEqual(segunda.l10n_co_ne_huella_calculo, segunda._ne_huella_calculo())
        primera.write({'state': 'paid'})
        self.assertEqual(segunda.l10n_co_ne_huella_calculo, segunda._ne_huella_calculo(), 'Pagar el anterior no cambia sus cifras')
        primera.write({'state': 'cancel'})
        self.assertNotEqual(segunda.l10n_co_ne_huella_calculo, segunda._ne_huella_calculo())

    # ── parámetro de la base ─────────────────────────────────────────
    def test_el_parametro_trae_la_base_aprobada(self):
        self.assertEqual(self._recibo(self._contrato(), date(2026, 9, 1), date(2026, 9, 15), calculado=False)._ne_rete_parametro(), BASE_APROBADA)

    def test_parametro_con_otra_forma_es_un_error_que_lo_nombra(self):
        contrato = self._contrato(periodicidad='monthly')
        sin_clave = {k: v for k, v in BASE_APROBADA.items() if k != 'reglas_excluidas'}
        for dia, malo in enumerate((sin_clave, dict(BASE_APROBADA, otra=[]), dict(BASE_APROBADA, categorias=[]), dict(BASE_APROBADA, reglas_excluidas='CO_AUX_TRANS'), ['DEV_SAL']), 1):
            self._nuevo_valor(malo, desde=date(2026, 8, dia))
            recibo = self._recibo(contrato, date(2026, 8, dia), date(2026, 8, 31), calculado=False)
            with self.subTest(valor=malo), self.assertRaisesRegex(UserError, PARAMETRO):
                recibo._ne_rete_parametro()

    def test_regla_incluida_y_regla_excluida(self):
        recibo = self._recibo(self._contrato(periodicidad='monthly'), date(2026, 9, 1), date(2026, 9, 30),
                              novedades=[('CO_BONIF_NOSAL', 1000000.0), ('CO_AUX_ALIM', 500000.0), ('CO_DOTACION', 200000.0)])
        self.assertGreater(self._total(recibo, 'CO_DOTACION'), 0.0, 'Premisa: la regla excluida está en el recibo')
        self.assertAlmostEqual(self._total(recibo, 'CO_RETEFUENTE_BASE_GROSS'), 13500000.0, delta=1.0)          # Q-125: el auxilio de alimentación entra; la dotación no
        self.assertAlmostEqual(-self._total(recibo, 'CO_RETEFUENTE'), self._oraculo(recibo, 13500000.0, 12000000.0, **self._aportes(recibo)), delta=1.0)

    def test_un_concepto_no_salarial_de_la_empresa_entra_y_un_valor_nuevo_lo_excluye(self):
        self.env['hr.salary.rule'].create({
            'name': 'Bono Propio de la Empresa', 'code': 'X_BONO_PROPIO', 'struct_id': self.general.id, 'sequence': 45,
            'category_id': self.env.ref('l10n_co_nomina_electronica.hr_salary_rule_category_devengados_no_salariales').id,
            'condition_select': 'none', 'amount_select': 'fix', 'amount_fix': 700000.0, 'quantity': '1.0', 'l10n_co_pila_origen_no_salarial': 'naturaleza'})
        contrato = self._contrato(periodicidad='monthly')
        recibo = self._recibo(contrato, date(2026, 9, 1), date(2026, 9, 30))
        self.assertAlmostEqual(self._total(recibo, 'CO_RETEFUENTE_BASE_GROSS'), 12700000.0, delta=1.0)
        self._nuevo_valor(dict(BASE_APROBADA, reglas_excluidas=BASE_APROBADA['reglas_excluidas'] + ['X_BONO_PROPIO']))
        recibo.compute_sheet()
        self.assertAlmostEqual(self._total(recibo, 'CO_RETEFUENTE_BASE_GROSS'), 12000000.0, delta=1.0)

    def test_el_apoyo_del_aprendiz_cuenta_una_sola_vez(self):
        contrato = self._contrato(salario=1750905.0, periodicidad='monthly', l10n_co_pila_tipo_cotizante='19')
        recibo = self._recibo(contrato, date(2026, 9, 1), date(2026, 9, 30))
        self.assertAlmostEqual(self._total(recibo, 'CO_RETEFUENTE_BASE_GROSS'), 1750905.0, delta=1.0)

    def test_en_la_liquidacion_la_base_del_mes_no_lleva_prima_cesantias_intereses_ni_indemnizacion(self):
        recibo = self._recibo(self._contrato(), date(2024, 1, 1), date(2026, 9, 15), estructura=self.liquidacion, calculado=False)
        codigos = recibo._ne_rete_codigos_base(self.liquidacion.rule_ids)
        self.assertTrue({'CO_LIQ_SALARIOS', 'CO_APOYO_SOST', 'CO_LIQ_VACACIONES'} <= codigos)
        self.assertFalse({'CO_LIQ_PRIMA', 'CO_LIQ_CESANTIAS', 'CO_LIQ_INT_CES', 'CO_LIQ_INDEMNIZACION'} & codigos)

    def test_liquidacion_retiene_el_mes_con_los_recibos_anteriores_y_sin_la_prima(self):
        contrato = self._contrato(salario=20000000.0, date_end=date(2026, 9, 30))
        primera = self._hecho(self._primera(contrato))
        liquidacion = self._recibo(contrato, contrato.date_start, date(2026, 9, 30), estructura=self.liquidacion)
        propia = sum(self._total(liquidacion, c) for c in liquidacion._ne_rete_codigos_base(self.liquidacion.rule_ids))
        salarial = sum(liquidacion.line_ids.filtered(lambda l: l.category_id.code in ('DEV_SAL', 'HEX')).mapped('total'))
        reales = self._aportes(primera)
        reales['aporte_salud'] -= self._total(liquidacion, 'CO_LIQ_SALUD')
        reales['aporte_pension'] -= self._total(liquidacion, 'CO_LIQ_PENSION')
        esperado = self._oraculo(liquidacion, propia + self._total(primera, 'CO_RETEFUENTE_BASE_GROSS'),
                                 salarial + self._total(primera, 'CO_RETEFUENTE_BASE_IBC'), fecha_mes=date(2026, 9, 30), **reales)
        self.assertGreater(esperado, 0.0)
        self.assertAlmostEqual(liquidacion.l10n_co_ne_rete_a_descontar, esperado, delta=1.0)
        self.assertGreater(self._total(liquidacion, 'CO_LIQ_PRIMA'), 0.0, 'Premisa: la liquidación trae prima')
        self._hecho(liquidacion)
        self._no_se_anula(primera, liquidacion)

    # ── la retención no cabe en el recibo de cierre ──────────────────
    def _no_cabe(self):
        contrato = self._contrato()
        self._hecho(self._primera(contrato, novedades=[('CO_COMISIONES', 30000000.0)]))
        return self._segunda(contrato)

    def test_se_retiene_lo_disponible_y_el_neto_queda_en_cero(self):
        recibo = self._no_cabe()
        disponible = self._total(recibo, 'CO_BASICO') + self._total(recibo, 'CO_SALUD_EMP') + self._total(recibo, 'CO_PENSION_EMP') + self._total(recibo, 'CO_FSP')
        self.assertAlmostEqual(recibo.l10n_co_ne_rete_disponible, disponible, delta=0.01)
        self.assertAlmostEqual(-self._total(recibo, 'CO_RETEFUENTE'), disponible, delta=0.01)
        self.assertAlmostEqual(recibo.l10n_co_ne_rete_faltante, recibo.l10n_co_ne_rete_a_descontar - disponible, delta=0.01)
        self.assertGreater(recibo.l10n_co_ne_rete_faltante, 0.0)
        self.assertAlmostEqual(self._total(recibo, 'CO_NETO'), 0.0, delta=0.01)

    def test_confirmar_sin_autorizacion_es_un_error_con_las_tres_cifras(self):
        recibo = self._no_cabe()
        with self.assertRaisesRegex(UserError, 'Autorizo confirmar con retención incompleta') as error:
            self._confirmar(recibo)
        self.assertIn(recibo.employee_id.name, str(error.exception))
        self.assertEqual(recibo.state, 'verify')

    def test_solo_el_administrador_de_nomina_autoriza(self):
        recibo = self._no_cabe()
        oficial = self._usuario('hr_payroll.group_hr_payroll_user')
        with self.assertRaises(UserError):
            recibo.with_user(oficial).write({'l10n_co_ne_rete_autorizada': True})
        for campo, valor in (('l10n_co_ne_rete_autorizada', True), ('l10n_co_ne_rete_faltante', 1.0), ('l10n_co_ne_rete_autorizada_por', self.env.uid)):
            with self.subTest(campo=campo), self.assertRaises(UserError):
                self._primera(self._contrato(), calculado=False, **{campo: valor})
        with self.assertRaises(UserError):
            self.env['hr.payslip'].with_context(default_l10n_co_ne_rete_autorizada=True).create({
                'name': 'Con default', 'employee_id': recibo.employee_id.id, 'contract_id': recibo.contract_id.id, 'company_id': self.company.id,
                'struct_id': self.general.id, 'date_from': date(2026, 10, 1), 'date_to': date(2026, 10, 15)})
        administrador = self._usuario('hr_payroll.group_hr_payroll_manager')
        for campo in ('l10n_co_ne_rete_faltante', 'l10n_co_ne_rete_a_descontar', 'l10n_co_ne_rete_autorizada_fecha', 'l10n_co_ne_rete_autorizada_disponible'):
            with self.subTest(campo=campo), self.assertRaises(UserError):
                recibo.with_user(administrador).write({campo: False})
        recibo.with_user(administrador).write({'l10n_co_ne_rete_autorizada': True})
        self.assertEqual(recibo.l10n_co_ne_rete_autorizada_por, administrador)
        self.assertTrue(recibo.l10n_co_ne_rete_autorizada_fecha)
        self.assertTrue(self._confirmar(recibo).called)

    def test_no_se_autoriza_un_recibo_al_que_no_le_falta_nada(self):
        recibo = self._primera(self._contrato())
        with self.assertRaises(UserError):
            recibo.with_user(self._usuario('hr_payroll.group_hr_payroll_manager')).write({'l10n_co_ne_rete_autorizada': True})

    def test_la_autorizacion_se_conserva_con_las_mismas_cifras_y_se_borra_si_cambian(self):
        recibo = self._no_cabe()
        recibo.with_user(self._usuario('hr_payroll.group_hr_payroll_manager')).write({'l10n_co_ne_rete_autorizada': True})
        recibo.compute_sheet()
        self.assertTrue(recibo.l10n_co_ne_rete_autorizada)
        self.assertFalse(recibo.copy().l10n_co_ne_rete_autorizada)
        self.env['hr.payslip.input'].create({
            'payslip_id': recibo.id, 'input_type_id': self.env.ref('l10n_co_nomina_electronica.input_co_comisiones').id, 'code': 'CO_COMISIONES', 'amount': 100000.0})
        self.assertFalse(recibo.l10n_co_ne_rete_autorizada)
        self.assertFalse(recibo.l10n_co_ne_rete_autorizada_por)

    # ── neto negativo ────────────────────────────────────────────────
    def test_neto_negativo_no_se_confirma_y_nombra_las_deducciones(self):
        recibo = self._primera(self._contrato(l10n_co_ne_sindicato_partner_id=self.entidad.id), novedades=[('CO_SINDICATO', 9000000.0)])
        regla = self.general.rule_ids.filtered(lambda r: r.code == 'CO_SINDICATO')
        with self.assertRaisesRegex(UserError, 'neto negativo') as error:
            self._confirmar(recibo)
        self.assertIn(regla.name, str(error.exception))
        recibo.input_line_ids.write({'amount': 1000.0})
        recibo.compute_sheet()
        self.assertTrue(self._confirmar(recibo).called)

    def test_el_neto_negativo_no_se_revisa_en_reembolsos_ni_en_recibos_confirmados(self):
        recibo = self._primera(self._contrato(l10n_co_ne_sindicato_partner_id=self.entidad.id), novedades=[('CO_SINDICATO', 9000000.0)])
        with self.assertRaises(UserError):
            recibo._ne_validar_neto_no_negativo()
        recibo.write({'credit_note': True})
        recibo._ne_validar_neto_no_negativo()
        recibo.write({'credit_note': False, 'state': 'done'})
        recibo._ne_validar_neto_no_negativo()
