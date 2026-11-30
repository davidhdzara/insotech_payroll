# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-124 (porte a v19): en compañía colombiana la ausencia «por aplazar» no se reporta al mes siguiente por ninguno de los caminos nativos; rechazarla sigue permitido."""

from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests.common import tagged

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

    def test_rechazarla_sigue_permitido(self):
        ausencia = self._aplazada()
        ausencia.action_refuse()
        self.assertEqual(ausencia.state, 'refuse')

    def test_una_compania_de_otro_pais_conserva_el_nativo(self):
        ausencia = self._aplazada()
        with patch.object(type(ausencia.employee_company_id), '_ne_es_colombia', lambda s: False):
            ausencia.activity_feedback([_ACTIVIDAD])
        self.assertEqual(ausencia.payslip_state, 'done')
