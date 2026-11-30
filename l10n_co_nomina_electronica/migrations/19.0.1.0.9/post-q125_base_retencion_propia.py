# -*- coding: utf-8 -*-
"""Q-125 y Q-127: el valor sembrado de ``l10n_co_retefuente_base_mes`` cambia con la actualización; un valor propio de la empresa manda y no se toca. Se avisa en el log si aún deja las cesantías en la
liquidación, excluye el auxilio de alimentación o no excluye la indemnización de la liquidación (que ya se retiene aparte)."""

import ast
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    parametro = env.ref('l10n_co_nomina_electronica.rule_parameter_retefuente_base_mes', raise_if_not_found=False)
    sembrado = env.ref('l10n_co_nomina_electronica.rule_parameter_retefuente_base_mes_2023', raise_if_not_found=False)
    if not parametro:
        return
    valores = env['hr.rule.parameter.value'].search([('rule_parameter_id', '=', parametro.id)])
    for valor in valores - sembrado if sembrado else valores:
        try:
            datos = ast.literal_eval(valor.parameter_value)
            avisos = []
            if {'CO_LIQ_CESANTIAS', 'CO_LIQ_INT_CES'} & set(datos['reglas_adicionales_liquidacion']):
                avisos.append('deja las cesantías o sus intereses en la base de la liquidación (DUR 1625/2016 art. 1.2.4.1.11)')
            if 'CO_AUX_ALIM' in datos['reglas_excluidas']:
                avisos.append('excluye el auxilio de alimentación')
            if 'CO_LIQ_INDEMNIZACION' not in datos['reglas_excluidas']:
                avisos.append('no excluye CO_LIQ_INDEMNIZACION, que se retiene aparte (el cálculo de una liquidación con indemnización se detendrá)')
        except (ValueError, SyntaxError, KeyError, TypeError):
            avisos = ['no se pudo leer']
        if avisos:
            _logger.warning('l10n_co_retefuente_base_mes, valor propio vigente desde %s: %s. Revíselo en Nómina > Configuración > Parámetros de reglas salariales.', valor.date_from, '; '.join(avisos))
