# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-96 (porte a v19 de v18 .340 y .341): qué anula un reembolso confirmado y qué se hace con ello.

Odoo 19 liga el reembolso con su original (``origin_payslip_id``; ``hr_payroll/models/hr_payslip.py`` ``_action_refund_payslips``), así que el emparejamiento de v18 por pago, orden y líneas se cambia por ese vínculo.
Anulado: exactamente un reembolso confirmado ligado, con sus líneas en contrario. Si no se puede saber qué anuló un reembolso (ligado con otras líneas, más de uno, o sin vínculo) no se adivina: es una duda que
detiene, con su salida.

Protecciones: un recibo con un reembolso ligado sin cancelar no se elimina ni vuelve a borrador; con uno confirmado no se cancela si el reembolso no va en la operación; un reembolso solo se confirma sobre su recibo
confirmado y sin otro reembolso. En v19 «Ajustar recibo > Corregir» hace el reembolso y un recibo nuevo del mismo periodo: el recibo anulado entero y sin pago no ocupa su periodo (se puede confirmar el corregido) y,
mientras otro recibo confirmado cruce el periodo de un recibo, su reembolso no se cancela ni vuelve a borrador (aunque el recibo figure pagado después: quedarían dos recibos del mismo periodo sin el contrario)."""

from odoo import _, api, models
from odoo.exceptions import UserError
from odoo.tools import float_is_zero, float_round

_CONFIRMADOS = ('validated', 'paid')


class HrPayslipReembolso(models.Model):
    _inherit = 'hr.payslip'

    # ── el emparejamiento ────────────────────────────────────────────
    def _ne_huella_de_lineas(self, signo=1):
        """Las líneas con valor del recibo como lista ordenada ``(código, total)``; con ``signo`` -1, las que tendría su reembolso."""
        self.ensure_one()
        return sorted((linea.code, float_round(signo * linea.total, precision_digits=2)) for linea in self.sudo().line_ids if not float_is_zero(linea.total, precision_digits=2))

    def _ne_mismo_pago(self):
        """Dominio de los recibos del mismo pago que este: empleado, compañía, contrato (las versiones con su mismo inicio de contrato), estructura y fechas."""
        self.ensure_one()
        return [('employee_id', '=', self.employee_id.id), ('company_id', '=', self.company_id.id), ('struct_id', '=', self.struct_id.id),
                ('version_id.contract_date_start', '=', self.version_id.sudo().contract_date_start), ('date_from', '=', self.date_from), ('date_to', '=', self.date_to)]

    def _ne_reembolsos(self):
        """``(anulados, dudas)``: de ``self``, los recibos que un reembolso confirmado anuló, y un texto por cada caso en que NO se puede saber (quien arma o envía un XML se detiene con él).

        Anulado: tiene exactamente un reembolso confirmado ligado a él, con sus líneas en contrario. Duda: ligado con otras líneas o más de uno; o un reembolso confirmado SIN vínculo del mismo pago (hecho a mano o
        anterior a v19). El recibo corregido también va ligado a su original, pero no es nota crédito: no cuenta. Un reembolso sin confirmar no anula nada. Un recibo anulado que figura pagado no se saca solo: se
        detiene y dice las dos salidas. Solo para el XML de nómina: la retención, la liquidación y la PILA siguen con su neteo."""
        propios = self._ne_solo_colombia().filtered(lambda r: r.id and not r.credit_note and not r.l10n_co_ne_is_adjustment)
        anulados, dudas = self.browse(), []
        if not propios:
            return anulados, dudas
        reembolsos = self.sudo().search([('credit_note', '=', True), ('state', 'in', _CONFIRMADOS), ('employee_id', 'in', propios.employee_id.ids), ('company_id', 'in', propios.company_id.ids)], order='id')
        if not reembolsos:
            return anulados, dudas
        sueltos = reembolsos.filtered(lambda r: not r.origin_payslip_id)
        for recibo in propios.sudo():
            suyos = reembolsos.filtered(lambda r: r.origin_payslip_id == recibo)
            if suyos:
                if len(suyos) == 1 and suyos._ne_huella_de_lineas(-1) == recibo._ne_huella_de_lineas():
                    if recibo._ne_figura_pagado():
                        dudas.append(recibo._ne_freno_por_pagado(suyos))
                    else:
                        anulados |= recibo
                elif recibo.state in _CONFIRMADOS:
                    dudas.append(recibo._ne_duda_del_reembolso_ligado(suyos))
            elif sueltos and recibo.state in _CONFIRMADOS:
                del_pago = sueltos.filtered_domain(recibo._ne_mismo_pago())
                if del_pago:
                    dudas.append(recibo._ne_duda_sin_vinculo(del_pago))
        return anulados, dudas

    def _ne_figura_pagado(self):
        """Estado «Pagado» o, confirmado, con fecha de pago según la fuente de la compañía (con «Pagos de Contabilidad», un pago conciliado con su neto: un cruce contra el asiento del reembolso no es un pago)."""
        self.ensure_one()
        return self.state == 'paid' or bool(self._ne_pagos_vigentes())

    def _ne_exigir_no_reembolsado(self):
        """Lo anulado por un reembolso confirmado tampoco viaja por el ciclo por recibo (ni el propio reembolso)."""
        reembolso = self.filtered('credit_note')[:1]
        if reembolso:
            raise UserError(_('«%s» es un reembolso: no se transmite a la DIAN.', reembolso._ne_referencia()))
        anulados, dudas = self._ne_reembolsos()
        if anulados:
            raise UserError(_('%s fue anulado por un reembolso confirmado: no se transmite a la DIAN.', ', '.join('«%s»' % r._ne_referencia() for r in anulados)))
        if dudas:
            raise UserError(' '.join(dudas))

    # ── el periodo: lo anulado entero no lo ocupa ────────────────────
    def _ne_anulado_entero(self, operacion):
        """¿Un reembolso confirmado (o que se confirma en ``operacion``), con sus líneas en contrario, lo anula y no figura pagado? Entonces no ocupa su periodo."""
        self.ensure_one()
        if self.credit_note or self.l10n_co_ne_is_adjustment:
            return False
        recibo = self.sudo()
        reembolsos = recibo.related_payslip_ids.filtered(lambda r: r.credit_note and (r.state in _CONFIRMADOS or (r.id in operacion.ids and r.state != 'cancel')))
        if len(reembolsos) != 1 or reembolsos._ne_huella_de_lineas(-1) != recibo._ne_huella_de_lineas():
            return False
        return not recibo._ne_figura_pagado()

    def _ne_dominio_de_solape(self):
        """Los recibos confirmados que cruzan el periodo de este: mismo empleado, compañía y estructura; ni notas de ajuste ni notas crédito."""
        self.ensure_one()
        return [
            ('id', '!=', self.id), ('employee_id', '=', self.employee_id.id), ('company_id', '=', self.company_id.id), ('struct_id', '=', self.struct_id.id), ('state', 'in', _CONFIRMADOS),
            ('credit_note', '=', False), ('l10n_co_ne_is_adjustment', '=', False), ('date_from', '<=', self.date_to), ('date_to', '>=', self.date_from)]

    def _ne_que_ocupan_su_periodo(self):
        """Los recibos confirmados, no anulados, que cruzan el periodo de este."""
        self.ensure_one()
        return self.sudo().search(self._ne_dominio_de_solape()).filtered(lambda r: not r._ne_anulado_entero(self.browse()))

    def _ne_exigir_que_nadie_ocupe_su_periodo(self, van_juntos):
        """``self``: recibos confirmados que van a dejar de estarlo. De ellos, un reembolso cuyo recibo sigue confirmado: mientras OTRO recibo confirmado cruce ese periodo, primero se resuelve ese (también si el
        recibo original figura pagado después de corregirlo: sin su reembolso quedarían los dos)."""
        for reembolso in self._ne_solo_colombia().filtered(lambda r: r.credit_note and r.state in _CONFIRMADOS):
            original = reembolso.sudo().origin_payslip_id
            if not original or original in van_juntos.sudo() or original.state not in _CONFIRMADOS:
                continue
            otros = original._ne_que_ocupan_su_periodo() - van_juntos.sudo()
            if not otros:
                continue
            if original._ne_figura_pagado():
                salida = original._ne_salidas_del_pago(reembolso)
            else:
                salida = reembolso._ne_en_este_orden(antes=otros._ne_pasos_para_liberar())
            raise UserError(_(
                'No se puede cancelar ni volver a borrador el reembolso %(reembolso)s de %(empleado)s: sin él, %(original)s y %(otros)s quedarían confirmados sobre el mismo periodo (%(desde)s a %(hasta)s). %(salida)s',
                reembolso=reembolso._ne_recibos_con_id(), empleado=reembolso.employee_id.name, original=original._ne_recibos_con_id(), otros=otros._ne_recibos_con_id(), desde=original.date_from,
                hasta=original.date_to, salida=salida))

    # ── un recibo reembolsado no se elimina ni vuelve a borrador ─────
    def _ne_reembolsos_que_lo_protegen(self, van_juntos=None):
        """Los reembolsos por los que este recibo no se elimina ni vuelve a borrador: sin él (Odoo borra el vínculo) o con otras líneas, el reembolso quedaría restando sin saberse qué anula. Cuenta todo reembolso
        ligado sin cancelar, sin comparar líneas. ``van_juntos``: los que se eliminan en la misma operación."""
        self.ensure_one()
        if not self.id or self.credit_note or self.l10n_co_ne_is_adjustment or not self._ne_solo_colombia():
            return self.browse()
        reembolsos = self.sudo().related_payslip_ids.filtered(lambda r: r.credit_note and r.state != 'cancel')
        if van_juntos:
            reembolsos -= van_juntos.sudo()
        return reembolsos.sorted('id')

    def _ne_exigir_que_ningun_reembolso_lo_anule(self, van_juntos=None):
        for recibo in self:
            reembolsos = recibo._ne_reembolsos_que_lo_protegen(van_juntos)
            if reembolsos:
                salida = reembolsos._ne_en_este_orden(_(
                    'decida sobre %s: si ese pago es real, consérvelo confirmado; si no, cancélelo (ya podrá volverlo a borrador o eliminarlo)', recibo._ne_recibos_con_id()))
                raise UserError(_('No se puede eliminar ni volver a borrador %(recibo)s de %(empleado)s: tiene el reembolso %(reembolsos)s. %(salida)s',
                                  recibo=recibo._ne_recibos_con_id(), empleado=recibo.employee_id.name, reembolsos=reembolsos._ne_recibos_con_id(), salida=salida))

    @api.ondelete(at_uninstall=False)
    def _ne_no_eliminar_lo_reembolsado(self):
        self._ne_exigir_que_ningun_reembolso_lo_anule(van_juntos=self)

    # ── cancelar y confirmar ─────────────────────────────────────────
    def _ne_exigir_cancelar_antes_su_reembolso(self, van_juntos):
        """``self``: recibos confirmados que se van a cancelar. Con un reembolso confirmado ligado que no vaya en la operación, se detiene."""
        for recibo in self._ne_solo_colombia().filtered(lambda r: not r.credit_note and not r.l10n_co_ne_is_adjustment):
            reembolsos = recibo.sudo().related_payslip_ids.filtered(lambda r: r.credit_note and r.state in _CONFIRMADOS) - van_juntos.sudo()
            if reembolsos:
                raise UserError(_(
                    'No se puede cancelar %(recibo)s de %(empleado)s: tiene el reembolso confirmado %(reembolsos)s, que quedaría restando solo. %(salida)s', recibo=recibo._ne_recibos_con_id(),
                    empleado=recibo.employee_id.name, reembolsos=reembolsos._ne_recibos_con_id(), salida=reembolsos._ne_en_este_orden(_('cancele %s', recibo._ne_recibos_con_id()))))

    def _ne_exigir_recibo_que_respalde(self):
        """``self``: reembolsos recién confirmados. Cada uno necesita estar ligado a un recibo confirmado (antes o en la misma operación), que no sea otro reembolso y que no tenga además otro reembolso confirmado."""
        for reembolso in self._ne_solo_colombia().sorted('id'):
            original = reembolso.sudo().origin_payslip_id
            if not original:
                motivo = _('no está ligado a ningún recibo (se hizo a mano): créelo desde el recibo que devuelve')
            elif original.credit_note:
                motivo = _('devuelve otro reembolso (%s)', original._ne_recibos_con_id())
            elif original.state not in _CONFIRMADOS:
                motivo = _('su recibo %s no está confirmado', original._ne_recibos_con_id())
            else:
                otros = original.related_payslip_ids.filtered(lambda r: r.credit_note and r.id != reembolso.id and r.state in _CONFIRMADOS)
                if not otros:
                    continue
                motivo = _('su recibo %(recibo)s ya tiene el reembolso %(otros)s', recibo=original._ne_recibos_con_id(), otros=otros._ne_recibos_con_id())
            raise UserError(_(
                'No se puede confirmar el reembolso %(reembolso)s de %(empleado)s (%(desde)s a %(hasta)s): %(motivo)s. Cancele este reembolso, o confirme primero el recibo que devuelve.',
                reembolso=reembolso._ne_recibos_con_id(), empleado=reembolso.employee_id.name, desde=reembolso.date_from, hasta=reembolso.date_to, motivo=motivo))

    # ── «Reintegro»: sin cuenta no se contabiliza a medias ───────────
    def _ne_validar_cuentas_reintegro(self):
        """Si la estructura contabiliza, cada línea de «Reintegro» necesita su cuenta en «Cuenta de débito» y la de crédito vacía (así el asiento cuadra con el devengado y con el descuento); si no, el nativo cuadraría
        en silencio contra la cuenta por defecto del diario."""
        for recibo in self._ne_solo_colombia():
            lineas = recibo.line_ids.filtered(
                lambda l: l.salary_rule_id.l10n_co_ne_dian_concept in ('Reintegro', 'ReintegroDed') and not float_is_zero(l.total, precision_digits=2))
            if not lineas or not recibo.struct_id.rule_ids.with_company(recibo.company_id).filtered(lambda r: r.account_debit or r.account_credit):
                continue
            malas = lineas.salary_rule_id.with_company(recibo.company_id).filtered(lambda r: not r.account_debit or r.account_credit)
            if malas:
                raise UserError(_(
                    'No se puede contabilizar %(recibo)s de %(empleado)s: ponga la cuenta de %(reglas)s (estructura «%(estructura)s», compañía «%(compania)s») en «Cuenta de débito» y deje vacía la de crédito, en '
                    'Nómina > Configuración > Nómina Colombia > Cuentas Contables. La cuenta depende de la causa del reintegro; en un descuento el asiento la acredita.', recibo=recibo._ne_recibos_con_id(),
                    empleado=recibo.employee_id.name, estructura=recibo.struct_id.name, compania=recibo.company_id.name, reglas=', '.join('«%s» (%s)' % (r.name, r.code) for r in malas)))

    # ── Q-129: «Corregir» no crea un recibo que pierda lo que tenía el original ──
    def _ne_lo_que_corregir_perderia(self):
        """El «Corregir» nativo crea el recibo nuevo sin estructura (toma la del tipo: la nómina general), sin las novedades, sin los ajustes y sin las líneas editadas. Devuelve qué de eso tiene este recibo (vacío: se puede
        corregir). Las novedades que Odoo vuelve a generar desde un ajuste salarial vigente en el periodo no cuentan. Los días trabajados editados a mano no se detectan."""
        self.ensure_one()
        perderia = []
        if self.struct_id != self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina'):
            perderia.append(_('la estructura «%s»', self.struct_id.name))
        se_regeneran = self.employee_id.salary_attachment_ids.filtered(
            lambda a: a.state == 'open' and a.date_start <= self.date_to and (not a.date_end or a.date_end >= self.date_from)).other_input_type_id
        novedades = self.input_line_ids.filtered(lambda e: e.input_type_id not in se_regeneran and not float_is_zero(e.amount, precision_digits=2))
        if novedades:
            perderia.append(_('las novedades %s', ', '.join('«%s»' % tipo.name for tipo in novedades.input_type_id)))
        if self.l10n_co_ajuste_ids:
            perderia.append(_('ajustes de la empresa'))
        if self.edited:
            perderia.append(_('líneas editadas a mano'))
        return perderia

    def _action_correct_payslips(self):
        """Q-129: se detiene antes de crear el recibo corregido (el error deshace también la devolución que el asistente hace primero)."""
        detalle = []
        for recibo in self._ne_solo_colombia():
            perderia = recibo._ne_lo_que_corregir_perderia()
            if perderia:
                detalle.append(_('%(recibo)s de %(empleado)s tiene %(que)s', recibo=recibo._ne_recibos_con_id(), empleado=recibo.employee_id.name, que='; '.join(perderia)))
        if detalle:
            raise UserError(_(
                'No se puede usar «Corregir»: Odoo crearía una nómina general sin lo que tenía el original. %(detalle)s. Cancele el recibo original (si figura pagado, quite primero el pago con su botón «Sin pagar») y haga uno '
                'nuevo con su estructura, sus novedades y sus ajustes. Este aviso no detecta los días trabajados editados a mano: revíselos también. %(permiso)s', detalle='. '.join(detalle), permiso=self._ne_aviso_permiso_contable()))
        return super()._action_correct_payslips()

    # ── los mensajes ─────────────────────────────────────────────────
    def _ne_recibos_con_id(self):
        return ', '.join('«%s» (id %s)' % (r._ne_referencia(), r.id) for r in self)

    def _ne_pasos_para_cancelar(self):
        """``self``: reembolsos que estorban. «Sin pagar» (botón nativo) solo si alguno figura pagado, porque un recibo pagado no tiene «Cancelar»."""
        pasos = []
        pagados = self.filtered(lambda r: r.state == 'paid')
        if pagados:
            pasos.append(_('quite el pago de %s con su botón «Sin pagar»', pagados._ne_recibos_con_id()))
        pasos.append(_('cancele %s con su botón «Cancelar» (administrador de nómina)', self._ne_recibos_con_id()))
        return pasos

    def _ne_aviso_permiso_contable(self):
        """Quién puede «Cancelar» según el asiento. ``hr_payroll_account`` lo reversa con ``sudo``, pero Contabilidad revisa al usuario real antes de volver a borrador un asiento publicado (N1 del 29-nov)."""
        return _('Si el asiento de un recibo que va a cancelar está publicado en un periodo sin bloquear, «Cancelar» exige además permiso de Contabilidad (rol «Contador»).')

    def _ne_en_este_orden(self, *despues, antes=()):
        """``self``: los reembolsos que estorban. La salida paso a paso, nombrándolos. ``antes``: pasos previos."""
        pasos = list(antes) + self._ne_pasos_para_cancelar()
        return _('En este orden: %(pasos)s %(permiso)s', pasos=' '.join('%s) %s.' % (numero, paso) for numero, paso in enumerate(pasos + list(despues), 1)), permiso=self._ne_aviso_permiso_contable())

    def _ne_salida_de_la_duda(self):
        """``self``: los reembolsos de la duda. Lo que sí la destraba: sin ellos confirmados no hay nada que emparejar, y quien sabe qué se pagó cancela lo demás. Nunca se pide eliminar."""
        return self._ne_en_este_orden(
            _('si un recibo de ese pago no se pagó o tenía un valor mal, cancélelo sin eliminarlo y, si hace falta, haga el que corresponda; deje confirmado el que sí se pagó'), _('genere o envíe el XML'))

    def _ne_duda_del_reembolso_ligado(self, reembolsos):
        """``self``: un recibo confirmado cuyos reembolsos confirmados ligados no son exactamente uno con sus líneas en contrario."""
        self.ensure_one()
        datos = {'recibo': self._ne_recibos_con_id(), 'empleado': self.employee_id.name, 'desde': self.date_from, 'hasta': self.date_to, 'reembolsos': reembolsos._ne_recibos_con_id(),
                 'salida': reembolsos._ne_salida_de_la_duda()}
        if len(reembolsos) > 1:
            return _('No se puede saber qué queda de %(recibo)s de %(empleado)s (%(desde)s a %(hasta)s): tiene más de un reembolso confirmado (%(reembolsos)s). %(salida)s', **datos)
        return _('No se puede saber qué anula el reembolso %(reembolsos)s de %(empleado)s (%(desde)s a %(hasta)s): sus líneas no son exactamente las contrarias de las de su recibo %(recibo)s. %(salida)s', **datos)

    def _ne_duda_sin_vinculo(self, reembolsos):
        """``self``: un recibo confirmado con reembolsos confirmados del mismo pago que no están ligados a ningún recibo."""
        self.ensure_one()
        return _(
            'No se puede saber si el reembolso %(reembolsos)s de %(empleado)s (%(desde)s a %(hasta)s) anula %(recibo)s: no está ligado a ningún recibo original (se hizo a mano o antes de Odoo 19). %(salida)s',
            reembolsos=reembolsos._ne_recibos_con_id(), empleado=self.employee_id.name, desde=self.date_from, hasta=self.date_to, recibo=self._ne_recibos_con_id(), salida=reembolsos._ne_salida_de_la_duda())

    def _ne_como_quitar_el_pago(self):
        """``self``: un recibo que figura pagado. Lo que hay que deshacer para que deje de figurarlo, según la fuente de la fecha de pago de la compañía."""
        self.ensure_one()
        fuente = self.company_id.l10n_co_ne_fuente_fecha_pago
        quitar = []
        if self.state == 'paid':
            quitar.append(_('pulse «Sin pagar» en %s', self._ne_recibos_con_id()))
        if fuente == 'contabilidad' and self._ne_fechas_pagos_contables():
            quitar.append(_('en Contabilidad, rompa la conciliación del pago con la línea del neto de su asiento'))
        elif fuente == 'recibo' and self.state == 'validated':
            quitar.append(_('borre la fecha de pago del recibo («Fecha de pago»)'))
        if not quitar:          # neto 0 con fecha registrada a mano
            quitar.append(_('quite la fecha de pago registrada en el recibo'))
        return _(' y ').join(quitar)

    def _ne_reembolso_que_lo_anularia(self):
        """El reembolso confirmado de este recibo si es exactamente uno con sus líneas en contrario (anula el recibo en cuanto no figure pagado); vacío si no tiene o los que tiene no lo anulan."""
        self.ensure_one()
        recibo = self.sudo()
        reembolsos = recibo.related_payslip_ids.filtered(lambda r: r.credit_note and r.state in _CONFIRMADOS)
        if len(reembolsos) == 1 and reembolsos._ne_huella_de_lineas(-1) == recibo._ne_huella_de_lineas():
            return reembolsos
        return reembolsos.browse()

    def _ne_pasos_para_liberar(self):
        """``self``: recibos que ocupan un periodo que otro vuelve a ocupar. Los pasos para que dejen de ocuparlo, sin pedir ninguno que el módulo niegue (con un reembolso confirmado el recibo no se cancela):

        sin reembolso confirmado se cancela (si figura pagado, antes se quita el pago); con su reembolso exacto solo ocupa porque figura pagado y basta quitar el pago; con reembolsos que no lo anulan, primero se
        cancelan ellos y, mientras tanto, deja de figurar pagado el recibo ya devuelto que cruce su periodo (si no, tampoco se cancelan)."""
        pasos = []
        for recibo in self:
            reembolsos = recibo.sudo().related_payslip_ids.filtered(lambda r: r.credit_note and r.state in _CONFIRMADOS).sorted('id')
            exacto = recibo._ne_reembolso_que_lo_anularia()
            if exacto:
                pasos.append(_(
                    'quite el pago de %(recibo)s (%(quitar)s) sin cancelarlo: con su reembolso %(reembolso)s queda anulado y deja de ocupar el periodo (si ese pago era real, regístrelo de nuevo solo cuando no quede otro '
                    'recibo confirmado en ese periodo)', recibo=recibo._ne_recibos_con_id(), quitar=recibo._ne_como_quitar_el_pago(), reembolso=exacto._ne_recibos_con_id()))
                continue
            por_ahora = self.browse()
            if reembolsos:
                por_ahora = (recibo._ne_que_ocupan_su_periodo() - self.sudo()).filtered(lambda r: r._ne_reembolso_que_lo_anularia())
                for otro in por_ahora:
                    pasos.append(_('quite por ahora el pago de %(otro)s (%(quitar)s): mientras figure pagado no se cancela el reembolso de %(recibo)s', otro=otro._ne_recibos_con_id(), quitar=otro._ne_como_quitar_el_pago(),
                                   recibo=recibo._ne_recibos_con_id()))
                pasos += reembolsos._ne_pasos_para_cancelar()
            if recibo._ne_figura_pagado():
                pasos.append(_('quite el pago de %(recibo)s (%(quitar)s) y cancélelo con su botón «Cancelar» (administrador de nómina)', recibo=recibo._ne_recibos_con_id(), quitar=recibo._ne_como_quitar_el_pago()))
            else:
                pasos.append(_('cancele %s con su botón «Cancelar» (administrador de nómina)', recibo._ne_recibos_con_id()))
            for otro in por_ahora:
                pasos.append(_('si el pago de %s era real, regístrelo de nuevo', otro._ne_recibos_con_id()))
        return pasos

    def _ne_salidas_del_pago(self, reembolsos, antes=()):
        """``self``: un recibo con reembolso que figura pagado. Las dos salidas: no se pagó (quitar el pago: el reembolso se queda) o sí se pagó (la devolución va como «Reintegro»). Si otro recibo ya ocupa su
        periodo, en la segunda salida va primero ese. ``antes``: otros pasos previos."""
        self.ensure_one()
        otros = self._ne_que_ocupan_su_periodo()
        previos = list(antes) + otros._ne_pasos_para_liberar()
        devolucion = _('registre la devolución como «Reintegro» (descuento, con orden escrita del trabajador) en el siguiente recibo')
        if previos:
            devolucion = _('%s; lo que le falte por pagar va como salario en un recibo posterior', devolucion)
        quitar = self._ne_como_quitar_el_pago()
        if otros:
            quitar = _('%(quitar)s (%(otros)s y el reembolso se quedan como están)', quitar=quitar, otros=otros._ne_recibos_con_id())
        return _(
            'Si NO se pagó: %(quitar)s. Si SÍ se pagó y el trabajador devuelve el dinero, el pago se reporta y la devolución va aparte. %(devolver)s',
            quitar=quitar, devolver=reembolsos._ne_en_este_orden(devolucion, _('genere o envíe el XML'), antes=previos))

    def _ne_freno_por_pagado(self, reembolso):
        """``self``: un recibo con su reembolso confirmado que figura pagado."""
        self.ensure_one()
        return _(
            'El recibo %(recibo)s de %(empleado)s (%(desde)s a %(hasta)s) tiene el reembolso %(reembolso)s confirmado, pero figura pagado: no se saca del XML ni se envía. %(salidas)s',
            recibo=self._ne_recibos_con_id(), empleado=self.employee_id.name, desde=self.date_from, hasta=self.date_to, reembolso=reembolso._ne_recibos_con_id(), salidas=self._ne_salidas_del_pago(reembolso))
