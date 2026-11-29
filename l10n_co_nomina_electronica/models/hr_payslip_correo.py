# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-72: el correo automático de la colilla (nativo, al confirmar desde la vista o validar el lote) no sale para periodos anteriores a la fecha que fije la compañía colombiana; el PDF se genera igual. En sus estructuras
colombianas el correo lleva una plantilla en español con el comprobante adjunto (la nativa está en inglés y promete un portal). Los envíos que el usuario pide en «Enviar y Procesar» no cambian."""

from odoo import api, models, _
from odoo.tools.misc import format_date

_PLANTILLA_CO = 'l10n_co_nomina_electronica.mail_template_comprobante_co'


class HrPayslipCorreo(models.Model):
    _inherit = 'hr.payslip'

    def _ne_anteriores_al_aviso(self):
        """Los recibos de compañía colombiana cuyo periodo termina antes de «Avisar al empleado desde» (sin fecha, ninguno)."""
        return self.filtered(lambda r: r.company_id._ne_es_colombia() and r.company_id.l10n_co_ne_avisar_desde and r.date_to < r.company_id.l10n_co_ne_avisar_desde)

    def _generate_pdf(self):
        """El nativo genera el PDF y envía el correo con UNA plantilla para todo el grupo: se separa por la plantilla que corresponde a cada recibo (se evalúa al generar, así cubre la cola)."""
        callados = self._ne_anteriores_al_aviso()
        colombianos = (self - callados).filtered(lambda r: r.company_id._ne_es_colombia() and r.struct_id.country_id.code == 'CO')
        for recibos, correo in ((callados, 'ninguno'), (colombianos, 'colombia'), (self - callados - colombianos, False)):
            if recibos:
                super(HrPayslipCorreo, recibos.with_context(ne_correo_del_recibo=correo))._generate_pdf()
        for recibo in callados:
            recibo.message_post(body=_('Sin correo al empleado: periodo anterior a %s.', format_date(self.env, recibo.company_id.l10n_co_ne_avisar_desde)))
        if colombianos and not self.env.ref(_PLANTILLA_CO, raise_if_not_found=False):
            for recibo in colombianos:
                recibo.message_post(body=_('Sin correo al empleado: no existe la plantilla de correo del comprobante de pago de Colombia. Actualice el módulo de nómina electrónica para restaurarla.'))

    @api.model
    def _get_email_template(self):
        correo = self.env.context.get('ne_correo_del_recibo')
        if correo == 'ninguno':
            return self.env['mail.template']
        if correo == 'colombia':
            return self.env.ref(_PLANTILLA_CO, raise_if_not_found=False) or self.env['mail.template']
        return super()._get_email_template()
