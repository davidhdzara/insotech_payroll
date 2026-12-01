# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Prima de servicios cuando cambia el sueldo fijo (decisión de David, 30-nov-2026): la parte fija de la base es el promedio proporcional por tramos, cada tramo (sueldo y su auxilio de transporte) pesado por sus
días. Vale para la prima de junio, la de diciembre y la prima de la liquidación. El CST art. 306 no fija la base.

El sueldo de cada día sale de la nómina general confirmada que lo cubre (``CO_BASICO``: valor día por el mes comercial), como en las cesantías. Un día sin nómina lleva el sueldo de la VERSIÓN del contrato en vigor ese día; en
los meses anteriores al que se liquida, la novedad «Sueldo fijo promedio de los días sin nómina», si se digitó, manda sobre la versión. Si ningún dato cubre el día (ni nómina, ni novedad, ni versión), lleva el vigente y el recibo avisa.

Porte a v19 (v18 .369): el contrato es la versión (``hr.version``). El sueldo vigente es el de la versión del mismo contrato en vigor al FIN de la ventana (el recibo toma la del inicio del periodo). NO ejecutado en Odoo."""

from datetime import timedelta

from odoo import api, models, _
from odoo.exceptions import UserError
from odoo.tools import float_round
from odoo.tools.misc import format_amount, format_date

_CONFIRMADOS = ('validated', 'paid')
_NOVEDAD_SUELDO_EXTERNO = 'CO_PRIMA_SUELDO_EXT'
_TOLERANCIA = 1.0          # la misma de las cesantías: el valor día guardado por el mes comercial no da el sueldo exacto


class HrPayslipPrimaTramos(models.Model):
    _inherit = 'hr.payslip'

    def _ne_aplica_prima_fija(self):
        """Recibo de prima o liquidación de un contrato que causa prima, sin salario integral ni apoyo de aprendiz."""
        self.ensure_one()
        if not (self.version_id and self.version_id.sudo().contract_date_start and self.date_from and self.date_to and not self.credit_note and self._ne_solo_colombia()):
            return False
        prima = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_prima')
        if self.struct_id != prima and not self._ne_es_liquidacion():
            return False
        return bool(not self.version_id.sudo().l10n_co_ne_integral_salary and self._ne_regimen_cotizante()['causa_prestaciones'] and not self._ne_es_aprendiz_validado())

    def _ne_ventana_prima_fija(self):
        """``(inicio, fin, fecha de los parámetros del sueldo vigente)``: el semestre (o desde el ingreso); en la liquidación, hasta el retiro."""
        self.ensure_one()
        if not self._ne_es_liquidacion():
            inicio, fin = self._ne_ventana_prima()
            return inicio, fin, self.date_from
        fin = self.date_to
        return max(self.version_id.sudo().contract_date_start, fin.replace(month=1 if fin.month <= 6 else 7, day=1)), fin, self.date_to

    def _ne_prima_version_del_dia(self, dia):
        """La versión del MISMO contrato en vigor el ``dia`` (con ``sudo``); vacía si ninguna lo cubre."""
        self.ensure_one()
        propia = self.version_id.sudo()
        del_contrato = propia.employee_id.version_ids.filtered(lambda v: v.contract_date_start == propia.contract_date_start and v.date_version <= dia)
        return del_contrato.sorted('date_version')[-1:]

    def _ne_prima_version_vigente(self, fin):
        """La versión del contrato en vigor a ``fin``; sin ninguna que lo cubra, la del recibo."""
        self.ensure_one()
        return self._ne_prima_version_del_dia(fin) or self.version_id.sudo()

    def _ne_prima_auxilio(self, sueldo, fecha):
        self.ensure_one()
        tope = self._rule_parameter('l10n_co_smmlv', fecha) * self._rule_parameter('l10n_co_aux_transporte_tope_smmlv', fecha)
        if sueldo <= tope and self._ne_regimen_cotizante()['paga_auxilio_transporte']:
            return self._rule_parameter('l10n_co_aux_transporte', fecha)
        return 0.0

    def _ne_prima_sueldos_confirmados(self, inicio, fin):
        """``[(desde, hasta, sueldo o None, recibo)]`` de las nóminas confirmadas que cruzan la ventana, en orden. ``None``: el recibo no pagó sueldo (p. ej. un mes de vacaciones o de incapacidad). Con un ajuste manual
        del sueldo cuenta el importe que sugirió el cálculo: corregir el pago de un recibo no es cambiar de sueldo. El sueldo se reconstruye al peso: el valor día guardado viene redondeado y, por el mes comercial, deja
        residuos de centavos (2.000.000 ÷ 30 = 66.666,67; × 30 = 2.000.000,10) que no son sueldo."""
        self.ensure_one()
        general = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        recibos = self.sudo().search([
            ('employee_id', '=', self.employee_id.id), ('version_id.contract_date_start', '=', self.version_id.sudo().contract_date_start), ('company_id', '=', self.company_id.id), ('struct_id', '=', general.id), ('state', 'in', _CONFIRMADOS),
            ('credit_note', '=', False), ('l10n_co_ne_is_adjustment', '=', False), ('date_to', '>=', inicio), ('date_from', '<=', fin), ('id', 'not in', self.ids)],
            order='date_from, date_to, id')
        recibos = recibos.filtered(lambda r: not r._ne_liq_reembolsado())
        dias_mes = self._rule_parameter('l10n_co_dias_mes_comercial', self._ne_fecha_parametros())
        resultado = []
        for recibo in recibos:
            basico = recibo.line_ids.filtered(lambda l: l.code == 'CO_BASICO' and l.quantity and l.amount)[:1]
            ajuste = recibo.l10n_co_ajuste_ids.filtered(lambda a: a.salary_rule_id.code == 'CO_BASICO' and a.con_sugerido and a.sugerido_amount)[:1]
            valor_dia = ajuste.sugerido_amount if ajuste else basico.amount
            resultado.append((max(recibo.date_from, inicio), min(recibo.date_to, fin), float_round(valor_dia * dias_mes, precision_digits=0) if valor_dia else None, recibo))
        return resultado

    def _ne_prima_sueldo_externo(self):
        self.ensure_one()
        entradas = self.input_line_ids.filtered(lambda e: e.code == _NOVEDAD_SUELDO_EXTERNO)
        if not entradas:
            return None
        if any(e.amount <= 0 for e in entradas) or len(entradas) > 1:
            raise UserError(_('La novedad «%(novedad)s» de %(empleado)s va una sola vez y con un valor mayor que cero: es el sueldo mensual promedio de esos días.',
                              novedad=entradas[0].input_type_id.name, empleado=self.employee_id.name))
        return entradas.amount

    def _ne_prima_fija(self):
        """La parte fija de la base de la prima con su detalle: ``{aplica, cambia, base, vigente, externo, sin_nomina: [meses], tramos: [{desde, hasta, sueldo, auxilio, dias}]}``. ``cambia``: algún tramo difiere del
        sueldo vigente o de su auxilio; si no, la regla usa la base de siempre."""
        self.ensure_one()
        nada = {'aplica': False, 'cambia': False, 'base': 0.0, 'vigente': 0.0, 'externo': None, 'sin_nomina': [], 'tramos': []}
        if not self._ne_aplica_prima_fija():
            return nada
        inicio, fin, fecha_vigente = self._ne_ventana_prima_fija()
        if inicio > fin:
            return nada
        vigente = self._ne_salario(self._ne_prima_version_vigente(fin))
        auxilio_vigente = self._ne_prima_auxilio(vigente, fecha_vigente)
        recibos = self._ne_prima_sueldos_confirmados(inicio, fin)
        externo = self._ne_prima_sueldo_externo()
        conocidos = [sueldo for _desde, _hasta, sueldo, _recibo in recibos if sueldo is not None]
        mes_que_se_liquida = fin.replace(day=1)
        dias, anterior, sin_nomina = [], None, []          # [(día, sueldo, fecha de parámetros)]
        dia = inicio
        while dia <= fin:
            cubre = [tramo for tramo in recibos if tramo[0] <= dia <= tramo[1]]
            if cubre:
                sueldo = next((t[2] for t in cubre if t[2] is not None), None)
                if sueldo is None:          # sin sueldo en ese recibo: el tramo anterior conocido o, si no hay, el siguiente
                    sueldo = anterior if anterior is not None else (conocidos[0] if conocidos else vigente)
                fecha = cubre[0][3].date_from
                anterior = sueldo
            elif dia < mes_que_se_liquida and externo is not None:
                sueldo, fecha = externo, dia
            else:
                version = self._ne_prima_version_del_dia(dia)
                if version:
                    sueldo = self._ne_salario(version)
                    fecha = dia if dia < mes_que_se_liquida else fecha_vigente
                else:
                    sueldo, fecha = vigente, dia if dia < mes_que_se_liquida else fecha_vigente
                    if dia < mes_que_se_liquida and dia.replace(day=1) not in sin_nomina:
                        sin_nomina.append(dia.replace(day=1))
            if abs(sueldo - vigente) <= _TOLERANCIA:
                sueldo = vigente
            dias.append((dia, sueldo, fecha))
            dia += timedelta(days=1)
        tramos = []
        for dia, sueldo, fecha in dias:
            auxilio = self._ne_prima_auxilio(sueldo, fecha)
            ultimo = tramos[-1] if tramos else None
            if ultimo and abs(ultimo['sueldo'] - sueldo) <= _TOLERANCIA and ultimo['auxilio'] == auxilio:
                ultimo['hasta'] = dia
            else:
                tramos.append({'desde': dia, 'hasta': dia, 'sueldo': sueldo, 'auxilio': auxilio})
        for tramo in tramos:
            tramo['dias'] = self._ne_dias_prestacion(tramo['desde'], tramo['hasta'])          # la misma cuenta de los días de la prima
        total = sum(t['dias'] for t in tramos)
        # v19: la regla trae el sueldo de la versión del recibo (la del inicio del periodo); si el vigente al final es otro, la base también sale de aquí.
        cambia = bool(total) and (vigente != self._ne_salario() or any(t['sueldo'] != vigente or t['auxilio'] != auxilio_vigente for t in tramos))
        base = sum((t['sueldo'] + t['auxilio']) * t['dias'] for t in tramos) / total if cambia else vigente + auxilio_vigente
        return {'aplica': True, 'cambia': cambia, 'base': base, 'vigente': vigente, 'externo': externo, 'sin_nomina': sin_nomina, 'tramos': tramos}

    def _ne_prima_base_fija(self, base_vigente):
        """Para ``CO_PRIMA_BASE`` y ``CO_LIQ_PRIMA``: ``base_vigente`` (sueldo del contrato más su auxilio) o, si cambió en la ventana, el promedio proporcional por tramos."""
        self.ensure_one()
        detalle = self._ne_prima_fija()
        return detalle['base'] if detalle['cambia'] else base_vigente

    def _ne_prima_tramos_huella(self):
        """Los tramos que la prima lee de otros recibos; ``None`` (sin cambio de sueldo) no cambia la huella."""
        self.ensure_one()
        detalle = self._ne_prima_fija()
        if not detalle['cambia']:
            return None
        return [[str(t['desde']), str(t['hasta']), round(t['sueldo'], 2), round(t['auxilio'], 2), t['dias']] for t in detalle['tramos']]

    def _ne_textos_prima_fija(self):
        """Avisos del recibo: rebaja de sueldo en la ventana (la prima no toma el último sueldo) y meses sin ningún dato (ni nómina, ni novedad, ni versión) pesados con el vigente."""
        self.ensure_one()
        detalle = self._ne_prima_fija()
        if not detalle['aplica']:
            return []

        def pesos(valor):
            return format_amount(self.env, valor, self.currency_id)
        textos = []
        mayores = sorted({t['sueldo'] for t in detalle['tramos'] if t['sueldo'] > detalle['vigente'] + _TOLERANCIA})
        if mayores:
            textos.append(_('A %(empleado)s le bajó el sueldo en el periodo de la prima (antes %(antes)s, vigente %(vigente)s): la base fija es el promedio proporcional por días de cada sueldo, %(base)s con auxilio, no el último sueldo.',
                            empleado=self.employee_id.name, antes=', '.join(pesos(v) for v in mayores), vigente=pesos(detalle['vigente']), base=pesos(detalle['base'])))
        if detalle['sin_nomina'] and detalle['externo'] is None:
            textos.append(_('No hay nóminas confirmadas ni registro del contrato de %(empleado)s en %(meses)s: la prima toma el sueldo vigente en esos días. Si era otro, digite la novedad «Sueldo fijo promedio de los días sin nómina (prima)» y recalcule.',
                            empleado=self.employee_id.name, meses=', '.join(format_date(self.env, mes, date_format='MMMM yyyy') for mes in detalle['sin_nomina'])))
        return textos
