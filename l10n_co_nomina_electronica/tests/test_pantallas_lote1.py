# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Pantallas del lote 1 de mejoras: solo componentes nativos."""

from datetime import date

from lxml import etree

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval

from . import test_documento_enviar as enviar
from .common_documento import DocumentoFixture
from .common_version import crear_usuario_nomina


@tagged('post_install', '-at_install')
class TestPantallasLote1(TransactionCase):

    def _arbol(self, modelo, xmlid):
        return etree.fromstring(self.env[modelo].get_view(self.env.ref(xmlid).id, 'form')['arch'].encode())

    def test_la_actividad_arl_va_encima_de_la_clase_de_riesgo(self):
        """Q-59. v19: los campos del contrato se editan en la ficha del empleado."""
        arbol = self._arbol('hr.employee', 'hr.view_employee_form')
        actividad, = arbol.xpath("//group[@name='pila_cotizacion']//field[@name='l10n_co_pila_actividad_economica']")
        clase, = arbol.xpath("//group[@name='pila_cotizacion']//field[@name='l10n_co_pila_clase_riesgo']")
        self.assertEqual(actividad.getparent(), clase.getparent())
        hermanos = list(actividad.getparent())
        self.assertEqual(hermanos.index(clase), hermanos.index(actividad) + 1)

    def test_las_filas_que_genera_la_actualizacion_salen_en_espanol(self):
        """Q-38: ``-u`` corre en inglés y las filas son texto guardado («Attendance»)."""
        self.env['res.lang']._activate_lang('es_CO')
        idiomas = []
        modelo = type(self.env['hr.payslip'])
        self.patch(modelo, '_ne_regenerar_conceptos', lambda recibos: idiomas.append(recibos.env.lang))
        self.env['hr.payslip'].with_context(lang='en_US')._ne_generar_conceptos_pendientes()
        self.assertEqual(idiomas, ['es_CO'])

    def test_en_una_compania_colombiana_el_lote_solo_ofrece_estructuras_de_colombia(self):
        """Q-48; decide la compañía del lote. En una compañía de otro país queda el dominio nativo."""
        arbol = self._arbol('hr.payslip.run', 'hr_payroll.hr_payslip_run_form')
        campo, = arbol.xpath("//field[@name='structure_id']")
        self.assertTrue(arbol.xpath("//field[@name='country_code']"), 'El dominio lee el país de la compañía del lote')
        for pais, colombiana in (('base.co', True), ('base.mx', False)):
            with self.subTest(pais):
                country = self.env.ref(pais)
                dominio = safe_eval(campo.get('domain'), {'country_id': country.id, 'country_code': country.code})
                if colombiana:
                    estructuras = self.env['hr.payroll.structure'].search(dominio)
                    self.assertEqual(set(estructuras.mapped('country_id.code')), {'CO'})
                    self.assertIn(self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina'), estructuras)
                    self.assertNotIn(self.env.ref('hr_payroll.structure_002'), estructuras)
                else:
                    self.assertEqual(dominio, [('country_id', 'in', [country.id, False])], 'El dominio nativo')

    def test_enviar_y_procesar_sale_en_un_recibo_pagado_sin_documento(self):
        """Q-73: en Producción; en habilitación el ciclo por recibo exige el recibo confirmado («validated»)."""
        arbol = self._arbol('hr.payslip', 'hr_payroll.view_hr_payslip_form')
        boton, = arbol.xpath("//header/button[@string='Enviar y Procesar']")
        base = {'country_code': 'CO', 'l10n_co_ne_documento_id': False, 'l10n_co_ne_state': 'draft', 'l10n_co_ne_en_produccion': True}
        casos = (({'state': 'paid'}, False), ({'state': 'validated'}, False), ({'state': 'paid', 'l10n_co_ne_en_produccion': False}, True),
                 ({'state': 'validated', 'l10n_co_ne_en_produccion': False}, False), ({'state': 'draft'}, True), ({'state': 'paid', 'l10n_co_ne_state': 'accepted'}, True),
                 ({'state': 'paid', 'country_code': 'MX'}, True))
        for cambios, oculto in casos:
            with self.subTest(**cambios):
                self.assertEqual(bool(safe_eval(boton.get('invisible'), dict(base, **cambios))), oculto)


@tagged('post_install', '-at_install')
class TestResumenDelEnvio(DocumentoFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        enviar.TestDocumentoEnviar._preparar_compania(cls, 'Compañía Resumen de Envío')

    def test_el_resumen_lista_todos_los_recibos_que_llevara_el_documento(self):
        """Q-83: aunque se abra uno solo."""
        doc = self._documento(date(2024, 3, 1))
        primera, segunda = doc.payslip_ids.sorted('date_to')
        Envio = self.env['l10n.co.ne.documento.send']
        grupos = Envio._ne_grupos(primera, self.env['l10n.co.ne.documento'])
        self.assertEqual(Envio._ne_recibos_que_van(grupos[0]), primera | segunda)
        resumen = str(Envio._ne_resumen(grupos))
        for recibo in (primera, segunda):
            self.assertIn('%s a %s' % (recibo.date_from, recibo.date_to), resumen)

    def test_la_lista_de_recibos_lee_los_pagos_sin_exigir_permiso_contable(self):
        """Q-83: con «Pagos de Contabilidad», un administrador de nómina sin permiso contable. Aquí «Contabilidad» solo responde al sistema."""
        doc = self._documento(date(2024, 3, 1))
        self.company.l10n_co_ne_fuente_fecha_pago = 'contabilidad'

        def fechas(recibo):
            if not recibo.env.su:
                raise AccessError('sin permiso contable')
            return [recibo.paid_date]
        self.patch(type(self.env['hr.payslip']), '_ne_fechas_segun_contabilidad', fechas)
        usuario = crear_usuario_nomina(self.env, self.company, 'ne_nomina_sin_contabilidad', administrador=True)
        Documento = self.env['l10n.co.ne.documento'].with_user(usuario).with_company(self.company)
        with self.assertRaises(AccessError):          # premisa: por sí solo no lee los pagos
            Documento._ne_recibos_del_mes(self.company, doc.employee_id, doc.period)
        grupo = {'documentos': doc.with_user(usuario).with_company(self.company), 'period': doc.period, 'company': self.company, 'employee': doc.employee_id}
        van = self.env['l10n.co.ne.documento.send'].with_user(usuario).with_company(self.company)._ne_recibos_que_van(grupo)
        self.assertEqual(van, doc.payslip_ids)
