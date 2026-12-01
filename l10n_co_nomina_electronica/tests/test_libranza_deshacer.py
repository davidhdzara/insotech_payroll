# -*- coding: utf-8 -*-
"""Q-115: anular o volver a borrador una nómina con libranza deja la asignación como estaba, y al rehacerla se descuenta una sola vez."""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .test_retefuente_mes import TestRetefuenteMes


@tagged('post_install', '-at_install')
class TestLibranzaDeshacer(TestRetefuenteMes):

    def _con_libranza(self, cuota=300000.0, total=300000.0, **extra):
        contrato = self._contrato(salario=3000000.0, periodicidad='monthly')
        asignacion = self.env['hr.salary.attachment'].create(dict({
            'employee_ids': [(6, 0, contrato.employee_id.ids)], 'company_id': self.company.id, 'description': 'Libranza Q115',
            'other_input_type_id': self.env.ref('l10n_co_nomina_electronica.input_l10n_co_libranza').id, 'monthly_amount': cuota, 'total_amount': total, 'no_end_date': False,
            'date_start': date(2026, 9, 1), 'l10n_co_partner_id': self.entidad.id}, **extra))
        return contrato, asignacion

    def _septiembre(self, contrato):
        return self._recibo(contrato, date(2026, 9, 1), date(2026, 9, 30))

    def _confirmar_libranza(self, recibo):
        recibo._ne_validar_reparto_de_libranza()
        recibo._ne_aplicar_libranzas()
        return self._hecho(recibo)

    def test_volver_a_borrador_reabre_y_al_rehacer_se_descuenta_una_sola_vez(self):
        contrato, asignacion = self._con_libranza()
        fin = asignacion.date_end
        recibo = self._confirmar_libranza(self._septiembre(contrato))
        self.assertEqual((asignacion.state, asignacion.paid_amount), ('close', 300000.0))
        recibo.write({'state': 'draft'})          # el camino que no pasa por el botón
        self.assertEqual((asignacion.state, asignacion.paid_amount, asignacion.date_end), ('open', 0.0, fin))
        recibo.compute_sheet()
        self.assertAlmostEqual(self._total(recibo, 'CO_LIBRANZAS'), -300000.0)
        self._confirmar_libranza(recibo)
        self.assertEqual((asignacion.state, asignacion.paid_amount), ('close', 300000.0))

    def test_cancelar_dos_veces_no_devuelve_dos_veces(self):
        contrato, asignacion = self._con_libranza(total=900000.0)
        recibo = self._confirmar_libranza(self._septiembre(contrato))
        recibo.action_payslip_cancel()
        recibo.action_payslip_draft()
        self.assertEqual((asignacion.state, asignacion.paid_amount), ('open', 0.0))

    def test_un_cierre_a_mano_no_se_reabre_y_el_reparto_viejo_no_se_aplica(self):
        contrato, asignacion = self._con_libranza(total=900000.0)
        recibo = self._confirmar_libranza(self._septiembre(contrato))
        asignacion.action_done()
        recibo.action_payslip_cancel()
        self.assertEqual((asignacion.state, asignacion.paid_amount), ('close', 0.0))
        recibo.action_payslip_draft()
        recibo.compute_sheet()
        self.assertFalse(recibo.line_ids.filtered(lambda l: l.code == 'CO_LIBRANZAS' and l.total))
        self.assertFalse(recibo._ne_filas_de_libranza(aplicadas=False))
        self._confirmar_libranza(recibo)
        self.assertEqual(asignacion.paid_amount, 0.0)

    def test_confirmar_con_un_reparto_distinto_de_la_linea_pide_recalcular(self):
        contrato, _asignacion = self._con_libranza(total=900000.0)
        recibo = self._septiembre(contrato)
        recibo._ne_filas_de_libranza(aplicadas=False).amount = 100000.0
        with self.assertRaisesRegex(UserError, 'Calcular hoja'):
            recibo._ne_validar_reparto_de_libranza()
        recibo.compute_sheet()
        recibo._ne_validar_reparto_de_libranza()
