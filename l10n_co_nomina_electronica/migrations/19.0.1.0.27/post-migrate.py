# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.

"""La novedad y la regla «Intereses sobre Cesantías» (``CO_INT_CES``) pasan a ser las del AÑO EN CURSO (el recibo anual y la liquidación las restan; las de años anteriores tienen su propia novedad). El tipo de
novedad es ``noupdate`` y el nombre traducido de ambos no se actualiza solo: se renombran en cada idioma instalado, solo donde conservan el nombre de fábrica. Idempotente."""

from odoo import SUPERUSER_ID, api

_NUEVO = 'Intereses sobre cesantías del año en curso'
_DE_FABRICA = ('Intereses sobre Cesantías',)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    idiomas = ['en_US'] + [codigo for codigo, _nombre in env['res.lang'].get_installed() if codigo != 'en_US']
    for xmlid in ('input_co_int_ces', 'hr_salary_rule_co_int_cesantias'):
        registro = env.ref('l10n_co_nomina_electronica.%s' % xmlid, raise_if_not_found=False)
        if not registro:
            continue
        for idioma in idiomas:
            if registro.with_context(lang=idioma).name in _DE_FABRICA:
                registro.with_context(lang=idioma).name = _NUEVO
