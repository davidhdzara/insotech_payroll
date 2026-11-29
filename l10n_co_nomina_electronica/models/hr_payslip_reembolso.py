# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-96 (porte a v19 de v18 .340 y .341): qué anula un reembolso confirmado y qué se hace con ello.

Odoo 19 liga el reembolso con su original (``origin_payslip_id``; ``hr_payroll/models/hr_payslip.py`` ``_action_refund_payslips``), así que el emparejamiento de v18 por pago, orden y líneas se cambia por ese vínculo.
Anulado: exactamente un reembolso confirmado ligado, con sus líneas en contrario. Si no se puede saber qué anuló un reembolso (ligado con otras líneas, más de uno, o sin vínculo) no se adivina: es una duda que
detiene, con su salida."""

from odoo import _, models
from odoo.exceptions import UserError
from odoo.tools import float_is_zero, float_round

_CONFIRMADOS = ('validated', 'paid')


class HrPayslipReembolso(models.Model):
    _inherit = 'hr.payslip'

    # ── el emparejamiento ────────────────────────────────────────────
    def _ne_huella_de_lineas(self, signo=1):
        """Las líneas con valor del recibo como lista ordenada ``(código, total)``; con ``signo`` -1, las que tendría su reembolso."""
        self.ensure_one()
        return sorted((linea.code, float_round(signo * linea.total, precision_digits=2)) for linea in self.sudo().line_ids if not float_is_zero(linea.total, precision_digits=2))

    def _ne_mismo_pago(self):
        """Dominio de los recibos del mismo pago que este: empleado, compañía, contrato (las versiones con su mismo inicio de contrato), estructura y fechas."""
        self.ensure_one()
        return [('employee_id', '=', self.employee_id.id), ('company_id', '=', self.company_id.id), ('struct_id', '=', self.struct_id.id),
                ('version_id.contract_date_start', '=', self.version_id.sudo().contract_date_start), ('date_from', '=', self.date_from), ('date_to', '=', self.date_to)]

    def _ne_reembolsos(self):
        """``(anulados, dudas)``: de ``self``, los recibos que un reembolso confirmado anuló, y un texto por cada caso en que NO se puede saber (quien arma o envía un XML se detiene con él).

        Anulado: tiene exactamente un reembolso confirmado ligado a él, con sus líneas en contrario. Duda: ligado con otras líneas o más de uno; o un reembolso confirmado SIN vínculo del mismo pago (hecho a mano o
        anterior a v19). El recibo corregido también va ligado a su original, pero no es nota crédito: no cuenta. Un reembolso sin confirmar no anula nada. Un recibo anulado que figura pagado no se saca solo: se
        detiene y dice las dos salidas. Solo para el XML de nómina: la retención, la liquidación y la PILA siguen con su neteo."""
        propios = self._ne_solo_colombia().filtered(lambda r: r.id and not r.credit_note and not r.l10n_co_ne_is_adjustment)
        anulados, dudas = self.browse(), []
        if not propios:
            return anulados, dudas
        reembolsos = self.sudo().search([('credit_note', '=', True), ('state', 'in', _CONFIRMADOS), ('employee_id', 'in', propios.employee_id.ids), ('company_id', 'in', propios.company_id.ids)], order='id')
        if not reembolsos:
            return anulados, dudas
        sueltos = reembolsos.filtered(lambda r: not r.origin_payslip_id)
        for recibo in propios.sudo():
            suyos = reembolsos.filtered(lambda r: r.origin_payslip_id == recibo)
            if suyos:
                if len(suyos) == 1 and suyos._ne_huella_de_lineas(-1) == recibo._ne_huella_de_lineas():
                    if recibo._ne_figura_pagado():
                        dudas.append(recibo._ne_freno_por_pagado(suyos))
                    else:
                        anulados |= recibo
                elif recibo.state in _CONFIRMADOS:
                    dudas.append(recibo._ne_duda_del_reembolso_ligado(suyos))
            elif sueltos and recibo.state in _CONFIRMADOS:
                del_pago = sueltos.filtered_domain(recibo._ne_mismo_pago())
                if del_pago:
                    dudas.append(recibo._ne_duda_sin_vinculo(del_pago))
        return anulados, dudas

    def _ne_figura_pagado(self):
        """Estado «Pagado» o, confirmado, con fecha de pago según la fuente de la compañía (con «Pagos de Contabilidad», un pago conciliado con su neto: un cruce contra el asiento del reembolso no es un pago)."""
        self.ensure_one()
        return self.state == 'paid' or bool(self._ne_pagos_vigentes())

    def _ne_exigir_no_reembolsado(self):
        """Lo anulado por un reembolso confirmado tampoco viaja por el ciclo por recibo (ni el propio reembolso)."""
        reembolso = self.filtered('credit_note')[:1]
        if reembolso:
            raise UserError(_('«%s» es un reembolso: no se transmite a la DIAN.', reembolso._ne_referencia()))
        anulados, dudas = self._ne_reembolsos()
        if anulados:
            raise UserError(_('%s fue anulado por un reembolso confirmado: no se transmite a la DIAN.', ', '.join('«%s»' % r._ne_referencia() for r in anulados)))
        if dudas:
            raise UserError(' '.join(dudas))

    # ── los mensajes ─────────────────────────────────────────────────
    def _ne_recibos_con_id(self):
        return ', '.join('«%s» (id %s)' % (r._ne_referencia(), r.id) for r in self)

    def _ne_en_este_orden(self, *despues):
        """``self``: los reembolsos que estorban. La salida paso a paso, nombrándolos: «Sin pagar» (botón nativo) solo si alguno figura pagado, porque un recibo pagado no tiene «Cancelar»."""
        pasos = []
        pagados = self.filtered(lambda r: r.state == 'paid')
        if pagados:
            pasos.append(_('quite el pago de %s con su botón «Sin pagar»', pagados._ne_recibos_con_id()))
        pasos.append(_('cancele %s con su botón «Cancelar» (administrador de nómina; con permiso de Contabilidad si tiene asiento)', self._ne_recibos_con_id()))
        return _('En este orden: %s', ' '.join('%s) %s.' % (numero, paso) for numero, paso in enumerate(pasos + list(despues), 1)))

    def _ne_salida_de_la_duda(self):
        """``self``: los reembolsos de la duda. Lo que sí la destraba: sin ellos confirmados no hay nada que emparejar, y quien sabe qué se pagó cancela lo demás. Nunca se pide eliminar."""
        return self._ne_en_este_orden(
            _('si un recibo de ese pago no se pagó o tenía un valor mal, cancélelo sin eliminarlo y, si hace falta, haga el que corresponda; deje confirmado el que sí se pagó'), _('genere o envíe el XML'))

    def _ne_duda_del_reembolso_ligado(self, reembolsos):
        """``self``: un recibo confirmado cuyos reembolsos confirmados ligados no son exactamente uno con sus líneas en contrario."""
        self.ensure_one()
        datos = {'recibo': self._ne_recibos_con_id(), 'empleado': self.employee_id.name, 'desde': self.date_from, 'hasta': self.date_to, 'reembolsos': reembolsos._ne_recibos_con_id(),
                 'salida': reembolsos._ne_salida_de_la_duda()}
        if len(reembolsos) > 1:
            return _('No se puede saber qué queda de %(recibo)s de %(empleado)s (%(desde)s a %(hasta)s): tiene más de un reembolso confirmado (%(reembolsos)s). %(salida)s', **datos)
        return _('No se puede saber qué anula el reembolso %(reembolsos)s de %(empleado)s (%(desde)s a %(hasta)s): sus líneas no son exactamente las contrarias de las de su recibo %(recibo)s. %(salida)s', **datos)

    def _ne_duda_sin_vinculo(self, reembolsos):
        """``self``: un recibo confirmado con reembolsos confirmados del mismo pago que no están ligados a ningún recibo."""
        self.ensure_one()
        return _(
            'No se puede saber si el reembolso %(reembolsos)s de %(empleado)s (%(desde)s a %(hasta)s) anula %(recibo)s: no está ligado a ningún recibo original (se hizo a mano o antes de Odoo 19). %(salida)s',
            reembolsos=reembolsos._ne_recibos_con_id(), empleado=self.employee_id.name, desde=self.date_from, hasta=self.date_to, recibo=self._ne_recibos_con_id(), salida=reembolsos._ne_salida_de_la_duda())

    def _ne_freno_por_pagado(self, reembolso):
        """``self``: un recibo con su reembolso confirmado que figura pagado."""
        self.ensure_one()
        fuente = self.company_id.l10n_co_ne_fuente_fecha_pago
        quitar = []
        if self.state == 'paid':
            quitar.append(_('pulse «Sin pagar» en %s', self._ne_recibos_con_id()))
        if fuente == 'contabilidad' and self._ne_fechas_pagos_contables():
            quitar.append(_('en Contabilidad, rompa la conciliación del pago con la línea del neto de su asiento'))
        elif fuente == 'recibo' and self.state == 'validated':
            quitar.append(_('borre la fecha de pago del recibo («Fecha de pago»)'))
        if not quitar:          # neto 0 con fecha registrada a mano
            quitar.append(_('quite la fecha de pago registrada en el recibo'))
        return _(
            'El recibo %(recibo)s de %(empleado)s (%(desde)s a %(hasta)s) tiene el reembolso %(reembolso)s confirmado, pero figura pagado: no se saca del XML ni se envía. Si NO se pagó: %(quitar)s. '
            'Si SÍ se pagó y el trabajador devuelve el dinero, el pago se reporta y la devolución va aparte. %(devolver)s',
            recibo=self._ne_recibos_con_id(), empleado=self.employee_id.name, desde=self.date_from, hasta=self.date_to, reembolso=reembolso._ne_recibos_con_id(), quitar=_(' y ').join(quitar),
            devolver=reembolso._ne_en_este_orden(_('registre la devolución como «Reintegro» (descuento, con orden escrita del trabajador) en el siguiente recibo'), _('genere o envíe el XML')))
