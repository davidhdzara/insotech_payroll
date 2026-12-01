# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.

"""
Retención en la Fuente — Procedimiento 2 (Art. 384 ET), doc 8 del roadmap
comercial (`especificaciones_proximos_desarrollos.md` §8).

Hallazgo de diseño (2026-09-13): los campos ``procedure``/``percentage_
procedure2`` que ya existían en ``l10n.co.retefuente.uvt`` estaban a nivel
de AÑO+COMPAÑÍA (1 solo valor compartido por todos los empleados) -- forma
equivocada para lo que exige el Art. 384 ET, que es un porcentaje fijo
POR EMPLEADO, calculado sobre el promedio de SUS propios ingresos de los
últimos 12 meses. Este módulo mueve la selección del procedimiento a
``hr.contract`` (mismo lugar que las demás deducciones/retención propias
del contrato, ver ``hr_contract_deductions.py``) y agrega
``l10n.co.retefuente.procedure2`` como histórico real por contrato+semestre
-- a diferencia del bug de UVT corregido en doc 06 (que NO debía cachear),
aquí SÍ corresponde guardar un valor "congelado": la ley fija la tarifa
para todo el semestre aunque el ingreso cambie después.

Decisiones confirmadas por David (2026-09-12/13):
- El cambio de procedimiento (``l10n_co_ne_retention_procedure``) solo se
  puede escribir en junio o diciembre -- sin modelo de "solicitud
  pendiente", el cambio aplica de inmediato dentro de la ventana (Opción 2
  de la propuesta original).
- El cálculo del % fijo semestral lo dispara un botón manual que RRHH
  presiona cada semestre -- sin cron automático (Opción 2).
"""

from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools.misc import format_date

_RETENTION_PROCEDURE_CHANGE_MONTHS = (6, 12)
_MAX_MONTHS_AVERAGE = 12
_DIVISOR_ANIO = 13          # D. 1625/2016 art. 1.2.4.1.4: con los 12 meses, los pagos se dividen por 13
_CONCEPTO_PRIMA = 'Primas'


def _semester_start_for_date(d):
    """Devuelve el 1 de enero o el 1 de julio del semestre que contiene ``d``."""
    return d.replace(month=1, day=1) if d.month <= 6 else d.replace(month=7, day=1)


class HrContractRetefuenteProcedure(models.Model):
    """Selección del procedimiento de retención en la fuente por contrato."""

    _inherit = 'hr.contract'

    l10n_co_ne_retention_procedure = fields.Selection(
        selection=[
            ('1', 'Procedimiento 1 — Tabla Marginal Mensual (Art. 383 ET)'),
            ('2', 'Procedimiento 2 — Porcentaje Fijo Semestral (Art. 384 ET)'),
        ],
        string='Procedimiento de Retención',
        default='1',
        help='Procedimiento de retención en la fuente que aplica a este '
             'contrato. Por ley, solo puede cambiarse en junio o diciembre '
             '(Art. 384 ET) -- el cambio aplica de inmediato al guardar '
             'dentro de esa ventana, vigente para las nóminas que se '
             'calculen desde ese momento.',
    )
    l10n_co_ne_retention_procedure2_ids = fields.One2many(
        comodel_name='l10n.co.retefuente.procedure2',
        inverse_name='contract_id',
        string='Histórico Procedimiento 2',
    )

    def write(self, vals):
        if 'l10n_co_ne_retention_procedure' in vals:
            today = fields.Date.context_today(self)
            if today.month not in _RETENTION_PROCEDURE_CHANGE_MONTHS:
                for contract in self:
                    if contract.l10n_co_ne_retention_procedure != vals['l10n_co_ne_retention_procedure']:
                        raise UserError(_(
                            'El procedimiento de retención en la fuente solo '
                            'puede cambiarse en junio o diciembre (Art. 384 '
                            'ET), para que el nuevo procedimiento quede '
                            'vigente desde el semestre correspondiente. '
                            'Contrato: %(name)s',
                            name=contract.name,
                        ))
        return super().write(vals)

    def _ne_promedio_procedimiento2(self, hoy, semestre):
        """Q-101 (Decreto 1625/2016, art. 1.2.4.1.4): ``(meses, divisor, pagos, base salarial, salud, pensión)`` mensuales promedio. Todos los pagos gravables (nómina, bonificación, prima y liquidación; sin cesantías ni sus
        intereses) de los 12 meses ANTERIORES al del cálculo (por «Hasta»), divididos por 13 si el vínculo cubre los 12 meses y, si no, por los meses de vinculación. Con un tramo del vínculo sin nómina confirmada no se
        calcula con datos incompletos: se nombran los meses."""
        self.ensure_one()
        primero = hoy.replace(day=1)
        desde, hasta = primero - relativedelta(months=12), primero - timedelta(days=1)
        inicio, fin = max(desde, self.date_start), min(hasta, self.date_end or hasta)
        a_mano = _('También puede registrar el porcentaje a mano en el contrato, en «Histórico Procedimiento 2», para el semestre que inicia %s.', format_date(self.env, semestre))
        if inicio > fin:
            raise UserError(_('No hay meses anteriores al del cálculo en el contrato de %(empleado)s para promediar. %(a_mano)s', empleado=self.employee_id.name, a_mano=a_mano))
        estructuras = {nombre: self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_%s' % nombre) for nombre in ('nomina', 'bonificacion', 'prima', 'liquidacion')}
        recibos = self.env['hr.payslip'].sudo().search([
            ('contract_id', '=', self.id), ('struct_id', 'in', [e.id for e in estructuras.values()]), ('state', 'in', ('done', 'paid')),
            ('date_to', '>=', desde), ('date_to', '<=', hasta)], order='date_to, id')
        de_nomina = recibos.filtered(lambda r: r.struct_id in (estructuras['nomina'] | estructuras['liquidacion']) and not r.credit_note and not r._ne_rete_reembolsado(self.env['hr.payslip']))
        cubiertos = set()
        for recibo in de_nomina:
            cubiertos |= recibo._ne_dias_comerciales_del_tramo(max(recibo.date_from, inicio), min(recibo.date_to, fin))
        faltan, meses, mes = [], 0, inicio.replace(day=1)
        while mes <= fin:
            siguiente = mes + relativedelta(months=1)
            if not de_nomina or de_nomina[:1]._ne_dias_comerciales_del_tramo(max(mes, inicio), min(siguiente - timedelta(days=1), fin)) - cubiertos:
                faltan.append(mes)
            meses, mes = meses + 1, siguiente
        if faltan:
            raise UserError(_(
                'No se puede calcular el porcentaje fijo de %(empleado)s: faltan nóminas confirmadas de %(meses)s (12 meses anteriores al del cálculo). Cárguelas y confírmelas. %(a_mano)s',
                empleado=self.employee_id.name, meses=', '.join(format_date(self.env, m, date_format='MMMM yyyy') for m in faltan), a_mano=a_mano))
        sumas = [0.0, 0.0, 0.0, 0.0]
        for recibo in recibos:
            cifras = recibo._ne_rete_cifras_de(recibo)
            prima = sum(recibo.line_ids.filtered(lambda l: l.salary_rule_id.l10n_co_ne_dian_concept == _CONCEPTO_PRIMA).mapped('total'))          # la prima se retiene aparte y no está en la base del mes
            sumas = [sumas[0] + cifras[0] + prima, sumas[1] + cifras[1], sumas[2] + cifras[2], sumas[3] + cifras[3]]
        divisor = _DIVISOR_ANIO if self.date_start <= desde and meses == _MAX_MONTHS_AVERAGE else meses
        return (meses, divisor, *(suma / divisor for suma in sumas))

    def action_calculate_retention_procedure2(self):
        """Calcula y guarda el % fijo del semestre siguiente (Art. 384 ET).

        Botón manual -- RRHH lo presiona cada junio/diciembre para los
        contratos en Procedimiento 2. Promedia los pagos gravables de los 12
        meses anteriores (``_ne_promedio_procedimiento2``), aplica la depuración
        + tabla marginal Art. 383 sobre ese promedio (vía
        ``compute_retefuente(force_procedure='1')``,
        sin importar el procedimiento por defecto de la configuración
        anual) y guarda el % resultante como el fijo vigente para el
        semestre que arranca. La UVT (y los topes) son los del AÑO DEL CÁLCULO, no los del año del semestre: «se divide por el
        valor de la UVT del correspondiente año del cálculo» (Decreto 1625/2016, art. 1.2.4.1.4, parágrafo).
        """
        self.ensure_one()
        if self.l10n_co_ne_retention_procedure != '2':
            raise UserError(_(
                'Este contrato no está configurado en Procedimiento 2.'
            ))
        today = fields.Date.context_today(self)
        if today.month not in _RETENTION_PROCEDURE_CHANGE_MONTHS:
            raise UserError(_(
                'El cálculo del porcentaje fijo semestral solo puede '
                'hacerse en junio o diciembre (Art. 384 ET).'
            ))

        next_semester_start = (
            today.replace(year=today.year + 1, month=1, day=1)
            if today.month == 12
            else today.replace(month=7, day=1)
        )

        meses, divisor, avg_gross, avg_ibc, avg_salud, avg_pension = self._ne_promedio_procedimiento2(today, next_semester_start)
        months_considered = meses

        RetefuenteUvt = self.env['l10n.co.retefuente.uvt']
        rete_cfg = RetefuenteUvt.get_uvt_for_year(today.year, self.company_id)          # Q-23: en diciembre es el año que termina
        result = rete_cfg.compute_retefuente(
            self.employee_id, avg_gross, avg_ibc, avg_ibc,
            self.company_id, contract=self, force_procedure='1',
            aporte_salud=avg_salud, aporte_pension=avg_pension,
            fecha_calculo=today,          # tabla vigente el día del cálculo (.334)
        )
        base_uvt = result['base_uvt']
        if base_uvt > 0:
            fixed_percentage = (result['retencion_uvt'] / base_uvt) * 100
        else:
            fixed_percentage = 0.0

        Procedure2 = self.env['l10n.co.retefuente.procedure2']
        existing = Procedure2.search([
            ('contract_id', '=', self.id),
            ('semester_start', '=', next_semester_start),
        ], limit=1)
        vals = {
            'contract_id': self.id,
            'semester_start': next_semester_start,
            'months_considered': months_considered,
            'average_gross': avg_gross,
            'average_ibc': avg_ibc,
            'fixed_percentage': fixed_percentage,
            'computation_date': fields.Datetime.now(),
            'computed_by': self.env.user.id,
        }
        if existing:
            existing.write(vals)
        else:
            Procedure2.create(vals)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Procedimiento 2 calculado'),
                'message': _(
                    'Porcentaje fijo para el semestre desde %(date)s: '
                    '%(pct).4f%% (promedio de %(months)d meses).',
                    date=next_semester_start,
                    pct=fixed_percentage,
                    months=months_considered,
                ),
                'type': 'success',
                'sticky': True,
            },
        }


class L10nCoRetefuenteProcedure2(models.Model):
    """Histórico del % fijo de Procedimiento 2 por contrato y semestre.

    1 registro por (contrato, semestre) -- la ley fija esta tarifa para
    todo el semestre (Art. 384 ET), por eso se guarda "congelada" en vez
    de recalcularse en cada payslip (a diferencia del UVT, doc 06, donde
    cachear un valor corregible era el bug).
    """

    _name = 'l10n.co.retefuente.procedure2'
    _check_company_auto = True
    _description = 'Retención en la Fuente - Procedimiento 2 - Histórico Semestral'
    _order = 'semester_start desc'

    contract_id = fields.Many2one(
        comodel_name='hr.contract',
        string='Contrato',
        required=True,
        ondelete='cascade',
    )
    employee_id = fields.Many2one(
        related='contract_id.employee_id',
        string='Empleado',
        store=True,
    )
    company_id = fields.Many2one(
        related='contract_id.company_id',
        string='Compañía',
        store=True,
    )
    currency_id = fields.Many2one(
        related='company_id.currency_id',
        string='Moneda',
    )
    semester_start = fields.Date(
        string='Inicio del Semestre',
        required=True,
        help='1 de enero o 1 de julio -- semestre para el que aplica el '
             'porcentaje fijo calculado.',
    )
    months_considered = fields.Integer(
        string='Meses Considerados',
        help='Cantidad de nóminas confirmadas usadas para el promedio '
             '(hasta 12, o menos si el empleado lleva menos tiempo).',
    )
    average_gross = fields.Monetary(
        string='Ingreso Bruto Promedio',
        currency_field='currency_id',
    )
    average_ibc = fields.Monetary(
        string='IBC Promedio',
        currency_field='currency_id',
    )
    fixed_percentage = fields.Float(
        string='Porcentaje Fijo (%)',
        digits=(5, 4),
        help='Porcentaje fijo aplicado sobre la base gravable de cada '
             'payslip durante este semestre (Art. 384 ET).',
    )
    computation_date = fields.Datetime(
        string='Fecha de Cálculo',
        readonly=True,
    )
    computed_by = fields.Many2one(
        comodel_name='res.users',
        string='Calculado por',
        readonly=True,
    )

    @api.constrains('semester_start', 'fixed_percentage')
    def _check_registro(self):
        """También se registra a mano (Q-101): el semestre empieza el 1 de enero o el 1 de julio y el porcentaje va de 0 a 100."""
        for registro in self:
            if registro.semester_start.day != 1 or registro.semester_start.month not in (1, 7):
                raise ValidationError(_('El semestre del Procedimiento 2 empieza el 1 de enero o el 1 de julio.'))
            if not 0.0 <= registro.fixed_percentage <= 100.0:
                raise ValidationError(_('El porcentaje fijo va de 0 a 100.'))

    _sql_constraints = [
        (
            'contract_semester_uniq',
            'UNIQUE(contract_id, semester_start)',
            'Ya existe un cálculo de Procedimiento 2 para este contrato '
            'en este semestre.',
        ),
    ]
