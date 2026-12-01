# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Freno: una ausencia aprobada que no quedó completa en las entradas de trabajo detiene el cálculo y la confirmación.

La entrada faltante se simula en la base (en un Odoo corregido las entradas salen bien): ``UPDATE`` directo, porque cambiar por el ORM una entrada de una ausencia cancela la ausencia."""

from datetime import date
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from . import test_retefuente_mes
from .common_version import crear_empleado_con_contrato

INICIO, FIN = date(2026, 9, 1), date(2026, 9, 30)
DESDE, HASTA, FALTA = date(2026, 9, 14), date(2026, 9, 18), date(2026, 9, 16)
NO_QUEDARON = 'no quedaron bien en las entradas de trabajo'


@tagged('post_install', '-at_install')
class TestEntradasDeAusencia(test_retefuente_mes.MontajeRetencionMes):

    # ── apoyo ────────────────────────────────────────────────────────
    def _con_ausencia(self, desde=DESDE, hasta=HASTA):
        """Recibo de septiembre calculado, con vacaciones aprobadas y sus entradas de trabajo."""
        contrato = self._contrato(1800000.0, 'monthly')
        contrato.generate_work_entries(INICIO, FIN)
        ausencia = self.env['hr.leave'].create({
            'employee_id': contrato.employee_id.id, 'holiday_status_id': self.env.ref('l10n_co_nomina_electronica.hr_leave_type_co_vac').id,
            'request_date_from': desde, 'request_date_to': hasta})
        ausencia.action_approve(check_state=False)
        self.assertEqual(ausencia.state, 'validate')
        return self._recibo(contrato, INICIO, FIN), ausencia

    def _sin_entradas_generadas(self):
        """Contrato con vacaciones aprobadas y sin ninguna entrada de trabajo del mes: el nativo las genera al calcular."""
        _empleado, contrato = crear_empleado_con_contrato(
            self.env, self.company, 1800000.0, test_retefuente_mes.INGRESO, self.general.type_id, nombre='Empleado Sin Entradas', schedule_pay='monthly')
        ausencia = self.env['hr.leave'].create({
            'employee_id': contrato.employee_id.id, 'holiday_status_id': self.env.ref('l10n_co_nomina_electronica.hr_leave_type_co_vac').id,
            'request_date_from': DESDE, 'request_date_to': HASTA})
        ausencia.action_approve(check_state=False)
        self.assertEqual(ausencia.state, 'validate')
        self.assertFalse(self.env['hr.work.entry'].search_count([('employee_id', '=', contrato.employee_id.id), ('date', '>=', INICIO), ('date', '<=', FIN)]),
                         'Premisa: sin entradas generadas')
        return contrato, ausencia

    def _entrada(self, ausencia, dia=FALTA):
        entrada = self.env['hr.work.entry'].search([('leave_id', '=', ausencia.id), ('date', '=', dia), ('state', 'in', ('draft', 'validated'))])
        self.assertEqual(len(entrada), 1, 'Premisa: el día tiene una entrada de la ausencia')
        return entrada

    def _dañar(self, entrada, cambio, *valores):
        self.env.flush_all()
        self.env.cr.execute('UPDATE hr_work_entry SET %s WHERE id = %%s' % cambio, (*valores, entrada.id))
        entrada.invalidate_recordset()

    def _como_trabajado(self, recibo, entrada):
        """El síntoma de junio de 2026: ese día queda como asistencia, sin la ausencia."""
        self._dañar(entrada, 'leave_id = NULL, work_entry_type_id = %s', recibo._ne_tipo_asistencia().id)

    def _confirmar(self, recibo):
        for nombre in ('_ne_validar_cuenta_neto', '_ne_validar_pacto_no_salarial', '_ne_validar_afiliaciones', '_ne_validar_cuentas_reintegro', '_action_create_account_move'):
            self.patch(type(recibo), nombre, lambda recibos, *a, **k: None)
        recibo.action_payslip_done()

    def _se_detiene(self, accion, recibo, ausencia, dia=FALTA):
        with self.assertRaisesRegex(UserError, NO_QUEDARON) as caso, self.env.cr.savepoint():
            accion()
        texto = str(caso.exception)
        for dato in (recibo.employee_id.name, ausencia.holiday_status_id.name, dia.strftime('%d/%m/%Y'), 'avise a soporte'):
            self.assertIn(dato, texto)
        return texto

    # ── pruebas ──────────────────────────────────────────────────────
    def test_con_las_entradas_completas_calcula_y_confirma(self):
        recibo, _ausencia = self._con_ausencia()
        self.assertFalse(recibo._ne_ausencias_sin_entradas())
        recibo.compute_sheet()
        self._confirmar(recibo)
        self.assertEqual(recibo.state, 'validated')

    def test_un_dia_de_la_ausencia_sin_su_entrada_detiene_el_calculo_y_la_confirmacion(self):
        recibo, ausencia = self._con_ausencia()
        self._como_trabajado(recibo, self._entrada(ausencia))
        self.assertEqual(recibo._ne_ausencias_sin_entradas(), [(ausencia, [FALTA], [])])
        self._se_detiene(recibo.compute_sheet, recibo, ausencia)
        self._se_detiene(lambda: self._confirmar(recibo), recibo, ausencia)
        self.assertEqual(recibo.state, 'draft')

    def test_una_entrada_en_conflicto_no_cuenta(self):
        recibo, ausencia = self._con_ausencia()
        self._dañar(self._entrada(ausencia), "state = 'conflict'")
        self._se_detiene(recibo.compute_sheet, recibo, ausencia)

    def test_las_horas_repetidas_detienen(self):
        recibo, ausencia = self._con_ausencia()
        entrada = self._entrada(ausencia)
        self._dañar(entrada, 'duration = %s', entrada.duration * 2)
        texto = self._se_detiene(recibo.compute_sheet, recibo, ausencia)
        self.assertIn('más horas de ausencia que la jornada', texto)

    def test_una_ausencia_fuera_del_periodo_no_detiene(self):
        recibo, ausencia = self._con_ausencia(date(2026, 10, 5), date(2026, 10, 7))
        self.env.flush_all()
        self.env.cr.execute('UPDATE hr_work_entry SET leave_id = NULL WHERE leave_id = %s', (ausencia.id,))
        self.env.invalidate_all()
        self.assertFalse(recibo._ne_ausencias_sin_entradas())
        recibo.compute_sheet()

    def test_el_recalculo_automatico_del_nativo_no_se_detiene(self):
        """Rechazar o cambiar una ausencia recalcula los borradores: ahí no se detiene, para poder corregir; el cálculo que pide el usuario sí."""
        recibo, ausencia = self._con_ausencia()
        self._como_trabajado(recibo, self._entrada(ausencia))
        with patch.object(type(recibo), 'action_refresh_from_work_entries', lambda recibos: recibos.compute_sheet()):
            ausencia._recompute_payslips()
        self._se_detiene(recibo.compute_sheet, recibo, ausencia)

    def test_un_recibo_recien_creado_sin_entradas_generadas_calcula(self):
        """Las entradas se generan dentro del cálculo: revisar antes detenía un recibo correcto."""
        contrato, ausencia = self._sin_entradas_generadas()
        recibo = self._recibo(contrato, INICIO, FIN, calculado=False)
        recibo.compute_sheet()
        self.assertTrue(recibo.line_ids)
        self.assertTrue(self._entrada(ausencia))
        self.assertFalse(recibo._ne_ausencias_sin_entradas())

    def test_el_lote_crea_y_calcula_en_la_misma_operacion(self):
        contrato, ausencia = self._sin_entradas_generadas()
        lote = self.env['hr.payslip.run'].create({
            'name': 'Lote Entradas', 'date_start': INICIO, 'date_end': FIN, 'company_id': self.company.id, 'structure_id': self.general.id})
        lote.generate_payslips(employee_ids=contrato.employee_id.ids)
        recibo = lote.slip_ids
        self.assertEqual((len(recibo), recibo.version_id), (1, contrato))
        self.assertTrue(recibo.line_ids)
        self.assertTrue(self._entrada(ausencia))
        self.assertFalse(recibo._ne_ausencias_sin_entradas())
