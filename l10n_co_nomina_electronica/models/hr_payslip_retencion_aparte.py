# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-127: retenciones que no suman a la del mes.

- Prima de servicios (E.T. art. 385), en cualquier estructura que la pague: sobre la prima del semestre (recibos confirmados más este) menos lo ya retenido sobre ella.
- Indemnización por retiro (E.T. art. 401-3; DIAN 30573 de 2015 y 43115 de 2004): solo si el ingreso del mes del retiro, depurado y sin la indemnización, supera el umbral en UVT; tarifa fija sobre el valor
  menos la renta exenta (E.T. art. 206 num. 10), sin tope de UVT.
- Bonificación por retiro (DUR 1625/2016 art. 1.2.4.1.8): sobre el valor menos la renta exenta, a la tarifa efectiva de la tabla sobre el promedio mensual depurado de los pagos gravables de los doce meses
  anteriores (o de los meses vinculados).
Las líneas llevan el concepto ``RetencionFuente``; ``_ORDEN`` no las cuenta como retención del mes."""

from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from odoo import models, _
from odoo.exceptions import UserError
from odoo.tools import float_is_zero
from odoo.tools.misc import format_date

from .hr_payslip_retencion import RETENCIONES_APARTE

_CONFIRMADOS = ('validated', 'paid')
_ABIERTOS = ('draft',)
_PRIMA = 'Primas'
_INDEMNIZACION = 'Indemnizacion'
_BONIFICACION = 'BonifRetiro'
_NOVEDAD_PROMEDIO = 'CO_RETIRO_PROMEDIO'


class HrPayslipRetencionAparte(models.Model):
    _inherit = 'hr.payslip'

    # ── lo ya calculado en este recibo ──
    def _ne_rete_total_de(self, result_rules, codigo):
        return self._ne_total_regla(result_rules, codigo)          # v19: leer sin insertar la clave en ``result_rules``

    def _ne_rete_valor_concepto(self, result_rules, concepto):
        """Lo que pagan en este recibo las reglas ya calculadas con ese concepto DIAN."""
        self.ensure_one()
        return sum(self._ne_rete_total_de(result_rules, regla.code) for regla in self.struct_id.rule_ids if regla.l10n_co_ne_dian_concept == concepto)

    def _ne_rete_otros_confirmados(self, desde, hasta, dominio=()):
        """Recibos confirmados del empleado y la compañía con «Hasta» en el tramo, sin este. Un reembolso confirmado trae sus líneas negadas y resta."""
        self.ensure_one()
        return self.sudo().search([
            ('id', 'not in', self.ids), ('employee_id', '=', self.employee_id.id), ('company_id', '=', self.company_id.id), ('state', 'in', _CONFIRMADOS),
            ('date_to', '>=', desde), ('date_to', '<=', hasta), *dominio], order='date_to, id')

    # ── prima ──
    def _ne_rete_semestre(self):
        self.ensure_one()
        anio, primero = self.date_to.year, self.date_to.month <= 6
        return date(anio, 1 if primero else 7, 1), date(anio, 6, 30) if primero else date(anio, 12, 31)

    def _ne_rete_prima_previa(self):
        """``(prima, retenida)`` de los otros recibos confirmados del semestre del «Hasta» de este."""
        self.ensure_one()
        lineas = self._ne_rete_otros_confirmados(*self._ne_rete_semestre()).line_ids
        prima = sum(lineas.filtered(lambda l: l.salary_rule_id.l10n_co_ne_dian_concept == _PRIMA).mapped('total'))
        return prima, -sum(lineas.filtered(lambda l: l.code == 'CO_PRIMA_RETE').mapped('total'))

    def _ne_rete_prima(self, result_rules):
        """Pesos (positivos) que retiene este recibo por su prima. Con el procedimiento y el porcentaje fijo del contrato, sin aportes (la prima no cotiza) ni aportes voluntarios."""
        self.ensure_one()
        valor = self._ne_rete_valor_concepto(result_rules, _PRIMA)
        if valor <= 0:
            return 0.0
        previa, retenida = self._ne_rete_prima_previa()
        calculo = self._ne_retefuente_config().compute_retefuente(
            self.employee_id, previa + valor, 0.0, 0.0, self.employee_id.company_id, contract=self.version_id, payslip=self, fecha_mes=self.date_to, sin_aportes_voluntarios=True)
        return max(calculo['retencion_pesos'] - retenida, 0.0)

    def _ne_validar_prima_a_la_vez(self):
        """Dos recibos con prima del mismo empleado y semestre confirmados a la vez no se ven entre sí: se confirman uno por uno."""
        grupos = {}
        for recibo in self.filtered(lambda r: r.state in _ABIERTOS and not r.credit_note and r.date_to):
            if recibo.line_ids.filtered(lambda l: l.salary_rule_id.l10n_co_ne_dian_concept == _PRIMA and l.total):
                clave = (recibo.employee_id, recibo.company_id, recibo._ne_rete_semestre())
                grupos[clave] = grupos.get(clave, self.browse()) | recibo
        for grupo in grupos.values():
            if len(grupo) > 1:
                raise UserError(_(
                    'No se pueden confirmar a la vez %(recibos)s de %(empleado)s: la retención de la prima suma la del semestre. Confírmelos uno por uno y pulse «Calcular hoja» en el siguiente antes de confirmarlo.',
                    recibos=', '.join('«%s»' % r._ne_referencia() for r in grupo), empleado=grupo[0].employee_id.name))

    # ── cuenta (diseño, punto 6) ──
    def _ne_validar_cuentas_retencion_aparte(self):
        """Si la estructura contabiliza, una retención de prima o de retiro con valor necesita su cuenta: sin ella el asiento la cuadraría en silencio contra la cuenta por defecto del diario."""
        for recibo in self._ne_solo_colombia():
            lineas = recibo.line_ids.filtered(lambda l: l.code in RETENCIONES_APARTE and not float_is_zero(l.total, precision_digits=2))
            if not lineas or not recibo.struct_id.rule_ids.with_company(recibo.company_id).filtered(lambda r: r.account_debit or r.account_credit):
                continue
            sin_cuenta = lineas.salary_rule_id.with_company(recibo.company_id).filtered(lambda r: not (r.account_debit or r.account_credit))
            if sin_cuenta:
                raise UserError(_(
                    'No se puede contabilizar %(recibo)s de %(empleado)s: ponga la cuenta por pagar de %(reglas)s (estructura «%(estructura)s», compañía «%(compania)s») en «Cuenta de débito» y deje vacía la de crédito, en '
                    'Nómina > Configuración > Nómina Colombia > Cuentas Contables.', recibo=recibo._ne_referencia(), empleado=recibo.employee_id.name, estructura=recibo.struct_id.name,
                    compania=recibo.company_id.name, reglas=', '.join('«%s» (%s)' % (r.name, r.code) for r in sin_cuenta)))

    # ── retiro: indemnización y bonificación ──
    def _ne_rete_hay_retiro(self, result_rules):
        self.ensure_one()
        return any(self._ne_rete_valor_concepto(result_rules, concepto) > 0 for concepto in (_INDEMNIZACION, _BONIFICACION))

    def _ne_rete_validar_base_sin_retiro(self):
        """La indemnización y la bonificación por retiro se retienen aparte: si el parámetro de la base del mes (un valor propio de la empresa) las incluye, se retendrían dos veces."""
        self.ensure_one()
        reglas = self.struct_id.rule_ids
        dobles = reglas.filtered(lambda r: r.code in self._ne_rete_codigos_base(reglas) and r.l10n_co_ne_dian_concept in (_INDEMNIZACION, _BONIFICACION))
        if dobles:
            raise UserError(_(
                'No se puede calcular «%(recibo)s»: el parámetro de nómina l10n_co_retefuente_base_mes incluye en la base del mes %(reglas)s, que ya se retienen aparte; se retendrían dos veces. Agregue esos códigos a '
                '«reglas_excluidas» en Nómina > Configuración > Parámetros de reglas salariales.', recibo=self._ne_referencia(), reglas=', '.join('«%s» (%s)' % (r.name, r.code) for r in dobles)))

    def _ne_rete_ingreso_depurado_del_mes(self, result_rules):
        """Ingreso gravable del mes del retiro ya depurado (la depuración mensual): todos los ingresos laborales del mes de este recibo y de los confirmados, incluidas la prima y la bonificación por retiro, y sin la
        indemnización (DIAN 43115 de 2004)."""
        self.ensure_one()
        base, ibc, salud, pension = self._ne_rete_propias(result_rules) if self._ne_rete_codigo() else (0.0, 0.0, 0.0, 0.0)
        aparte = (_PRIMA, _BONIFICACION)          # no están en la base de la retención del mes, pero son ingreso del mes
        base += sum(self._ne_rete_valor_concepto(result_rules, concepto) for concepto in aparte)
        inicio = self.date_to.replace(day=1)
        for recibo in self._ne_rete_otros_confirmados(inicio, inicio + relativedelta(months=1) - timedelta(days=1)):
            if recibo._ne_rete_codigo():
                cifras = self._ne_rete_cifras_de(recibo)
                base, ibc, salud, pension = base + cifras[0], ibc + cifras[1], salud + cifras[2], pension + cifras[3]
            base += sum(recibo.line_ids.filtered(lambda l: l.salary_rule_id.l10n_co_ne_dian_concept in aparte).mapped('total'))
        return self._ne_retefuente_config().compute_retefuente(
            self.employee_id, base, ibc, ibc, self.employee_id.company_id, contract=self.version_id, payslip=self, fecha_mes=self.date_to, force_procedure='1',
            aporte_salud=salud, aporte_pension=pension)['base_gravable']

    def _ne_rete_fsp_pct(self, ibc):
        """Porcentaje del fondo de solidaridad pensional sobre ``ibc``, con los mismos parámetros y tramos que la regla ``CO_FSP``; 0 por debajo del umbral."""
        self.ensure_one()
        fecha = self._ne_fecha_parametros()
        smmlv = self._rule_parameter('l10n_co_smmlv', fecha)
        if ibc < smmlv * self._rule_parameter('l10n_co_fsp_umbral_base', fecha):
            return 0.0
        pct = self._rule_parameter('l10n_co_fsp_pct_base', fecha)
        for tramo in range(1, 6):
            if ibc >= smmlv * self._rule_parameter('l10n_co_fsp_umbral_tier%s' % tramo, fecha):
                pct = self._rule_parameter('l10n_co_fsp_pct_tier%s' % tramo, fecha)
        return pct

    def _ne_rete_aportes_sobre(self, ibc):
        """``(salud, pensión con fondo de solidaridad)`` del trabajador calculados sobre ``ibc``, cuando no hay recibos de donde leer lo descontado."""
        self.ensure_one()
        fecha = self._ne_fecha_parametros()
        salud = ibc * self._rule_parameter('l10n_co_pct_salud_empleado', fecha) / 100.0
        if self._ne_no_cotiza_pension():
            return salud, 0.0
        return salud, ibc * (self._rule_parameter('l10n_co_pct_pension_empleado', fecha) + self._ne_rete_fsp_pct(ibc)) / 100.0

    def _ne_rete_promedio_del_retiro(self):
        """``(pagos gravables, base salarial, salud, pensión)`` mensuales promedio para la bonificación por retiro. Con la novedad del promedio, el digitado (la salud, la pensión y el fondo de solidaridad se calculan sobre él). Si no,
        el de los recibos confirmados de nómina, bonificación y prima del contrato en los doce meses anteriores al mes del retiro, o en los meses vinculados; sin cesantías ni el propio retiro. Con un mes sin nómina
        completa, un error que lo nombra: no se inventa un promedio."""
        self.ensure_one()
        novedad = self.input_line_ids.filtered(lambda i: i.code == _NOVEDAD_PROMEDIO)
        if novedad:
            valor = sum(novedad.mapped('amount'))
            if valor <= 0:
                raise UserError(_('La novedad «Retención por retiro: promedio mensual de pagos gravables» de %(empleado)s debe ser mayor que cero.', empleado=self.employee_id.name))
            ibc = self._ne_rete_ibc(valor)
            return (valor, ibc, *self._ne_rete_aportes_sobre(ibc))
        primero_del_mes = self.date_to.replace(day=1)
        ingreso = self.version_id.sudo().contract_date_start          # v19: el contrato son todas las versiones con ese inicio
        inicio, fin = max(primero_del_mes - relativedelta(months=12), ingreso), primero_del_mes - timedelta(days=1)
        pedir = _('Cargue y confirme esos recibos o digite en las entradas del recibo «Retención por retiro: promedio mensual de pagos gravables».')
        if inicio > fin:
            raise UserError(_('No se puede calcular la retención de la bonificación por retiro de %(empleado)s: no hay meses anteriores al del retiro en el contrato. %(pedir)s', empleado=self.employee_id.name, pedir=pedir))
        estructuras = self.env['hr.payroll.structure']
        for xmlid in ('hr_payroll_structure_co_nomina', 'hr_payroll_structure_co_bonificacion', 'hr_payroll_structure_co_prima'):
            estructuras |= self.env.ref('l10n_co_nomina_electronica.%s' % xmlid)
        recibos = self._ne_rete_otros_confirmados(inicio, fin, [('version_id.contract_date_start', '=', ingreso), ('struct_id', 'in', estructuras.ids)])
        general = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        cubiertos = set()
        for recibo in recibos.filtered(lambda r: r.struct_id == general and not r.credit_note and not r._ne_liq_reembolsado()):
            cubiertos |= self._ne_dias_comerciales_del_tramo(max(recibo.date_from, inicio), min(recibo.date_to, fin))
        faltan, meses, mes = [], 0, inicio.replace(day=1)
        while mes <= fin:
            siguiente = mes + relativedelta(months=1)
            if self._ne_dias_comerciales_del_tramo(max(mes, inicio), siguiente - timedelta(days=1)) - cubiertos:
                faltan.append(mes)
            meses, mes = meses + 1, siguiente
        if faltan:
            raise UserError(_(
                'No se puede calcular la retención de la bonificación por retiro de %(empleado)s: faltan los recibos de nómina confirmados de %(meses)s para promediar los pagos gravables. %(pedir)s',
                empleado=self.employee_id.name, meses=', '.join(format_date(self.env, m, date_format='MMMM yyyy') for m in faltan), pedir=pedir))
        sumas = [0.0, 0.0, 0.0, 0.0]
        for recibo in recibos:
            cifras = self._ne_rete_cifras_de(recibo)
            prima = sum(recibo.line_ids.filtered(lambda l: l.salary_rule_id.l10n_co_ne_dian_concept == _PRIMA).mapped('total'))
            sumas = [sumas[0] + cifras[0] + prima, sumas[1] + cifras[1], sumas[2] + cifras[2], sumas[3] + cifras[3]]
        return tuple(suma / meses for suma in sumas)

    def _ne_rete_tarifa_de_la_bonificacion(self):
        """Retención de la tabla del año del retiro sobre el promedio depurado ÷ ese promedio (la cuenta del porcentaje del Procedimiento 2)."""
        self.ensure_one()
        bruto, ibc, salud, pension = self._ne_rete_promedio_del_retiro()
        calculo = self._ne_retefuente_config().compute_retefuente(
            self.employee_id, bruto, ibc, ibc, self.employee_id.company_id, contract=self.version_id, force_procedure='1', fecha_mes=self.date_to, aporte_salud=salud, aporte_pension=pension)
        return calculo['retencion_uvt'] / calculo['base_uvt'] if calculo['base_uvt'] > 0 else 0.0

    def _ne_rete_retiro(self, result_rules):
        """Pesos (positivos) que retiene este recibo por la indemnización y la bonificación por retiro."""
        self.ensure_one()
        indemnizacion = max(self._ne_rete_valor_concepto(result_rules, _INDEMNIZACION), 0.0)
        bonificacion = max(self._ne_rete_valor_concepto(result_rules, _BONIFICACION), 0.0)
        if not (indemnizacion or bonificacion):
            return 0.0
        self._ne_rete_validar_base_sin_retiro()
        fecha = self._ne_fecha_parametros()
        gravado = 1.0 - self._rule_parameter('l10n_co_pct_renta_exenta', fecha) / 100.0
        total = 0.0
        if indemnizacion:
            umbral = self._rule_parameter('l10n_co_retefuente_indemnizacion_umbral_uvt', fecha) * self._ne_retefuente_config().uvt_value
            if self._ne_rete_ingreso_depurado_del_mes(result_rules) > umbral:
                total += round(indemnizacion * gravado * self._rule_parameter('l10n_co_retefuente_indemnizacion_pct', fecha) / 100.0, 0)
        if bonificacion:
            total += round(bonificacion * gravado * self._ne_rete_tarifa_de_la_bonificacion(), 0)
        return total

    # ── huella del cálculo (C-24) ──
    def _ne_rete_aparte_huella(self):
        """Lo que estas retenciones leen de otros recibos, solo si el recibo paga prima o pagos de retiro; ``None`` en los demás."""
        self.ensure_one()
        conceptos = set(self.line_ids.filtered(lambda l: l.total > 0).mapped('salary_rule_id.l10n_co_ne_dian_concept'))
        if not self.date_to or not conceptos & {_PRIMA, _INDEMNIZACION, _BONIFICACION}:
            return None
        datos, reglas = {}, set(self.struct_id.rule_ids.mapped('code'))          # sin la regla que retiene, el recibo no lee nada
        if _PRIMA in conceptos and 'CO_PRIMA_RETE' in reglas:
            datos['prima'] = [round(valor, 2) for valor in self._ne_rete_prima_previa()]
        if conceptos & {_INDEMNIZACION, _BONIFICACION} and 'CO_RETIRO_RETE' in reglas:
            inicio = self.date_to.replace(day=1)
            datos['mes'] = self._ne_rete_otros_confirmados(inicio, inicio + relativedelta(months=1) - timedelta(days=1)).ids
            if _BONIFICACION in conceptos:
                datos['promedio'] = [round(valor, 2) for valor in self._ne_rete_promedio_del_retiro()]
        return datos or None
