# -*- coding: utf-8 -*-
"""Q-44: las compañías que quedaron en producción con el proceso de certificación activo (oculto en Ajustes) lo apagan. Idempotente."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    mixtas = env['res.company'].with_context(active_test=False).search([('l10n_co_ne_environment', '=', '1'), ('l10n_co_ne_certification_process', '=', True)])
    mixtas.write({'l10n_co_ne_certification_process': False})
