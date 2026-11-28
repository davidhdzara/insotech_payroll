# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.

"""H-F5-11: la novedad «Libranzas» (``CO_LIBRANZAS``) se ofrecía en los recibos y ninguna regla del módulo la lee, así que no descontaba nada. Se archiva en las bases existentes (el dato es ``noupdate``).
Si la empresa tiene una regla propia activa que sí la lee, se deja como está. Idempotente; corre una sola vez, al pasar la base a 19.0.1.0.1."""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    tipo = env.ref('l10n_co_nomina_electronica.input_co_libranzas', raise_if_not_found=False)
    if not tipo or not tipo.active:
        return
    if env['hr.salary.rule'].search([])._ne_alguna_lee_la_novedad(tipo.code):
        _logger.warning('H-F5-11 (19.0.1.0.1): una regla salarial propia lee la novedad «Libranzas» (%s): no se archiva.', tipo.code)
        return
    usos = env['hr.payslip.input'].search_count([('input_type_id', '=', tipo.id), ('amount', '!=', 0)])
    tipo.active = False
    _logger.info('H-F5-11 (19.0.1.0.1): novedad «Libranzas» archivada; %d entradas de recibos la traen con valor (se conservan; un recibo sin confirmar que la tenga pide quitarla).', usos)
