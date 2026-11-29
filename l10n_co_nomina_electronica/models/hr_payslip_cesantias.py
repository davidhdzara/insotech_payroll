# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-78: cesantías anuales y base única de las cesantías (anuales y de la liquidación).

Ley 50/1990 art. 99: a 31 de diciembre se liquidan las cesantías del año (o fracción), se consignan antes del 15 de febrero en el fondo que elija el trabajador y los intereses del 12 % anual se le pagan en
enero. CST art. 253: base = último salario si no varió en los tres últimos meses; si varió, o es variable, el promedio del último año (o del tiempo servido). La nómina electrónica las informa por devengo, en
el documento de diciembre (oficios DIAN 912416/2021 y 900657/2022). No llevan retención (DUR 1625/2016 art. 1.2.4.1.11)."""

from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from odoo import models, _
from odoo.exceptions import UserError
from odoo.tools import float_is_zero

_CONFIRMADOS = ('done', 'paid')
_ESTRUCTURA = 'l10n_co_nomina_electronica.hr_payroll_structure_co_cesantias'
_NOVEDAD_VARIABLES = 'CO_VAR_PRIMA_CES'
# Reglas de la estructura cuyo asiento necesita las dos cuentas (las cesantías van del pasivo estimado al por pagar al fondo; los ajustes, del gasto al pasivo estimado) y la que solo necesita la de débito (los
# intereses salen en el neto, cuya cuenta de crédito es la de la regla del neto).
_CON_LAS_DOS_CUENTAS = ('CO_CES_VALOR', 'CO_CES_AJUSTE', 'CO_CES_INT_AJUSTE')
_CON_CUENTA_DE_DEBITO = ('CO_CES_INT',)


class HrPayslipCesantias(models.Model):
    _inherit = 'hr.payslip'

    # ── qué recibo es de cesantías ──
    def _ne_es_cesantias_anuales(self):
        self.ensure_one()
        return self.struct_id == self.env.ref(_ESTRUCTURA, raise_if_not_found=False)

    def _ne_fecha_de_devengo(self):
        """La fecha con la que un recibo de cesantías anuales entra a la nómina electrónica, con cualquiera de las dos fuentes de fecha de pago: el 31 de diciembre del año que liquida (el pago real queda en
        Contabilidad). False en los demás recibos y en un reembolso."""
        self.ensure_one()
        if self.credit_note or not self.date_to or not self._ne_es_cesantias_anuales():
            return False
        return date(self.date_to.year, 12, 31)

    def _ne_causa_cesantias(self):
        """¿El contrato causa cesantías aquí? No: salario integral (CST art. 132 num. 2), quien no causa prestaciones (aprendiz en etapa lectiva) y el contrato anterior a la Ley 50/1990 (régimen tradicional, que no
        se liquida anualmente aquí)."""
        self.ensure_one()
        contrato = self.contract_id
        if not contrato or contrato.l10n_co_ne_integral_salary or not self._ne_regimen_cotizante()['causa_prestaciones']:
            return False
        return not self._ne_regimen_tradicional_de_cesantias()

    def _ne_regimen_tradicional_de_cesantias(self):
        self.ensure_one()
        desde = self._rule_parameter('l10n_co_cesantias_ley50_desde', self._ne_fecha_parametros())
        return bool(self.contract_id.date_start) and self.contract_id.date_start < date.fromisoformat(desde)

    # ── la base única (CST art. 253) ──
    def _ne_fin_de_cesantias(self):
        """Hasta dónde liquida: el retiro en la liquidación; en el recibo anual, su «Hasta» sin pasar del 31 de diciembre ni del fin del contrato."""
        self.ensure_one()
        fin = self.date_to
        if self._ne_es_cesantias_anuales():
            fin = min([f for f in (fin, date(fin.year, 12, 31), self.contract_id.date_end) if f])
        return fin

    def _ne_dias_de_cesantias(self):
        """Días del año (o desde el ingreso) hasta el fin que se liquida, con tope en el año comercial: la misma cuenta de la liquidación."""
        self.ensure_one()
        fin = self._ne_fin_de_cesantias()
        dias = self._ne_dias_prestacion(max(self.contract_id.date_start, date(fin.year, 1, 1)), fin)
        return min(dias, self._rule_parameter('l10n_co_dias_anio_comercial', self._ne_fecha_parametros()))

    def _ne_salario_para_cesantias(self, desde, fin):
        """La parte fija (CST art. 253): el sueldo vigente si las nóminas confirmadas de los tres últimos meses lo pagaron; si no, el promedio ponderado por días de lo pagado como sueldo desde ``desde``."""
        self.ensure_one()
        vigente = self.contract_id.wage
        general = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        recibos = self.sudo().search([
            ('contract_id', '=', self.contract_id.id), ('company_id', '=', self.company_id.id), ('struct_id', '=', general.id), ('state', 'in', _CONFIRMADOS),
            ('credit_note', '=', False), ('l10n_co_ne_is_adjustment', '=', False), ('date_to', '>=', desde), ('date_to', '<=', fin), ('id', 'not in', self.ids)])
        recibos = recibos.filtered(lambda r: not r._ne_rete_reembolsado(self.browse()))
        sueldos = recibos.line_ids.filtered(lambda l: l.code == 'CO_BASICO' and l.quantity)
        dias_mes = self._rule_parameter('l10n_co_dias_mes_comercial', self._ne_fecha_parametros())
        tres_meses = fin - relativedelta(months=3) + timedelta(days=1)
        cambio = sueldos.filtered(lambda l: l.slip_id.date_to >= tres_meses and abs(l.amount * dias_mes - vigente) > 1.0)
        if not cambio:
            return vigente
        return sum(sueldos.mapped('total')) / sum(sueldos.mapped('quantity')) * dias_mes

    def _ne_cesantias_datos(self):
        """``{salario, auxilio, promedio, base, variable}`` de las cesantías de este recibo (anual o liquidación). El aprendiz conserva su apoyo, sin promedios."""
        self.ensure_one()
        contrato = self.contract_id
        fin = self._ne_fin_de_cesantias()
        desde = max(contrato.date_start, fin - relativedelta(years=1) + timedelta(days=1))
        fecha = self._ne_fecha_parametros()
        auxilio = 0.0
        if (contrato.wage <= self._rule_parameter('l10n_co_smmlv', fecha) * self._rule_parameter('l10n_co_aux_transporte_tope_smmlv', fecha)
                and self._ne_regimen_cotizante()['paga_auxilio_transporte']):
            auxilio = self._rule_parameter('l10n_co_aux_transporte', fecha)
        if self._ne_es_aprendiz_validado():
            salario, variable = contrato.wage, None
        else:
            salario = self._ne_salario_para_cesantias(desde, fin)
            # En el recibo anual el último mes (diciembre) también debe estar cargado: la causación y el promedio lo usan.
            variable = self._ne_promedio_variable(desde, fin, 'l10n_co_ne_base_prima_cesantias', _NOVEDAD_VARIABLES, incluir_mes_final=self._ne_es_cesantias_anuales())
        promedio = variable['promedio'] if variable else 0.0
        return {'salario': salario, 'auxilio': auxilio, 'promedio': promedio, 'base': salario + auxilio + promedio, 'variable': variable}

    # ── lo ya causado en el año ──
    def _ne_cesantias_provisionadas(self, codigo):
        """Lo que las nóminas confirmadas del año causaron por la regla de provisión ``codigo`` (los reembolsos restan)."""
        self.ensure_one()
        fin = self._ne_fin_de_cesantias()
        recibos = self.sudo().search([
            ('contract_id', '=', self.contract_id.id), ('company_id', '=', self.company_id.id), ('state', 'in', _CONFIRMADOS),
            ('date_to', '>=', date(fin.year, 1, 1)), ('date_to', '<=', fin), ('id', 'not in', self.ids)])
        return sum(recibos.line_ids.filtered(lambda l: l.code == codigo).mapped('total'))

    def _ne_cesantias_ajuste(self, result_rules, codigo_valor, codigo_provision):
        """Lo liquidado por ``codigo_valor`` menos lo provisionado en el año por ``codigo_provision``; 0 si el recibo no liquida."""
        self.ensure_one()
        if codigo_valor not in result_rules:
            return 0.0
        return self.company_id.currency_id.round(result_rules[codigo_valor]['total'] - self._ne_cesantias_provisionadas(codigo_provision))

    # ── paradas ──
    def _ne_validar_periodo_de_cesantias(self):
        """El recibo anual liquida un año completo: «Hasta» el 31 de diciembre del año de «Desde», y solo de un contrato que siga vigente ese día (el que termina antes se paga en la liquidación)."""
        for recibo in self.filtered(lambda r: r._ne_es_cesantias_anuales() and not r.credit_note and r.contract_id and r.date_from and r.date_to):
            if recibo.date_to != date(recibo.date_to.year, 12, 31) or recibo.date_from.year != recibo.date_to.year:
                raise UserError(_(
                    'El recibo de cesantías anuales de %(empleado)s va del %(desde)s al %(hasta)s: liquida un año completo. Ponga «Hasta» el 31 de diciembre del año que liquida y «Desde» el 1 de enero (o la fecha de ingreso) de ese año.',
                    empleado=recibo.employee_id.name, desde=recibo.date_from, hasta=recibo.date_to))
            retiro = recibo.contract_id.date_end
            if retiro and retiro < recibo.date_to:
                raise UserError(_(
                    'El contrato de %(empleado)s terminó el %(retiro)s, antes del 31 de diciembre: sus cesantías se pagan en la liquidación del contrato, no en el recibo anual. Quite este recibo.',
                    empleado=recibo.employee_id.name, retiro=retiro))

    def _ne_texto_no_causa_cesantias(self):
        self.ensure_one()
        if self.contract_id.l10n_co_ne_integral_salary:
            motivo = _('tiene salario integral (CST, artículo 132)')
        elif not self._ne_regimen_cotizante()['causa_prestaciones']:
            motivo = _('su etapa de aprendizaje no causa prestaciones')
        else:
            motivo = _('su contrato es anterior a la Ley 50 de 1990 (régimen tradicional de cesantías: se liquidan fuera de esta estructura)')
        return _('%(empleado)s no causa cesantías anuales: %(motivo)s. Quite este recibo.', empleado=self.employee_id.name, motivo=motivo)

    def _ne_validar_nomina_tras_cesantias(self):
        """Con las cesantías del año ya confirmadas no se calcula ni se confirma otra nómina general de ese año: volvería a provisionar lo que las cesantías ya liquidaron y ajustaron."""
        general = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        anual = self.env.ref(_ESTRUCTURA)
        for recibo in self.filtered(lambda r: r.struct_id == general and r.contract_id and r.date_to and not r.credit_note and not r.l10n_co_ne_is_adjustment):
            anio = recibo.date_to.year
            cesantias = self.sudo().search([
                ('contract_id', '=', recibo.contract_id.id), ('company_id', '=', recibo.company_id.id), ('struct_id', '=', anual.id), ('state', 'in', _CONFIRMADOS),
                ('credit_note', '=', False), ('date_to', '>=', date(anio, 1, 1)), ('date_to', '<=', date(anio, 12, 31))]).filtered(lambda r: not r._ne_rete_reembolsado(self.browse()))
            if cesantias:
                raise UserError(_(
                    'Las cesantías de %(anio)s de %(empleado)s ya están liquidadas en %(cesantias)s: esta nómina volvería a provisionarlas. Reembolse ese recibo (y confirme el reembolso), confirme la nómina y vuelva a liquidar las cesantías.',
                    anio=anio, empleado=recibo.employee_id.name, cesantias=', '.join(c.number or c.name for c in cesantias)))

    def _ne_validar_causa_cesantias(self):
        """No se confirma un recibo anual de quien no causa cesantías ni con nóminas de ese año sin confirmar (su provisión quedaría fuera del ajuste y se causaría otra vez). Dos recibos anuales del mismo año ya los detiene el control de periodos cruzados."""
        recibos = self.filtered(lambda r: r._ne_es_cesantias_anuales() and not r.credit_note and r.contract_id)
        avisos = [r._ne_texto_no_causa_cesantias() for r in recibos if not r._ne_causa_cesantias()]
        if avisos:
            raise UserError('\n'.join(avisos))
        general = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        for recibo in recibos:
            sin_confirmar = self.sudo().search([
                ('contract_id', '=', recibo.contract_id.id), ('company_id', '=', recibo.company_id.id), ('struct_id', '=', general.id), ('state', 'in', ('draft', 'verify')),
                ('credit_note', '=', False), ('date_to', '>=', date(recibo.date_to.year, 1, 1)), ('date_to', '<=', date(recibo.date_to.year, 12, 31))])
            if sin_confirmar:
                raise UserError(_(
                    'No se pueden confirmar las cesantías de %(anio)s de %(empleado)s: hay nóminas de ese año sin confirmar: %(recibos)s. Confírmelas si ya se pagaron, o cancélelas.', anio=recibo.date_to.year,
                    empleado=recibo.employee_id.name, recibos=', '.join(r.number or r.name for r in sin_confirmar)))

    def _ne_validar_fondo_de_cesantias(self):
        """Quien causa cesantías necesita el fondo al que se consignan."""
        sin_fondo = self.filtered(lambda r: r._ne_es_cesantias_anuales() and not r.credit_note and r._ne_causa_cesantias() and not r.employee_id.l10n_co_fondo_cesantias_id)
        if sin_fondo:
            raise UserError(_(
                'Falta el fondo de cesantías de: %s. Complételo en la ficha del empleado, pestaña Nómina, campo «Fondo de cesantías» (contacto con «Tipo de Entidad (Nómina)» = Fondo de cesantías).',
                ', '.join(sin_fondo.mapped('employee_id.name'))))

    def _ne_validar_cuentas_de_cesantias(self):
        """Si la estructura contabiliza, cada línea de cesantías con valor necesita sus cuentas: sin ellas el asiento se cuadraría en silencio contra la cuenta por defecto del diario."""
        for recibo in self._ne_solo_colombia().filtered(lambda r: r._ne_es_cesantias_anuales()):
            reglas = recibo.struct_id.rule_ids.with_company(recibo.company_id)
            if not reglas.filtered(lambda r: r.account_debit or r.account_credit):
                continue
            con_valor = recibo.line_ids.filtered(lambda l: not float_is_zero(l.total, precision_digits=2)).mapped('code')
            malas = reglas.filtered(lambda r: (r.code in _CON_LAS_DOS_CUENTAS and r.code in con_valor and not (r.account_debit and r.account_credit))
                                    or (r.code in _CON_CUENTA_DE_DEBITO and r.code in con_valor and not r.account_debit))
            if 'CO_CES_INT' in con_valor and not reglas.filtered(lambda r: r.code in ('NET', 'CO_CES_NETO') and r.account_credit):
                malas |= reglas.filtered(lambda r: r.code == 'NET') or reglas.filtered(lambda r: r.code == 'CO_CES_NETO')          # el neto (los intereses) necesita su cuenta por pagar
            if malas:
                raise UserError(_(
                    'No se puede contabilizar %(recibo)s de %(empleado)s: complete las cuentas de %(reglas)s (estructura «%(estructura)s», compañía «%(compania)s»): las cesantías y los ajustes necesitan débito y crédito, '
                    'los intereses la de débito y el neto la de crédito, en Nómina > Configuración > Nómina Colombia > Cuentas Contables.', recibo=recibo.number or recibo.name, empleado=recibo.employee_id.name,
                    reglas=', '.join('«%s» (%s)' % (r.name, r.code) for r in malas), estructura=recibo.struct_id.name, compania=recibo.company_id.name))

    # ── huella del cálculo (C-24) ──
    def _ne_cesantias_huella(self):
        """Lo que un recibo de cesantías (o la liquidación) lee de otros recibos para las cesantías; ``None`` en los demás."""
        self.ensure_one()
        anual = self._ne_es_cesantias_anuales()
        if not (anual or self._ne_es_liquidacion()) or not self.contract_id or not self.date_to or not self._ne_solo_colombia():
            return None
        if anual:
            if not self._ne_causa_cesantias():
                return None
        elif self.contract_id.l10n_co_ne_integral_salary or not self._ne_regimen_cotizante()['causa_prestaciones']:
            return None
        datos = self._ne_cesantias_datos()
        huella = [round(datos['base'], 2)]
        if anual:
            huella += [round(self._ne_cesantias_provisionadas(codigo), 2) for codigo in ('CO_PROV_CESANTIAS', 'CO_PROV_INT_CES')]
        return huella
