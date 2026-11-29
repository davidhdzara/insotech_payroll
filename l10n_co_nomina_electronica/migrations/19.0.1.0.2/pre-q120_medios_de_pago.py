# -*- coding: utf-8 -*-
"""Q-120: los códigos de medio de pago pasan a los del Anexo Técnico V1.0, tabla 5.3.3.2: «1» (que en el anexo es «Instrumento no definido» y aquí se ofrecía como transferencia bancaria) a «47» Transferencia
Débito Bancaria, y «2» («Crédito ACH», ofrecido como cheque) a «20» Cheque. Antes de cargar el módulo (si no, la actualización borraría los valores que ya no están en la lista). No toca documentos ni XML."""

import logging

_logger = logging.getLogger(__name__)

_NUEVOS = {'1': '47', '2': '20'}


def migrate(cr, version):
    for viejo, nuevo in _NUEVOS.items():
        for tabla in ('res_company', 'hr_employee'):
            cr.execute('SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = %s', (tabla, 'l10n_co_ne_payment_method'))
            if not cr.fetchone():
                continue
            cr.execute('UPDATE %s SET l10n_co_ne_payment_method = %%s WHERE l10n_co_ne_payment_method = %%s' % tabla, (nuevo, viejo))
            if cr.rowcount:
                _logger.warning('Q-120: %s registro(s) de %s pasan del medio de pago %s al %s.', cr.rowcount, tabla, viejo, nuevo)
        cr.execute("""UPDATE ir_default SET json_value = %s WHERE json_value = %s AND field_id IN (
                          SELECT id FROM ir_model_fields WHERE name = 'l10n_co_ne_payment_method' AND model IN ('res.company', 'hr.employee'))""",
                   ('"%s"' % nuevo, '"%s"' % viejo))
