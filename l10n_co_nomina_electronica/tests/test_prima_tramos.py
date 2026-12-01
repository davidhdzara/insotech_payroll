# -*- coding: utf-8 -*-
"""Prima con cambio de sueldo fijo: promedio proporcional por tramos, cada sueldo (con su auxilio) pesado por sus días. Junio, diciembre y liquidación.

Porte a v19 (v18 .369): un cambio de sueldo es otra versión del mismo contrato y el recibo de prima toma la del inicio del semestre. NO EJECUTADAS en Odoo en v19.

Mes comercial de 30 días. Dos meses a 2.000.000 (con auxilio de transporte) y cuatro a 4.000.000 (sin él): base fija = ((2.000.000 + auxilio) × 60 + 4.000.000 × 120) ÷ 180; prima = base × 180 ÷ 360."""

import calendar
from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .common_version import crear_aumento, crear_empleado_con_contrato
from .test_retefuente_mes import MontajeRetencionMes

_BAJO, _ALTO = 2000000.0, 4000000.0
_EXTERNO = 'CO_PRIMA_SUELDO_EXT'


@tagged('post_install', '-at_install')
class TestPrimaTramos(MontajeRetencionMes):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company.l10n_co_ne_febrero_modo = '30'
        cls.prima = cls.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_prima')

    def _aux(self):
        return self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_aux_transporte', date(2026, 6, 30))

    def _trabajador(self, salario=_BAJO):
        """La primera versión del contrato (desde el 1 de enero); los cambios de sueldo se agregan con ``_cambio``."""
        _empleado, version = crear_empleado_con_contrato(
            self.env, self.company, salario, date(2026, 1, 1), self.tipo, nombre='Empleado Prima Tramos %s' % self._siguiente(), schedule_pay='monthly')
        return version

    def _siguiente(self):
        type(self).n += 1
        return type(self).n

    def _vigente(self, contrato, dia):
        return contrato.employee_id._get_version(dia)

    def _cambio(self, contrato, desde, sueldo):
        """v19: un cambio de sueldo es otra versión del mismo contrato desde ``desde``."""
        actual = self._vigente(contrato, desde)
        if actual.wage == sueldo:
            return actual
        return crear_aumento(self.env, contrato.employee_id, actual, desde, sueldo)

    def _mes(self, contrato, mes, sueldo=None):
        if sueldo:
            self._cambio(contrato, date(2026, mes, 1), sueldo)
        recibo = self._recibo(self._vigente(contrato, date(2026, mes, 1)), date(2026, mes, 1), date(2026, mes, calendar.monthrange(2026, mes)[1]))
        return self._hecho(recibo)

    def _de_prima(self, contrato, desde=date(2026, 1, 1), hasta=date(2026, 6, 30), novedades=()):
        return self._recibo(contrato, desde, hasta, estructura=self.prima, novedades=novedades)

    def _aviso(self, recibo):
        recibo.invalidate_recordset(['l10n_co_ne_aviso_variables'])
        return recibo.l10n_co_ne_aviso_variables or ''

    def _filas(self, recibo):
        return [f.name for f in recibo.l10n_co_calculo_ids if (f.name or '').startswith(('Base de la prima por sueldo', 'Sueldo del', 'Base fija de la prima'))]

    def _comprobar(self, recibo, base, codigo_valor='CO_PRIMA_VALOR'):
        self.assertAlmostEqual(self._total(recibo, codigo_valor), base * 180 / 360, delta=1.0)

    # ── junio, diciembre, liquidación ──
    def test_aumento_en_junio_pesa_cada_sueldo_por_sus_dias(self):
        contrato = self._trabajador()
        self._mes(contrato, 1)
        self._mes(contrato, 2)
        for mes in (3, 4, 5):
            self._mes(contrato, mes, _ALTO)
        prima = self._de_prima(contrato)          # junio todavía sin nómina: el sueldo vigente
        base = ((_BAJO + self._aux()) * 60 + _ALTO * 120) / 180
        self.assertAlmostEqual(self._total(prima, 'CO_PRIMA_BASE'), base, delta=0.01)
        self._comprobar(prima, base)
        self.assertEqual(len(self._filas(prima)), 4, self._filas(prima))          # sección, dos tramos y la base
        aviso = self._aviso(prima)
        self.assertNotIn('bajó el sueldo', aviso)
        self.assertNotIn('Sueldo fijo promedio', aviso)

    def test_rebaja_en_diciembre_no_toma_el_ultimo_sueldo_y_avisa(self):
        contrato = self._trabajador(_ALTO)
        self._mes(contrato, 7)
        self._mes(contrato, 8)
        for mes in (9, 10, 11):
            self._mes(contrato, mes, _BAJO)
        prima = self._de_prima(contrato, date(2026, 7, 1), date(2026, 12, 31))
        base = (_ALTO * 60 + (_BAJO + self._aux()) * 120) / 180
        self._comprobar(prima, base)
        aviso = self._aviso(prima)
        self.assertIn('bajó el sueldo', aviso)
        self.assertIn(contrato.employee_id.name, aviso)

    def test_en_la_liquidacion_tambien_se_promedia(self):
        contrato = self._trabajador()
        self._mes(contrato, 1)
        self._mes(contrato, 2)
        for mes in (3, 4, 5):
            self._mes(contrato, mes, _ALTO)
        liquidacion = self._recibo(contrato, date(2026, 1, 1), date(2026, 6, 30), estructura=self.liquidacion)
        base = ((_BAJO + self._aux()) * 60 + _ALTO * 120) / 180
        self._comprobar(liquidacion, base, 'CO_LIQ_PRIMA')
        self.assertTrue(self._filas(liquidacion))

    def test_con_un_solo_sueldo_nada_cambia(self):
        contrato = self._trabajador(_ALTO)
        for mes in range(1, 6):
            self._mes(contrato, mes)
        prima = self._de_prima(contrato)
        self.assertAlmostEqual(self._total(prima, 'CO_PRIMA_BASE'), _ALTO, delta=0.001)
        self.assertFalse(self._filas(prima))
        self.assertIsNone(prima._ne_prima_tramos_huella())
        self.assertFalse(self._aviso(prima))

    # ── días sin nómina y recibos sin sueldo ──
    def test_meses_sin_nomina_toman_el_vigente_con_aviso_o_la_novedad(self):
        contrato = self._trabajador(_ALTO)
        contrato.date_version = date(2026, 4, 1)          # el contrato empieza en enero y su primer registro rige desde abril: de enero a marzo no hay ningún dato
        self.assertEqual(contrato.contract_date_start, date(2026, 1, 1), 'Premisa: el contrato sigue empezando en enero')
        self._mes(contrato, 4)
        self._mes(contrato, 5)
        sin = self._de_prima(contrato)
        self._comprobar(sin, _ALTO)
        self.assertIn('Sueldo fijo promedio de los días sin nómina', self._aviso(sin))
        sin.action_payslip_cancel()
        con = self._de_prima(contrato, novedades=[(_EXTERNO, _BAJO)])
        self._comprobar(con, ((_BAJO + self._aux()) * 90 + _ALTO * 90) / 180)
        self.assertNotIn('Sueldo fijo promedio de los días sin nómina', self._aviso(con))
        con.action_payslip_cancel()
        with self.assertRaisesRegex(UserError, 'mayor que cero'):
            self._de_prima(contrato, novedades=[(_EXTERNO, 0.0)])

    def test_un_recibo_sin_sueldo_toma_el_del_tramo_anterior(self):
        contrato = self._trabajador()
        self._mes(contrato, 1)
        self._mes(contrato, 2)
        marzo = self._mes(contrato, 3, _ALTO)
        marzo.line_ids.filtered(lambda l: l.code == 'CO_BASICO').unlink()          # como un mes completo de vacaciones: sin línea de sueldo
        self._mes(contrato, 4)
        self._mes(contrato, 5)
        self._comprobar(self._de_prima(contrato), ((_BAJO + self._aux()) * 90 + _ALTO * 90) / 180)

    def test_un_ajuste_manual_del_sueldo_no_es_un_cambio_de_sueldo(self):
        contrato = self._trabajador(_ALTO)
        self._mes(contrato, 1)
        febrero = self._recibo(contrato, date(2026, 2, 1), date(2026, 2, 28))
        regla = self.general.rule_ids.filtered(lambda r: r.code == 'CO_BASICO')
        self.env['l10n.co.payslip.ajuste'].create({'slip_id': febrero.id, 'salary_rule_id': regla.id, 'quantity': 1.0, 'rate': 100.0, 'amount': _BAJO})          # el total digitado como importe
        febrero.compute_sheet()
        self._hecho(febrero)
        self.assertAlmostEqual(self._total(febrero, 'CO_BASICO'), _BAJO, delta=1.0, msg='Premisa: el ajuste quedó en la línea')
        for mes in (3, 4, 5):
            self._mes(contrato, mes)
        prima = self._de_prima(contrato)
        self._comprobar(prima, _ALTO)
        self.assertIsNone(prima._ne_prima_tramos_huella())

    # ── huella y provisión ──
    def test_una_nomina_confirmada_despues_con_otro_sueldo_exige_recalcular(self):
        contrato = self._trabajador(_ALTO)
        for mes in (1, 2):
            self._mes(contrato, mes)
        bajo = self._cambio(contrato, date(2026, 3, 1), _BAJO)
        marzo = self._recibo(bajo, date(2026, 3, 1), date(2026, 3, 31), calculado=False)
        self._cambio(contrato, date(2026, 4, 1), _ALTO)
        marzo.compute_sheet()
        for mes in (4, 5):
            self._mes(contrato, mes)
        prima = self._de_prima(contrato)
        antes = prima._ne_huella_calculo()
        self._hecho(marzo)
        self.assertNotEqual(prima._ne_huella_calculo(), antes)
        self.assertTrue(prima._ne_prima_tramos_huella())

    def test_la_provision_de_las_nominas_iguala_la_prima_promediada(self):
        contrato = self._trabajador()
        meses = [self._mes(contrato, 1), self._mes(contrato, 2)]
        meses += [self._mes(contrato, mes, _ALTO) for mes in (3, 4, 5, 6)]
        prima = self._de_prima(contrato)
        provisionado = sum(self._total(r, 'CO_PROV_PRIMA') for r in meses)
        self.assertAlmostEqual(self._total(prima, 'CO_PRIMA_VALOR'), provisionado, delta=2.0)

    def test_un_cambio_de_sueldo_en_meses_sin_nomina_sale_de_las_versiones(self):
        """Solo v19: sin nóminas en el sistema y con un aumento en marzo, cada día lleva el sueldo de su versión, aunque el recibo tome la del inicio del semestre; no hace falta la novedad ni hay aviso."""
        contrato = self._trabajador()
        self._cambio(contrato, date(2026, 3, 1), _ALTO)
        prima = self._de_prima(contrato)
        self.assertEqual(prima.version_id, contrato, 'Premisa: el recibo lleva la versión del inicio')
        self._comprobar(prima, ((_BAJO + self._aux()) * 60 + _ALTO * 120) / 180)
        self.assertTrue(prima._ne_prima_tramos_huella())
        self.assertNotIn('Sueldo fijo promedio de los días sin nómina', self._aviso(prima))

    def test_la_novedad_digitada_manda_sobre_la_version_en_los_meses_sin_nomina(self):
        contrato = self._trabajador()
        self._cambio(contrato, date(2026, 3, 1), _ALTO)
        prima = self._de_prima(contrato, novedades=[(_EXTERNO, _ALTO)])          # enero a mayo: la novedad; junio (el mes que se liquida): su versión
        self._comprobar(prima, _ALTO)
