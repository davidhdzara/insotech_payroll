# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.

"""Q-114: la habilitación numera aparte. A cada compañía colombiana existente se le crean sus secuencias de pruebas (HNE y HNA), sin relleno, y sus secuencias de producción (nómina y ajuste) con las que nada
salió a la DIAN en producción quedan sin relleno (D2); donde ya viajó un número no se toca. No cambia «Siguiente número», prefijos ni plantillas, ni corrige números. Idempotente; corre una sola vez, al pasar
la base a 19.0.1.0.3."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    companias = env['res.company'].with_context(active_test=False).search([])
    companias._ne_asegurar_secuencias_de_pruebas()
    companias._ne_quitar_relleno_sin_enviar()
