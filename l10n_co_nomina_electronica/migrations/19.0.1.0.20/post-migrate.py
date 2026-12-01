# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.

"""Q-114: una base instalada sin las secuencias de alguna compañía colombiana (el módulo no las creaba al instalarse sobre compañías existentes) las recibe al actualizar. Solo crea lo que falta; idempotente."""

from odoo import SUPERUSER_ID, api

from odoo.addons.l10n_co_nomina_electronica.hooks import post_init_hook


def migrate(cr, version):
    post_init_hook(api.Environment(cr, SUPERUSER_ID, {}))
