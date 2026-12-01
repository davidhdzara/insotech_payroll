# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Freno: una ausencia aprobada que no quedó completa en las entradas de trabajo detiene el recibo.

El módulo paga y descuenta las ausencias desde las entradas de trabajo. En el Odoo 19 de junio de 2026, aprobar una ausencia de un empleado con dos o más versiones del contrato puede dejar una versión sin las entradas de la
ausencia (``hr_work_entry_holidays/models/hr_leave.py:42-49``) y el recibo la paga como trabajada sin avisar. Se mira el RESULTADO y no la versión de Odoo: con las entradas bien no detiene nada.

Detiene el cálculo y la confirmación que pide el usuario; el recálculo automático del nativo (al rechazar o cambiar ausencias y al regenerar entradas) no se detiene, para no impedir esa corrección."""

from collections import defaultdict
from datetime import datetime, time, timedelta

import pytz

from odoo import models, _
from odoo.exceptions import UserError
from odoo.tools.misc import format_date

_MARGEN_HORAS = 0.01


class HrLeave(models.Model):
    _inherit = 'hr.leave'

    def _recompute_payslips(self):
        return super(HrLeave, self.with_context(ne_recalculo_automatico=True))._recompute_payslips()


class HrVersion(models.Model):
    _inherit = 'hr.version'

    def _recompute_payslips(self, date_from, date_to):
        return super(HrVersion, self.with_context(ne_recalculo_automatico=True))._recompute_payslips(date_from, date_to)


class HrPayslipEntradasAusencia(models.Model):
    _inherit = 'hr.payslip'

    def _ne_validar_entradas_de_ausencia(self):
        """UserError si a un recibo colombiano que lee días trabajados le faltan (o le sobran) horas de una ausencia aprobada de su tramo. Un reembolso no se detiene."""
        for recibo in self._ne_solo_colombia().filtered(lambda r: not r.credit_note and r.struct_id.use_worked_day_lines and r.version_id and r.date_from and r.date_to):
            problemas = recibo._ne_ausencias_sin_entradas()
            if not problemas:
                continue
            detalle = []
            for ausencia, faltan, sobran in problemas:
                partes = []
                if faltan:
                    partes.append(_('días sin la entrada de la ausencia: %s', ', '.join(format_date(self.env, dia) for dia in faltan)))
                if sobran:
                    partes.append(_('días con más horas de ausencia que la jornada: %s', ', '.join(format_date(self.env, dia) for dia in sobran)))
                detalle.append(_('«%(tipo)s» del %(desde)s al %(hasta)s (%(partes)s)', tipo=ausencia.holiday_status_id.name, desde=format_date(self.env, ausencia.request_date_from),
                                 hasta=format_date(self.env, ausencia.request_date_to), partes='; '.join(partes)))
            raise UserError(_(
                'No se puede calcular ni confirmar «%(recibo)s» de %(empleado)s: hay ausencias aprobadas que no quedaron bien en las entradas de trabajo y el recibo no las pagaría ni las descontaría como corresponde: '
                '%(detalle)s. No confirme este recibo y avise a soporte.', recibo=recibo._ne_referencia(), empleado=recibo.employee_id.name, detalle='. '.join(detalle)))

    def _ne_ausencias_sin_entradas(self):
        """``[(ausencia, [fechas sin su entrada], [fechas con horas de más])]`` de las ausencias aprobadas en el tramo que paga este recibo (el de su versión; en liquidación, el del contrato)."""
        self.ensure_one()
        desde, hasta = self._ne_rango_de_la_version(*self._ne_tramo_pagable_periodo())
        if desde > hasta:
            return []
        empleado = self.employee_id.sudo()
        ausencias = self.env['hr.leave'].sudo().search(
            [('employee_id', '=', empleado.id), ('state', '=', 'validate'), ('request_date_from', '<=', hasta), ('request_date_to', '>=', desde)], order='request_date_from, id')
        if not ausencias:
            return []
        entradas = self.env['hr.work.entry'].sudo().search(
            [('employee_id', '=', empleado.id), ('state', 'in', ('draft', 'validated')), ('date', '>=', desde), ('date', '<=', hasta), ('leave_id', 'in', ausencias.ids), ('duration', '>', 0)])
        horas = defaultdict(float)          # (fecha, versión, tipo de ausencia) -> horas en entradas de trabajo
        for entrada in entradas:
            horas[entrada.date, entrada.version_id.id, entrada.leave_id.holiday_status_id.work_entry_type_id.id] += entrada.duration
        problemas = []
        for ausencia in ausencias:
            faltan, sobran = [], []
            dia = max(desde, ausencia.request_date_from)
            while dia <= min(hasta, ausencia.request_date_to):
                version = empleado._get_version(dia)
                jornada, la_toca = self._ne_jornada_y_ausencia(version, dia, ausencia)
                if la_toca:
                    registradas = horas.get((dia, version.id, ausencia.holiday_status_id.work_entry_type_id.id), 0.0)
                    if not registradas:
                        faltan.append(dia)
                    elif registradas > jornada + _MARGEN_HORAS:
                        sobran.append(dia)
                dia += timedelta(days=1)
            if faltan or sobran:
                problemas.append((ausencia, faltan, sobran))
        return problemas

    def _ne_jornada_y_ausencia(self, version, dia, ausencia):
        """``(horas de jornada del día, ¿la ausencia toca esa jornada?)`` según el horario de la versión. Sin horario fijo (flexible) o en festivo no se exige entrada: ``(0.0, False)``."""
        horario = version.resource_calendar_id
        if not horario or horario.flexible_hours:
            return 0.0, False
        zona = pytz.timezone(horario.tz)
        inicio, fin = zona.localize(datetime.combine(dia, time.min)), zona.localize(datetime.combine(dia, time.max))
        festivo = self.env['resource.calendar.leaves'].sudo().search_count([
            ('resource_id', '=', False), ('time_type', '=', 'leave'), ('company_id', 'in', (False, version.company_id.id)), ('calendar_id', 'in', (False, horario.id)),
            ('date_from', '<=', fin.astimezone(pytz.utc).replace(tzinfo=None)), ('date_to', '>=', inicio.astimezone(pytz.utc).replace(tzinfo=None))], limit=1)
        if festivo:
            return 0.0, False
        recurso = version.employee_id.resource_id
        tramos = list(horario._attendance_intervals_batch(inicio, fin, resources=recurso, tz=zona)[recurso.id])
        desde_ausencia, hasta_ausencia = pytz.utc.localize(ausencia.date_from), pytz.utc.localize(ausencia.date_to)
        jornada = sum((final - principio).total_seconds() for principio, final, _registro in tramos) / 3600.0
        return jornada, any(principio < hasta_ausencia and final > desde_ausencia for principio, final, _registro in tramos)
