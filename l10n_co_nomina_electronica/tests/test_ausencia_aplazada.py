# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-124 (porte a v19): en compañía colombiana la ausencia «por aplazar» no se reporta al mes siguiente por ninguno de los caminos nativos; rechazarla sigue permitido."""

from datetime import date
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests.common import tagged
from odoo.tools.misc import format_date

from . import test_novedad_ausencia, test_retefuente_mes

_Q112 = test_novedad_ausencia.TestNovedadAusencia          # solo sus ayudas: heredar la clase correría otra vez sus pruebas
_ACTIVIDAD = 'hr_payroll_holidays.mail_activity_data_hr_leave_to_defer'
_MENSAJE = 'se reporta en el mes en que ocurrió'


@tagged('post_install', '-at_install')
class TestAusenciaAplazada(test_retefuente_mes.MontajeRetencionMes):

    _mensual = _Q112._mensual
    _calculado_antes = _Q112._calculado_antes
    _confirmar = _Q112._confirmar
    _registrar = _Q112._registrar
    _pagado_con_novedad = _Q112._pagado_con_novedad

    def _aplazada(self):
        original = self._pagado_con_novedad()
        ausencia = self._registrar(original.version_id)
        self.assertEqual(ausencia.payslip_state, 'blocked', 'Premisa: registrada sobre un periodo pagado')
        return ausencia

    def _entradas(self, ausencia):
        return self.env['hr.work.entry'].search([('employee_id', '=', ausencia.employee_id.id)]).sorted(lambda e: (e.date, e.id)).mapped(lambda e: (e.date, e.work_entry_type_id.code, e.duration))

    def test_ningun_camino_la_pasa_al_mes_siguiente(self):
        ausencia = self._aplazada()
        ausencia.employee_id.version_id.generate_work_entries(ausencia.request_date_to.replace(month=10, day=1), ausencia.request_date_to.replace(month=10, day=31))
        antes = self._entradas(ausencia)
        actividad = ausencia.activity_schedule(_ACTIVIDAD, user_id=self.env.uid)
        caminos = (('reportar al siguiente periodo', ausencia.action_report_to_next_month), ('marcar', lambda: ausencia.activity_feedback([_ACTIVIDAD])),
                   ('cerrar la actividad', actividad.action_done), ('escritura', lambda: ausencia.write({'payslip_state': 'done'})))
        for nombre, camino in caminos:
            with self.subTest(camino=nombre):
                with self.assertRaises(UserError) as error:
                    camino()
                for texto in (_MENSAJE, ausencia.employee_id.name, 'recibo nuevo'):
                    self.assertIn(texto, error.exception.args[0])
        self.assertEqual((ausencia.payslip_state, self._entradas(ausencia)), ('blocked', antes))

    def _avisos(self, recibo):
        """Sin invalidar a mano: el campo almacenado se rehace solo por sus dependencias."""
        return [aviso['message'] for aviso in (recibo.issues or {}).values() if 'por aplazar' in aviso['message'] and aviso['level'] == 'warning']

    def test_otro_periodo_avisa_en_el_recibo_y_en_el_lote_hasta_que_se_rechaza(self):
        ausencia = self._aplazada()
        octubre = self._recibo(ausencia.employee_id.version_id, date(2026, 10, 1), date(2026, 10, 31), calculado=False)
        aviso = self._avisos(octubre)
        self.assertEqual(len(aviso), 1)
        for texto in (ausencia.employee_id.name, format_date(self.env, ausencia.request_date_from), 'recibo nuevo'):
            self.assertIn(texto, aviso[0])
        lote = self.env['hr.payslip.run'].create({'name': 'Lote Q-124', 'company_id': octubre.company_id.id, 'date_start': date(2026, 10, 1), 'date_end': date(2026, 10, 31)})
        octubre.payslip_run_id = lote
        self.assertEqual(lote.payslips_with_issues, 1)
        ausencia.action_refuse()
        self.assertFalse(self._avisos(octubre))

    def test_el_aviso_aparece_en_un_borrador_que_ya_existia(self):
        original = self._pagado_con_novedad()
        octubre = self._recibo(original.version_id, date(2026, 10, 1), date(2026, 10, 31), calculado=False)
        self.assertFalse(self._avisos(octubre))
        self._registrar(original.version_id)
        self.assertEqual(len(self._avisos(octubre)), 1)

    def test_una_compania_de_otro_pais_no_lleva_el_aviso(self):
        ausencia = self._aplazada()
        with patch.object(type(ausencia.employee_company_id), '_ne_es_colombia', lambda s: False):
            octubre = self._recibo(ausencia.employee_id.version_id, date(2026, 10, 1), date(2026, 10, 31), calculado=False)
            self.assertFalse(self._avisos(octubre))

    def test_rechazarla_sigue_permitido(self):
        ausencia = self._aplazada()
        ausencia.action_refuse()
        self.assertEqual(ausencia.state, 'refuse')

    def test_una_compania_de_otro_pais_conserva_el_nativo(self):
        ausencia = self._aplazada()
        with patch.object(type(ausencia.employee_company_id), '_ne_es_colombia', lambda s: False):
            ausencia.activity_feedback([_ACTIVIDAD])
        self.assertEqual(ausencia.payslip_state, 'done')
