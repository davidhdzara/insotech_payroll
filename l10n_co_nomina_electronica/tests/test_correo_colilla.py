# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-72: el correo automático de la colilla no sale para periodos anteriores a «Avisar al empleado desde»; en las estructuras colombianas va en español con el comprobante adjunto. Se prueba ``_generate_pdf``,
que es lo que corren la confirmación directa y la acción planificada; el correo queda en la cola (no se envía nada)."""

from datetime import date

from odoo.tests.common import tagged

from .common_version import confirmar_a_mano, crear_contrato
from .test_retefuente_mes import MontajeRetencionMes

_ADJUNTO = 'Adjunto va su comprobante de pago'
_NOTA = 'Sin correo al empleado: periodo anterior a'


@tagged('post_install', '-at_install')
class TestCorreoColilla(MontajeRetencionMes):

    def _confirmado(self, contrato=None, mes=9, **extra):
        contrato = contrato or self._contrato(periodicidad='monthly')
        fin = 30 if mes in (9, 11) else 31
        return self._hecho(self._recibo(contrato, date(2026, mes, 1), date(2026, mes, fin), **extra))

    def _correos(self, recibos):
        return self.env['mail.mail'].sudo().search([('model', '=', 'hr.payslip'), ('res_id', 'in', recibos.ids)])

    def _pdf(self, recibo):
        return self.env['ir.attachment'].sudo().search([('res_model', '=', 'hr.payslip'), ('res_id', '=', recibo.id)])

    def _notas(self, recibo):
        return recibo.message_ids.filtered(lambda m: _NOTA in str(m.body))

    def test_un_periodo_anterior_a_la_fecha_genera_el_pdf_y_ningun_correo(self):
        self.company.l10n_co_ne_avisar_desde = date(2026, 12, 1)
        recibo = self._confirmado()
        antes = self._pdf(recibo)
        recibo._generate_pdf()
        self.assertTrue(self._pdf(recibo) - antes, 'El PDF se genera igual')
        self.assertFalse(self._correos(recibo))
        self.assertEqual(len(self._notas(recibo)), 1)

    def test_un_periodo_que_termina_en_la_fecha_o_despues_envia_un_correo_en_espanol_con_el_comprobante(self):
        self.company.l10n_co_ne_avisar_desde = date(2026, 9, 30)
        recibo = self._confirmado()
        recibo._generate_pdf()
        correo = self._correos(recibo)
        self.assertEqual(len(correo), 1)
        self.assertIn(_ADJUNTO, str(correo.body_html))
        self.assertIn('Comprobante de pago del 01/09/2026 al 30/09/2026', correo.subject)
        self.assertTrue(correo.attachment_ids, 'El correo lleva el comprobante adjunto')
        self.assertEqual(correo.recipient_ids, recibo.employee_id.work_contact_id)
        self.assertFalse(self._notas(recibo))

    def test_sin_fecha_se_avisa_siempre(self):
        self.assertFalse(self.company.l10n_co_ne_avisar_desde)
        recibo = self._confirmado()
        recibo._generate_pdf()
        self.assertEqual(len(self._correos(recibo)), 1)

    def test_en_un_mismo_grupo_solo_se_calla_el_anterior_y_la_fecha_puesta_despues_de_encolar_cuenta(self):
        contrato = self._contrato(periodicidad='monthly')
        septiembre, octubre = self._confirmado(contrato, 9), self._confirmado(contrato, 10)
        (septiembre | octubre).write({'queued_for_pdf': True})
        self.company.l10n_co_ne_avisar_desde = date(2026, 10, 1)
        (septiembre | octubre)._generate_pdf()
        self.assertFalse(self._correos(septiembre))
        self.assertEqual(len(self._correos(octubre)), 1)

    def test_una_prima_que_termina_en_diciembre_avisa(self):
        self.company.l10n_co_ne_avisar_desde = date(2026, 12, 1)
        prima = self._hecho(self._recibo(
            self._contrato(periodicidad='monthly'), date(2026, 7, 1), date(2026, 12, 15), estructura=self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_prima')))
        prima._generate_pdf()
        self.assertEqual(len(self._correos(prima)), 1)

    def test_una_compania_de_otro_pais_no_cambia(self):
        compania = self.env['res.company'].create({'name': 'Compañía de otro país Q-72', 'country_id': self.env.ref('base.ec').id, 'l10n_co_ne_avisar_desde': date(2027, 1, 1)})
        self.env.user.company_ids = [(4, compania.id)]
        pais = self.env.ref('base.ec')
        empleado = self.env['hr.employee'].create({'name': 'Empleado de otro país Q-72', 'company_id': compania.id, 'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00'})
        tipo = self.env['hr.payroll.structure.type'].create({'name': 'Tipo otro país Q-72', 'country_id': pais.id})
        estructura = self.env['hr.payroll.structure'].create({'name': 'Estructura otro país Q-72', 'type_id': tipo.id, 'country_id': pais.id})
        contrato = crear_contrato(self.env, {
            'name': 'Contrato otro país Q-72', 'employee_id': empleado.id, 'company_id': compania.id, 'structure_type_id': tipo.id, 'wage': 1000.0, 'date_start': date(2024, 1, 1), 'state': 'open',
            'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01', 'l10n_co_pila_subtipo_cotizante': '00'})
        recibo = self.env['hr.payslip'].create({
            'name': 'Recibo otro país', 'employee_id': empleado.id, 'version_id': contrato.id, 'company_id': compania.id, 'struct_id': estructura.id, 'date_from': date(2026, 9, 1), 'date_to': date(2026, 9, 30)})
        self.assertFalse(recibo._ne_anteriores_al_aviso())
        confirmar_a_mano(recibo)
        recibo._generate_pdf()
        correo = self._correos(recibo)
        self.assertEqual(len(correo), 1)
        self.assertNotIn(_ADJUNTO, str(correo.body_html), 'Plantilla nativa')
        self.assertFalse(self._notas(recibo))

    def test_el_asistente_envia_lo_pedido_y_dice_cuantos_son_anteriores(self):
        self.company.l10n_co_ne_avisar_desde = date(2026, 12, 1)
        recibo = self._confirmado()
        asistente = self.env['hr.payslip.send'].create({'payslip_ids': [(6, 0, recibo.ids)], 'checkbox_send_dian': False, 'checkbox_send_mail': True})
        resultado = asistente.action_send_and_print()
        self.assertIn('1 recibo(s) de este envío son de periodos anteriores', resultado['params']['message'])

    def test_el_asistente_propone_la_plantilla_en_espanol_y_el_comprobante_va_una_sola_vez(self):
        self.company.l10n_co_ne_fuente_fecha_pago = 'recibo'
        recibo = self._confirmado()
        recibo.employee_id.work_contact_id.email = 'persona@ejemplo.co'
        recibo.paid_date = date(2026, 9, 30)
        plantilla = self.env.ref('l10n_co_nomina_electronica.mail_template_comprobante_co')
        valores = self.env['hr.payslip.send'].with_context(active_model='hr.payslip', active_ids=recibo.ids).default_get(['mail_template_id'])
        self.assertEqual(valores['mail_template_id'], plantilla.id)
        self.env['hr.payslip.send'].create({'payslip_ids': [(6, 0, recibo.ids)], 'checkbox_send_dian': False, 'checkbox_send_mail': True, 'mail_template_id': plantilla.id}).action_send_and_print()
        correo = self._correos(recibo)
        self.assertEqual(len(correo), 1)
        self.assertEqual(len(correo.attachment_ids), 1, 'El comprobante no va dos veces')
        self.assertTrue(correo.attachment_ids.name.startswith('Comprobante_de_pago_'))
        self.assertIn('persona@ejemplo.co', correo.email_to)
        self.assertFalse(correo.recipient_ids, 'La misma persona no recibe el correo dos veces')
        self.assertIn(_ADJUNTO, str(correo.body_html))
