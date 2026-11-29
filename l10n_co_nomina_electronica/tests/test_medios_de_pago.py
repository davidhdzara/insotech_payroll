# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-120: el medio de pago de la nómina electrónica usa los códigos del Anexo Técnico V1.0, tabla 5.3.3.2 (Pago/@Metodo). Antes la transferencia salía como «1» (Instrumento no definido) y el cheque como «2»
(Crédito ACH)."""

import importlib.util

from odoo.exceptions import UserError
from odoo.modules.module import get_module_path
from odoo.tests.common import TransactionCase, tagged

from ..services import nomina_xml_builder

_ANEXO = {'10': 'Efectivo', '20': 'Cheque', '42': 'Consignación bancaria', '45': 'Transferencia Crédito Bancario', '47': 'Transferencia Débito Bancaria'}


@tagged('post_install', '-at_install')
class TestMediosDePago(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env['res.company'].create({
            'l10n_co_pila_tipo_aportante': '1', 'l10n_co_pila_forma_presentacion': 'U', 'country_id': cls.env.ref('base.co').id, 'name': 'Compañía Medios de Pago', 'l10n_co_ne_payment_method': '10'})
        cls.empleado = cls.env['hr.employee'].create({'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00', 'name': 'Empleado Medios de Pago', 'company_id': cls.company.id})

    def test_las_opciones_son_las_del_anexo_con_su_nombre(self):
        for modelo in ('res.company', 'hr.employee'):
            self.assertEqual(dict(self.env[modelo]._fields['l10n_co_ne_payment_method'].selection), _ANEXO, modelo)

    def test_la_cuenta_bancaria_se_exige_en_consignacion_y_transferencias(self):
        recibo = self.env['hr.payslip'].new({'employee_id': self.empleado.id, 'company_id': self.company.id})
        for codigo in _ANEXO:
            with self.subTest(codigo=codigo):
                self.empleado.l10n_co_ne_payment_method = codigo
                if codigo in ('42', '45', '47'):
                    with self.assertRaisesRegex(UserError, _ANEXO[codigo]):
                        recibo._ne_validar_cuenta_transferencia()
                else:
                    recibo._ne_validar_cuenta_transferencia()

    def test_el_xml_no_pone_un_medio_por_defecto(self):
        self.assertEqual(nomina_xml_builder._get_pago_node({'Forma': '1', 'Metodo': '47'})['Metodo'], '47')
        with self.assertRaises(KeyError):
            nomina_xml_builder._get_pago_node({'Forma': '1'})

    def test_la_migracion_pasa_1_a_47_y_2_a_20(self):
        ruta = '%s/migrations/18.0.3.0.356/pre-q120_medios_de_pago.py' % get_module_path('l10n_co_nomina_electronica')
        spec = importlib.util.spec_from_file_location('pre_q120', ruta)
        migracion = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migracion)
        self.env.flush_all()
        self.env.cr.execute("UPDATE res_company SET l10n_co_ne_payment_method = '1' WHERE id = %s", (self.company.id,))
        self.env.cr.execute("UPDATE hr_employee SET l10n_co_ne_payment_method = '2' WHERE id = %s", (self.empleado.id,))
        with self.assertLogs('pre_q120', level='WARNING'):
            migracion.migrate(self.env.cr, '18.0.3.0.355')
        self.env.invalidate_all()
        self.assertEqual((self.company.l10n_co_ne_payment_method, self.empleado.l10n_co_ne_payment_method), ('47', '20'))
