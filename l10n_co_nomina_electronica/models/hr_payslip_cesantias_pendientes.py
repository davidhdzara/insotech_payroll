# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-134: retiro con cesantías de años anteriores sin consignar.

Ley 50/1990 art. 99 num. 4: al terminar el contrato, el saldo de cesantías que no se entregó al fondo se le paga directamente al trabajador. El dato es la «Fecha de consignación al fondo» del recibo anual: la
liquidación no supone nada por estar vacía, exige decidir (registrar la fecha o pagarlas en la liquidación) y, sin el recibo anual del año anterior, pide generarlo. Los intereses son del recibo anual y no se
repiten; la nómina electrónica ya las informó por devengo en diciembre, así que la línea que las paga no lleva concepto DIAN."""

from datetime import date

from odoo import api, fields, models, _
from odoo.exceptions import UserError
from odoo.tools import float_is_zero
from odoo.tools.misc import format_date

_CONFIRMADOS = ('validated', 'paid')
_ANUAL = 'l10n_co_nomina_electronica.hr_payroll_structure_co_cesantias'
_REGLA = 'CO_LIQ_CES_ANT'


class HrPayslipCesantiasPendientes(models.Model):
    _inherit = 'hr.payslip'

    l10n_co_ne_ces_consignada_el = fields.Date(
        string='Fecha de consignación al fondo', copy=False, tracking=True,
        help='Q-134: la fecha en que las cesantías de este recibo anual se consignaron al fondo (Ley 50/1990 art. 99 num. 3). Se puede registrar en varios recibos desde el listado «Consignación de cesantías». '
             'Vacía no significa que no se consignaron: al liquidar el contrato hay que registrarla o pagarlas en la liquidación.')
    l10n_co_ne_liq_pagar_ces = fields.Boolean(
        string='Pagar al trabajador las cesantías sin consignar', copy=False, tracking=True,
        help='Q-134: la liquidación paga directamente las cesantías de años anteriores cuyos recibos anuales no tienen fecha de consignación (Ley 50/1990 art. 99 num. 4). Sus intereses se pagan con el recibo anual.')
    l10n_co_ne_liq_ces_fuera = fields.Boolean(
        string='Cesantías de años anteriores consignadas fuera del sistema', copy=False, tracking=True,
        help='Q-134: no hay recibo anual del año anterior en el sistema porque esas cesantías se liquidaron y consignaron fuera de él.')
    l10n_co_ne_liq_ces_ids = fields.Many2many(
        'hr.payslip', 'l10n_co_ne_liq_ces_rel', 'liquidacion_id', 'recibo_id', string='Cesantías anteriores que paga esta liquidación', copy=False, readonly=True)
    l10n_co_ne_es_liquidacion = fields.Boolean(compute='_compute_ne_clase_de_cesantias', string='Es liquidación de contrato')
    l10n_co_ne_es_cesantias_anuales = fields.Boolean(compute='_compute_ne_clase_de_cesantias', string='Es recibo de cesantías anuales')

    @api.depends('struct_id')
    def _compute_ne_clase_de_cesantias(self):
        for recibo in self:
            recibo.l10n_co_ne_es_liquidacion = bool(recibo.struct_id) and recibo._ne_es_liquidacion()
            recibo.l10n_co_ne_es_cesantias_anuales = bool(recibo.struct_id) and recibo._ne_es_cesantias_anuales()

    # ── lo que queda de años anteriores ──
    def _ne_ces_pagadas_por(self):
        """Las liquidaciones confirmadas y no reembolsadas que pagaron el recibo anual ``self``."""
        self.ensure_one()
        liquidaciones = self.sudo().search([('l10n_co_ne_liq_ces_ids', 'in', self.ids), ('state', 'in', _CONFIRMADOS), ('credit_note', '=', False)])
        return liquidaciones.filtered(lambda l: not l._ne_liq_reembolsado())

    def _ne_liq_ces_anteriores(self):
        """Para una liquidación: ``(pendientes, consignadas, sin_recibo)``. ``pendientes``: recibos anuales confirmados de años anteriores al retiro, sin fecha de consignación y que no pagó otra liquidación.
        ``sin_recibo``: ``False`` o ``(año, detiene)`` cuando el año anterior causó cesantías y no tiene recibo anual: detiene hasta el plazo de consignación y, después, si hay nóminas de ese año en el sistema."""
        self.ensure_one()
        nada = (self.browse(), self.browse(), False)
        inicio_contrato, retiro = self.version_id.sudo().contract_date_start, self.date_to
        if not (inicio_contrato and retiro and self._ne_es_liquidacion() and not self.credit_note and self._ne_solo_colombia()):
            return nada
        anual = self.env.ref(_ANUAL)
        anteriores = self.sudo().search([
            ('employee_id', '=', self.employee_id.id), ('version_id.contract_date_start', '=', inicio_contrato), ('company_id', '=', self.company_id.id), ('struct_id', '=', anual.id), ('state', 'in', _CONFIRMADOS), ('credit_note', '=', False),
            ('date_to', '<', date(retiro.year, 1, 1))], order='date_to, id').filtered(lambda r: not r._ne_liq_reembolsado())
        consignadas = anteriores.filtered('l10n_co_ne_ces_consignada_el')
        pendientes = (anteriores - consignadas).filtered(
            lambda r: not r.company_id.currency_id.is_zero(r.l10n_co_ne_ces_valor) and not (r._ne_ces_pagadas_por() - self.sudo()))
        anio = retiro.year - 1
        fin = date(anio, 12, 31)
        sin_recibo = False
        if inicio_contrato <= fin and not anteriores.filtered(lambda r: r.date_to.year == anio) and self._ne_contrato_causa_cesantias(self._ne_version_de_cesantias(), retiro):          # la tabla vigente al retiro: la de un año sin parámetros no se supone
            mes, dia = self._rule_parameter('l10n_co_cesantias_plazo_consignacion', retiro)
            con_nominas = self.sudo().search_count([
                ('employee_id', '=', self.employee_id.id), ('version_id.contract_date_start', '=', inicio_contrato), ('company_id', '=', self.company_id.id), ('struct_id', '=', self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina').id),
                ('state', 'in', _CONFIRMADOS), ('credit_note', '=', False), ('date_to', '>=', date(anio, 1, 1)), ('date_to', '<=', fin)])
            sin_recibo = (anio, bool(retiro <= date(retiro.year, mes, dia) or con_nominas))
        return pendientes, consignadas, sin_recibo

    def _ne_liq_ces_anteriores_valor(self):
        """Lo que la liquidación paga de cesantías de años anteriores: 0 si no se marcó."""
        self.ensure_one()
        if not self.l10n_co_ne_liq_pagar_ces:
            return 0.0
        return sum(self._ne_liq_ces_anteriores()[0].mapped('l10n_co_ne_ces_valor'))

    def _ne_liq_validar_ces_anteriores(self):
        """Antes de calcular o confirmar una liquidación: nada se supone sobre las cesantías de años anteriores."""
        for liq in self:
            pendientes, _consignadas, sin_recibo = liq._ne_liq_ces_anteriores()
            if sin_recibo and sin_recibo[1] and not liq.l10n_co_ne_liq_ces_fuera:
                raise UserError(_(
                    'No se puede liquidar a %(empleado)s con retiro el %(retiro)s: faltan las cesantías anuales de %(anio)s. Genere y confirme ese recibo con la estructura «Cesantías Anuales» (después registre su fecha de '
                    'consignación o páguelas en esta liquidación) o, si se liquidaron y consignaron fuera del sistema, marque «Cesantías de años anteriores consignadas fuera del sistema».',
                    empleado=liq.employee_id.name, retiro=liq.date_to, anio=sin_recibo[0]))
            if pendientes and not liq.l10n_co_ne_liq_pagar_ces:
                raise UserError(_(
                    'No se puede liquidar a %(empleado)s con retiro el %(retiro)s: las cesantías de %(recibos)s no tienen fecha de consignación al fondo. Si ya se consignaron, registre la «Fecha de consignación al fondo» '
                    'en cada recibo; si no, marque en la liquidación «Pagar al trabajador las cesantías sin consignar» (Ley 50/1990 artículo 99 numeral 4).',
                    empleado=liq.employee_id.name, retiro=liq.date_to, recibos=', '.join('%s (%s)' % (r._ne_referencia(), r.date_to.year) for r in pendientes)))

    def _ne_liq_registrar_ces_anteriores(self):
        """Deja en cada liquidación calculada los recibos anuales que paga (se leen mientras esté confirmada)."""
        for liq in self.filtered(lambda r: r._ne_es_liquidacion()):
            pendientes = liq._ne_liq_ces_anteriores()[0] if liq.l10n_co_ne_liq_pagar_ces else liq.browse()
            if liq.sudo().l10n_co_ne_liq_ces_ids != pendientes:
                liq.sudo().l10n_co_ne_liq_ces_ids = [fields.Command.set(pendientes.ids)]

    def _ne_liq_textos_ces_anteriores(self):
        """Lo que se informa de una liquidación sobre los años anteriores: intereses de lo que paga, mora y lo que solo se avisa."""
        self.ensure_one()
        pendientes, consignadas, sin_recibo = self._ne_liq_ces_anteriores()
        textos = []
        if sin_recibo and not sin_recibo[1]:
            textos.append(_('No hay recibo de cesantías anuales ni nóminas de %s en el sistema: confirme que esas cesantías se consignaron.', sin_recibo[0]))
        if self.l10n_co_ne_liq_pagar_ces and pendientes:
            for recibo in pendientes:
                if recibo.state == 'paid':
                    textos.append(_('Cesantías de %(anio)s pagadas en esta liquidación; sus intereses ya figuran pagados en %(recibo)s.', anio=recibo.date_to.year, recibo=recibo._ne_referencia()))
                else:
                    textos.append(_('Cesantías de %(anio)s pagadas en esta liquidación; sus intereses están pendientes de pagar en el recibo %(recibo)s.', anio=recibo.date_to.year, recibo=recibo._ne_referencia()))
            mes, dia = self._rule_parameter('l10n_co_cesantias_plazo_consignacion', self.date_to)
            vencidas = pendientes.filtered(lambda r: self.date_to > date(r.date_to.year + 1, mes, dia))
            if vencidas:
                textos.append(_('El retiro es posterior al plazo de consignación de %s: puede deberse la sanción por mora de un día de salario por cada día de retardo (Ley 50/1990 artículo 99 numeral 3). El sistema no la calcula.',
                                ', '.join(sorted({str(r.date_to.year) for r in vencidas}))))
        for recibo in consignadas.filtered(lambda r: r.date_to.year == self.date_to.year - 1):
            textos.append(_('Cesantías de %(anio)s consignadas al fondo el %(fecha)s.', anio=recibo.date_to.year, fecha=format_date(self.env, recibo.l10n_co_ne_ces_consignada_el)))
        return textos

    def _ne_validar_cuentas_de_cesantias_anteriores(self):
        """Pagar lo que estaba por pagar al fondo es una reclasificación: la regla de la liquidación debita la MISMA cuenta que acreditó el recibo anual y no tiene cuenta de crédito."""
        for liq in self._ne_solo_colombia().filtered(lambda r: r._ne_es_liquidacion() and r.line_ids.filtered(lambda l: l.code == _REGLA and not float_is_zero(l.total, precision_digits=2))):
            reglas = liq.struct_id.rule_ids.with_company(liq.company_id)
            if not reglas.filtered(lambda r: r.account_debit or r.account_credit):
                continue
            regla = reglas.filtered(lambda r: r.code == _REGLA)
            anual = self.env.ref(_ANUAL).rule_ids.with_company(liq.company_id).filtered(lambda r: r.code == 'CO_CES_VALOR')
            if not (anual.account_credit and regla.account_debit == anual.account_credit and not regla.account_credit):
                raise UserError(_(
                    'No se puede contabilizar %(recibo)s de %(empleado)s: en la regla «%(regla)s» de la liquidación ponga en «Cuenta de débito» la misma cuenta de crédito de «%(anual)s» de la estructura anual (cesantías por pagar al '
                    'fondo: %(cuenta)s) y deje vacía la de crédito, en Nómina > Configuración > Nómina Colombia > Cuentas Contables.', recibo=liq._ne_referencia(), empleado=liq.employee_id.name, regla=regla.name,
                    anual=anual.name, cuenta=anual.account_credit.display_name or _('sin configurar')))

    # ── el recibo anual que una liquidación pagó no se toca ──
    def _ne_exigir_anual_sin_liquidar(self, que):
        for recibo in self.filtered(lambda r: r._ne_es_cesantias_anuales() and not r.credit_note):
            liquidaciones = recibo._ne_ces_pagadas_por()
            if liquidaciones:
                raise UserError(_(
                    '%(que)s %(recibo)s de %(empleado)s: sus cesantías las pagó la liquidación %(liquidacion)s. Cancele primero la liquidación (si figura pagada, quite antes el pago con «Sin pagar»).', que=que, recibo=recibo._ne_referencia(),
                    empleado=recibo.employee_id.name, liquidacion=', '.join(l._ne_referencia() for l in liquidaciones)))

    def write(self, vals):
        if 'l10n_co_ne_ces_consignada_el' in vals and vals['l10n_co_ne_ces_consignada_el']:
            fecha = fields.Date.to_date(vals['l10n_co_ne_ces_consignada_el'])
            otros = self.filtered(lambda r: not r._ne_es_cesantias_anuales() or r.credit_note or r.state not in _CONFIRMADOS)
            if otros:
                raise UserError(_('La fecha de consignación al fondo solo se registra en un recibo de cesantías anuales confirmado: %s.', ', '.join(r._ne_referencia() for r in otros)))
            if fecha > fields.Date.context_today(self):
                raise UserError(_('La fecha de consignación al fondo no puede ser futura.'))
            self._ne_exigir_anual_sin_liquidar(_('No se puede registrar la consignación de'))
        if vals.get('state') in ('draft', 'cancel'):
            self.filtered(lambda r: r.state in _CONFIRMADOS)._ne_exigir_anual_sin_liquidar(_('No se puede cancelar ni reabrir'))
        return super().write(vals)

    def _action_refund_payslips(self):          # v19: por aquí pasan «Reembolsar» y «Corregir»
        self._ne_exigir_anual_sin_liquidar(_('No se puede reembolsar'))
        return super()._action_refund_payslips()
