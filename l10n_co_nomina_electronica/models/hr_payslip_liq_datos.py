# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Liquidación con datos que no están en el sistema (30-nov-2026, caso de una empresa que empieza a usar la nómina con contratos antiguos): lo que no se puede leer de las nóminas confirmadas se declara en una
novedad y, sin ella, la liquidación no se confirma. Nada se supone en silencio."""

from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.tools.misc import format_amount, format_date

_NOVEDAD_VACACIONES = 'CO_LIQ_VAC_EXT'
_CONFIRMADOS = ('done', 'paid')


class HrPayslipLiquidacionDatos(models.Model):
    _inherit = 'hr.payslip'

    l10n_co_ne_liq_datos_revisados = fields.Boolean(
        string='Datos fuera del sistema revisados', copy=False, tracking=True,
        help='Liquidación con meses sin nómina en el sistema: confirma que revisó los meses sin nómina, el ingreso, el tipo de contrato y su fecha de fin. «Calcular hoja» la quita.')
    l10n_co_ne_liq_revisado_por = fields.Many2one('res.users', string='Datos revisados por', readonly=True, copy=False)
    l10n_co_ne_liq_revisado_el = fields.Datetime(string='Fecha de la revisión', readonly=True, copy=False)

    def write(self, vals):
        if 'l10n_co_ne_liq_datos_revisados' in vals:
            marcada = vals['l10n_co_ne_liq_datos_revisados']
            vals = dict(vals, l10n_co_ne_liq_revisado_por=marcada and self.env.uid or False, l10n_co_ne_liq_revisado_el=marcada and fields.Datetime.now() or False)
        return super().write(vals)

    def compute_sheet(self):
        res = super().compute_sheet()
        self.filtered(lambda r: r.state in ('draft', 'verify') and r.l10n_co_ne_liq_datos_revisados).write({'l10n_co_ne_liq_datos_revisados': False})          # lo revisado eran las cifras anteriores
        return res

    def _ne_texto_liq_revision(self):
        """El bloque «Datos fuera del sistema»: lo que hay que revisar antes de confirmar; False si la nómina del contrato está completa."""
        self.ensure_one()
        if not self._ne_liq_aplica_datos():
            return False
        sin_nomina = self._ne_liq_dias_sin_nomina(self.contract_id.date_start)
        if not sin_nomina:
            return False
        contrato = self.contract_id
        tipo = dict(contrato._fields['l10n_co_ne_contract_type'].selection).get(contrato.l10n_co_ne_contract_type, '')
        return _('Datos fuera del sistema: sin nómina de %(meses)s; ingreso %(ingreso)s; contrato %(tipo)s, fecha de fin %(fin)s; sueldo vigente %(sueldo)s.', meses=self._ne_texto_meses(sin_nomina),
                 ingreso=format_date(self.env, contrato.date_start), tipo=tipo, fin=format_date(self.env, contrato.date_end) if contrato.date_end else _('sin registrar'),
                 sueldo=format_amount(self.env, contrato.wage, self.currency_id))

    def _ne_liq_aplica_datos(self):
        self.ensure_one()
        return bool(self.contract_id and self.date_to and not self.credit_note and self._ne_solo_colombia() and self._ne_es_liquidacion()
                    and self._ne_regimen_cotizante()['causa_prestaciones'])

    def _ne_liq_dias_sin_nomina(self, desde):
        """Los días comerciales ``(año, mes, día)`` de ``desde`` (o el ingreso) al último día del mes anterior al retiro que ninguna nómina confirmada del contrato cubre."""
        self.ensure_one()
        inicio, fin = max(desde, self.contract_id.date_start), self.date_to.replace(day=1) - timedelta(days=1)
        if inicio > fin:
            return set()
        general = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        recibos = self.sudo().search([
            ('contract_id', '=', self.contract_id.id), ('company_id', '=', self.company_id.id), ('struct_id', '=', general.id), ('state', 'in', _CONFIRMADOS),
            ('credit_note', '=', False), ('l10n_co_ne_is_adjustment', '=', False), ('date_to', '>=', inicio), ('date_from', '<=', fin)])
        dias = self._ne_dias_comerciales_del_tramo(inicio, fin)
        for recibo in recibos.filtered(lambda r: not r._ne_rete_reembolsado(self.browse())):
            dias -= self._ne_dias_comerciales_del_tramo(max(recibo.date_from, inicio), min(recibo.date_to, fin))
        return dias

    def _ne_texto_meses(self, dias):
        """Los meses de un conjunto de días comerciales, en texto; si son muchos, el primero, el último y cuántos."""
        self.ensure_one()
        meses = sorted({(anio, mes) for anio, mes, _dia in dias})
        nombres = [format_date(self.env, self.date_to.replace(year=anio, month=mes, day=1), date_format='MMMM yyyy') for anio, mes in meses]
        if len(nombres) > 6:
            return _('%(primero)s a %(ultimo)s (%(cuantos)s meses)', primero=nombres[0], ultimo=nombres[-1], cuantos=len(nombres))
        return ', '.join(nombres)

    def _ne_liq_novedad(self, codigo):
        """Valor de la novedad ``codigo``, o ``None`` si el recibo no la trae (0 es un dato declarado). Negativa, error."""
        self.ensure_one()
        entradas = self.input_line_ids.filtered(lambda e: e.code == codigo)
        if not entradas:
            return None
        if any(e.amount < 0 for e in entradas):
            raise UserError(_('La novedad «%(novedad)s» de %(empleado)s no puede ser negativa.', novedad=entradas[0].input_type_id.name, empleado=self.employee_id.name))
        return sum(entradas.mapped('amount'))

    def _ne_liq_faltantes(self):
        """Lo que falta declarar para confirmar la liquidación: lista de textos."""
        self.ensure_one()
        faltan = []
        if not self._ne_liq_aplica_datos():
            return faltan
        sin_nomina = self._ne_liq_dias_sin_nomina(self.contract_id.date_start)
        if sin_nomina and self._ne_liq_novedad(_NOVEDAD_VACACIONES) is None:
            faltan.append(_('Vacaciones: no hay nómina de %(meses)s y no se sabe cuántos días se disfrutaron o compensaron fuera del sistema. Agregue la novedad «%(novedad)s» (0 si ninguno).',
                            meses=self._ne_texto_meses(sin_nomina), novedad=self.env.ref('l10n_co_nomina_electronica.input_co_liq_vac_ext').name))
        if self._ne_liq_causa_cesantias() and self._ne_liq_novedad('CO_LIQ_CES_SUELDO') is None:
            # CST art. 253: con cambio de sueldo en los últimos tres meses se promedia. Sin nómina de esos meses no se sabe si cambió; con cambio conocido, faltan los meses sin nómina del periodo promediado.
            retiro = self._ne_fin_de_cesantias()
            desde = max(self.contract_id.date_start, retiro - relativedelta(years=1) + timedelta(days=1))          # el periodo que promedian las cesantías
            recientes = self._ne_liq_dias_sin_nomina(max(desde, retiro - timedelta(days=89)))
            del_periodo = self._ne_liq_dias_sin_nomina(desde)
            cambio = bool(del_periodo) and abs(self._ne_salario_para_cesantias(desde, retiro) - self.contract_id.wage) > 1.0
            if recientes or cambio:
                faltan.append(_('Cesantías: no hay nómina de %(meses)s y no se sabe si el sueldo cambió. Agregue la novedad «%(novedad)s» con el sueldo promedio de esos días (el vigente, %(vigente)s, si no cambió).',
                                meses=self._ne_texto_meses(recientes or del_periodo), novedad=self.env.ref('l10n_co_nomina_electronica.input_co_liq_ces_sueldo').name,
                                vigente=format_amount(self.env, self.contract_id.wage, self.currency_id)))
        return faltan

    def _ne_textos_liq_datos(self):
        """Avisos del recibo sobre los datos de la liquidación."""
        self.ensure_one()
        textos = self._ne_textos_liq_indemnizacion()
        revision = self._ne_texto_liq_revision()
        if revision:
            textos.append(revision)
        faltan = self._ne_liq_faltantes()
        if faltan:
            return textos + [_('Esta liquidación de %(empleado)s no se puede confirmar todavía. %(faltan)s', empleado=self.employee_id.name, faltan=' '.join(faltan))]
        return textos

    def _ne_textos_liq_indemnizacion(self):
        """Con salario variable, la indemnización se calcula sobre el sueldo del contrato: se dice la base usada y el promedio variable que no entra (CST art. 64)."""
        self.ensure_one()
        if not (self._ne_liq_aplica_datos() and self.l10n_co_ne_liquidacion_cause == 'sin_justa_causa' and self._ne_liq_causa_cesantias()):
            return []
        variable = self._ne_cesantias_datos()['variable']
        if not variable or self.currency_id.is_zero(variable['promedio']):
            return []
        return [_('La indemnización de %(empleado)s se calculó sobre el sueldo del contrato (%(sueldo)s). Tiene un promedio de pagos variables de %(variable)s que no entra en esa base: revise cuál corresponde (CST, artículo 64) y, si '
                  'es otra, ajuste la línea.', empleado=self.employee_id.name, sueldo=format_amount(self.env, self.contract_id.wage, self.currency_id),
                  variable=format_amount(self.env, variable['promedio'], self.currency_id))]

    def _ne_liq_validar_datos(self):
        """Al confirmar: no se confirma una liquidación a la que le faltan datos."""
        for recibo in self:
            faltan = recibo._ne_liq_faltantes()
            revision = recibo._ne_texto_liq_revision()
            if revision and not recibo.l10n_co_ne_liq_datos_revisados:
                faltan.append(_('%s Revíselos y marque «Datos fuera del sistema revisados».', revision))
            if faltan:
                raise UserError(_('No se puede confirmar la liquidación de %(empleado)s. %(faltan)s', empleado=recibo.employee_id.name, faltan=' '.join(faltan)))
