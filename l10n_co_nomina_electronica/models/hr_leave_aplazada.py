# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-124: en una compañía colombiana una ausencia no se «reporta al mes siguiente».

El módulo lee las ausencias por sus fechas: al pasar sus entradas de trabajo al mes siguiente, la incapacidad y la maternidad no descuentan ni pagan, y la nómina electrónica y la PILA no las llevan. El nativo
(``hr_payroll_holidays``) marca la ausencia como reportada por tres caminos (la acción «Reportar al siguiente periodo», marcarla y cerrar su actividad) y todos escriben ``payslip_state``: se detienen ahí. Rechazarla
o anularla sigue permitido.

Mientras nadie actúe, Odoo 19 solo marca los borradores que cruzan sus fechas y los demás periodos se calculan: esos recibos (y su lote, que los cuenta) llevan un aviso que no detiene nada."""

from odoo import _, models
from odoo.exceptions import UserError
from odoo.tools.misc import format_date


class HrLeave(models.Model):
    _inherit = 'hr.leave'

    def _ne_aplazadas_de_colombia(self):
        """De ``self``, las ausencias aprobadas «por aplazar» de compañías colombianas."""
        return self.filtered(lambda a: a.payslip_state == 'blocked' and a.state == 'validate' and a.employee_company_id and a.employee_company_id._ne_es_colombia())

    def _ne_detener_aplazamiento(self):
        if not self:
            return
        detalle = ', '.join(_('%(empleado)s (%(tipo)s, del %(desde)s al %(hasta)s)', empleado=a.employee_id.name, tipo=a.holiday_status_id.name, desde=a.request_date_from, hasta=a.request_date_to)
                            for a in self.sudo())
        raise UserError(_(
            'En Colombia una ausencia se reporta en el mes en que ocurrió, no en el siguiente: pasada al mes siguiente puede quedar sin descontar ni pagar y fuera de la nómina electrónica y la PILA. %s. '
            'Para corregirlo: rechace la ausencia, cancele el recibo de ese periodo, regístrela y apruébela de nuevo, y haga un recibo nuevo.', detalle))

    def write(self, vals):
        if vals.get('payslip_state') == 'done':
            self._ne_aplazadas_de_colombia()._ne_detener_aplazamiento()
        return super().write(vals)

    def action_report_to_next_month(self):
        self._ne_aplazadas_de_colombia()._ne_detener_aplazamiento()          # antes de tocar las entradas de trabajo
        return super().action_report_to_next_month()


class HrPayslipAplazadas(models.Model):
    _inherit = 'hr.payslip'

    def _issues_dependencies(self):
        """``issues`` es almacenado: sin estas rutas el aviso no aparece ni desaparece en un borrador de otras fechas cuando cambia la ausencia (el nativo solo las agrega a ``_error_dependencies``, que nadie lee)."""
        return super()._issues_dependencies() + ['employee_id.leave_ids.%s' % campo for campo in ('payslip_state', 'state', 'request_date_from', 'request_date_to')]

    def _get_warnings_by_slip(self):
        """Q-124: aviso en los recibos colombianos en borrador de quien tiene ausencias «por aplazar» de otras fechas (las que cruzan el recibo ya las marca el nativo como error)."""
        avisos = super()._get_warnings_by_slip()
        for recibo in self._ne_solo_colombia().filtered(lambda r: r.state == 'draft' and r.date_from and r.date_to):
            pendientes = recibo.sudo().employee_id.leave_ids._ne_aplazadas_de_colombia().filtered(
                lambda a: a.request_date_to < recibo.date_from or a.request_date_from > recibo.date_to).sorted('request_date_from')
            if not pendientes:
                continue
            fechas = ', '.join(_('del %(desde)s al %(hasta)s', desde=format_date(self.env, a.request_date_from), hasta=format_date(self.env, a.request_date_to)) for a in pendientes)
            avisos[recibo].append({
                'message': _('%(empleado)s tiene ausencias por aplazar %(fechas)s: este recibo no las paga ni las descuenta. Rechace la ausencia, cancele el recibo de ese periodo, regístrela y apruébela de nuevo, y '
                             'haga un recibo nuevo.', empleado=recibo.employee_id.name, fechas=fechas),
                'level': 'warning',
            })
        return avisos
