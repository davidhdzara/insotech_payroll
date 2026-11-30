# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-72: el correo del comprobante de «Enviar y Procesar» lleva el PDF del pago una sola vez y llega una sola vez."""

from odoo import models


class MailMail(models.Model):
    _inherit = 'mail.mail'

    def _ne_un_solo_comprobante(self, plantilla, comprobante, contacto):
        """La plantilla del correo automático adjunta la colilla y dirige al contacto; el asistente ya pone el comprobante del pago y la dirección. Se quita lo repetido: el contacto como destinatario adicional
        y, si los informes de la plantilla son solo comprobantes de pago, sus adjuntos."""
        self.ensure_one()
        correo = self.sudo()
        if correo.email_to and contacto in correo.recipient_ids:
            correo.write({'recipient_ids': [(3, contacto.id)]})
        propios = self.env.ref('l10n_co_nomina_electronica.action_report_payslip_ne') | self.env.ref('l10n_co_nomina_electronica.action_report_comprobante_pago')
        informes = plantilla.sudo().report_template_ids
        if informes and not (informes - propios.sudo()):
            sobrantes = correo.attachment_ids - comprobante.sudo() - plantilla.sudo().attachment_ids        # nunca un archivo fijo de la plantilla
            correo.write({'attachment_ids': [(3, sobrante.id) for sobrante in sobrantes]})
            sobrantes.unlink()
