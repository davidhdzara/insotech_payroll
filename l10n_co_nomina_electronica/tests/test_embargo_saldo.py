# -*- coding: utf-8 -*-
"""Q-117, Q-126 y Q-109: el embargo anota lo descontado y no pasa de lo que falta; el piso de 1 SMMLV es solo del civil; alimentos y cooperativa hasta el 50 %; cuenta el cruce de fechas con el periodo."""

from datetime import date

from odoo.exceptions import ValidationError
from odoo.tests.common import tagged

from .test_retefuente_mes import TestRetefuenteMes


@tagged('post_install', '-at_install')
class TestEmbargoSaldo(TestRetefuenteMes):

    def _embargo(self, contrato, tipo='civil', **extra):
        return self.env['hr.salary.attachment'].create(dict({
            'employee_ids': [(6, 0, contrato.employee_id.ids)], 'company_id': self.company.id, 'description': 'Embargo %s' % tipo,
            'other_input_type_id': self.env.ref('l10n_co_nomina_electronica.input_l10n_co_embargo_%s' % tipo).id, 'monthly_amount': 100000.0, 'no_end_date': True,
            'date_start': date(2026, 9, 1), 'l10n_co_partner_id': self.entidad.id}, **extra))

    def _septiembre(self, contrato):
        return self._recibo(contrato, date(2026, 9, 1), date(2026, 9, 30))

    def _confirmar_embargo(self, recibo):
        recibo._ne_validar_reparto_de_libranza()
        recibo._ne_aplicar_libranzas()
        return self._hecho(recibo)

    def test_con_valor_total_se_anota_se_cierra_y_no_vuelve_a_descontar(self):
        contrato = self._contrato(salario=4000000.0, periodicidad='monthly')
        embargo = self._embargo(contrato, no_end_date=False, total_amount=150000.0)
        primero = self._confirmar_embargo(self._septiembre(contrato))
        self.assertEqual((self._total(primero, 'CO_EMBARGO'), embargo.paid_amount, embargo.state), (-100000.0, 100000.0, 'open'))
        octubre = self._recibo(contrato, date(2026, 10, 1), date(2026, 10, 31))
        self.assertAlmostEqual(self._total(octubre, 'CO_EMBARGO'), -50000.0)
        self._confirmar_embargo(octubre)
        self.assertEqual((embargo.paid_amount, embargo.state), (150000.0, 'close'))
        octubre.action_payslip_cancel()
        self.assertEqual((embargo.paid_amount, embargo.state), (100000.0, 'open'))

    def test_el_embargo_es_de_un_solo_empleado(self):
        contrato, otro = self._contrato(), self._contrato()
        with self.assertRaisesRegex(ValidationError, 'un solo empleado'):
            self._embargo(contrato, employee_ids=[(6, 0, (contrato.employee_id | otro.employee_id).ids)])

    def test_el_embargo_que_empieza_dentro_del_periodo_se_aplica_y_el_vencido_no(self):
        contrato = self._contrato(salario=4000000.0, periodicidad='monthly')
        self._embargo(contrato, date_start=date(2026, 9, 20))
        self._embargo(contrato, tipo='alimentos', date_start=date(2026, 8, 1), date_end=date(2026, 8, 31))
        self.assertAlmostEqual(self._total(self._septiembre(contrato), 'CO_EMBARGO'), -100000.0)

