# -*- coding: utf-8 -*-
"""Q-40: antes de publicar, el contador cambia cuenta, tercero y analítica del asiento de nómina (lo nativo ya lo permite).
Con «No cambiar importes en los asientos de nómina» en la compañía, las líneas y sus importes salen solo de los recibos y la
línea del neto conserva cuenta y tercero. Sin la opción, el asiento es el nativo."""

from odoo import _, api, models
from odoo.exceptions import UserError

# Marca que un cliente RPC no puede fabricar: las líneas se están borrando junto con su asiento.
_BORRADO_DEL_ASIENTO = object()
_CAMPOS_FIJOS = ('debit', 'credit', 'balance', 'amount_currency', 'currency_id', 'move_id')
_CAMPOS_DEL_NETO = ('account_id', 'partner_id')


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _ne_asientos_de_nomina_protegidos(self):
        """De estos, los asientos de algún recibo, en compañía colombiana con la opción marcada."""
        candidatos = self.filtered(lambda m: m.company_id.l10n_co_ne_asiento_importes_fijos and m.company_id._ne_es_colombia())
        if not candidatos:
            return candidatos
        return candidatos & self.env['hr.payslip'].sudo().search([('move_id', 'in', candidatos.ids)]).move_id

    def unlink(self):
        return super(AccountMove, self.with_context(ne_borrando_asiento=_BORRADO_DEL_ASIENTO)).unlink()


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    def _ne_error_de_asiento_fijo(self, asientos):
        return UserError(_(
            'El asiento %(asientos)s es de nómina: sus líneas e importes salen de los recibos y no se cambian a mano. Antes de '
            'publicar puede cambiar la cuenta, el tercero y la analítica; para otro valor, cancele el recibo, corríjalo y confírmelo '
            'de nuevo (opción «No cambiar importes en los asientos de nómina» de los ajustes de Nómina).',
            asientos=', '.join('«%s»' % a.display_name for a in asientos)))

    def _ne_validar_cambio_de_nomina(self, vals):
        protegidos = self.move_id._ne_asientos_de_nomina_protegidos()
        if not protegidos:
            return
        Asiento = self.env['account.move']
        lineas = self.filtered(lambda l: l.move_id in protegidos)

        def cambia(linea, campos):
            return any(campo in vals and Asiento._field_will_change(linea, vals, campo) for campo in campos)
        fijas = lineas.filtered(lambda l: l.parent_state == 'draft' and cambia(l, _CAMPOS_FIJOS))
        if fijas:
            raise self._ne_error_de_asiento_fijo(fijas.move_id)
        tocadas = lineas.filtered(lambda l: cambia(l, _CAMPOS_DEL_NETO))
        if not tocadas:
            return
        netas, cuentas = self.browse(), set()
        for recibo in self.env['hr.payslip'].sudo().search([('move_id', 'in', tocadas.move_id.ids)]):
            netas |= self.browse(recibo._ne_lineas_del_neto().ids)
            cuentas |= set(recibo._ne_cuentas_del_neto().ids)
        malas = tocadas.filtered(lambda l: l in netas or (cambia(l, ('account_id',)) and vals['account_id'] in cuentas))
        if malas:
            raise UserError(_(
                'En el asiento %(asientos)s la línea del neto conserva su cuenta y su tercero, y ninguna otra pasa a la cuenta del '
                'neto: de ellos dependen el botón «Pagar» y la fecha de pago del documento de nómina electrónica.',
                asientos=', '.join('«%s»' % a.display_name for a in malas.move_id)))

    def write(self, vals):
        if vals and set(vals).intersection(_CAMPOS_FIJOS + _CAMPOS_DEL_NETO):
            self._ne_validar_cambio_de_nomina(vals)
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        # Al generar el asiento de nómina el recibo todavía no está enlazado: solo se detiene lo que se agrega después.
        ids = {vals.get('move_id') or self.env.context.get('default_move_id') for vals in vals_list} - {None, False}
        asientos = self.env['account.move'].browse(sorted(ids)).exists()
        protegidos = asientos._ne_asientos_de_nomina_protegidos().filtered(lambda m: m.state == 'draft')
        if protegidos:
            raise self._ne_error_de_asiento_fijo(protegidos)
        return super().create(vals_list)

    @api.ondelete(at_uninstall=False)
    def _ne_no_quitar_lineas_de_nomina(self):
        if self.env.context.get('ne_borrando_asiento') is _BORRADO_DEL_ASIENTO:
            return
        protegidos = self.move_id._ne_asientos_de_nomina_protegidos().filtered(lambda m: m.state == 'draft')
        if protegidos:
            raise self._ne_error_de_asiento_fijo(protegidos)
