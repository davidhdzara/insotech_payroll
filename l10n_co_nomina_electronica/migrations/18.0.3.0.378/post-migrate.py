# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.

"""Q-114: la habilitación numera aparte. A cada compañía colombiana existente se le crean las secuencias que le falten, también las de pruebas (HNE y HNA, sin relleno). Las secuencias de producción (nómina y
ajuste) quedan sin relleno solo en las compañías que nunca enviaron nada a la DIAN en producción; a la que ya envió no se le cambia ninguna secuencia. No cambia «Siguiente número», prefijos ni plantillas, ni corrige
números. Idempotente."""

from odoo import SUPERUSER_ID, api

from odoo.addons.l10n_co_nomina_electronica.hooks import post_init_hook


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    post_init_hook(env)
    env['res.company'].with_context(active_test=False).search([])._ne_quitar_relleno_sin_enviar()
