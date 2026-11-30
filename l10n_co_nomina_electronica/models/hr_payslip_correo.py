# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-72: el correo automático de la colilla (nativo, al confirmar desde la vista o validar el lote) no sale para periodos anteriores a la fecha que fije la compañía colombiana; el PDF se genera igual. En sus estructuras
colombianas el correo lleva una plantilla en español con el comprobante adjunto (la nativa está en inglés y promete un portal). Los envíos que el usuario pide en «Enviar y Procesar» no cambian."""

from odoo import models, _
from odoo.tools.misc import format_date

_PLANTILLA_CO = 'l10n_co_nomina_electronica.mail_template_comprobante_co'


class HrPayslipCorreo(models.Model):
    _inherit = 'hr.payslip'

    def _ne_anteriores_al_aviso(self):
        """Los recibos de compañía colombiana cuyo periodo termina antes de «Avisar al empleado desde» (sin fecha, ninguno)."""
        return self.filtered(lambda r: r.company_id._ne_es_colombia() and r.company_id.l10n_co_ne_avisar_desde and r.date_to < r.company_id.l10n_co_ne_avisar_desde)

    # v19: el nativo pide la plantilla y pregunta si envía RECIBO por recibo (``hr_payroll/models/hr_payslip.py``, ``_generate_pdf``): no hace falta separar el grupo como en v18.
    def _check_send_payslip_mail(self):
        self.ensure_one()
        if self._ne_anteriores_al_aviso():
            return False
        return super()._check_send_payslip_mail()

    def _get_email_template(self):
        if len(self) == 1 and self._ne_lleva_correo_colombiano():
            return self.env.ref(_PLANTILLA_CO, raise_if_not_found=False) or self.env['mail.template']
        return super()._get_email_template()

    def _ne_lleva_correo_colombiano(self):
        self.ensure_one()
        return self.company_id._ne_es_colombia() and self.struct_id.country_id.code == 'CO'

    def _generate_pdf(self):
        """Deja constancia en el recibo cuando no sale correo (se evalúa al generar, así cubre la cola)."""
        res = super()._generate_pdf()
        callados = self._ne_anteriores_al_aviso()
        for recibo in callados:
            recibo._message_log(body=_('Sin correo al empleado: periodo anterior a %s.', format_date(self.env, recibo.company_id.l10n_co_ne_avisar_desde)))
        colombianos = (self - callados).filtered(lambda r: r._ne_lleva_correo_colombiano())
        if colombianos and not self.env.ref(_PLANTILLA_CO, raise_if_not_found=False):
            for recibo in colombianos:
                recibo._message_log(body=_('Sin correo al empleado: no existe la plantilla de correo del comprobante de pago de Colombia. Actualice el módulo de nómina electrónica para restaurarla.'))
        return res
