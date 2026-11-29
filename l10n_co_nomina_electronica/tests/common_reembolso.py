# -*- coding: utf-8 -*-
"""Ayudas compartidas de las pruebas de reembolsos (no es un archivo de pruebas: no empieza por test_)."""

from .common_version import confirmar_a_mano


def linea(env, recibo, valor):
    """Una línea de sueldo por ``valor``, sin pasar por las reglas."""
    regla = env.ref('l10n_co_nomina_electronica.hr_salary_rule_co_basico')
    env['hr.payslip.line'].create({
        'slip_id': recibo.id, 'salary_rule_id': regla.id, 'code': regla.code, 'name': regla.name, 'version_id': recibo.version_id.id, 'employee_id': recibo.employee_id.id,
        'sequence': 1, 'quantity': 1.0, 'rate': 100.0, 'amount': valor, 'total': valor})


def quitar_el_pago(recibo):
    if recibo.state == 'paid':
        recibo.action_payslip_unpaid()
    recibo.paid_date = False


def reembolsos_de(recibo):
    return recibo.env['hr.payslip'].search([('origin_payslip_id', '=', recibo.id), ('credit_note', '=', True)])


def reembolsar(recibo, confirmar=True, quitar_pago=True):
    """El reembolso como lo hace Odoo (``refund_sheet``: copia el recibo, niega sus líneas y lo liga). ``quitar_pago``: solo lo NO pagado se excluye del XML; uno pagado detiene."""
    if quitar_pago:
        quitar_el_pago(recibo)
    antes = reembolsos_de(recibo)
    recibo.refund_sheet()
    reembolso = reembolsos_de(recibo) - antes
    reembolso.ensure_one()
    if confirmar:
        confirmar_a_mano(reembolso)
    return reembolso


def otro_recibo(base, valor, **vals):
    """Un recibo nuevo (creado ahora) del mismo pago que ``base``, con una línea por ``valor``, pagado en la fecha de pago de ``base``."""
    datos = {'name': 'Recibo nuevo', 'employee_id': base.employee_id.id, 'version_id': base.version_id.id, 'company_id': base.company_id.id, 'struct_id': base.struct_id.id,
             'date_from': base.date_from, 'date_to': base.date_to}
    datos.update(vals)
    fecha = datos.pop('paid_date', base.paid_date)
    recibo = base.env['hr.payslip'].create(datos)
    linea(base.env, recibo, valor)
    confirmar_a_mano(recibo, 'paid', paid_date=fecha)
    return recibo
