# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.

"""Q-114: la habilitación numera aparte. A cada compañía colombiana existente se le crean sus secuencias de pruebas (HNE y HNA), sin relleno. Ninguna secuencia existente cambia (ni su relleno ni su
«Siguiente número»), ni se corrigen números. Idempotente; corre una sola vez, al pasar la base a 19.0.1.0.3."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['res.company'].with_context(active_test=False).search([])._ne_asegurar_secuencias_de_pruebas()
