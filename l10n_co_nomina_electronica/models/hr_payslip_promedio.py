# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""CC-12, primera entrega: la prima de servicios promedia el salario variable.

Es salario lo fijo y lo variable (CST arts. 127 y 128). La prima son 30 días de salario por año (art. 306) y con salario variable se liquida sobre el promedio (CST art. 253; CSJ SL1659-2025: salario fijo
vigente más el promedio de lo variable, dividido por el tiempo efectivamente servido, sin las suspensiones). El promedio sale de los recibos CONFIRMADOS: en los meses que faltan no se inventan ceros; el recibo
avisa, la novedad «Variables no registradas en el sistema» completa lo pagado fuera y la compañía puede impedir la confirmación."""

from datetime import date, timedelta

from odoo import api, fields, models, _
from odoo.exceptions import UserError
from odoo.tools.misc import format_date

from .hr_payslip import _NOVEDAD_AUSENCIA_CALENDARIO_CODES

_CONFIRMADOS = ('validated', 'paid')
_NOVEDAD_VARIABLES_PRIMA = 'CO_VAR_PRIMA_CES'
_SIN_PROMEDIO = {'aplica': False, 'inicio': False, 'corte': False, 'recibos': [], 'novedad': None, 'faltan': [], 'dias': 0.0, 'dias_excluidos': 0.0, 'total': 0.0, 'promedio': 0.0}


class HrPayslipPromedio(models.Model):
    _inherit = 'hr.payslip'

    l10n_co_ne_aviso_variables = fields.Char(
        string='Aviso de meses sin recibo (salario variable)', compute='_compute_ne_aviso_variables',
        help='Solo para las vistas: aviso de un recibo de prima cuando faltan en el sistema recibos confirmados de meses que entran en el promedio del salario variable. Sale aunque la compañía no exija esos meses para confirmar.')

    # ── qué recibo promedia y desde cuándo ──────────────────────────────
    def _ne_aplica_promedio_variable(self):
        """Recibo de prima de un contrato que causa prima y promedia lo variable: ni el salario integral (CST art. 132 num. 2) ni el aprendiz (sin cambio)."""
        self.ensure_one()
        prima = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_prima')
        if not (self.struct_id == prima and self.version_id and self.version_id.sudo().contract_date_start and self.date_from and self.date_to and self._ne_solo_colombia()):
            return False
        return bool(not self.version_id.sudo().l10n_co_ne_integral_salary and self._ne_regimen_cotizante()['causa_prestaciones'] and not self._ne_es_aprendiz_validado())

    def _ne_ventana_prima(self):
        """``(inicio, fin)``: el semestre del recibo, o el ingreso, hasta su «Hasta» sin pasar del semestre (el mismo semestre de ``CO_PRIMA_VALOR``)."""
        self.ensure_one()
        anio, primero = self.date_from.year, self.date_from.month <= 6
        inicio = date(anio, 1 if primero else 7, 1)
        fin = date(anio, 6, 30) if primero else date(anio, 12, 31)
        return max(self.version_id.sudo().contract_date_start, inicio), min(self.date_to, fin)

    def _ne_promedio_prima(self):
        """Lo variable que suma a la base de la prima (``CO_PRIMA_BASE``), con su detalle (ver ``_ne_promedio_variable``). Si el recibo no promedia, todo en 0."""
        self.ensure_one()
        if not self._ne_aplica_promedio_variable():
            return dict(_SIN_PROMEDIO)
        inicio, fin = self._ne_ventana_prima()
        return self._ne_promedio_variable(inicio, fin, 'l10n_co_ne_base_prima_cesantias', _NOVEDAD_VARIABLES_PRIMA)

    # ── el promedio ─────────────────────────────────────────────────────
    def _ne_dias_comerciales_del_tramo(self, ini, fin):
        """Los días comerciales de [ini, fin] como conjunto ``(año, mes, día)``: la misma cuenta de ``_ne_dias_comerciales``, para unir y restar tramos sin contar un día dos veces."""
        self.ensure_one()
        dias = set()
        if ini > fin:
            return dias
        dias_mes = int(self._rule_parameter('l10n_co_dias_mes_comercial', self._ne_fecha_parametros()))
        primero = ini.replace(day=1)
        while primero <= fin:
            ultimo = primero.replace(day=self._ne_dias_en_mes_calendario(primero.year, primero.month))
            desde, hasta = max(ini, primero), min(fin, ultimo)
            dias.update((primero.year, primero.month, dia) for dia in range(self._ne_dia_comercial(desde, dias_mes), self._ne_dia_comercial(hasta, dias_mes) + 1))
            primero = ultimo + timedelta(days=1)
        return dias

    def _ne_dias_sin_servicio(self, inicio, corte, recibos_de_nomina):
        """``(por_fecha, de_novedades)``: los días de [inicio, corte] que no son tiempo servido para el promedio: ausencias sin sueldo (suspensión, licencia no remunerada), incapacidades, maternidad y paternidad.
        De Ausencias salen como días comerciales (una ausencia de parte de un día no quita el día); las novedades manuales de días de un recibo, solo si ninguna ausencia de ese código lo cruza."""
        self.ensure_one()
        codigos = self._ne_codigos_tipos_no_remunerados() | _NOVEDAD_AUSENCIA_CALENDARIO_CODES
        ausencias = self.env['hr.leave'].sudo().search([
            ('employee_id', '=', self.employee_id.id), ('state', '=', 'validate'), ('holiday_status_id.work_entry_type_id.code', 'in', sorted(codigos)),
            ('request_date_from', '<=', corte), ('request_date_to', '>=', inicio)])
        por_fecha = set()
        for ausencia in ausencias:
            if ausencia.request_date_from == ausencia.request_date_to and 0.0 < ausencia.number_of_days < 1.0:
                continue
            por_fecha |= self._ne_dias_comerciales_del_tramo(max(ausencia.request_date_from, inicio), min(ausencia.request_date_to, corte))
        de_novedades = 0.0
        for recibo in recibos_de_nomina:
            for entrada in recibo.input_line_ids.filtered(lambda i: i.code in codigos and i.amount > 0):
                if not ausencias.filtered(lambda a: a.holiday_status_id.work_entry_type_id.code == entrada.code
                                          and a.request_date_from <= recibo.date_to and a.request_date_to >= recibo.date_from):
                    de_novedades += entrada.amount
        return por_fecha, de_novedades

    def _ne_promedio_variable(self, inicio, fin, marca_base, codigo_novedad):
        """Promedio mensual de lo variable del contrato entre ``inicio`` y ``fin``.

        Recibos: de nómina y de bonificación del contrato (v19: todas sus versiones, por «inicio del contrato») y la compañía, confirmados o pagados, sin reembolsos ni reembolsados, con «Hasta» en la ventana; una bonificación, solo si es salarial y su mes («Hasta») tiene
        días cubiertos por la nómina o el recibo trae la novedad (sin eso inflaría el promedio de los meses cargados). Suman las líneas de las
        reglas marcadas «Se promedia en prestaciones» que además tienen ``marca_base``. Resultado: suma ÷ días servidos × días del mes comercial. Con meses sin recibo de nómina (el mes de ``fin`` no cuenta) el
        promedio es el de los días cubiertos; con la novedad ``codigo_novedad`` (basta que la línea exista) suma su valor y cuenta todos los días servidos de la ventana."""
        self.ensure_one()
        nomina = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        bonificacion = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_bonificacion')
        candidatos = self.sudo().search([
            ('employee_id', '=', self.employee_id.id), ('version_id.contract_date_start', '=', self.version_id.sudo().contract_date_start), ('company_id', '=', self.company_id.id), ('struct_id', 'in', (nomina | bonificacion).ids), ('state', 'in', _CONFIRMADOS),
            ('credit_note', '=', False), ('l10n_co_ne_is_adjustment', '=', False), ('date_to', '>=', inicio), ('date_to', '<=', fin), ('id', 'not in', self.ids)], order='date_from, date_to, id')
        candidatos = candidatos.filtered(lambda r: not r._ne_liq_reembolsado() and (r.struct_id == nomina or r.l10n_co_ne_is_salarial))
        de_nomina, cubiertos = candidatos.filtered(lambda r: r.struct_id == nomina), set()
        for recibo in de_nomina:
            cubiertos |= self._ne_dias_comerciales_del_tramo(max(recibo.date_from, inicio), min(recibo.date_to, fin))
        entradas = self.input_line_ids.filtered(lambda i: i.code == codigo_novedad)
        novedad = sum(entradas.mapped('amount')) if entradas else None
        meses_cubiertos = {(anio, mes) for anio, mes, _dia in cubiertos}
        recibos = []
        for recibo in candidatos:
            if recibo.struct_id == bonificacion and novedad is None and (recibo.date_to.year, recibo.date_to.month) not in meses_cubiertos:
                continue
            lineas = recibo.line_ids.filtered(lambda l: l.salary_rule_id.l10n_co_ne_promedia_variable and l.salary_rule_id[marca_base])
            recibos.append((recibo, sum(lineas.mapped('total'))))

        vigente_hasta = self.version_id.sudo().contract_date_end
        mes_del_recibo = fin.replace(day=1)
        faltan, mes = [], inicio.replace(day=1)
        while mes < mes_del_recibo:
            ultimo = mes.replace(day=self._ne_dias_en_mes_calendario(mes.year, mes.month))
            if self._ne_dias_comerciales_del_tramo(max(mes, inicio), min(ultimo, vigente_hasta or ultimo)) - cubiertos:
                faltan.append(mes)
            mes = ultimo + timedelta(days=1)

        corte = max(de_nomina.mapped('date_to'), default=False)
        contados = cubiertos
        if novedad is not None:
            anterior = mes_del_recibo - timedelta(days=1)
            corte = max([fecha for fecha in (corte, anterior if anterior >= inicio else False) if fecha], default=fin)
            corte = min(corte, vigente_hasta or corte)
            contados = self._ne_dias_comerciales_del_tramo(inicio, corte)

        dias = excluidos = 0.0
        if contados:
            por_fecha, de_novedades = self._ne_dias_sin_servicio(inicio, corte, de_nomina)
            dias = max(0.0, len(contados - por_fecha) - de_novedades)
            excluidos = len(contados) - dias
        total = sum(valor for _recibo, valor in recibos) + (novedad or 0.0)
        dias_mes = self._rule_parameter('l10n_co_dias_mes_comercial', self._ne_fecha_parametros())
        return {
            'aplica': True, 'inicio': inicio, 'corte': corte, 'recibos': recibos, 'novedad': novedad, 'faltan': faltan, 'dias': dias, 'dias_excluidos': excluidos,
            'total': total, 'promedio': total / dias * dias_mes if dias else 0.0}

    def _ne_promedio_huella(self):
        """Lo que el promedio lee fuera del recibo (huella del cálculo, C-24): si cambian los recibos promediados o los días servidos, la hoja queda desactualizada. ``None`` si el recibo no promedia."""
        self.ensure_one()
        if not self._ne_aplica_promedio_variable():
            return None
        detalle = self._ne_promedio_prima()
        return [round(detalle['total'], 2), round(detalle['dias'], 4), sorted([recibo.id, round(valor, 2)] for recibo, valor in detalle['recibos'])]

    # ── meses que faltan: aviso siempre; error al confirmar solo si la compañía lo exige ──
    def _ne_texto_meses_del_variable(self, meses):
        self.ensure_one()
        nombres = ', '.join(format_date(self.env, mes, date_format='MMMM yyyy') for mes in meses)
        return _('A %(empleado)s le faltan en el sistema los recibos confirmados de %(meses)s: el promedio de lo variable para la prima (CST, artículos 306 y 253) se calcula solo con los meses cargados. '
                 'Confirme esos recibos o digite en «Variables no registradas en el sistema (prima y cesantías)» lo pagado en ellos (0 si no hubo).', empleado=self.employee_id.name, meses=nombres)

    @api.depends('struct_id', 'version_id', 'date_from', 'date_to', 'state', 'credit_note', 'company_id', 'input_line_ids', 'input_line_ids.amount', 'input_line_ids.input_type_id')
    def _compute_ne_aviso_variables(self):
        """No lee el ajuste de la compañía. Un parámetro que falta no se calla ni bloquea el formulario: el aviso dice qué falta."""
        for recibo in self:
            recibo.l10n_co_ne_aviso_variables = False
            if not isinstance(recibo.id, int) or recibo.credit_note or recibo.state == 'cancel':
                continue
            try:
                detalle = recibo._ne_promedio_prima()
            except UserError as error:
                recibo.l10n_co_ne_aviso_variables = error.args[0]
                continue
            if detalle['faltan'] and detalle['novedad'] is None:
                recibo.l10n_co_ne_aviso_variables = recibo._ne_texto_meses_del_variable(detalle['faltan'])

    def _ne_validar_meses_del_variable(self):
        """Al confirmar, con «Exigir meses completos para promediar lo variable» en la compañía: no se confirma una prima con meses sin recibo ni novedad."""
        avisos = []
        for recibo in self.filtered(lambda r: not r.credit_note and r.company_id.l10n_co_ne_exigir_meses_variable):
            detalle = recibo._ne_promedio_prima()
            if detalle['faltan'] and detalle['novedad'] is None:
                avisos.append(recibo._ne_texto_meses_del_variable(detalle['faltan']))
        if avisos:
            raise UserError(_(
                'No se puede confirmar: la compañía exige completos los meses que entran en el promedio del salario variable (Ajustes > Nómina, «Exigir meses completos para promediar lo variable»).\n%s', '\n'.join(avisos)))
