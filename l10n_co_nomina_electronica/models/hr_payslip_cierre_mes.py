# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Cierre del mes en la nómina que se paga más de una vez al mes (diseño del 29-nov-2026, E1 y E3): lo que la ley o el acuerdo fijan por MES no se decide recibo por recibo.

Cierra el mes el mismo recibo que en la retención (``_ne_rete_es_cierre``): la nómina que cubre el fin del contrato o es el último pago del mes según la periodicidad; una nómina calculada con un cierre ya
confirmado también ajusta. En ese recibo se descuenta o aporta el valor del mes menos lo ya practicado en los recibos confirmados del mes (leído de las líneas, con signo: un reembolso resta). Los demás recibos y
los confirmados no cambian. Fuera de esta entrega: la liquidación (CC-06), el tope y el 40 % por mes de salud y pensión (CC-17); un ajuste manual del recibo manda sobre este cálculo."""

from odoo import _, models
from odoo.exceptions import UserError
from odoo.tools import formatLang

_ESTRUCTURA = 'l10n_co_nomina_electronica.hr_payroll_structure_co_nomina'
_ABIERTOS = ('draft', 'verify')


class HrPayslipCierreMes(models.Model):
    _inherit = 'hr.payslip'

    def _ne_mes_aplica(self):
        """Nómina general colombiana que no es un reembolso."""
        self.ensure_one()
        return bool(self.date_to and self.employee_id and self.contract_id and not self.credit_note and self._ne_solo_colombia()
                    and self.struct_id == self.env.ref(_ESTRUCTURA, raise_if_not_found=False))

    def _ne_mes_ajusta(self):
        """¿Este recibo completa lo del mes? El que lo cierra, o uno calculado cuando ya hay un cierre confirmado con «Hasta» igual o posterior."""
        self.ensure_one()
        return self._ne_mes_aplica() and (self._ne_rete_es_cierre() or self._ne_rete_hay_cierre_confirmado(desde=self.date_to))

    def _ne_mes_previos(self):
        """Las nóminas generales confirmadas del mes (por «Hasta») del empleado en la compañía, reembolsos incluidos."""
        self.ensure_one()
        general = self.env.ref(_ESTRUCTURA)
        return self._ne_rete_confirmados_del_mes().filtered(lambda r: r.struct_id == general)

    def _ne_mes_suma(self, recibos, codigo):
        return sum(recibos.line_ids.filtered(lambda l: l.code == codigo).mapped('total'))

    def _ne_mes_validar_pendientes(self):
        """Antes de calcular un recibo que completa el mes: las nóminas del mes de periodos que terminan antes de su «Desde» tienen que estar confirmadas (o canceladas). Un borrador del mismo periodo (un duplicado, el
        corregido de un reembolso) no es un pago anterior."""
        for recibo in self.filtered(lambda r: r.state in _ABIERTOS and r._ne_mes_ajusta()):
            general = recibo.struct_id
            pendientes = recibo._ne_rete_otros_del_mes().filtered(lambda o: o.struct_id == general and o.state in _ABIERTOS and o.date_to < recibo.date_from)
            if pendientes:
                raise UserError(_(
                    'No se puede calcular «%(recibo)s» de %(empleado)s: completa los aportes y descuentos del mes y hay nóminas de ese mes sin confirmar: %(pendientes)s. Confírmelas o cancélelas primero y vuelva a '
                    'pulsar «Calcular hoja».', recibo=recibo.number or recibo.name, empleado=recibo.employee_id.name, pendientes=', '.join('«%s»' % (p.number or p.name) for p in pendientes)))

    def _ne_mes_codigos_leidos(self):
        """Los códigos cuyas líneas de otros recibos del mes entran en el cálculo (huella)."""
        return ('CO_IBC_SP', 'CO_IBC_SLN', 'CO_FSP', 'CO_IBC_PARAF', 'CO_SALUD_CIA', 'CO_SENA_CIA', 'CO_ICBF_CIA') + tuple(self._NE_DESCUENTOS_DEL_CONTRATO)

    # ── CC-02: fondo de solidaridad pensional (Ley 100/1993 arts. 18, 20 y 27) ──
    def _ne_fsp_pct(self, ibc):
        """Porcentaje del fondo para un ingreso base de ``ibc``, con los parámetros y tramos vigentes en el «Desde»; 0 por debajo del umbral."""
        self.ensure_one()
        smmlv = self._rule_parameter('l10n_co_smmlv', self.date_from)
        if ibc < smmlv * self._rule_parameter('l10n_co_fsp_umbral_base', self.date_from):
            return 0.0
        pct = self._rule_parameter('l10n_co_fsp_pct_base', self.date_from)
        for tramo in range(1, 6):
            if ibc >= smmlv * self._rule_parameter('l10n_co_fsp_umbral_tier%s' % tramo, self.date_from):
                pct = self._rule_parameter('l10n_co_fsp_pct_tier%s' % tramo, self.date_from)
        return pct

    def _ne_fsp_del_mes(self, ibc_propio):
        """``(porcentaje, por descontar)`` en un recibo que completa el mes: la tarifa y la base del MES (con su tope) menos lo ya descontado. Negativo: se descontó de más."""
        self.ensure_one()
        previos = self._ne_mes_previos()
        tope = self._rule_parameter('l10n_co_ibc_max_smmlv', self.date_from) * self._rule_parameter('l10n_co_smmlv', self.date_from)
        ibc = min(max(ibc_propio + self._ne_mes_suma(previos, 'CO_IBC_SP') - self._ne_mes_suma(previos, 'CO_IBC_SLN'), 0.0), tope)
        pct = self._ne_fsp_pct(ibc)
        return pct, ibc * pct / 100.0 + self._ne_mes_suma(previos, 'CO_FSP')

    def _ne_fsp(self, result_rules):
        """Para ``CO_FSP``: ``(base, porcentaje)``; la línea es base por porcentaje. En un recibo que no completa el mes (o sin otros confirmados), su propio ingreso base. En el que completa, la base equivalente a lo que
        falta del mes, para que el porcentaje de la línea (y del XML) siga siendo el de la tarifa."""
        self.ensure_one()
        if self._ne_no_cotiza_pension():
            return 0.0, 0.0
        ibc = max(0.0, result_rules['CO_IBC_SP']['total'] - result_rules['CO_IBC_SLN']['total'])
        if not (self._ne_mes_ajusta() and self._ne_mes_previos()):
            pct = self._ne_fsp_pct(ibc)
            return (ibc, pct) if pct else (0.0, 0.0)
        pct, falta = self._ne_fsp_del_mes(ibc)
        if not pct or self.currency_id.compare_amounts(falta, 0.0) <= 0:
            return 0.0, 0.0
        return falta * 100.0 / pct, pct

    def _ne_mes_huella(self):
        """Lo que este recibo lee de las otras nóminas confirmadas del mes; ``None`` (sin otras o fuera de la nómina general) no cambia su huella."""
        self.ensure_one()
        codigos = self._ne_mes_codigos_leidos()
        if not (codigos and self._ne_mes_aplica()):
            return None
        previos = self._ne_mes_previos()
        if not previos:
            return None
        return [self._ne_mes_ajusta(), sorted([r.id] + [round(r._ne_mes_suma(r, codigo), 2) for codigo in codigos] for r in previos)]

    # ── CC-03: aportes del empleador cuando el mes no resulta exonerado (E.T. art. 114-1) ──
    _NE_APORTES_114_1 = {
        'CO_SALUD_CIA': ('CO_IBC_SP', 'l10n_co_pct_salud_empleador'),
        'CO_SENA_CIA': ('CO_IBC_PARAF', 'l10n_co_pct_sena'),
        'CO_ICBF_CIA': ('CO_IBC_PARAF', 'l10n_co_pct_icbf'),
    }

    def _ne_pendiente_114_1(self, codigo):
        """Para ``CO_SALUD_CIA``, ``CO_SENA_CIA`` y ``CO_ICBF_CIA`` (solo se calculan si el mes NO está exonerado): lo que debían las otras nóminas confirmadas del mes sin la exoneración menos lo que aportaron. 0 en un
        recibo que no completa el mes."""
        self.ensure_one()
        if not self._ne_mes_ajusta():
            return 0.0
        base, parametro = self._NE_APORTES_114_1[codigo]
        falta = 0.0
        for recibo in self._ne_mes_previos():
            lectiva = recibo._ne_regimen_cotizante()['etapa'] == 'lectiva'
            if lectiva and codigo != 'CO_SALUD_CIA':
                continue
            pct = recibo._rule_parameter(parametro, recibo.date_from)
            if lectiva:
                pct += recibo._rule_parameter('l10n_co_pct_salud_empleado', recibo.date_from)
            falta += recibo._ne_mes_suma(recibo, base) * pct / 100.0 - recibo._ne_mes_suma(recibo, codigo)
        return self.currency_id.round(falta) if abs(falta) >= 1.0 else 0.0

    # ── CC-01: descuentos mensuales del contrato ──
    _NE_DESCUENTOS_DEL_CONTRATO = {
        'CO_SINDICATO': 'l10n_co_ne_sindicato', 'CO_AFC': 'l10n_co_ne_afc', 'CO_PENSION_VOL': 'l10n_co_ne_pension_voluntaria',
        'CO_COOPERATIVA': 'l10n_co_ne_cooperativa', 'CO_PLAN_COMP': 'l10n_co_ne_plan_complementario', 'CO_EDUCACION': 'l10n_co_ne_educacion',
    }

    def _ne_pendiente_del_descuento(self, codigo):
        """Lo que falta del valor mensual del contrato después de lo descontado en las nóminas confirmadas del mes (una novedad también cuenta); nunca negativo."""
        self.ensure_one()
        mensual = self.contract_id[self._NE_DESCUENTOS_DEL_CONTRATO[codigo]] or 0.0
        return max(mensual + self._ne_mes_suma(self._ne_mes_previos(), codigo), 0.0) if mensual > 0 else 0.0

    def _ne_descuento_del_contrato(self, codigo, novedad):
        """Valor (positivo) de la regla ``codigo`` en este recibo. La novedad reemplaza el valor en su recibo. Sin ella: en el recibo que completa el mes, lo pendiente; en los demás, el mensual repartido por los días
        pagados sobre el mes comercial, sin pasar de lo pendiente (diseño del 29-nov, D1)."""
        self.ensure_one()
        if novedad > 0:
            return novedad
        mensual = self.contract_id[self._NE_DESCUENTOS_DEL_CONTRATO[codigo]] or 0.0
        if mensual <= 0:
            return 0.0
        if not self._ne_mes_aplica():
            return mensual
        pendiente = self._ne_pendiente_del_descuento(codigo)
        if self._ne_mes_ajusta():
            return self.currency_id.round(pendiente)
        dias_mes = self._rule_parameter('l10n_co_dias_mes_comercial', self._ne_fecha_parametros())
        return self.currency_id.round(min(mensual * min(self._ne_dias_pagables(), dias_mes) / dias_mes, pendiente))

    def _ne_textos_cierre_mes(self):
        """Avisos del recibo sobre lo del mes (no bloquean)."""
        self.ensure_one()
        textos = []
        if self.date_to and self.contract_id and not self.credit_note and self._ne_solo_colombia() and self._ne_es_liquidacion():
            faltan = [(self.contract_id._fields[campo].string, self._ne_pendiente_del_descuento(codigo)) for codigo, campo in self._NE_DESCUENTOS_DEL_CONTRATO.items()]
            faltan = ', '.join('%s %s' % (nombre, formatLang(self.env, valor, currency_obj=self.currency_id)) for nombre, valor in faltan if valor >= 1.0)
            if faltan:
                textos.append(_('La liquidación no cobra los descuentos mensuales del contrato de %(empleado)s y en el mes falta: %(faltan)s. Si hay autorización para descontarlos, agréguelos como novedad o ajuste.',
                                empleado=self.employee_id.name, faltan=faltan))
        if self._ne_mes_ajusta() and self.line_ids and self._ne_mes_previos() and not self._ne_no_cotiza_pension():
            ibc = max(0.0, self._ne_mes_suma(self, 'CO_IBC_SP') - self._ne_mes_suma(self, 'CO_IBC_SLN'))
            _pct, falta = self._ne_fsp_del_mes(ibc)
            if falta < -1.0:
                textos.append(_('A %(empleado)s ya se le descontaron %(exceso)s de más del fondo de solidaridad pensional en el mes. El sistema no lo devuelve: revíselo con Contabilidad.',
                                empleado=self.employee_id.name, exceso=formatLang(self.env, -falta, currency_obj=self.currency_id)))
        return textos
