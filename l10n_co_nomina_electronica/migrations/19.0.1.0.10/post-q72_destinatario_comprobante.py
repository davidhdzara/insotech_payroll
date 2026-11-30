# -*- coding: utf-8 -*-
"""Q-72 (v19): la plantilla del comprobante de pago es ``noupdate``: en una base que ya la tiene, la actualización no le quita «Destinatarios predeterminados», que descarta «partner_to» y deja el correo sin
destinatario. Se corrige solo ese dato y solo si la plantilla conserva su destinatario en «partner_to»."""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    plantilla = env.ref('l10n_co_nomina_electronica.mail_template_comprobante_co', raise_if_not_found=False)
    if plantilla and plantilla.use_default_to and plantilla.partner_to:
        plantilla.use_default_to = False
        _logger.info('Q-72: la plantilla del comprobante de pago (id %s) queda sin «Destinatarios predeterminados».', plantilla.id)
