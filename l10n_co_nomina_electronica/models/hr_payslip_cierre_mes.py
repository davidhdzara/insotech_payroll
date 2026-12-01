# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Cierre del mes en la nómina que se paga más de una vez al mes (diseño del 29-nov-2026, E1 y E3): lo que la ley o el acuerdo fijan por MES no se decide recibo por recibo.

Cierra el mes el mismo recibo que en la retención (``_ne_rete_es_cierre``): la nómina que cubre el fin del contrato o es el último pago del mes según la periodicidad; una nómina calculada con un cierre ya
confirmado también ajusta. En ese recibo se descuenta o aporta el valor del mes menos lo ya practicado en los recibos confirmados del mes (leído de las líneas, con signo: un reembolso resta). Los demás recibos y
los confirmados no cambian. Fuera de esta entrega: la liquidación (CC-06), el tope y el 40 % por mes de salud y pensión (CC-17); un ajuste manual del recibo manda sobre este cálculo."""

from odoo import _, models
from odoo.exceptions import UserError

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
        """Antes de calcular un recibo que completa el mes: las nóminas anteriores del mes tienen que estar confirmadas (o canceladas)."""
        for recibo in self.filtered(lambda r: r.state in _ABIERTOS and r._ne_mes_ajusta()):
            general = recibo.struct_id
            clave = (recibo.date_to, recibo.id)
            pendientes = recibo._ne_rete_otros_del_mes().filtered(lambda o: o.struct_id == general and o.state in _ABIERTOS and (o.date_to, o.id) < clave)
            if pendientes:
                raise UserError(_(
                    'No se puede calcular «%(recibo)s» de %(empleado)s: completa los aportes y descuentos del mes y hay nóminas de ese mes sin confirmar: %(pendientes)s. Confírmelas o cancélelas primero y vuelva a '
                    'pulsar «Calcular hoja».', recibo=recibo.number or recibo.name, empleado=recibo.employee_id.name, pendientes=', '.join('«%s»' % (p.number or p.name) for p in pendientes)))

    def _ne_mes_codigos_leidos(self):
        """Los códigos cuyas líneas de otros recibos del mes entran en el cálculo (huella)."""
        return ()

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

    def _ne_textos_cierre_mes(self):
        """Avisos del recibo sobre lo del mes (no bloquean)."""
        self.ensure_one()
        return []
