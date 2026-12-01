# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-78: cesantías anuales y base única de las cesantías (anuales y de la liquidación).

Ley 50/1990 art. 99: a 31 de diciembre se liquidan las cesantías del año (o fracción), se consignan antes del 15 de febrero en el fondo que elija el trabajador y los intereses del 12 % anual se le pagan en
enero. CST art. 253: base = último salario si no varió en los tres últimos meses; si varió, o es variable, el promedio del último año (o del tiempo servido). La nómina electrónica las informa por devengo, en
el documento de diciembre (oficios DIAN 912416/2021 y 900657/2022). No llevan retención (DUR 1625/2016 art. 1.2.4.1.11)."""

from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, _
from odoo.exceptions import UserError
from odoo.tools import float_is_zero
from odoo.tools.misc import format_amount, format_date

_CONFIRMADOS = ('validated', 'paid')
_ESTRUCTURA = 'l10n_co_nomina_electronica.hr_payroll_structure_co_cesantias'
_NOVEDAD_VARIABLES = 'CO_VAR_PRIMA_CES'
# Lo provisionado fuera de Odoo en el año (meses antes de usar el sistema o saldos iniciales): la novedad que completa cada regla de provisión.
_PROVISION_EXTERNA = {'CO_PROV_CESANTIAS': 'CO_CES_PROV_EXT', 'CO_PROV_INT_CES': 'CO_INT_CES_PROV_EXT'}
# Reglas de la estructura cuyo asiento necesita las dos cuentas (las cesantías van del pasivo estimado al por pagar al fondo; los ajustes, del gasto al pasivo estimado) y la que solo necesita la de débito (los
# intereses salen en el neto, cuya cuenta de crédito es la de la regla del neto).
_CON_LAS_DOS_CUENTAS = ('CO_CES_VALOR', 'CO_CES_AJUSTE', 'CO_CES_INT_AJUSTE')
_CON_CUENTA_DE_DEBITO = ('CO_CES_INT',)
# Intereses de cesantías del año que ya se pagaron: la regla de la nómina (los de años anteriores van en CO_INT_CES_ANT, que no se resta) y la novedad de lo pagado fuera de Odoo.
_INTERESES_PAGADOS = 'CO_INT_CES'
_INTERESES_PAGADOS_EXTERNOS = 'CO_INT_CES_PAG_EXT'
_INTERESES_ANTERIORES = 'CO_INT_CES_ANT'
# Reglas que liquidan los intereses -> la regla de las cesantías sobre las que se calculan.
_REGLAS_DE_INTERESES = {'CO_CES_INT': 'CO_CES_VALOR', 'CO_LIQ_INT_CES': 'CO_LIQ_CESANTIAS'}


class HrPayslipCesantias(models.Model):
    _inherit = 'hr.payslip'

    # ── lo que se consigna (listado por fondo) ──
    l10n_co_ne_ces_fondo_id = fields.Many2one('res.partner', string='Fondo de cesantías (al calcular)', compute='_compute_ne_consignacion', store=True,
                                              help='Q-78: el fondo del empleado cuando se calculó el recibo anual; es el tercero al que se consigna.')
    l10n_co_ne_ces_documento = fields.Char(string='Documento', related='employee_id.identification_id')
    l10n_co_ne_ces_dias = fields.Float(string='Días de cesantías', compute='_compute_ne_consignacion', store=True)
    l10n_co_ne_ces_base = fields.Monetary(string='Base de cesantías', compute='_compute_ne_consignacion', store=True)
    l10n_co_ne_ces_valor = fields.Monetary(string='Cesantías a consignar', compute='_compute_ne_consignacion', store=True)

    @api.depends('struct_id', 'line_ids.total', 'line_ids.quantity')
    def _compute_ne_consignacion(self):
        anual = self.env.ref(_ESTRUCTURA, raise_if_not_found=False)
        for recibo in self:
            lineas = recibo.line_ids.filtered(lambda l: l.code == 'CO_CES_VALOR') if anual and recibo.struct_id == anual else recibo.line_ids.browse()
            valor, dias = sum(lineas.mapped('total')), sum(lineas.mapped('quantity'))
            recibo.l10n_co_ne_ces_fondo_id = recibo.employee_id.l10n_co_fondo_cesantias_id if lineas else False
            recibo.l10n_co_ne_ces_valor = valor
            recibo.l10n_co_ne_ces_dias = dias
            anio = recibo._rule_parameter('l10n_co_dias_anio_comercial', recibo._ne_fecha_parametros()) if lineas and dias else 0.0
            recibo.l10n_co_ne_ces_base = valor / dias * anio if anio else 0.0

    @api.model
    def _ne_cesantias_confirmadas(self):
        """Recibos anuales confirmados o pagados, no reembolsados y con cesantías, de las compañías activas."""
        anual = self.env.ref(_ESTRUCTURA)
        recibos = self.search([('struct_id', '=', anual.id), ('state', 'in', _CONFIRMADOS), ('credit_note', '=', False), ('company_id', 'in', self.env.companies.ids)])
        return recibos.filtered(lambda r: not r._ne_liq_reembolsado() and not r.company_id.currency_id.is_zero(r.l10n_co_ne_ces_valor))

    @api.model
    def _ne_accion_consignacion_cesantias(self, recibos=None):
        """El listado por fondo de lo que se consigna (menú Reportes Colombia y aviso del panel); se exporta con la exportación de la lista."""
        if recibos is None:
            recibos = self._ne_cesantias_confirmadas().filtered(lambda r: not r._ne_ces_pagadas_por())          # Q-134: las que pagó una liquidación ya no se consignan
        modulo = 'l10n_co_nomina_electronica.'
        return {
            'type': 'ir.actions.act_window', 'name': _('Consignación de cesantías'), 'res_model': 'hr.payslip', 'view_mode': 'list,form',
            'views': [(self.env.ref(modulo + 'view_hr_payslip_consignacion_cesantias_list').id, 'list'), (False, 'form')],
            'search_view_id': [self.env.ref(modulo + 'view_hr_payslip_consignacion_cesantias_search').id],
            'domain': [('id', 'in', recibos.ids)], 'context': {'search_default_por_fondo': 1}}

    @api.model
    def _ne_cesantias_por_atender(self, hoy):
        """``(intereses, consignar)`` para los avisos del panel de Nómina: recibos confirmados cuyos intereses no figuran pagados (se pagan en enero, Ley 50/1990 art. 99 num. 2; ver ``_ne_con_intereses_por_pagar``) y recibos sin fecha de consignación (ni
        pagados por una liquidación) cuyo plazo para consignar al fondo (parámetro ``l10n_co_cesantias_plazo_consignacion``: mes y día del año siguiente, num. 3) no ha vencido en ``hoy``."""
        recibos = self._ne_cesantias_confirmadas()
        intereses = recibos._ne_con_intereses_por_pagar()
        consignar = self.browse()
        if recibos:
            mes, dia = self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_cesantias_plazo_consignacion', hoy)
            consignar = recibos.filtered(lambda r: hoy <= date(r.date_to.year + 1, mes, dia) and not r.l10n_co_ne_ces_consignada_el and not r._ne_ces_pagadas_por())
        return intereses, consignar

    def _ne_con_intereses_por_pagar(self):
        """De estos recibos anuales, los confirmados sin pagar cuyos intereses aún tienen saldo: por empleado, compañía y año, lo liquidado menos lo pagado como «intereses de años anteriores» (``CO_INT_CES_ANT``)
        en las nóminas confirmadas del año siguiente (un reembolso resta)."""
        pendientes = self.filtered(lambda r: r.state == 'validated' and any(l.total for l in r.line_ids if l.code == 'CO_CES_INT'))
        con_saldo = self.browse()
        for (empleado, compania, anio), recibos in pendientes.grouped(lambda r: (r.employee_id, r.company_id, r.date_to.year)).items():
            pagos = self.sudo().search([
                ('employee_id', '=', empleado.id), ('company_id', '=', compania.id), ('state', 'in', _CONFIRMADOS),
                ('date_from', '>=', date(anio + 1, 1, 1)), ('date_from', '<=', date(anio + 1, 12, 31))])
            pagado = sum(pagos.line_ids.filtered(lambda l: l.code == _INTERESES_ANTERIORES).mapped('total'))
            liquidado = sum(recibos.line_ids.filtered(lambda l: l.code == 'CO_CES_INT').mapped('total'))
            if compania.currency_id.compare_amounts(liquidado, pagado) > 0:
                con_saldo |= recibos
        return con_saldo

    @api.model
    def _ne_titulo_plazo_intereses(self, recibos, hoy):
        """Título de la lista que abre el aviso de intereses: la fecha límite (parámetro ``l10n_co_cesantias_plazo_intereses``) del año más antiguo con saldo y si ya venció."""
        mes, dia = self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_cesantias_plazo_intereses', hoy)
        limite = date(min(recibos.mapped('date_to')).year + 1, mes, dia)
        texto = _('Intereses de cesantías: VENCIDOS, debían pagarse a más tardar el %s') if hoy > limite else _('Intereses de cesantías: pagar a más tardar el %s')
        return texto % format_date(self.env, limite)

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

    def _ne_version_de_cesantias(self):
        """v19: la versión del MISMO contrato vigente al fin que se liquida (con ``sudo``). El recibo toma la del INICIO del periodo (``_compute_version_id``) y las cesantías van con el último salario (CST art. 253):
        un aumento durante el año está en una versión posterior. En la liquidación es la misma versión del recibo."""
        self.ensure_one()
        propia = self.version_id.sudo()
        inicio = propia.contract_date_start
        if not inicio or not self.date_to:
            return propia
        fin = self._ne_fin_de_cesantias()
        del_contrato = propia.employee_id.version_ids.filtered(lambda v: v.contract_date_start == inicio and v.date_version <= fin)
        return del_contrato.sorted('date_version')[-1:] or propia

    def _ne_causa_cesantias(self):
        """¿El contrato de este recibo causa cesantías anuales? (``_ne_contrato_causa_cesantias`` a la fecha de los parámetros del recibo)."""
        self.ensure_one()
        return bool(self.version_id.sudo().contract_date_start) and self._ne_contrato_causa_cesantias(self._ne_version_de_cesantias(), self._ne_fecha_parametros())

    @api.model
    def _ne_contrato_causa_cesantias(self, version, fecha):
        """No causan cesantías anuales: salario integral (CST art. 132 num. 2), quien no causa prestaciones (aprendiz en etapa lectiva) y el contrato anterior a la Ley 50/1990 (régimen tradicional, que no se liquida
        anualmente aquí). v19: el contrato es la versión del recibo."""
        version = version.sudo()
        if version.l10n_co_ne_integral_salary:
            return False
        regimen = self._ne_regimen_de(version.l10n_co_pila_tipo_cotizante or '', version.l10n_co_ne_contract_type or '', fecha, version.employee_id.name)
        return regimen['causa_prestaciones'] and not self._ne_contrato_en_regimen_tradicional(version, fecha)

    @api.model
    def _ne_contrato_en_regimen_tradicional(self, version, fecha):
        desde = self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_cesantias_ley50_desde', fecha)
        inicio = version.sudo().contract_date_start
        return bool(inicio) and inicio < date.fromisoformat(desde)

    # ── la base única (CST art. 253) ──
    def _ne_fin_de_cesantias(self):
        """Hasta dónde liquida: el retiro en la liquidación; en el recibo anual, su «Hasta» sin pasar del 31 de diciembre ni del fin del contrato."""
        self.ensure_one()
        fin = self.date_to
        if self._ne_es_cesantias_anuales():
            fin = min([f for f in (fin, date(fin.year, 12, 31), self.version_id.sudo().contract_date_end) if f])
        return fin

    def _ne_dias_de_cesantias(self):
        """Días del año (o desde el ingreso) hasta el fin que se liquida, con tope en el año comercial: la misma cuenta de la liquidación."""
        self.ensure_one()
        fin = self._ne_fin_de_cesantias()
        dias = self._ne_dias_prestacion(max(self.version_id.sudo().contract_date_start, date(fin.year, 1, 1)), fin)
        return min(dias, self._rule_parameter('l10n_co_dias_anio_comercial', self._ne_fecha_parametros()))

    def _ne_salario_para_cesantias(self, desde, fin):
        """La parte fija (CST art. 253): el sueldo vigente si las nóminas confirmadas de los tres últimos meses lo pagaron; si no, el promedio ponderado por días de lo pagado como sueldo desde ``desde``."""
        self.ensure_one()
        vigente = self._ne_salario(self._ne_version_de_cesantias())
        general = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        recibos = self.sudo().search([
            ('employee_id', '=', self.employee_id.id), ('version_id.contract_date_start', '=', self.version_id.sudo().contract_date_start), ('company_id', '=', self.company_id.id), ('struct_id', '=', general.id), ('state', 'in', _CONFIRMADOS),
            ('credit_note', '=', False), ('l10n_co_ne_is_adjustment', '=', False), ('date_to', '>=', desde), ('date_to', '<=', fin), ('id', 'not in', self.ids)])
        recibos = recibos.filtered(lambda r: not r._ne_liq_reembolsado())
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
        fin = self._ne_fin_de_cesantias()
        desde = max(self.version_id.sudo().contract_date_start, fin - relativedelta(years=1) + timedelta(days=1))
        fecha = self._ne_fecha_parametros()
        version = self._ne_version_de_cesantias()
        auxilio = 0.0
        if (self._ne_salario(version) <= self._rule_parameter('l10n_co_smmlv', fecha) * self._rule_parameter('l10n_co_aux_transporte_tope_smmlv', fecha)
                and self._ne_regimen_cotizante()['paga_auxilio_transporte']):
            auxilio = self._rule_parameter('l10n_co_aux_transporte', fecha)
        if self._ne_es_aprendiz_validado():
            salario, variable = self._ne_salario(version), None
        else:
            salario = self._ne_salario_para_cesantias(desde, fin)
            # En el recibo anual el último mes (diciembre) también debe estar cargado: la causación y el promedio lo usan.
            variable = self._ne_promedio_variable(desde, fin, 'l10n_co_ne_base_prima_cesantias', _NOVEDAD_VARIABLES, incluir_mes_final=self._ne_es_cesantias_anuales())
        promedio = variable['promedio'] if variable else 0.0
        return {'salario': salario, 'auxilio': auxilio, 'promedio': promedio, 'base': salario + auxilio + promedio, 'variable': variable}

    # ── lo ya causado en el año ──
    def _ne_recibos_confirmados_del_anio(self, por_inicio=False):
        """Los demás recibos confirmados del contrato en el año de las cesantías (hasta su fin), reembolsos incluidos. ``por_inicio``: también el que empezó antes del fin y termina después (la nómina del mes
        de un retiro a mitad de mes)."""
        self.ensure_one()
        fin = self._ne_fin_de_cesantias()
        hasta = [('date_from', '<=', fin), ('date_to', '<=', date(fin.year, 12, 31))] if por_inicio else [('date_to', '<=', fin)]
        return self.sudo().search([
            ('employee_id', '=', self.employee_id.id), ('version_id.contract_date_start', '=', self.version_id.sudo().contract_date_start), ('company_id', '=', self.company_id.id), ('state', 'in', _CONFIRMADOS),
            ('date_to', '>=', date(fin.year, 1, 1)), ('id', 'not in', self.ids)] + hasta)

    def _ne_cesantias_provisionadas(self, codigo):
        """Lo que las nóminas confirmadas del año causaron por la regla de provisión ``codigo`` (los reembolsos restan)."""
        self.ensure_one()
        return sum(self._ne_recibos_confirmados_del_anio().line_ids.filtered(lambda l: l.code == codigo).mapped('total'))

    # ── intereses del año ya pagados ──
    def _ne_intereses_pagados_en_nominas(self):
        """``[(recibo, valor)]`` de los intereses de cesantías del año pagados en los recibos confirmados (los reembolsos restan)."""
        self.ensure_one()
        pagos = [(r, sum(r.line_ids.filtered(lambda l: l.code == _INTERESES_PAGADOS).mapped('total'))) for r in self._ne_recibos_confirmados_del_anio(por_inicio=True).sorted(lambda r: (r.date_to, r.id))]
        return [(recibo, valor) for recibo, valor in pagos if not self.company_id.currency_id.is_zero(valor)]

    def _ne_intereses_pagados_externos(self):
        """Los intereses de este año pagados fuera del sistema, digitados en su novedad; 0 sin novedad."""
        self.ensure_one()
        entradas = self.input_line_ids.filtered(lambda e: e.code == _INTERESES_PAGADOS_EXTERNOS)
        negativas = entradas.filtered(lambda e: e.amount < 0)
        if negativas:
            raise UserError(_('La novedad «%(novedad)s» de %(empleado)s es lo ya pagado fuera del sistema: no puede ser negativa.', novedad=negativas[0].input_type_id.name, empleado=self.employee_id.name))
        return sum(entradas.mapped('amount'))

    def _ne_intereses_pagados(self):
        self.ensure_one()
        return self.company_id.currency_id.round(sum(valor for _recibo, valor in self._ne_intereses_pagados_en_nominas()) + self._ne_intereses_pagados_externos())

    def _ne_interes_sin_lo_pagado(self, valor_diario, dias):
        """Para ``CO_CES_INT`` y ``CO_LIQ_INT_CES`` (cantidad = días): el valor por día que deja el total en lo causado menos lo ya pagado en el año, nunca negativo (lo pagado de más no se descuenta solo: CST
        art. 149). Sin pagos, el valor de la fórmula."""
        self.ensure_one()
        pagado = self._ne_intereses_pagados()
        if not pagado or not dias:
            return valor_diario
        return max(self.company_id.currency_id.round(valor_diario * dias) - pagado, 0.0) / dias

    def _ne_textos_intereses_pagados(self):
        """Aviso del recibo anual o de la liquidación que resta intereses ya pagados: cuánto, de dónde y, si se pagó más de lo causado, el exceso."""
        self.ensure_one()
        if not (self.version_id and self.date_to and self._ne_solo_colombia()):
            return []
        if not ((self._ne_es_cesantias_anuales() and self._ne_causa_cesantias()) or (self._ne_es_liquidacion() and self._ne_liq_causa_cesantias())):
            return []
        pagado = self._ne_intereses_pagados()
        if not pagado:
            return []

        def pesos(valor):
            return format_amount(self.env, valor, self.currency_id)
        origenes = ['%s (%s)' % (r._ne_referencia(), pesos(valor)) for r, valor in self._ne_intereses_pagados_en_nominas()]
        externo = self._ne_intereses_pagados_externos()
        if externo:
            origenes.append(_('fuera del sistema (%s)', pesos(externo)))
        textos = [_('A %(empleado)s se le restan de los intereses de cesantías %(pagado)s ya pagados en el año: %(origenes)s. Si alguno era de un año anterior, páselo a la novedad «Intereses sobre cesantías de años anteriores» y recalcule.',
                    empleado=self.employee_id.name, pagado=pesos(pagado), origenes=', '.join(origenes))]
        fecha = self._ne_fecha_parametros()
        for codigo, base in _REGLAS_DE_INTERESES.items():
            interes, cesantias = self.line_ids.filtered(lambda l: l.code == codigo), self.line_ids.filtered(lambda l: l.code == base)
            if interes and cesantias:
                causado = self.company_id.currency_id.round(sum(cesantias.mapped('total')) * self._rule_parameter('l10n_co_pct_intereses_cesantias', fecha) / 100
                                                            / self._rule_parameter('l10n_co_dias_anio_comercial', fecha) * sum(interes.mapped('quantity')))
                if self.company_id.currency_id.compare_amounts(pagado, causado) > 0:
                    textos.append(_('A %(empleado)s se le pagaron %(exceso)s de intereses de más (causado %(causado)s, pagado %(pagado)s). El sistema no lo descuenta: sin autorización escrita no hay descuento (CST, artículo 149).',
                                    empleado=self.employee_id.name, exceso=pesos(pagado - causado), causado=pesos(causado), pagado=pesos(pagado)))
        return textos

    def _ne_validar_cuenta_intereses_pagados(self):
        """El pago de intereses del año en la nómina descarga la provisión: si la estructura contabiliza y la provisión tiene cuenta de crédito, la regla del pago debita esa misma cuenta y no tiene cuenta de crédito
        (con el gasto quedaría dos veces y la provisión sin saldar). El de años anteriores necesita su cuenta de débito: sin ella el asiento se cuadraría en silencio contra la cuenta por defecto del diario."""
        for recibo in self._ne_solo_colombia():
            reglas = recibo.struct_id.rule_ids.with_company(recibo.company_id)
            anteriores = reglas.filtered(lambda r: r.code == _INTERESES_ANTERIORES)
            if (recibo.line_ids.filtered(lambda l: l.code == _INTERESES_ANTERIORES and not float_is_zero(l.total, precision_digits=2))
                    and reglas.filtered(lambda r: r.account_debit or r.account_credit) and not anteriores.account_debit):
                raise UserError(_(
                    'No se puede contabilizar %(recibo)s de %(empleado)s: ponga la «Cuenta de débito» de la regla «%(regla)s» (el pasivo de intereses de cesantías que se está pagando) en Nómina > Configuración > '
                    'Nómina Colombia > Cuentas Contables.', recibo=recibo._ne_referencia(), empleado=recibo.employee_id.name, regla=anteriores.name))
            if not recibo.line_ids.filtered(lambda l: l.code == _INTERESES_PAGADOS and not float_is_zero(l.total, precision_digits=2)):
                continue
            regla = reglas.filtered(lambda r: r.code == _INTERESES_PAGADOS)
            provision = reglas.filtered(lambda r: r.code == 'CO_PROV_INT_CES')
            if provision.account_credit and not (regla.account_debit == provision.account_credit and not regla.account_credit):
                raise UserError(_(
                    'No se puede contabilizar %(recibo)s de %(empleado)s: en la regla «%(regla)s» ponga en «Cuenta de débito» la misma cuenta de crédito de «%(provision)s» (%(cuenta)s) y deje vacía la de crédito, en '
                    'Nómina > Configuración > Nómina Colombia > Cuentas Contables.', recibo=recibo._ne_referencia(), empleado=recibo.employee_id.name, regla=regla.name, provision=provision.name,
                    cuenta=provision.account_credit.display_name))

    def _ne_cesantias_provision_externa(self, codigo_provision):
        """Lo provisionado fuera del sistema, digitado en la novedad de la regla de provisión ``codigo_provision``; 0 sin novedad."""
        self.ensure_one()
        entradas = self.input_line_ids.filtered(lambda e: e.code == _PROVISION_EXTERNA[codigo_provision])
        negativas = entradas.filtered(lambda e: e.amount < 0)
        if negativas:
            raise UserError(_('La novedad «%(novedad)s» de %(empleado)s es lo ya provisionado fuera del sistema: no puede ser negativa.', novedad=negativas[0].input_type_id.name, empleado=self.employee_id.name))
        return sum(entradas.mapped('amount'))

    def _ne_cesantias_ajuste(self, result_rules, codigo_valor, codigo_provision):
        """Lo liquidado por ``codigo_valor`` menos lo provisionado en el año por ``codigo_provision`` (en las nóminas del sistema y, con su novedad, fuera de él); 0 si el recibo no liquida."""
        self.ensure_one()
        if codigo_valor not in result_rules:
            return 0.0
        provisionado = self._ne_cesantias_provisionadas(codigo_provision) + self._ne_cesantias_provision_externa(codigo_provision)
        liquidado = self._ne_total_regla(result_rules, codigo_valor)
        if codigo_valor in _REGLAS_DE_INTERESES:          # el gasto del año es lo que se paga ahora más lo ya pagado
            liquidado += self._ne_intereses_pagados()
        return self.company_id.currency_id.round(liquidado - provisionado)

    def _ne_textos_provision_externa(self):
        """Aviso de un recibo anual con meses sin nómina en el sistema y sin las novedades de lo provisionado fuera de él: el ajuste llevaría al gasto lo que ya se hubiera provisionado en otra parte."""
        self.ensure_one()
        if not (self._ne_es_cesantias_anuales() and self.version_id and self.date_to and self._ne_solo_colombia() and self._ne_causa_cesantias()):
            return []
        variable = self._ne_cesantias_datos()['variable']
        if not variable:          # el aprendiz que causa cesantías no promedia lo variable, pero su provisión sí puede estar fuera
            fin = self._ne_fin_de_cesantias()
            variable = self._ne_promedio_variable(max(self.version_id.sudo().contract_date_start, date(fin.year, 1, 1)), fin, 'l10n_co_ne_base_prima_cesantias', _NOVEDAD_VARIABLES, incluir_mes_final=True)
        digitadas = set(self.input_line_ids.mapped('code'))
        if not variable['faltan'] or set(_PROVISION_EXTERNA.values()) <= digitadas:
            return []
        tipos = self.env['hr.payslip.input.type'].search([('code', 'in', sorted(_PROVISION_EXTERNA.values()))], order='code')
        return [_('Hay meses sin nómina en el sistema: digite en %(novedades)s lo que ya esté provisionado fuera de él (0 si nada). Sin ese dato el ajuste lleva al gasto todo lo que no esté provisionado aquí.',
                  novedades=' y '.join('«%s»' % tipo.name for tipo in tipos))]

    # ── paradas ──
    def _ne_validar_novedad_de_cesantias(self):
        """La novedad «Cesantías» de la nómina general paga al empleado lo que se consigna al fondo: se detiene y remite a la estructura anual o a la liquidación. Solo el contrato anterior a la Ley 50 de 1990 (pagos parciales
        autorizados del régimen tradicional) la sigue usando. Un reembolso no se detiene."""
        general = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        for recibo in self._ne_solo_colombia().filtered(lambda r: r.struct_id == general and not r.credit_note and r.version_id):
            entradas = recibo.input_line_ids.filtered(lambda e: e.code == 'CO_CESANTIAS' and not float_is_zero(e.amount, precision_digits=2))
            if entradas and not self._ne_contrato_en_regimen_tradicional(recibo.version_id, recibo._ne_fecha_parametros()):
                raise UserError(_(
                    'No se puede calcular ni confirmar «%(recibo)s» de %(empleado)s: tiene la novedad «%(novedad)s». Las cesantías no se pagan en la nómina (se pagarían al empleado): las del año se liquidan con la estructura '
                    '«Cesantías Anuales», que las deja por pagar al fondo, y las del retiro, en la liquidación del contrato. Quite la novedad.',
                    recibo=recibo._ne_referencia(), empleado=recibo.employee_id.name, novedad=entradas[0].input_type_id.name))

    def _ne_validar_periodo_de_cesantias(self):
        """El recibo anual liquida un año completo: «Hasta» el 31 de diciembre del año de «Desde», y solo de un contrato que siga vigente ese día (el que termina antes se paga en la liquidación)."""
        for recibo in self.filtered(lambda r: r._ne_es_cesantias_anuales() and not r.credit_note and r.version_id and r.date_from and r.date_to):
            if recibo.date_to != date(recibo.date_to.year, 12, 31) or recibo.date_from.year != recibo.date_to.year:
                raise UserError(_(
                    'El recibo de cesantías anuales de %(empleado)s va del %(desde)s al %(hasta)s: liquida un año completo. Ponga «Hasta» el 31 de diciembre del año que liquida y «Desde» el 1 de enero (o la fecha de ingreso) de ese año.',
                    empleado=recibo.employee_id.name, desde=recibo.date_from, hasta=recibo.date_to))
            retiro = recibo.version_id.sudo().contract_date_end
            if retiro and retiro < recibo.date_to:
                raise UserError(_(
                    'El contrato de %(empleado)s terminó el %(retiro)s, antes del 31 de diciembre: sus cesantías se pagan en la liquidación del contrato, no en el recibo anual. Quite este recibo.',
                    empleado=recibo.employee_id.name, retiro=retiro))

    def _ne_texto_no_causa_cesantias(self):
        self.ensure_one()
        if self._ne_version_de_cesantias().l10n_co_ne_integral_salary:
            motivo = _('tiene salario integral (CST, artículo 132)')
        elif not self._ne_regimen_cotizante()['causa_prestaciones']:
            motivo = _('su etapa de aprendizaje no causa prestaciones')
        else:
            motivo = _('su contrato es anterior a la Ley 50 de 1990 (régimen tradicional de cesantías: se liquidan fuera de esta estructura)')
        return _('%(empleado)s no causa cesantías anuales: %(motivo)s. Quite este recibo.', empleado=self.employee_id.name, motivo=motivo)

    def _ne_cambian_las_cesantias(self):
        """De ``self``, los recibos que cambian las cesantías del año: la nómina general (provisiona y paga sueldo) y la bonificación salarial (hace parte de la base)."""
        general = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        bonificacion = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_bonificacion')
        return self.filtered(lambda r: r.struct_id == general or (r.struct_id == bonificacion and r.l10n_co_ne_is_salarial))

    def _ne_validar_nomina_tras_cesantias(self):
        """Con las cesantías del año ya confirmadas no se calcula ni se confirma otra nómina general de ese año (volvería a provisionar lo que las cesantías ya liquidaron y ajustaron) ni una bonificación salarial (cambia su base)."""
        general = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        anual = self.env.ref(_ESTRUCTURA)
        for recibo in self._ne_cambian_las_cesantias().filtered(lambda r: r.version_id and r.date_to and not r.credit_note and not r.l10n_co_ne_is_adjustment):
            anio = recibo.date_to.year
            cesantias = self.sudo().search([
                ('employee_id', '=', recibo.employee_id.id), ('version_id.contract_date_start', '=', recibo.version_id.sudo().contract_date_start), ('company_id', '=', recibo.company_id.id), ('struct_id', '=', anual.id), ('state', 'in', _CONFIRMADOS),
                ('credit_note', '=', False), ('date_to', '>=', date(anio, 1, 1)), ('date_to', '<=', date(anio, 12, 31))]).filtered(lambda r: not r._ne_liq_reembolsado())
            if cesantias:
                datos = {'anio': anio, 'empleado': recibo.employee_id.name, 'cesantias': ', '.join(c._ne_referencia() for c in cesantias)}
                if recibo.struct_id == general:
                    raise UserError(_(
                        'Las cesantías de %(anio)s de %(empleado)s ya están liquidadas en %(cesantias)s: esta nómina volvería a provisionarlas. Reembolse ese recibo (y confirme el reembolso), confirme la nómina y vuelva a liquidar las cesantías.', **datos))
                raise UserError(_(
                    'Las cesantías de %(anio)s de %(empleado)s ya están liquidadas en %(cesantias)s y esta bonificación salarial hace parte de su base. Reembolse ese recibo (y confirme el reembolso), confirme la bonificación y vuelva a liquidar las cesantías.', **datos))

    def _ne_validar_causa_cesantias(self):
        """No se confirma un recibo anual de quien no causa cesantías ni con nóminas o bonificaciones salariales de ese año sin confirmar (su provisión y su base quedarían fuera). Dos recibos anuales del mismo año ya los detiene el control de periodos cruzados."""
        recibos = self.filtered(lambda r: r._ne_es_cesantias_anuales() and not r.credit_note and r.version_id)
        avisos = [r._ne_texto_no_causa_cesantias() for r in recibos if not r._ne_causa_cesantias()]
        if avisos:
            raise UserError('\n'.join(avisos))
        for recibo in recibos:
            sin_confirmar = self.sudo().search([
                ('employee_id', '=', recibo.employee_id.id), ('version_id.contract_date_start', '=', recibo.version_id.sudo().contract_date_start), ('company_id', '=', recibo.company_id.id), ('state', '=', 'draft'), ('credit_note', '=', False),
                ('date_to', '>=', date(recibo.date_to.year, 1, 1)), ('date_to', '<=', date(recibo.date_to.year, 12, 31))])._ne_cambian_las_cesantias()
            if sin_confirmar:
                raise UserError(_(
                    'No se pueden confirmar las cesantías de %(anio)s de %(empleado)s: hay recibos de nómina o bonificaciones salariales de ese año sin confirmar: %(recibos)s. Confírmelos si ya se pagaron, o cancélelos.', anio=recibo.date_to.year,
                    empleado=recibo.employee_id.name, recibos=', '.join(r._ne_referencia() for r in sin_confirmar)))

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
                    'los intereses la de débito y el neto la de crédito, en Nómina > Configuración > Nómina Colombia > Cuentas Contables.', recibo=recibo._ne_referencia(), empleado=recibo.employee_id.name,
                    reglas=', '.join('«%s» (%s)' % (r.name, r.code) for r in malas), estructura=recibo.struct_id.name, compania=recibo.company_id.name))

    # ── huella del cálculo (C-24) ──
    def _ne_liq_causa_cesantias(self):
        """La liquidación calcula cesantías del año en curso (como siempre): ni salario integral ni etapa que no cause prestaciones."""
        self.ensure_one()
        return bool(self.version_id) and not self._ne_version_de_cesantias().l10n_co_ne_integral_salary and self._ne_regimen_cotizante()['causa_prestaciones']

    def _ne_cesantias_huella(self):
        """Lo que un recibo de cesantías (o la liquidación) lee de otros recibos para las cesantías; ``None`` en los demás."""
        self.ensure_one()
        anual = self._ne_es_cesantias_anuales()
        if not (anual or self._ne_es_liquidacion()) or not self.version_id or not self.date_to or not self._ne_solo_colombia():
            return None
        if anual:
            if not self._ne_causa_cesantias():
                return None
            huella = [round(self._ne_cesantias_datos()['base'], 2), self.employee_id.l10n_co_fondo_cesantias_id.id]          # el listado y el asiento llevan el mismo fondo
            pagado = self._ne_intereses_pagados()          # solo con pagos: no cambia la huella de los demás recibos
            return huella + [round(self._ne_cesantias_provisionadas(codigo), 2) for codigo in ('CO_PROV_CESANTIAS', 'CO_PROV_INT_CES')] + ([pagado] if pagado else [])
        causa = self._ne_liq_causa_cesantias()
        pendientes, _consignadas, sin_recibo = self._ne_liq_ces_anteriores()          # Q-134
        if not (causa or pendientes or sin_recibo):
            return None
        anteriores = [[r.id, round(r.l10n_co_ne_ces_valor, 2)] for r in pendientes]
        pagado = self._ne_intereses_pagados() if causa else 0.0
        huella = [round(self._ne_cesantias_datos()['base'], 2) if causa else None, anteriores, self.l10n_co_ne_liq_pagar_ces, self.l10n_co_ne_liq_ces_fuera, list(sin_recibo or ())]
        return huella + ([pagado] if pagado else [])
