# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-114: al instalar el módulo, las compañías colombianas que ya existen reciben sus secuencias (las propias y las de pruebas HNE y HNA). Solo crea lo que falta; no cambia secuencias existentes."""


def post_init_hook(env):
    companias = env['res.company'].with_context(active_test=False).search([])
    companias._ne_asegurar_secuencias()
    companias._ne_asegurar_secuencias_de_pruebas()
