# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Documento mensual de nómina electrónica por empleado (doc 53 §3, §16.2, §18.6, §20).

Etapa 1b: SOLO el modelo, la relación con el recibo, las reglas multiempresa y la migración de lo ya
transmitido (``legacy``, 1:1). Todavía no genera XML ni envía (etapas 3 y 4): no hereda el mixin del ciclo
DIAN; sus campos de estado son ``etapa`` + ``state`` calculado del último intento (patrón de ``account.move`` +
``l10n_co_dian.document``)."""

import base64
import hashlib
import logging
from datetime import datetime as _dt, time, timedelta

import pytz

from markupsafe import Markup

from odoo import _, api, fields, models, modules
from odoo.exceptions import AccessError, UserError, ValidationError

from ..services import (
    cune as cune_service, dian_message, dian_respuesta, dian_utils, documento_merge, documento_segmentos, ne_xml_utils,
    nomina_xml_builder, nota_ajuste, representacion_grafica, soap_client, xml_signer)
from ..services.soap_client import _parse_response

_logger = logging.getLogger(__name__)

# Mapa del estado del recibo (ciclo DIAN de hoy) al documento legacy: (etapa, estado del intento o None).
# 'generated' (XML con número, sin enviar) queda como etapa 'ready' con su CUNE/número/XML; 'uncertain'
# conserva un intento pendiente y la marca ``incierto``; 'eliminated' conserva un intento aceptado y ``eliminado``.
_MAPA_ESTADO_LEGACY = {
    'draft': ('draft', None),
    'generated': ('ready', None),
    'demo': ('ready', None),          # Q-44: validado en demo, sin envío
    'sent': ('draft', 'invoice_pending'),
    'uncertain': ('draft', 'invoice_pending'),
    'accepted': ('draft', 'invoice_accepted'),
    'rejected': ('draft', 'invoice_rejected'),
    'eliminated': ('draft', 'invoice_accepted'),
}
_OPERACIONES_ENVIO = ('send_sync', 'send_test_set')

# Veredicto neutral del servicio (dian_respuesta) -> estado del intento del documento (doc 53 §23.13). Un fallo de
# transporte NUNCA es rechazo.
_ESTADO_INTENTO_POR_VEREDICTO = {
    dian_respuesta.ACEPTADO: 'invoice_accepted',
    dian_respuesta.RECHAZADO: 'invoice_rejected',
    dian_respuesta.PENDIENTE: 'invoice_pending',
    dian_respuesta.ERROR_TRANSPORTE: 'invoice_sending_failed',
    # H-DIAN-03: ninguno es un veredicto sobre el documento: nunca rechazo.
    dian_respuesta.YA_PROCESADO: 'invoice_pending',
    dian_respuesta.NO_CONOCIDO: 'invoice_pending',
}


class L10nCoNeDocumento(models.Model):
    _name = 'l10n.co.ne.documento'
    _description = 'Documento mensual de nómina electrónica'
    _inherit = ['mail.thread']
    _order = 'period desc, employee_id, id desc'
    _check_company_auto = True

    name = fields.Char(string='Documento', compute='_compute_name', store=True)
    company_id = fields.Many2one('res.company', string='Compañía', required=True, index=True,
                                 default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    employee_id = fields.Many2one('hr.employee', string='Empleado', required=True, index=True,
                                  check_company=True, ondelete='restrict')
    contract_id = fields.Many2one('hr.contract', string='Contrato', check_company=True, ondelete='restrict',
                                  help='Contrato vigente en el mes (ingreso/retiro, tipo de contrato).')
    period = fields.Date(string='Mes', required=True, index=True,
                         help='Primer día del mes del documento (mes de la primera fecha de pago de sus recibos).')
    segmento = fields.Integer(
        string='Segmento del mes', default=1, required=True, copy=False,
        help='H-F3-04 (opción A del doc 95): si el tipo de trabajador cambia dentro del mes y la compañía activó la separación del mes, el mes tiene un documento por cada tramo consecutivo; este es el número del '
             'tramo (1, 2, 3...). Sin cambio de tipo, o con la separación apagada, es siempre 1. La nota de ajuste hereda el de su documento original.')
    novedad_de_id = fields.Many2one(
        'l10n.co.ne.documento', string='Novedad de', copy=False, ondelete='restrict', check_company=True,
        help='El documento del tramo anterior del mes: el XML de este documento lleva Novedad = true con su CUNE (Anexo Técnico NIE199 y NIE204). Solo del segundo tramo en adelante.')
    payslip_ids = fields.One2many('hr.payslip', 'l10n_co_ne_documento_id', string='Recibos incluidos', check_company=True)       # H-F2-03 (C5)
    recibo_xml_ids = fields.Many2many('hr.payslip', string='Recibos del XML', compute='_compute_recibo_xml_ids',
                                      help='Recibos con los que se arma el XML: los propios y, en una nota de ajuste, '
                                           'los de la cadena de documentos (doc 53 §23.16, D-1).')

    xml_recibo_ids = fields.Many2many(
        'hr.payslip', 'l10n_co_ne_documento_xml_recibo_rel', 'documento_id', 'payslip_id', string='Recibos del XML generado', copy=False, readonly=True, check_company=True,
        help='Q-111: los recibos con los que se armó el último XML generado; cada envío guarda los de su CUNE. Vacío si el XML se generó antes de la versión 18.0.3.0.347.')

    etapa = fields.Selection([('draft', 'Borrador'), ('ready', 'Listo')], string='Etapa', default='draft',
                             required=True, copy=False,
                             help='Preparación previa al envío: Borrador (composición editable) y Listo (validado).')
    incierto = fields.Boolean(string='Envío incierto', copy=False,
                              help='No hubo acuse ni veredicto pasado el tiempo configurado; requiere conciliación y '
                                   'sale del cron de reconsulta.')
    eliminado = fields.Boolean(string='Eliminado por nota de ajuste', copy=False)
    eliminado_por_id = fields.Many2one('l10n.co.ne.documento', string='Eliminado por', copy=False,
                                       ondelete='set null', check_company=True)
    # Estado DIAN: SOLO los 4 valores nativos de l10n_co_dian (account.move.l10n_co_dian_state), calculado del último
    # intento y VACÍO mientras no hay un envío del XML vigente. Borrador/Listo viven en ``etapa``; Incierto y
    # Eliminado en sus banderas (doc 53 §26b).
    state = fields.Selection([
        ('invoice_sending_failed', 'Envío fallido'),
        ('invoice_pending', 'Pendiente'),
        ('invoice_rejected', 'Rechazado'),
        ('invoice_accepted', 'Aceptado'),
        ('invoice_demo', 'Validado en demo (no enviado)'),
    ], string='Estado DIAN', compute='_compute_state', store=True, copy=False, index=True)
    intento_ids = fields.One2many('l10n.co.ne.documento.intento', 'documento_id', string='Intentos')
    message = fields.Html(string='Motivo', compute='_compute_message', sanitize=False)

    cune = fields.Char(string='CUNE', copy=False, index=True, readonly=True)
    consecutive = fields.Char(string='Consecutivo NE', copy=False, readonly=True)
    xml_attachment_id = fields.Many2one('ir.attachment', string='XML firmado', copy=False, readonly=True,
                                        ondelete='set null')
    zip_key = fields.Char(string='ZipKey DIAN', copy=False, readonly=True)
    hab_set_id = fields.Char(string='Set de habilitación DIAN', copy=False, index=True)
    exchange_ids = fields.Many2many('l10n.co.ne.exchange', 'l10n_co_ne_exchange_documento_rel',
                                    'documento_id', 'exchange_id', string='Historial de intercambios DIAN',
                                    readonly=True, copy=False, check_company=True)

    regla_90_sin_conciliar = fields.Boolean(string='Número por conciliar (regla 90)', compute='_compute_regla_90_sin_conciliar')

    is_adjustment = fields.Boolean(string='Es nota de ajuste', copy=False)
    adjustment_type = fields.Selection([('1', 'Reemplazar'), ('2', 'Eliminar')], string='Tipo de nota de ajuste',
                                       copy=False)
    adjustment_ref_cune = fields.Char(string='CUNE del documento original', copy=False)
    parent_id = fields.Many2one('l10n.co.ne.documento', string='Documento original', copy=False,
                                ondelete='restrict', check_company=True)
    error_conocido_el = fields.Date(string='Error conocido el', copy=False,
                                    help='Fecha en que se conoció el error (nota de ajuste): fija el plazo de 10 días hábiles.')
    legacy = fields.Boolean(string='Migrado (legacy)', copy=False, readonly=True,
                            help='Documento migrado 1:1 desde un recibo ya transmitido: conserva su CUNE y número; '
                                 'queda fuera de la unicidad por mes y del plazo.')
    fecha_limite = fields.Date(
        string='Fecha límite', compute='_compute_fecha_limite', store=True, readonly=True,
        help='10.º día hábil del mes siguiente al del documento (Res. DIAN 000013/2021 art. 8); en una nota de ajuste, '
             'del mes siguiente al conocimiento del error. Día hábil = día con jornada en el calendario del contrato '
             '(o de la compañía) y no festivo (D10). Solo alerta, no bloquea (sin sanción automática). No aplica a '
             'documentos migrados.')

    # Reconsulta automática (doc 53 §23.17, 7c / D-B): una consulta por documento por intervalo y espera creciente tras
    # fallos de transporte seguidos. Solo técnicos (sin vista).
    proxima_consulta = fields.Datetime(string='Próxima consulta DIAN', copy=False, readonly=True)
    fallos_consulta = fields.Integer(string='Fallos de consulta seguidos', copy=False, readonly=True)

    # Cola de envío y alertas (patrón de account.move.send; los llena el asistente y el cron, etapas 2 y 4).
    sending_data = fields.Json(string='Datos de envío en cola', copy=False, readonly=True)
    entregar_representacion = fields.Boolean(
        string='Entregar representación al empleado', copy=False, readonly=True,
        help='Intención registrada desde Enviar y Procesar (casilla "Correo: representación gráfica y XML"): cuando la '
             'DIAN acepte el documento se envía al empleado un ZIP con la representación gráfica (PDF) y el XML '
             'validado. Es una comodidad de este módulo, no un contenedor definido por la DIAN. No es parte de la cola '
             'de envío a la DIAN: un documento puede tener la intención sin estar en la cola.')
    is_being_sent = fields.Boolean(string='En cola', compute='_compute_is_being_sent')
    alertas = fields.Json(string='Alertas', copy=False,
                          help='Lista de {"key", "level" (danger/warning), "message"} calculada al validar el documento.')
    alertas_texto = fields.Html(string='Alertas', compute='_compute_alertas_texto', sanitize=False)

    _sql_constraints = [
        ('cune_unique', 'UNIQUE(cune)', 'El CUNE debe ser único: ya existe un documento con este CUNE.'),
        ('consecutive_company_unique', 'UNIQUE(consecutive, company_id)',
         'El consecutivo de nómina electrónica debe ser único por empresa.'),
    ]

    def init(self):
        """Un original activo por (compañía, empleado, mes, segmento): índice parcial (el ORM no lo expresa). H-F3-04: antes era (compañía, empleado, mes); sin cambio de tipo en el mes todo es el
        segmento 1 y la regla es la de siempre. Los documentos que ya existían quedan en el segmento 1 (el valor por defecto de la columna): no hay migración de datos."""
        self.env.cr.execute("DROP INDEX IF EXISTS l10n_co_ne_documento_mes_unico")
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS l10n_co_ne_documento_mes_segmento_unico
            ON l10n_co_ne_documento (company_id, employee_id, period, segmento)
            WHERE is_adjustment IS NOT TRUE AND legacy IS NOT TRUE AND eliminado IS NOT TRUE
        """)

    # ──────────────────────────────────────────────────────────────────
    # Calculados
    # ──────────────────────────────────────────────────────────────────
    @api.depends('employee_id.name', 'period', 'is_adjustment', 'segmento')
    def _compute_name(self):
        for doc in self:
            mes = doc.period.strftime('%Y-%m') if doc.period else ''
            base = '%s %s' % (doc.employee_id.name or '', mes)
            if doc.segmento > 1:
                base = '%s (%s)' % (base, doc.segmento)       # H-F3-04: el tramo del mes
            doc.name = ('%s %s' % (_('Ajuste'), base) if doc.is_adjustment else base).strip()

    @api.depends('payslip_ids', 'payslip_ids.state', 'payslip_ids.paid_date', 'parent_id', 'parent_id.payslip_ids.state', 'parent_id.payslip_ids.paid_date', 'is_adjustment', 'adjustment_type',
                 'cune', 'xml_recibo_ids', 'intento_ids.recibo_ids', 'intento_ids.state', 'sending_data', 'incierto')
    def _compute_recibo_xml_ids(self):
        for doc in self:
            doc.recibo_xml_ids = doc._ne_recibos_para_xml()

    def _ultimo_intento(self):
        """Último intento (como el nativo: ``.sorted()[:1]``); el orden es por fecha y luego id."""
        self.ensure_one()
        intentos = self.intento_ids.sorted(lambda i: (i.datetime or _dt.min, i.id), reverse=True)
        ultimo = intentos[:1]
        if ultimo.state == 'invoice_demo':
            # Q-44: una validación en demo no tapa un envío real del mismo XML (p. ej. uno fallido que pudo haber llegado).
            return intentos.filtered(lambda i: i.state != 'invoice_demo' and i.identifier == ultimo.identifier)[:1] or ultimo
        return ultimo

    def _ne_estado_ante_dian(self):
        """El estado frente a la DIAN: «Validado en demo» no es ninguno (el documento no viajó y se compone, se genera y se envía como uno sin enviar)."""
        self.ensure_one()
        return False if self.state == 'invoice_demo' else self.state

    @api.depends('intento_ids.state', 'intento_ids.datetime', 'intento_ids.identifier', 'cune')
    def _compute_state(self):
        for doc in self:
            ultimo = doc._ultimo_intento()
            if not ultimo or (ultimo.state in ('invoice_rejected', 'invoice_demo') and ultimo.identifier != doc.cune):
                # Sin envío, o el rechazo fue de un XML ANTERIOR: el documento se regeneró (CUNE nuevo; el número se conserva si ``_ne_numero_se_conserva``) y el XML vigente todavía no se envió: sin estado
                # DIAN. El intento rechazado queda en el historial como evidencia.
                doc.state = False
            else:
                doc.state = ultimo.state

    @api.depends('cune', 'eliminado', 'intento_ids.state', 'intento_ids.identifier', 'intento_ids.datetime', 'intento_ids.ya_procesado', 'intento_ids.message_json')
    def _compute_regla_90_sin_conciliar(self):
        for doc in self:
            doc.regla_90_sin_conciliar = bool(doc._ne_envio_por_conciliar())

    def _ne_envio_por_conciliar(self):
        """El último envío del XML vigente si recibió la regla 90 y sigue sin veredicto; vacío si no."""
        self.ensure_one()
        return self._ultimo_intento().filtered(lambda i: not self.eliminado and i.identifier == self.cune and i.state == 'invoice_pending' and i._ne_recibio_regla_90())

    def _ne_rechazado_por_regenerar(self):
        """Rechazado por la DIAN y sin nada pendiente (ni en la cola, ni incierto, ni otro envío sin veredicto): se corrige, se recompone, se regenera y se envía en el MISMO documento (.338)."""
        self.ensure_one()
        return self.state == 'invoice_rejected' and not self.is_being_sent and not self.incierto and not self._ne_envios_sin_rechazo()

    def _ne_tiene_historia(self):
        """XML, número o envíos: un documento así no se borra (``unlink``)."""
        self.ensure_one()
        return bool(self.legacy or self.cune or self.consecutive or self.xml_attachment_id or self.intento_ids)

    def _ne_se_compone(self):
        """True si sus recibos todavía pueden cambiar: sin enviar o rechazado (``_ne_rechazado_por_regenerar``), fuera de la cola y sin envío incierto. Lo demás ya viajó o puede estar viajando (D-5)."""
        self.ensure_one()
        return not self.is_being_sent and not self.incierto and (not self._ne_estado_ante_dian() or self._ne_rechazado_por_regenerar())

    @api.depends('intento_ids.message', 'intento_ids.datetime')
    def _compute_message(self):
        for doc in self:
            doc.message = doc._ultimo_intento().message or False

    @api.depends('sending_data')
    def _compute_is_being_sent(self):
        for doc in self:
            doc.is_being_sent = bool(doc.sending_data)

    @api.depends('alertas')
    def _compute_alertas_texto(self):
        etiquetas = {'danger': _('Bloqueo'), 'warning': _('Advertencia')}
        for doc in self:
            items = doc.alertas or []
            doc.alertas_texto = Markup('<ul>%s</ul>') % Markup('').join(
                Markup('<li>%s: %s</li>') % (etiquetas.get(a.get('level'), a.get('level') or ''),
                                              a.get('message') or '') for a in items) if items else False

    # ──────────────────────────────────────────────────────────────────
    # Plazo de transmisión (doc 53 §4.4, D10): los días salen del parámetro versionado ``l10n_co_ne_dias_plazo_transmision`` (H-F3-05)
    # ──────────────────────────────────────────────────────────────────
    def _ne_calendario(self):
        """Calendario laboral del documento: el del contrato; si no, el de la compañía."""
        self.ensure_one()
        return self.contract_id.resource_calendar_id or self.company_id.resource_calendar_id

    def _ne_dias_habiles(self, desde, hasta):
        """Fechas hábiles de [desde, hasta]: con jornada en el calendario y sin festivo (festivos globales de la
        compañía del documento). El sábado cuenta si la jornada lo incluye (D10)."""
        self.ensure_one()
        calendario = self._ne_calendario()
        if not calendario:
            return set()
        zona = pytz.timezone(calendario.tz or self.env.user.tz or 'UTC')
        inicio = zona.localize(_dt.combine(desde, time.min))
        fin = zona.localize(_dt.combine(hasta, time.max))
        # Sin ``resources``, el nativo NO filtra los festivos por compañía (su filtro solo corre cuando
        # hay un recurso): los festivos globales de otra compañía restarían días hábiles de ESTE plazo.
        # Se limita explícitamente a los de la compañía del documento (o sin compañía).
        dominio_festivos = [('time_type', '=', 'leave'), ('company_id', 'in', [self.company_id.id, False])]
        intervalos = calendario.with_company(self.company_id)._work_intervals_batch(
            inicio, fin, domain=dominio_festivos, compute_leaves=True)[False]
        return {a.astimezone(zona).date() for a, _b, _rec in intervalos}

    def _ne_calcular_fecha_limite(self):
        """10.º día hábil del mes siguiente, o False si no se puede calcular (sin calendario o sin 10 días hábiles
        en ~45 días: falta cargar jornada o hay festivos de más).

        Original: el mes siguiente al del documento. NOTA de ajuste (doc 53 §28.4, doctrina que entregó David: oficios
        DIAN 914809/2021 y 901476/2022; NO verificada contra el texto primario): el mes siguiente al CONOCIMIENTO del
        error (``error_conocido_el``); sin esa fecha no hay plazo."""
        self.ensure_one()
        base = self.error_conocido_el if self.is_adjustment else self.period
        if not base:
            return False
        primero = (base.replace(day=28) + timedelta(days=4)).replace(day=1)
        try:
            dias = int(self.env['hr.rule.parameter']._get_parameter_from_code('l10n_co_ne_dias_plazo_transmision', primero))   # Res. DIAN 000013/2021 art. 8 (versionado)
        except UserError:
            raise UserError(_(
                'Falta el parámetro de nómina «Colombia: Plazo de Transmisión de Nómina Electrónica (días hábiles)» (código l10n_co_ne_dias_plazo_transmision) para el %(fecha)s, que se necesita para '
                'calcular la fecha límite de transmisión de «%(documento)s» a la DIAN (Resolución DIAN 000013 de 2021, art. 8). Actualice el módulo de nómina electrónica o créelo en Nómina > '
                'Configuración > Parámetros de reglas.', fecha=primero, documento=self.display_name)) from None
        habiles = sorted(self._ne_dias_habiles(primero, primero + timedelta(days=44)))
        return habiles[dias - 1] if len(habiles) >= dias else False

    @api.depends('period', 'contract_id.resource_calendar_id', 'company_id.resource_calendar_id',
                 'legacy', 'is_adjustment', 'error_conocido_el')
    def _compute_fecha_limite(self):
        for doc in self:
            doc.fecha_limite = (doc._ne_calcular_fecha_limite()
                                if doc.period and not doc.legacy and (not doc.is_adjustment or doc.error_conocido_el)
                                else False)

    # ──────────────────────────────────────────────────────────────────
    # Preparar: agrupar recibos, crear/reutilizar el documento y validarlo (doc 53 §17.2, §20.2, §22.2)
    # ──────────────────────────────────────────────────────────────────
    @api.model
    def _ne_recibos_del_mes(self, company, employee, period):
        """Recibos pagados (hechos o pagados, no notas de crédito) del empleado cuya PRIMERA fecha de pago cae en el
        mes ``period``. Con fuente 'recibo' filtra en SQL por fecha; con 'contabilidad' calcula por recibo. NO entran
        las notas de ajuste por recibo, los recibos de un documento migrado (legacy) ni los de habilitación."""
        return self._ne_recibos_pagados_en(company, employee, period).filtered(lambda s: not self._ne_motivo_no_entra(s))

    @api.model
    def _ne_recibos_pagados_en(self, company, employee, period):
        """Los recibos pagados (hechos o pagados, sin notas de crédito ni de ajuste) del empleado cuya PRIMERA fecha de pago cae en el mes ``period``, todavía sin descartar los que no pueden entrar."""
        fin = (period.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        dominio = [('company_id', '=', company.id), ('employee_id', '=', employee.id),
                   ('state', 'in', ('done', 'paid')), ('credit_note', '=', False),
                   ('l10n_co_ne_is_adjustment', '=', False)]
        # Q-78: las cesantías anuales entran por devengo, en diciembre del año que liquidan, aunque se paguen en enero.
        cesantias = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_cesantias')
        sin_devengo = dominio + [('struct_id', '!=', cesantias.id)]
        if company.l10n_co_ne_fuente_fecha_pago == 'recibo':
            recibos = self.env['hr.payslip'].search(sin_devengo + [('paid_date', '>=', period), ('paid_date', '<=', fin)])
        else:
            recibos = self.env['hr.payslip'].search(sin_devengo).filtered(lambda s: s._ne_fechas_segun_contabilidad() and period <= s._ne_fechas_segun_contabilidad()[0] <= fin)
        if period.month == 12:
            recibos |= self.env['hr.payslip'].search(dominio + [('struct_id', '=', cesantias.id), ('date_to', '>=', period.replace(day=1, month=1)), ('date_to', '<=', fin)])
        return recibos

    @api.model
    def _ne_motivo_no_entra(self, slip):
        """Motivo (texto) por el que un recibo NO puede entrar a un documento mensual, o False si puede."""
        motivo = self._ne_motivo_propio_no_entra(slip)
        if motivo:
            return motivo
        documentos = self._ne_retienen_en_otro_mes(slip)          # Q-111
        return self._ne_texto_en_otro_documento(slip, documentos) if documentos else False

    @api.model
    def _ne_motivo_propio_no_entra(self, slip):
        """Lo que impide entrar al recibo por lo que él mismo es (ajuste por recibo, migrado, habilitación, reembolso)."""
        if slip.l10n_co_ne_is_adjustment:
            return _('El recibo "%s" es una nota de ajuste por recibo: no entra a un documento mensual.',
                     slip.display_name)
        if slip.l10n_co_ne_documento_id.legacy:
            return _('El recibo "%(recibo)s" ya fue transmitido por recibo y está en el documento migrado "%(doc)s": '
                     'no se reporta otra vez.', recibo=slip.display_name, doc=slip.l10n_co_ne_documento_id.display_name)
        if slip._ne_historia_solo_habilitacion():
            return _('El recibo "%s" solo tiene historia de habilitación (pruebas): no entra a un documento real.',
                     slip.display_name)
        if slip.credit_note:
            return _('El recibo "%s" es un reembolso: no se reporta a la DIAN.', slip.display_name)
        if slip._ne_reembolsos()[0]:      # .340: con duda no se saca aquí; la validación y el envío se detienen
            return _('El recibo "%s" fue anulado por un reembolso confirmado: no se reporta a la DIAN.', slip.display_name)
        return False

    # ──────────────────────────────────────────────────────────────────
    # Q-111: un recibo reportado no cambia de cadena
    # ──────────────────────────────────────────────────────────────────
    def _ne_recibos_del_cune(self, cune):
        """Lo grabado del XML con ``cune``: el último envío de ese CUNE que lo tiene y, sin envío, lo grabado al generarlo. Vacío si no hay registro."""
        self.ensure_one()
        envios = self.intento_ids.filtered(lambda i: i.identifier == cune and i.recibo_ids).sorted(lambda i: (i.datetime or _dt.min, i.id))
        return envios[-1:].recibo_ids or (self.xml_recibo_ids if cune and cune == self.cune else self.env['hr.payslip'])

    def _ne_recibos_del_intento(self, intento, para_retener=False):
        """Lo que llevó el XML de ``intento``. Sin registro (envíos anteriores a .347) se toma de más: los recibos del intercambio de ENVÍO (los de una consulta son los enlazados ese día) y los enlazados a este documento
        y, en una nota, a los de arriba. ``para_retener``: en una nota sin registro, además los que viajaron arriba (``_ne_enviados_arriba``)."""
        self.ensure_one()
        if intento.recibo_ids:
            return intento.recibo_ids
        del_cune = self.intento_ids.filtered(lambda i: i.identifier == intento.identifier).exchange_id.filtered(lambda e: e.operation in _OPERACIONES_ENVIO)
        envios = del_cune or self.exchange_ids.filtered(lambda e: e.operation in _OPERACIONES_ENVIO)
        recibos = envios.payslip_ids | self._ne_con_sus_padres().payslip_ids
        return recibos | self._ne_enviados_arriba() if para_retener else recibos

    def _ne_enviados_arriba(self):
        """Los recibos de los intercambios de envío de los documentos de arriba de una nota, solo de un CUNE aceptado o sin veredicto: lo que viajó en un envío rechazado no se reportó. Vacío en un original. Una nota deriva sus
        recibos de ellos: no están en su propio intercambio y, sin registro, pueden haber dejado de estar enlazados (un caso movido antes de .347)."""
        self.ensure_one()
        recibos = self.env['hr.payslip']
        for doc in self._ne_con_sus_padres() - self:
            vivos = {intento.identifier for intento in doc._ne_envios_sin_rechazo()} | {intento.identifier for intento in doc.intento_ids if intento.state == 'invoice_accepted'}
            envios = doc.intento_ids.filtered(lambda i: i.identifier in vivos).exchange_id.filtered(lambda e: e.operation in _OPERACIONES_ENVIO)
            recibos |= envios.payslip_ids
        return recibos

    def _ne_recibos_aceptados(self, para_retener=False):
        """Lo que llevó el XML que la DIAN aceptó de este documento."""
        self.ensure_one()
        recibos = self.env['hr.payslip']
        for intento in self.intento_ids.filtered(lambda i: i.state == 'invoice_accepted'):
            recibos |= self._ne_recibos_del_intento(intento, para_retener)
        return recibos

    def _ne_recibos_sin_veredicto(self):
        """Lo que este documento lleva en un envío que puede estar en la DIAN sin veredicto (pendiente, fallido, incierto) o en la cola."""
        self.ensure_one()
        recibos = self.env['hr.payslip']
        for intento in self._ne_envios_sin_rechazo():
            if intento.state != 'invoice_accepted':
                recibos |= self._ne_recibos_del_intento(intento, para_retener=True)
        if self.is_being_sent or self.incierto:
            recibos |= self._ne_recibos_para_xml()
            if not self._ne_recibos_del_cune(self.cune):
                recibos |= self._ne_enviados_arriba()
        return recibos

    @api.model
    def _ne_documentos_que_retienen(self, recibo):
        """Los documentos que hoy retienen ``recibo`` (solo lectura, en sudo): (a) el aceptado VIGENTE de cualquier cadena que lo llevó; (b) uno en cola o con un envío sin veredicto que lo lleva; (c) con una «Eliminar» sin
        rechazar en la cadena, el que volvería a regir si lo llevó. Libre: nunca viajó, rechazado sin nada pendiente, eliminado, o el vigente ya no lo lleva."""
        Documento = self.sudo()
        recibo = recibo.sudo()
        candidatos = recibo.l10n_co_ne_documento_id | Documento.search(
            ['|', '|', ('xml_recibo_ids', 'in', recibo.ids), ('intento_ids.recibo_ids', 'in', recibo.ids), ('exchange_ids.payslip_ids', 'in', recibo.ids)])
        retienen = vistos = Documento.browse()
        for candidato in candidatos:
            if candidato in vistos:
                continue
            cadena = candidato._ne_cadena()
            vistos |= cadena
            if not (cadena.intento_ids or cadena.filtered(lambda d: d.is_being_sent or d.incierto)):
                continue          # nada de esta cadena ha viajado ni está en la cola
            vigente = candidato._ne_ultimo_aceptado()
            if vigente and recibo in vigente._ne_recibos_aceptados(para_retener=True):
                retienen |= vigente
            for doc in cadena.filtered(lambda d: not d.eliminado and not d._ne_es_nota_eliminar()):
                if recibo in doc._ne_recibos_sin_veredicto():
                    retienen |= doc
            if vigente and cadena.filtered(lambda d: d._ne_es_nota_eliminar() and not d.eliminado and d.state != 'invoice_accepted' and not d._ne_rechazado_por_regenerar()):
                revive = candidato._ne_ultimo_aceptado(sin=vigente)
                if revive and recibo in revive._ne_recibos_aceptados(para_retener=True):
                    retienen |= revive
        return retienen

    def _ne_retenidos_por_su_cadena(self, recibos):
        self.ensure_one()
        cadena = self._ne_cadena()
        return recibos.filtered(lambda s: s._ne_documentos_que_lo_retienen() & cadena)

    def _ne_retenidos_por_otra_cadena(self, recibos):
        """De ``recibos``, los que retiene un documento que no es de esta cadena (una nota deriva los de su original: eso no la estorba)."""
        self.ensure_one()
        cadena = self._ne_cadena()
        return recibos.filtered(lambda s: s._ne_documentos_que_lo_retienen() - cadena)

    def _ne_por_adoptar(self, recibos):
        """De ``recibos``, los que no están en esta cadena y ningún otro documento retiene: sin documento, o libres que siguen enlazados a otra cadena."""
        self.ensure_one()
        cadena = self._ne_cadena()
        ajenos = recibos.filtered(lambda s: s.l10n_co_ne_documento_id not in cadena)
        return ajenos - self._ne_retenidos_por_otra_cadena(ajenos)

    @api.model
    def _ne_retienen_en_otro_mes(self, slip):
        """Los documentos de OTRO mes que retienen ``slip``, según el mes de su primera fecha de pago de hoy. Sin fecha, ninguno (corre dentro de búsquedas: no lanza)."""
        retienen = slip._ne_documentos_que_lo_retienen()
        if not retienen:
            return retienen
        try:
            mes = slip.sudo()._ne_fecha_pago().replace(day=1)
        except UserError:
            return retienen.browse()
        return retienen.filtered(lambda d: d.period != mes)

    @api.model
    def _ne_texto_en_otro_documento(self, slip, documentos):
        estados = dict(self._fields['state'].selection)
        sin_estado = _('sin veredicto')
        nombres = []
        for documento in documentos:
            nombres.append('"%s" (%s)' % (documento.display_name, estados.get(documento.state) or sin_estado))
        return _('El recibo "%(recibo)s" ya está en el documento %(documentos)s: no entra en otro mes mientras ese documento lo retenga. Con el documento aceptado, desde el documento original, corríjalo con una nota de ajuste «Reemplazar» '
                 '(sale sin él; «Eliminar» solo si es su único recibo y la cadena no ha dejado fuera otro recibo): queda libre cuando la DIAN acepte la nota.', recibo=slip.display_name, documentos=', '.join(nombres))

    @api.model
    def _ne_recibos_en_otro_documento(self, company, employee, period):
        """``[(recibo, documentos)]``: los recibos pagados en el mes que no entran SOLO porque un documento de otro mes los retiene."""
        retenidos = []
        if not company.l10n_co_ne_fuente_fecha_pago:
            return retenidos          # sin fuente de la fecha de pago no hay mes que comparar
        for slip in self.sudo()._ne_recibos_pagados_en(company, employee, period):          # solo lectura: quien opera la nómina puede no ver los asientos de donde salen las fechas
            if self._ne_motivo_propio_no_entra(slip):
                continue
            documentos = self._ne_retienen_en_otro_mes(slip)
            if documentos:
                retenidos.append((slip, documentos))
        return retenidos

    def _ne_recibos_liberados(self):
        """Los recibos que un documento aceptado de la cadena llevó y el vigente ya no lleva: pudieron pasar a otro documento."""
        self.ensure_one()
        doc = self.sudo()
        vigente = doc._ne_ultimo_aceptado()
        llevados = self.sudo().env['hr.payslip']
        if vigente:
            for aceptado in doc._ne_cadena().filtered(lambda d: d.state == 'invoice_accepted' and not d.eliminado and not d._ne_es_nota_eliminar()):
                llevados |= aceptado._ne_recibos_aceptados()
            llevados -= vigente._ne_recibos_aceptados()
        return llevados

    def _ne_texto_solo_reemplazar(self, liberados):
        return _('El documento "%(doc)s" no admite una nota «Eliminar»: una nota ya aceptada dejó fuera %(recibos)s, que pudo pasar a otro documento, y «Eliminar» volvería a dejar vigente un documento que lo reporta. '
                 'Corríjalo con una nota «Reemplazar».', doc=self.display_name, recibos=', '.join(liberados.mapped('display_name')))

    def _ne_texto_salida_con_aceptado(self):
        """Cómo sacar un recibo de este documento aceptado que lo retiene (Q-111): la nota se crea desde el original, solo puede haber una abierta y, con un recibo ya liberado, la cadena no admite «Eliminar»."""
        self.ensure_one()
        doc = self.sudo()
        original = doc._ne_con_sus_padres().filtered(lambda d: not d.is_adjustment)[:1] or doc
        textos = []
        abierta = doc._ne_nota_en_curso()[:1]
        if abierta and abierta._ne_tiene_historia():
            textos.append(_('La cadena tiene abierta la nota "%s", que ya tiene XML, número o envíos y no se puede borrar: termínela primero; si no se puede generar ni enviar, hoy no hay una salida para este caso.', abierta.display_name))
        elif abierta:
            textos.append(_('Primero termine o borre la nota abierta "%s": solo puede haber una.', abierta.display_name))
        textos.append(_('Desde el documento original "%s" cree una nota de ajuste «Reemplazar», que sale sin el recibo, y cuando la DIAN la acepte reintente este envío.', original.display_name))
        if doc._ne_recibos_liberados():
            textos.append(_('Si el recibo es el único del documento, hoy no hay una salida para este caso: una nota ya aceptada dejó fuera un recibo de la cadena, que por eso no admite «Eliminar».'))
        else:
            textos.append(_('Si el recibo es el único del documento, la nota es «Eliminar».'))
        return ' '.join(textos)

    def _ne_exigir_recibos_libres(self):
        """Ningún XML se genera ni sale con un recibo que retiene otra cadena (un caso ya dañado), ni una «Eliminar» en una cadena con un recibo liberado."""
        self.ensure_one()
        if self._ne_es_nota_eliminar():
            liberados = self._ne_recibos_liberados()
            if not liberados:
                return
            if self._ne_tiene_historia():          # ya existe y no se puede borrar: mientras siga abierta no admite otra nota
                raise UserError(_(
                    'La nota «Eliminar» "%(doc)s" no se puede generar ni enviar: una nota ya aceptada dejó fuera %(recibos)s, que pudo pasar a otro documento. Como esta nota ya tiene XML, número o envíos, no se puede '
                    'borrar e impide crear otra: hoy no hay una salida para este caso.', doc=self.display_name, recibos=', '.join(liberados.mapped('display_name'))))
            original = self._ne_con_sus_padres().filtered(lambda d: not d.is_adjustment)[:1] or self
            raise UserError(_(
                'El documento "%(original)s" no admite una nota «Eliminar»: una nota ya aceptada dejó fuera %(recibos)s, que pudo pasar a otro documento, y «Eliminar» volvería a dejar vigente un documento que lo reporta. '
                'Primero borre la nota «Eliminar» "%(doc)s" y después, desde ese documento original, corríjalo con una nota «Reemplazar».',
                original=original.display_name, recibos=', '.join(liberados.mapped('display_name')), doc=self.display_name))
        retenidos = self._ne_retenidos_por_otra_cadena(self._ne_recibos_para_xml())
        if not retenidos:
            return
        cadena = self._ne_cadena()
        detalle, retienen = [], self.browse()
        for recibo in retenidos:
            otros = recibo._ne_documentos_que_lo_retienen() - cadena
            retienen |= otros
            detalle.append(_('El recibo "%(recibo)s" está en %(documentos)s.', recibo=recibo.display_name, documentos=', '.join('"%s"' % nombre for nombre in otros.mapped('display_name'))))
        if self._ne_se_compone():
            salida = _('Vuelva a preparar el mes del empleado («Enviar y Procesar» desde sus recibos) para sacarlo.')
        elif 'invoice_sending_failed' in retienen.mapped('state'):
            salida = _('Lo retiene un documento con un envío fallido: consulte su estado por CUNE. Si la DIAN lo aceptó, corríjalo con una nota de ajuste «Reemplazar»; si no lo conoce, hoy no hay una salida para este caso.')
        elif retienen.filtered(lambda d: d.state != 'invoice_accepted'):
            salida = _('Consulte el estado del documento que lo retiene o espere el veredicto de la DIAN.')
        else:
            salida = ' '.join(dict.fromkeys(documento._ne_texto_salida_con_aceptado() for documento in retienen))          # dos documentos de una cadena dan el mismo texto
        raise UserError(_('El documento "%(doc)s" no se puede generar ni enviar. %(detalle)s %(salida)s', doc=self.display_name, detalle=' '.join(detalle), salida=salida))

    @api.model
    def _ne_recibos_que_faltan(self, company, employee, period, entran):
        """Recibos del mes (no cancelados, no notas de crédito) que NO entraron al documento: **sin pagar o sin fecha de
        pago**. Un recibo con fecha de pago en OTRO mes no falta: pertenece al documento de ese mes (con pagos los 5 y 20,
        mensual pagado el mes siguiente o semanal que cruza el mes, el periodo y el pago caen en meses distintos y eso es
        lo normal, doc 58 §12 H-F3-1). Excluye notas de ajuste por recibo, legacy y habilitación (no faltan: no
        aplican)."""
        fin = (period.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        faltan = self.env['hr.payslip'].search([
            ('company_id', '=', company.id), ('employee_id', '=', employee.id),
            ('credit_note', '=', False), ('state', '!=', 'cancel'), ('l10n_co_ne_is_adjustment', '=', False),
            ('date_to', '>=', period), ('date_to', '<=', fin), ('id', 'not in', entran.ids)])
        return faltan.filtered(lambda s: not self._ne_motivo_no_entra(s) and not self._ne_tiene_fecha_pago(s))

    @api.model
    def _ne_dias_sin_nomina(self, company, employee, period):
        """Q-70: ``(faltan, otros)`` del mes ``period``. ``faltan``: ``[(contrato, [días])]`` en que el contrato estaba vigente y ninguna nómina general ni liquidación confirmada (sin las reembolsadas) del empleado los
        cubre; el día 31 no cuenta (mes comercial de 30 días). ``otros``: las que cubren días del mes y se pagaron en otro mes (van en el documento de ese mes)."""
        fin = (period.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        estructuras = [self.env.ref('l10n_co_nomina_electronica.%s' % nombre).id for nombre in ('hr_payroll_structure_co_nomina', 'hr_payroll_structure_co_liquidacion')]
        recibos = self.env['hr.payslip'].sudo().search([
            ('company_id', '=', company.id), ('employee_id', '=', employee.id), ('struct_id', 'in', estructuras), ('state', 'in', ('done', 'paid')),
            ('credit_note', '=', False), ('l10n_co_ne_is_adjustment', '=', False), ('date_from', '<=', fin), ('date_to', '>=', period)])
        recibos = recibos.filtered(lambda r: not r._ne_rete_reembolsado(self.env['hr.payslip']))
        faltan = []
        contratos = self.env['hr.contract'].sudo().search([
            ('company_id', '=', company.id), ('employee_id', '=', employee.id), ('state', 'in', ('open', 'close')), ('date_start', '<=', fin),
            '|', ('date_end', '=', False), ('date_end', '>=', period)], order='date_start, id')
        for contrato in contratos:
            dia, hasta, sin = max(period, contrato.date_start), min(fin, contrato.date_end or fin), []
            while dia <= hasta:
                if dia.day <= 30 and not any(r.date_from <= dia <= r.date_to for r in recibos):
                    sin.append(dia)
                dia += timedelta(days=1)
            if sin:
                faltan.append((contrato, sin))
        otros = recibos.filtered(lambda r: r._ne_fecha_pago_o_falso() and not period <= r._ne_fecha_pago_o_falso() <= fin)
        return faltan, otros

    @api.model
    def _ne_avisos_dias_del_mes(self, company, employee, period):
        """Q-70: ``(texto de los días sin nómina, texto de los pagados en otro mes)``, cada uno False si no hay; solo con el mes terminado. Los usan el documento y el asistente de envío."""
        fin = (period.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if fields.Date.context_today(self) <= fin:
            return False, False
        faltan, otros = self._ne_dias_sin_nomina(company, employee, period)
        sin = ' '.join(_(
            'A %(empleado)s le falta la nómina de los días %(dias)s de %(mes)s: el contrato «%(contrato)s» estaba vigente y ningún recibo confirmado los cubre, así que no se reportan. Calcule y confirme ese recibo o '
            'confirme el mes incompleto.', empleado=employee.name, dias=self._ne_texto_dias(dias), mes=period.strftime('%Y-%m'), contrato=contrato.name) for contrato, dias in faltan)
        pagados = otros and _('Hay días de %(mes)s pagados en otro mes, que van en el documento de ese mes: %(recibos)s.', mes=period.strftime('%Y-%m'), recibos=', '.join(otros.mapped('display_name')))
        return sin or False, pagados or False

    @staticmethod
    def _ne_texto_dias(dias):
        """«1 a 15, 20»: los días de un mes agrupados en tramos seguidos."""
        tramos = []
        for dia in dias:
            if tramos and dia.day == tramos[-1][1] + 1:
                tramos[-1][1] = dia.day
            else:
                tramos.append([dia.day, dia.day])
        return ', '.join(str(a) if a == b else '%s a %s' % (a, b) for a, b in tramos)

    @api.model
    def _ne_tiene_fecha_pago(self, slip):
        """True si el recibo está hecho o pagado y su fecha de pago se puede resolver (``_ne_fechas_pago``); sin fecha, o
        sin la fuente de la fecha configurada, es False (se trata como "sin fecha de pago")."""
        if slip.state not in ('done', 'paid'):
            return False
        try:
            return bool(slip._ne_fechas_pago())
        except UserError:
            return False

    @api.model
    def _ne_segmentar(self, company, recibos):
        """Parte los recibos del mes de UN empleado en segmentos CONSECUTIVOS por ``HrPayslip._ne_clave_segmento`` (tipo y subtipo de trabajador; H-F3-04, opción A del doc 95, doc 98). Devuelve una lista de
        recordsets de ``hr.payslip`` ordenados en el tiempo (``date_to``, ``date_from``, ``id``). Con la separación del mes APAGADA en la compañía (por defecto) o sin recibos devuelve UN solo segmento (``[recibos]``):
        todo el módulo se comporta como antes. Un recibo cuya clave no se resuelve (dato incompleto: ya lo avisa la validación) se suma al segmento abierto. NO VERIFICADO con la DIAN (doc 95 §4)."""
        if not recibos or not company.l10n_co_ne_segmentar_mes:
            return [recibos]
        recibos = recibos.sorted(lambda slip: (slip.date_to, slip.date_from, slip.id))
        claves = []
        for slip in recibos:
            try:
                claves.append(slip._ne_clave_segmento())
            except UserError:
                claves.append(None)
        return [recibos.browse([recibos[posicion].id for posicion in segmento])
                for segmento in documento_segmentos.segmentar(claves)]

    def _ne_recibos_del_segmento(self):
        """Los recibos pagados del mes que le tocan al segmento de ESTE documento (una nota de ajuste hereda el del original). Con la separación apagada es el mes entero, igual que antes."""
        self.ensure_one()
        mes = self._ne_recibos_del_mes(self.company_id, self.employee_id, self.period)
        segmentos = self._ne_segmentar(self.company_id, mes)
        return segmentos[self.segmento - 1] if 0 < self.segmento <= len(segmentos) else mes.browse()

    @api.model
    def _ne_preparar(self, recibos):
        """Agrupa ``recibos`` por (compañía, empleado, mes de la primera fecha de pago), crea o reutiliza el documento
        de cada grupo (uno por segmento del mes, H-F3-04; uno solo con la separación apagada), enlaza TODOS los recibos
        pagados del mes (no solo los seleccionados) y lo valida.

        No gasta consecutivo ni envía. Devuelve ``{'documentos': recordset, 'sin_fecha': [(recibo, motivo)]}``: los
        recibos sin fecha de pago (o no hechos) no pertenecen a ningún mes y se informan aparte."""
        resultado = {'documentos': self.browse(), 'sin_fecha': []}
        previos = recibos.l10n_co_ne_documento_id   # antes de relinkear: de dónde vienen los recibos
        grupos = {}
        for slip in recibos:
            if not slip.company_id._ne_es_colombia():
                resultado['sin_fecha'].append((slip, _('La compañía no es colombiana.')))
                continue
            motivo = self._ne_motivo_no_entra(slip)
            if motivo:
                resultado['sin_fecha'].append((slip, motivo))
                continue
            if slip.state not in ('done', 'paid'):
                resultado['sin_fecha'].append((slip, _('El recibo no está en estado "Hecho" ni "Pagado".')))
                continue
            try:
                primera = slip._ne_fecha_pago()
            except UserError as error:
                resultado['sin_fecha'].append((slip, str(error)))
                continue
            clave = (slip.company_id, slip.employee_id, primera.replace(day=1))
            grupos.setdefault(clave, self.env['hr.payslip'])
            grupos[clave] |= slip
        for (company, employee, period) in grupos:
            self._ne_preparar_grupo(company, employee, period, resultado)
        # Un recibo que cambió de mes (nueva fecha de pago) sale del documento donde estaba: ese documento se
        # recompone y revalida; si queda vacío y sin historia, se elimina.
        for previo in previos - resultado['documentos']:
            if previo.is_adjustment and not previo.legacy:
                # D-M: un recibo adoptado cuya fecha de pago pasó a otro mes sale de la nota abierta; una nota ya
                # enviada no se toca (``_ne_validar`` deja la alerta persistente ``recibo_otro_mes``).
                if previo._ne_se_compone():
                    previo._ne_componer_adoptados(previo.payslip_ids & previo._ne_recibos_del_segmento())
                previo._ne_validar()
                continue
            if previo.legacy or not previo._ne_se_compone():          # Q-111: tampoco uno en cola
                continue
            previo._ne_componer(previo._ne_recibos_del_segmento())
            if previo.payslip_ids or previo.consecutive or previo.intento_ids:
                previo._ne_validar()          # con historia ante la DIAN no se borra (``unlink``): queda con la alerta «sin recibos»
            else:
                previo.unlink()
        return resultado

    @api.model
    def _ne_segmentos_coinciden(self, mes, segmentos, existentes):
        """¿Lo ya transmitido del mes cabe en SU segmento de hoy? Cada documento congelado (``not _ne_se_compone()``: enviado sin rechazo, en la cola o incierto) debe tener todos sus recibos (y los de sus notas) dentro del segmento que le
        toca por su número. Con un solo segmento y sin documentos de segmento > 1 es verdadero sin mirar (es el comportamiento de siempre). Si es falso no se mueve ni se crea nada (Q6 del TL)."""
        if len(segmentos) <= 1 and not any(d.segmento > 1 for d in existentes):
            return True
        congelados = existentes.filtered(lambda d: not d._ne_se_compone())
        return all(d.segmento <= len(segmentos) and ((d._ne_cadena().payslip_ids & mes) <= segmentos[d.segmento - 1]) for d in congelados)

    @api.model
    def _ne_preparar_grupo(self, company, employee, period, resultado):
        """Prepara los documentos de UN (compañía, empleado, mes): un documento por segmento (``_ne_segmentar``); con la separación apagada es un solo segmento y esto es lo que siempre hizo ``_ne_preparar``.

        Un documento ya transmitido NO se recompone y sus recibos nunca se mueven (D-5): los recibos nuevos de SU segmento se adoptan en la nota abierta. H-F3-04 (Q6 del TL): si lo ya transmitido no coincide
        con los segmentos de hoy (un recibo cambió de tipo, o llegó uno que abriría un segmento ANTES de un documento transmitido) no se crea ni se adopta nada: se avisa en el documento y en el recibo.
        Un documento de segmento que sobra y no tiene historia ante la DIAN se retira."""
        mes = self._ne_recibos_del_mes(company, employee, period)
        segmentos = self._ne_segmentar(company, mes)
        existentes = self.search([
            ('company_id', '=', company.id), ('employee_id', '=', employee.id), ('period', '=', period),
            ('is_adjustment', '=', False), ('legacy', '=', False), ('eliminado', '=', False)], order='segmento, id')
        congelados = existentes.filtered(lambda d: not d._ne_se_compone())
        if not self._ne_segmentos_coinciden(mes, segmentos, existentes):
            for doc in existentes:
                doc._ne_validar()
                resultado['documentos'] |= doc
            return
        for numero, segmento in enumerate(segmentos, 1):
            doc = existentes.filtered(lambda d: d.segmento == numero)[:1]
            if not doc:
                if any(d.segmento > numero for d in congelados):
                    continue      # abriría un segmento ANTES de uno ya transmitido: no se crea (el aviso lo da el recibo y ``_ne_validar``)
                doc = self.create({'company_id': company.id, 'employee_id': employee.id, 'period': period, 'segmento': numero})
                existentes |= doc
            # Se recompone un documento SIN estado DIAN o RECHAZADO (.338): uno con envío fallido (``invoice_sending_failed``) pudo haber
            # llegado a la DIAN, así que se reenvía el MISMO XML y su composición no cambia (solo se valida y alerta);
            # mismo criterio que un envío incierto (doc 53 §28.7, D6).
            if doc._ne_se_compone():
                anterior = existentes.filtered(lambda d: d.segmento == numero - 1)[:1] if numero > 1 else self.browse()
                if doc.novedad_de_id != anterior:
                    doc.novedad_de_id = anterior
                doc._ne_componer(segmento)
            else:
                # Documento ya transmitido (D-5): los recibos nuevos de su segmento se adoptan en la nota abierta, nunca en el
                # documento aceptado; sin nota abierta queda la alerta persistente ``recibo_tardio``.
                nota = doc._ne_nota_abierta()
                if nota:
                    if nota._ne_se_compone():          # Q-111: a una nota con envío fallido no se le suman recibos que su XML no lleva
                        nota._ne_componer_adoptados(doc._ne_adoptables(segmento, nota))
                    nota._ne_validar()
                    resultado['documentos'] |= nota
            doc._ne_validar()
            resultado['documentos'] |= doc
        for doc in existentes.filtered(lambda d: d.segmento > len(segmentos)):
            if not doc.state and not doc.is_being_sent and not doc.incierto and not doc.consecutive and not doc.intento_ids:
                doc._ne_componer(self.env['hr.payslip'])          # ya no tiene segmento: suelta sus recibos y se retira
                doc.unlink()
            else:
                doc._ne_validar()
                resultado['documentos'] |= doc

    @api.model
    def _ne_documento_del_grupo(self, company, employee, period, segmento=1):
        doc = self.search([
            ('company_id', '=', company.id), ('employee_id', '=', employee.id), ('period', '=', period),
            ('segmento', '=', segmento), ('is_adjustment', '=', False), ('legacy', '=', False), ('eliminado', '=', False)], limit=1)
        return doc or self.create({'company_id': company.id, 'employee_id': employee.id, 'period': period, 'segmento': segmento})

    def _ne_los_que_puede_llevar(self, recibos):
        """Un recibo que retiene otra cadena no se mueve (Q-111). H-F3-04: uno que ya está en un documento TRANSMITIDO de otro segmento tampoco."""
        self.ensure_one()
        recibos = recibos.filtered(lambda slip: not (
            slip.l10n_co_ne_documento_id and slip.l10n_co_ne_documento_id != self and slip.l10n_co_ne_documento_id.segmento != self.segmento
            and (slip.l10n_co_ne_documento_id.is_being_sent
                 or (slip.l10n_co_ne_documento_id._ne_estado_ante_dian() and not slip.l10n_co_ne_documento_id._ne_rechazado_por_regenerar()))))
        return recibos - self._ne_retenidos_por_otra_cadena(recibos)

    def _ne_composicion_de_hoy(self):
        """Los recibos que «Preparar» le pondría HOY a este documento (a una nota, los que adoptaría), o ``None`` si no hay con qué compararlo: «Eliminar», migrado o eliminado, o un mes partido en segmentos cuyos
        documentos transmitidos ya no coinciden (ahí «Preparar» no recompone). Solo recibos con fecha de pago en el mes y sin motivo para no entrar."""
        self.ensure_one()
        if self.legacy or self.eliminado or self._ne_es_nota_eliminar():
            return None
        original = self._ne_con_sus_padres().filtered(lambda d: not d.is_adjustment)[:1]
        if not original:
            return None
        mes = self._ne_recibos_del_mes(self.company_id, self.employee_id, self.period)
        segmentos = self._ne_segmentar(self.company_id, mes)
        existentes = self.search([
            ('company_id', '=', self.company_id.id), ('employee_id', '=', self.employee_id.id), ('period', '=', self.period),
            ('is_adjustment', '=', False), ('legacy', '=', False), ('eliminado', '=', False)], order='segmento, id')
        if not self._ne_segmentos_coinciden(mes, segmentos, existentes):
            return None
        del_segmento = segmentos[original.segmento - 1] if 0 < original.segmento <= len(segmentos) else mes.browse()
        return original._ne_adoptables(del_segmento, self) if self.is_adjustment else self._ne_los_que_puede_llevar(del_segmento)

    def _ne_texto_de_la_diferencia(self, hoy):
        partes = []
        if hoy - self.payslip_ids:
            partes.append(_('faltan %s', ', '.join((hoy - self.payslip_ids).mapped('display_name'))))
        if self.payslip_ids - hoy:
            partes.append(_('sobran %s', ', '.join((self.payslip_ids - hoy).mapped('display_name'))))
        return '; '.join(partes)

    def _ne_alerta_composicion(self):
        """``(clave, mensaje)`` si lo que ya se envió (envío fallido o último aceptado) no es lo que hoy se compondría; ``False`` si no. No se recompone ni se frena el reintento: se avisa y se corrige con nota."""
        self.ensure_one()
        if self.state == 'invoice_sending_failed':
            clave = 'fallo_envio_composicion'
        elif self.state == 'invoice_accepted' and self == self._ne_ultimo_aceptado():
            clave = 'aceptado_composicion'
        else:
            return False
        hoy = self.sudo()._ne_composicion_de_hoy()          # solo lectura: con «Pagos de Contabilidad» las fechas salen de asientos que quien opera la nómina puede no ver
        if hoy is None or hoy == self.payslip_ids:
            return False
        diferencia = self._ne_texto_de_la_diferencia(hoy)
        if clave == 'fallo_envio_composicion':
            return clave, _('El documento tuvo un envío fallido y su XML pudo haber llegado a la DIAN: no se recompone y se reintenta tal como está. Hoy este documento llevaría otros recibos (%s). Al ser aceptado, '
                            'corrija con una nota de ajuste.', diferencia)
        return clave, _('La DIAN aceptó el documento, pero hoy este documento llevaría otros recibos (%s). Corrija con una nota de ajuste.', diferencia)

    def _ne_dejar_constancia_de_composicion(self, mensaje):
        if not self.message_ids.filtered(lambda m: m.body and 'este documento llevaría otros recibos' in str(m.body)):
            self._message_log(body=mensaje)          # sin exigir correo a quien opera

    def _ne_avisar_composicion(self):
        """Tras un envío o un veredicto. Nunca lanza: lo que ya se envió queda registrado aunque no se pueda comparar."""
        for doc in self:
            try:
                with self.env.cr.savepoint():
                    otras = [a for a in (doc.alertas or []) if a['key'] not in ('fallo_envio_composicion', 'aceptado_composicion')]
                    aviso = doc._ne_alerta_composicion()
                    if aviso:
                        otras.append({'key': aviso[0], 'level': 'warning', 'message': aviso[1]})
                        doc._ne_dejar_constancia_de_composicion(aviso[1])
                    if otras != (doc.alertas or []):
                        doc.alertas = otras
            except Exception:      # noqa: BLE001
                _logger.exception('Documento %s: no se pudo comparar lo enviado con los recibos de hoy', doc.id)

    def _ne_componer(self, recibos):
        """Deja exactamente ``recibos`` en el documento (los que ya no corresponden se sueltan) y fija el contrato.
        Solo se compone un documento sin transmitir (draft/ready/envío fallido): lo llama ``_ne_preparar``."""
        self.ensure_one()
        recibos = self._ne_los_que_puede_llevar(recibos)
        sueltos = self.payslip_ids - recibos
        sueltos -= self._ne_retenidos_por_su_cadena(sueltos)
        if sueltos:
            sueltos.write({'l10n_co_ne_documento_id': False})
        nuevos = recibos - self.payslip_ids
        if nuevos:
            nuevos.write({'l10n_co_ne_documento_id': self.id})
        contratos = recibos.sorted('date_to').contract_id
        self.contract_id = contratos[-1:] or False
        if self.etapa == 'ready':
            self.etapa = 'draft'   # cambió la composición: se revalida
        if (sueltos or nuevos) and not self._ne_estado_ante_dian() and self.xml_attachment_id:
            # El XML generado ya no corresponde a los recibos: se descarta para que NADA inconsistente se encole ni se
            # transmita (hay que volver a generarlo). El consecutivo no usado se conserva y se reutiliza (doc 53 §28.7).
            self.write({'xml_attachment_id': False, 'cune': False})

    # ──────────────────────────────────────────────────────────────────
    # Cadena de notas de ajuste (doc 53 §23.16, precisión (e)): original → notas, por ``parent_id`` (sin parent_path)
    # ──────────────────────────────────────────────────────────────────
    def _ne_cadena(self):
        """Documento original y todas las notas que cuelgan de él (directa o indirectamente), con guarda de ciclos."""
        self.ensure_one()
        raiz = self
        vistos = {self.id}
        while raiz.parent_id and raiz.parent_id.id not in vistos:
            raiz = raiz.parent_id
            vistos.add(raiz.id)
        cadena = raiz
        frontera = raiz
        while frontera:
            hijos = self.search([('parent_id', 'in', frontera.ids)]) - cadena
            cadena |= hijos
            frontera = hijos
        return cadena

    def _ne_ultimo_aceptado(self, sin=None):
        """Último documento ACEPTADO de la cadena (D9): el de intento aceptado más reciente que no esté eliminado ni
        sea una nota Eliminar. Si no hay notas aceptadas, es el original. ``sin``: el que regiría si ese dejara de estar."""
        self.ensure_one()

        def fecha(doc):
            aceptados = doc.intento_ids.filtered(lambda i: i.state == 'invoice_accepted')
            return (max((i.datetime or _dt.min) for i in aceptados) if aceptados else _dt.min, doc.id)

        candidatos = self._ne_cadena().filtered(
            lambda d: d.state == 'invoice_accepted' and not d.eliminado
            and not (d.is_adjustment and d.adjustment_type == '2') and not (sin and d in sin))
        return candidatos.sorted(fecha)[-1:]

    def _ne_nota_en_curso(self):
        """Notas de la cadena que todavía no terminaron: cualquiera cuyo estado DIAN no sea 'aceptado' (borrador,
        listo, envío fallido, pendiente, incierta o rechazada sin regenerar)."""
        self.ensure_one()
        return self._ne_cadena().filtered(lambda d: d.is_adjustment and d.state != 'invoice_accepted')

    def _ne_nota_abierta(self):
        """Nota de la cadena que aún se puede componer: sin enviar, rechazada o con envío fallido, y fuera de la cola."""
        self.ensure_one()
        return self._ne_nota_en_curso().filtered(
            lambda d: d._ne_se_compone() or (d.state == 'invoice_sending_failed' and not d.is_being_sent and not d.incierto))[:1]

    def _ne_recomponer_nota_rechazada(self):
        """Una nota «Reemplazar» rechazada, enviada desde el propio documento (sin recibos que preparen el mes), toma los recibos de hoy que le tocan (.338)."""
        self.ensure_one()
        if self.is_adjustment and self.adjustment_type == '1' and self._ne_rechazado_por_regenerar():
            self._ne_componer_adoptados(self._ne_adoptables(self._ne_recibos_del_segmento(), self))

    def _ne_componer_adoptados(self, recibos):
        """Deja exactamente ``recibos`` como los recibos propios (adoptados) de la nota. NO toca el contrato (lo hereda de
        la cadena): una nota sin recibos propios no lo pierde (precisión (a))."""
        self.ensure_one()
        sueltos = self.payslip_ids - recibos
        sueltos -= self._ne_retenidos_por_su_cadena(sueltos)
        if sueltos:
            sueltos.write({'l10n_co_ne_documento_id': False})
        nuevos = recibos - self.payslip_ids
        if nuevos:
            nuevos.write({'l10n_co_ne_documento_id': self.id})
        if (sueltos or nuevos) and self.etapa == 'ready':
            self.etapa = 'draft'   # cambió la composición: se revalida

    def action_crear_ajuste(self, tipo, error_conocido_el=None):
        """Crea la nota de ajuste en borrador sobre este documento aceptado (doc 53 §23.16). ``tipo``: '1' Reemplazar o
        '2' Eliminar. No llama a la DIAN, no genera XML ni gasta consecutivo."""
        self.ensure_one()
        if self.legacy:
            raise UserError(_('El documento "%s" se migró del ciclo por recibo: se ajusta por recibo, no por documento.',
                              self.display_name))
        if tipo not in ('1', '2'):
            raise UserError(_('Tipo de nota de ajuste inválido: debe ser "1" (Reemplazar) o "2" (Eliminar).'))
        hoy = fields.Date.context_today(self)
        fecha = fields.Date.to_date(error_conocido_el) if error_conocido_el else hoy
        if fecha > hoy:
            raise UserError(_('La fecha en que se conoció el error no puede ser futura (%s).', fecha))
        if self.is_adjustment:
            raise UserError(_('"%s" es una nota de ajuste: la nota se crea desde el documento original.',
                              self.display_name))
        if self.eliminado:
            raise UserError(_('El documento "%s" ya fue eliminado por una nota de ajuste.', self.display_name))
        if self.state == 'invoice_rejected':
            raise UserError(_('El documento "%s" fue rechazado: se corrige y se regenera, no lleva nota de ajuste.',
                              self.display_name))
        if self.state != 'invoice_accepted':
            raise UserError(_('Solo se crean notas de ajuste para documentos aceptados por la DIAN; "%s" no lo está.',
                              self.display_name))
        # Eliminar la última nota aceptada SÍ se permite (David, 2026-11-14): la nota Eliminar toma como padre el
        # último aceptado de la cadena (``_ne_ultimo_aceptado``); al aceptarse, ese queda eliminado y vuelve a ser
        # vigente el anterior (nota previa u original).
        en_curso = self._ne_nota_en_curso()
        if en_curso:
            raise UserError(_('Ya hay una nota de ajuste en curso para este documento: "%s". Termínela antes de crear '
                              'otra.', en_curso[:1].display_name))
        if tipo == '2':
            liberados = self._ne_recibos_liberados()          # Q-111, decisión (3)
            if liberados:
                raise UserError(self._ne_texto_solo_reemplazar(liberados))
        padre = self._ne_ultimo_aceptado()
        nota = self.create({
            'company_id': self.company_id.id, 'employee_id': self.employee_id.id, 'period': self.period,
            'contract_id': self.contract_id.id, 'is_adjustment': True, 'adjustment_type': tipo, 'segmento': self.segmento,
            'parent_id': padre.id, 'adjustment_ref_cune': padre.cune, 'error_conocido_el': fecha, 'etapa': 'draft'})
        if tipo == '1':
            nota._ne_componer_adoptados(self._ne_adoptables(self._ne_recibos_del_segmento()))
        return nota

    def _ne_adoptables(self, recibos, nota=None):
        """De ``recibos`` (los pagados del mes), los que una nota de esta cadena puede adoptar: los que no están en ningún documento, los que ya son de ``nota``, (D-S, doc 53 §28.3) los de las notas ELIMINADAS de la
        cadena (al eliminar una nota sus recibos quedan sin reportar y la siguiente Reemplazar debe llevarlos) y (Q-111) los libres que siguen enlazados a otra cadena. Nunca uno que retiene otra cadena."""
        self.ensure_one()
        eliminadas = self._ne_cadena().filtered(lambda d: d.is_adjustment and d.eliminado)
        propios = recibos.filtered(lambda s: s.l10n_co_ne_documento_id and (s.l10n_co_ne_documento_id in eliminadas or (nota and s.l10n_co_ne_documento_id == nota)))
        admitidos = (propios - self._ne_retenidos_por_otra_cadena(propios)) | self._ne_por_adoptar(recibos)
        return recibos.filtered(lambda s: s in admitidos)

    def _ne_abrir_nota(self, tipo):
        nota = self.action_crear_ajuste(tipo)
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': nota.id, 'view_mode': 'form',
                'target': 'current'}

    def action_crear_nota_reemplazar(self):
        return self._ne_abrir_nota('1')

    def action_crear_nota_eliminar(self):
        return self._ne_abrir_nota('2')

    @api.constrains('error_conocido_el')
    def _check_error_conocido_el(self):
        hoy = fields.Date.context_today(self)
        for doc in self:
            if doc.error_conocido_el and doc.error_conocido_el > hoy:
                raise ValidationError(_('La fecha en que se conoció el error no puede ser futura (%s).',
                                        doc.error_conocido_el))

    def _ne_validar(self):
        """Calcula las alertas (persistidas en ``alertas``) y pasa a 'ready' si no hay bloqueos. Alertas de esta
        etapa; las del XML (conciliación de totales, Salud/FondoPension) llegan con la etapa 3."""
        self.ensure_one()
        alertas = []

        def alerta(key, level, message, **extra):
            alertas.append(dict({'key': key, 'level': level, 'message': message}, **extra))

        if self.state == 'invoice_pending':
            alerta('en_proceso', 'danger', _('El documento espera el veredicto de la DIAN: consulte su estado primero.'))
        elif self.state == 'invoice_accepted' and not self.eliminado:
            alerta('aceptado', 'danger', _(
                'El documento ya fue aceptado por la DIAN: un cambio se corrige con una nota de ajuste.'))
        recibos_xml = self._ne_recibos_para_xml()
        if not recibos_xml:
            if not (self.is_adjustment and not self._ne_es_nota_eliminar()):
                sin_recibos = _('El documento no tiene recibos pagados en el mes.')
            elif self._ne_recibos_liberados():
                sin_recibos = _('La nota «Reemplazar» queda sin recibos. Una nota anterior ya dejó fuera un recibo de la cadena, así que tampoco admite «Eliminar»: hoy no hay una salida para este caso.')
            elif self._ne_tiene_historia():
                sin_recibos = _('La nota «Reemplazar» queda sin recibos. Como ya tiene XML, número o envíos, no se puede borrar e impide crear otra nota: hoy no hay una salida para este caso.')
            else:
                sin_recibos = _('La nota «Reemplazar» queda sin recibos: bórrela y cree una nota «Eliminar».')
            alerta('sin_recibos', 'danger', sin_recibos)
        # Q-111: la nota que todavía se compone sale sin los recibos heredados que hoy se pagan en otro mes; y los del mes que retiene un documento de otro mes no entran.
        if self.is_adjustment and not self._ne_es_nota_eliminar() and self._ne_se_compone() and self.parent_id:
            fuera = self._ne_pagados_en_otro_mes(self.parent_id._ne_con_sus_padres().payslip_ids.filtered(lambda s: s.state in ('done', 'paid')))
            if fuera:
                alerta('recibo_fuera_de_la_nota', 'warning', _(
                    'La nota sale sin estos recibos, que hoy tienen su fecha de pago en otro mes: %(recibos)s. Quedan libres cuando la DIAN la acepte.', recibos=', '.join(fuera.mapped('display_name'))))
        if not self.legacy and not self.eliminado:
            textos = []
            for slip, documentos in self._ne_recibos_en_otro_documento(self.company_id, self.employee_id, self.period):
                textos.append(self._ne_texto_en_otro_documento(slip, documentos))
            if textos:
                alerta('recibo_en_otro_documento', 'warning', ' '.join(textos))
        # .340: un recibo propio anulado por un reembolso confirmado no puede viajar; con duda sobre cuál se anuló, tampoco.
        anulados, dudas = (self.payslip_ids | recibos_xml | self._ne_reembolsados_pagados_del_mes())._ne_reembolsos()
        if dudas and not self._ne_es_nota_eliminar():          # sobre un documento aceptado es solo un aviso
            alerta('reembolso_dudoso', 'warning' if self.state == 'invoice_accepted' else 'danger', ' '.join(dudas))
        for slip in anulados & self.payslip_ids:
            if self.state == 'invoice_accepted':
                alerta('recibo_reembolsado_%s' % slip.id, 'warning', _(
                    'El recibo %(recibo)s de este documento fue anulado por un reembolso confirmado después de enviarlo: corríjalo con una nota de ajuste (Reemplazar sin ese recibo, o Eliminar si no queda ninguno).',
                    recibo=slip.display_name))
            elif not self._ne_es_nota_eliminar():
                alerta('recibo_reembolsado_%s' % slip.id, 'danger', _(
                    'El recibo %(recibo)s fue anulado por un reembolso confirmado y no puede viajar a la DIAN: vuelva a preparar el mes del empleado («Enviar y Procesar» desde sus recibos) para sacarlo.',
                    recibo=slip.display_name))
        # Datos incompletos: los mismos prerrequisitos del ciclo por recibo, sin sus chequeos de estado.
        try:
            self.company_id._l10n_co_ne_validar_config()
        except UserError as error:
            alerta('compania', 'danger', str(error))
        for slip in recibos_xml:
            try:
                self._ne_validar_datos_recibo(slip)
            except UserError as error:
                alerta('datos_%s' % slip.id, 'danger', str(error))
        # Recibos propios cuya fecha de pago ya no cae en el mes del documento (cambio posterior a la transmisión).
        if not self.legacy:
            for slip in self.payslip_ids:
                try:
                    otro_mes = slip._ne_fecha_pago().replace(day=1) != self.period
                except UserError:
                    otro_mes = True
                if otro_mes:
                    mensaje = _('La fecha de pago del recibo %(recibo)s ya no cae en el mes del documento.', recibo=slip.display_name)
                    if not self._ne_se_compone():
                        mensaje = '%s %s' % (mensaje, _('Con el documento aceptado, desde el documento original, corríjalo con una nota de ajuste «Reemplazar» (sale sin él; «Eliminar» solo si es su único recibo y la cadena no ha dejado fuera otro recibo): queda libre cuando la DIAN acepte la nota.'))
                    alerta('recibo_otro_mes_%s' % slip.id, 'warning', mensaje)
        # Recibo pagado en el mes que no está en ningún documento y el original ya se transmitió (D-5): pide una nota.
        por_regenerar = self._ne_rechazado_por_regenerar()
        if self._ne_estado_ante_dian() and not por_regenerar and not self.is_adjustment and not self.legacy and not self.eliminado:
            tardios = self._ne_por_adoptar(self._ne_recibos_del_segmento())
            if tardios:
                alerta('recibo_tardio', 'warning', _(
                    'Hay recibos pagados del mes que no están en ningún documento: %(recibos)s. Cree una nota de '
                    'ajuste Reemplazar para incluirlos.', recibos=', '.join(tardios.mapped('display_name'))))
        # Envío fallido o aceptado: no se recompone; si hoy se compondría otra cosa, se avisa en el documento y en su historial.
        aviso = self._ne_alerta_composicion()
        if aviso:
            alerta(aviso[0], 'warning', aviso[1])
            self._ne_dejar_constancia_de_composicion(aviso[1])
        # H-F3-04: el mes partido en documentos por segmento (separación del mes, solo con el ajuste de la compañía encendido).
        for clave, nivel, mensaje in self._ne_alertas_segmento():
            alerta(clave, nivel, mensaje)
        # Recibos del mes que NO entraron (sin fecha de pago, en borrador...): ¿falta una quincena?
        fin = (self.period.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        faltan = self._ne_recibos_que_faltan(self.company_id, self.employee_id, self.period, recibos_xml)
        if faltan:
            alerta('faltan_recibos', 'warning', _(
                'Hay recibos del mes que no están en el documento (sin pagar, pagados en otro mes o sin fecha de pago): %(recibos)s.',
                recibos=', '.join(faltan.mapped('display_name'))), confirmable=True)
        if not self.legacy and not self.eliminado and not self._ne_es_nota_eliminar():          # Q-70
            sin_nomina, otro_mes = self._ne_avisos_dias_del_mes(self.company_id, self.employee_id, self.period)
            if sin_nomina:
                alerta('dias_sin_nomina', 'warning', sin_nomina, confirmable=True)
            if otro_mes:
                alerta('dias_en_otro_mes', 'info', otro_mes)
        sin_cesantias = self._ne_alerta_cesantias()          # Q-78
        if sin_cesantias:
            alerta('cesantias_sin_recibo', 'warning', sin_cesantias)
        # Mes en curso sin liquidación final pagada (D14: confirmación explícita del usuario, no bloqueo).
        hoy = fields.Date.context_today(self)
        liquidacion = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_liquidacion',
                                   raise_if_not_found=False)
        if hoy <= fin and not recibos_xml.filtered(lambda s: s.struct_id == liquidacion):
            alerta('mes_en_curso', 'warning', _(
                'El mes del documento no ha terminado y el empleado no tiene liquidación final pagada en él.'),
                confirmable=True)
        # Plazo de transmisión (D10): solo alerta, no bloquea.
        if self.fecha_limite and hoy > self.fecha_limite and (self._ne_estado_ante_dian() in (False, 'invoice_sending_failed') or por_regenerar):
            alerta('plazo_vencido', 'warning', _(
                'El plazo de transmisión venció el %(fecha)s (10 días hábiles del mes siguiente%(base)s). Se puede '
                'transmitir igual: es una advertencia, no un bloqueo.', fecha=self.fecha_limite,
                base=_(' al conocimiento del error') if self.is_adjustment else ''))
        elif not self.fecha_limite and not self.legacy:
            alerta('plazo_sin_calcular', 'warning', _(
                'No se pudo calcular el plazo de transmisión: revise el calendario laboral y los festivos%(nota)s.',
                nota=_(' y la fecha en que se conoció el error') if self.is_adjustment else ''))
        alertas += self._ne_validar_xml()
        self.alertas = alertas
        bloqueos = [a for a in alertas if a['level'] == 'danger']
        if not self._ne_estado_ante_dian() or por_regenerar:
            self.etapa = 'draft' if bloqueos else 'ready'

    def _ne_alerta_cesantias(self):
        """Q-78: en diciembre se informan las cesantías del año: texto del aviso si un contrato del empleado vigente el 31 de diciembre las causa y no tiene su recibo anual confirmado; vacío si no aplica."""
        self.ensure_one()
        if not self.period or self.period.month != 12 or self.legacy or self.eliminado or self._ne_es_nota_eliminar():
            return ''
        inicio, fin = self.period.replace(month=1, day=1), self.period.replace(day=31)
        Recibo = self.env['hr.payslip'].sudo()
        contratos = self.env['hr.contract'].sudo().search([
            ('employee_id', '=', self.employee_id.id), ('company_id', '=', self.company_id.id), ('state', 'in', ('open', 'close')), ('date_start', '<=', fin),
            '|', ('date_end', '=', False), ('date_end', '>=', fin)]).filtered(lambda c: Recibo._ne_contrato_causa_cesantias(c, fin))
        if not contratos:
            return ''
        anual = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_cesantias')
        confirmados = Recibo.search([
            ('contract_id', 'in', contratos.ids), ('struct_id', '=', anual.id), ('state', 'in', ('done', 'paid')), ('credit_note', '=', False),
            ('date_to', '>=', inicio), ('date_to', '<=', fin)]).filtered(lambda r: not r._ne_rete_reembolsado(Recibo.browse()))
        if not contratos - confirmados.contract_id:
            return ''
        return _('Falta el recibo de cesantías anuales de %(anio)s de %(empleado)s, que se informa en este documento: genérelo con la estructura «Cesantías Anuales» y confírmelo antes de transmitir diciembre; después solo entra con una nota de ajuste.',
                 anio=self.period.year, empleado=self.employee_id.name)

    def _ne_alertas_segmento(self):
        """``[(clave, nivel, mensaje)]`` del mes partido en segmentos (H-F3-04, doc 98). Vacío mientras la compañía tenga la separación apagada y el documento sea el segmento 1."""
        self.ensure_one()
        alertas = []
        if self.legacy or self.eliminado:
            return alertas
        company = self.company_id
        if self.segmento > 1 and not company.l10n_co_ne_segmentar_mes:
            alertas.append(('segmentacion_apagada', 'danger', _(
                'Este documento es el segmento %(n)s del mes de %(empleado)s, pero la compañía tiene apagada «Separar el mes en documentos por cambio de tipo de trabajador» (solo el administrador del '
                'sistema la activa, cuando la DIAN haya verificado cómo recibe el segundo documento: doc 95 §4). No se envía.', n=self.segmento, empleado=self.employee_id.name)))
        if not company.l10n_co_ne_segmentar_mes and self.segmento <= 1:
            return alertas
        grupo = self.search([
            ('company_id', '=', company.id), ('employee_id', '=', self.employee_id.id), ('period', '=', self.period),
            ('is_adjustment', '=', False), ('legacy', '=', False), ('eliminado', '=', False)])
        if len(grupo) > 1:
            alertas.append(('segmentos_del_mes', 'warning', _(
                'El tipo de trabajador de %(empleado)s cambió dentro del mes: el mes tiene %(n)s documentos (%(docs)s) y este es el segmento %(este)s. El segundo y los siguientes llevan «Novedad» con el CUNE del anterior. '
                'NO VERIFICADO con la DIAN (doc 95 §4).', empleado=self.employee_id.name, n=len(grupo), docs=', '.join(grupo.sorted('segmento').mapped('display_name')), este=self.segmento)))
        if self.segmento > 1 and not self.is_adjustment:
            anterior = self.novedad_de_id
            if not anterior:
                alertas.append(('segmento_sin_anterior', 'danger', _(
                    'El documento del segmento %(n)s no tiene el documento del segmento anterior: vuelva a preparar el mes del empleado %(empleado)s.', n=self.segmento, empleado=self.employee_id.name)))
            elif anterior.state != 'invoice_accepted' and (not self._ne_estado_ante_dian() or self._ne_rechazado_por_regenerar()):
                alertas.append(('segmento_espera', 'warning', _(
                    'Este documento queda pendiente hasta que "%(anterior)s" sea aceptado por la DIAN (la DIAN rechaza una «Novedad» sin el documento anterior recibido: NIE199a y NIE204a). Si se encola, '
                    'sale solo cuando el anterior esté aceptado.', anterior=anterior.display_name)))
        # Lo transmitido ya no cabe en los segmentos de hoy (un recibo cambió de tipo, o llegó uno que abriría un segmento antes de un documento transmitido): se avisa, no se mueve nada.
        mes = self._ne_recibos_del_mes(company, self.employee_id, self.period)
        segmento = self._ne_recibos_del_segmento()
        propios = self._ne_cadena().payslip_ids & mes if not self.is_adjustment else self.payslip_ids & mes
        ajenos = propios - segmento
        if ajenos and (self.is_being_sent or (self._ne_estado_ante_dian() and not self._ne_rechazado_por_regenerar())):
            alertas.append(('segmento_no_coincide', 'warning', _(
                'Estos recibos del documento ya no pertenecen a su segmento del mes (cambió el tipo de trabajador de un recibo): %(recibos)s. Un documento ya transmitido no se rehace ni se renumera: corríjalo con una nota de ajuste.',
                recibos=', '.join(ajenos.mapped('display_name')))))
        return alertas

    @api.model
    def _ne_aviso_de_segmento(self, slip):
        """Texto que se le muestra al usuario en el RECIBO cuando no cabe en el documento de su segmento del mes (H-F3-04, Q6 del TL), o False. Solo con la separación del mes encendida; nunca escribe."""
        if not slip.company_id.l10n_co_ne_segmentar_mes or slip.state not in ('done', 'paid') or slip.l10n_co_ne_is_adjustment or slip.credit_note:
            return False
        try:
            periodo = slip._ne_fecha_pago().replace(day=1)
        except UserError:
            return False
        mes = self._ne_recibos_del_mes(slip.company_id, slip.employee_id, periodo)
        if slip not in mes:
            return False
        segmentos = self._ne_segmentar(slip.company_id, mes)
        numero = next((n for n, segmento in enumerate(segmentos, 1) if slip in segmento), 0)
        documentos = self.search([
            ('company_id', '=', slip.company_id.id), ('employee_id', '=', slip.employee_id.id), ('period', '=', periodo),
            ('is_adjustment', '=', False), ('legacy', '=', False), ('eliminado', '=', False)])
        congelados = documentos.filtered(lambda d: not d._ne_se_compone())
        try:
            tipo = slip._ne_tipo_trabajador()
        except UserError:
            tipo = '?'
        doc = slip.l10n_co_ne_documento_id
        if doc and not doc.legacy:
            if doc.segmento != numero:
                return _('El recibo es del segmento %(n)s del mes (tipo de trabajador %(tipo)s) pero está en el documento "%(doc)s", del segmento %(d)s. Un documento transmitido no se rehace: corríjalo con una nota de ajuste.',
                         n=numero, tipo=tipo, doc=doc.display_name, d=doc.segmento)
            return False
        if not self._ne_segmentos_coinciden(mes, segmentos, documentos):
            return _('Los documentos ya transmitidos de este mes no coinciden con los segmentos de hoy (cambió el tipo de trabajador de un recibo o llegó uno nuevo) y este recibo (segmento %(n)s, tipo de trabajador %(tipo)s) no está en ninguno: no se mueve ni se crea nada. Corríjalo con una nota de ajuste del documento que corresponda.',
                     n=numero, tipo=tipo)
        propio = documentos.filtered(lambda d: d.segmento == numero)[:1]
        if not propio and any(d.segmento > numero for d in congelados):
            return _('El recibo abriría el segmento %(n)s del mes (tipo de trabajador %(tipo)s) ANTES de un documento ya transmitido: no se adopta. Corríjalo con una nota de ajuste del documento que corresponda.',
                     n=numero, tipo=tipo)
        if propio in congelados:
            return _('El documento "%(doc)s", del segmento %(n)s de este recibo, ya fue transmitido: cree una nota de ajuste Reemplazar para incluirlo.', doc=propio.display_name, n=numero)
        return False

    def _ne_espera_anterior(self):
        """Texto («queda pendiente...») si este documento debe ESPERAR a que el del segmento anterior sea aceptado por la DIAN, o False si puede seguir (H-F3-04, Q5 y Q7 del TL: el cron lo deja en espera y reintenta solo,
        es un bloqueo suave). ``UserError`` cuando NO puede salir hasta que el usuario corrija algo: la separación del mes está apagada, falta el documento anterior, el anterior fue rechazado o eliminado, o el XML
        ya generado lleva un CUNENov que ya no es el vigente del anterior (hay que regenerarlo). Solo el segmento 2 en adelante; la nota de ajuste y el segmento 1 no esperan a nadie. NO VERIFICADO con la DIAN
        (doc 95 §4.3): que el orden de envío importe se deduce de NIE199a y NIE204a."""
        self.ensure_one()
        if self.segmento <= 1:
            return False
        if not self.company_id.l10n_co_ne_segmentar_mes:
            raise UserError(_(
                'El documento "%(doc)s" es el segmento %(n)s del mes, pero la compañía tiene apagada «Separar el mes en documentos por cambio de tipo de trabajador»: solo el administrador del sistema la '
                'activa, cuando la DIAN haya verificado cómo recibe el segundo documento (doc 95 §4). No se envía.', doc=self.display_name, n=self.segmento))
        if self.is_adjustment:
            return False            # la nota cuelga de SU original (``parent_id``), que ya se exige aceptado
        anterior = self.novedad_de_id
        if not anterior or anterior.legacy or anterior.eliminado:
            raise UserError(_(
                'El documento "%(doc)s" lleva una «Novedad» del documento anterior del mes, que no existe o fue eliminado: vuelva a preparar el mes de %(empleado)s.', doc=self.display_name, empleado=self.employee_id.name))
        if anterior.state == 'invoice_rejected':
            raise UserError(_(
                'La DIAN rechazó el documento anterior del mes ("%(anterior)s"). Corríjalo y genere su XML otra vez, y después genere de nuevo el XML de "%(doc)s": su «Novedad» apunta al CUNE del anterior.',
                anterior=anterior.display_name, doc=self.display_name))
        if anterior.state == 'invoice_accepted':
            if self.xml_attachment_id and self._ne_cunenov_del_xml() != anterior.cune:
                raise UserError(_(
                    'El XML de "%(doc)s" lleva la «Novedad» de un CUNE que ya no es el de "%(anterior)s". Genere de nuevo el XML de "%(doc)s".', doc=self.display_name, anterior=anterior.display_name))
            return False
        estado = dict(anterior._fields['state'].selection).get(anterior.state) or _('sin enviar')
        return _('El documento "%(doc)s" queda pendiente hasta que "%(anterior)s" sea aceptado por la DIAN (hoy: %(estado)s): su «Novedad» exige el documento anterior ya recibido (NIE199a y NIE204a).',
                 doc=self.display_name, anterior=anterior.display_name, estado=estado)

    def _ne_cunenov_del_xml(self):
        """El ``Novedad/@CUNENov`` del XML YA GENERADO (la fuente de lo que viaja a la DIAN), o ''."""
        self.ensure_one()
        try:
            return ne_xml_utils.cunenov_de_xml(base64.b64decode(self.xml_attachment_id.datas))
        except Exception:      # XML ilegible: se trata como no coincidente
            return ''

    def _ne_novedad_del_segmento(self, estricto=True):
        """``{'CUNENov', 'value'}`` de un documento que NO es el primero del mes (H-F3-04), o None. ``estricto``: sin el CUNE del anterior (su XML aún no se genera) es un error claro; al VALIDAR no lo es (se
        valida la fusión, no el orden de generación)."""
        self.ensure_one()
        if self.segmento <= 1 or self.is_adjustment:
            return None
        anterior = self.novedad_de_id
        if not (anterior and anterior.cune):
            if estricto:
                raise UserError(_(
                    'Genere primero el XML del documento anterior del mes ("%(anterior)s"): este documento lleva una «Novedad» con su CUNE.', anterior=anterior.display_name or _('sin documento anterior')))
            return None
        return {'CUNENov': anterior.cune, 'value': True}

    def _ne_validar_datos_recibo(self, slip):
        """Datos mínimos del empleado/contrato para generar el documento (sin los chequeos de estado del recibo)."""
        self.ensure_one()
        if not slip.employee_id.identification_id:
            raise UserError(_('El empleado %s no tiene número de identificación configurado.',
                              slip.employee_id.name))
        if not slip.contract_id:
            raise UserError(_('El recibo %s no tiene contrato asociado.', slip.number or slip.name))
        slip._ne_validar_cuenta_transferencia()
        slip.employee_id._l10n_co_nombre_dian()

    # ──────────────────────────────────────────────────────────────────
    # XML mensual: fusión de los recibos (doc 53 §5.3, §19; etapa 3)
    # ──────────────────────────────────────────────────────────────────
    def _ne_recibos_para_xml(self):
        """Recibos con los que se arma el XML (doc 53 §23.16, D-1 opción A).

        Un original: sus ``payslip_ids``. Una nota de ajuste NO reenlaza recibos: se derivan de la cadena (el
        documento padre y los de arriba, subiendo por ``parent_id``) más los propios, y solo cuentan los PAGADOS (un
        recibo cancelado del original sale solo). El M2O recibo → documento queda en el original. «Eliminar» no lleva
        recibos ni pagos en su XML: si ya no queda ninguno confirmado, toma de la cadena solo los datos generales.

        Q-111: mientras el documento se compone (``_ne_se_compone``) son los de hoy (una nota «Reemplazar» deja fuera los que hoy se pagan en otro mes); en cola o ya enviado, lo grabado de su XML (sin registro, como antes)."""
        self.ensure_one()
        compone = self._ne_se_compone()
        if not compone:
            grabados = self._ne_recibos_del_cune(self.cune)
            if grabados:
                return grabados
        if not self.is_adjustment:
            return self.payslip_ids
        recibos = self._ne_con_sus_padres().payslip_ids
        if not recibos and self._ne_es_nota_eliminar() and self.parent_id:          # un original que se quedó sin recibos: los datos generales salen de lo que la DIAN aceptó (solo lectura)
            return self.parent_id.sudo()._ne_recibos_aceptados().with_env(self.env)
        vigentes = recibos.filtered(lambda slip: slip.state in ('done', 'paid'))
        vigentes -= vigentes._ne_reembolsos()[0]      # .340: lo anulado por un reembolso confirmado no vuelve a componerse
        if compone and not self._ne_es_nota_eliminar():
            vigentes -= self._ne_pagados_en_otro_mes(vigentes)
        return recibos if not vigentes and self._ne_es_nota_eliminar() else vigentes

    def _ne_pagados_en_otro_mes(self, recibos):
        """De ``recibos``, los que hoy tienen su primera fecha de pago fuera del mes del documento. Uno sin fecha no se saca: la nota se detiene con su motivo, como siempre."""
        self.ensure_one()

        def otro_mes(recibo):
            try:
                return recibo.sudo()._ne_fecha_pago().replace(day=1) != self.period
            except UserError:
                return False
        return recibos.filtered(otro_mes)

    def _ne_reembolsados_pagados_del_mes(self):
        """Recibos del empleado, de un pago con reembolso confirmado, que figuran pagados en el mes del documento: por su fecha de pago según la fuente o, si solo están marcados «Pagado», por su fecha de cierre o su
        «Hasta». ``_ne_reembolsos`` dice de cada uno si el reembolso lo anula (entonces detiene)."""
        self.ensure_one()
        Recibo = self.env['hr.payslip'].sudo()
        dominio = [('company_id', '=', self.company_id.id), ('employee_id', '=', self.employee_id.id), ('state', 'in', ('done', 'paid'))]
        del_pago = Recibo
        for reembolso in Recibo.search(dominio + [('credit_note', '=', True)]):
            del_pago |= Recibo.search(reembolso._ne_rete_mismo_pago() + dominio + [('credit_note', '=', False), ('l10n_co_ne_is_adjustment', '=', False)])

        def en_el_mes(recibo):
            fechas = recibo._ne_pagos_vigentes() or ([recibo.paid_date or recibo.date_to] if recibo.state == 'paid' else [])
            return self.period in {fecha.replace(day=1) for fecha in fechas}
        return del_pago.filtered(en_el_mes)

    def _ne_con_sus_padres(self):
        """Este documento y los de arriba, subiendo por ``parent_id`` (con guarda de ciclos)."""
        self.ensure_one()
        documentos = padre = self
        while padre.parent_id and padre.parent_id not in documentos:
            padre = padre.parent_id
            documentos |= padre
        return documentos

    def _ne_es_nota_eliminar(self):
        self.ensure_one()
        return bool(self.is_adjustment and self.adjustment_type == '2')

    def _ne_texto_nota_sin_pago(self):
        """Q-36 (decisión del TL): en una nota «Reemplazar» que todavía se puede generar, el motivo de cada recibo de la cadena sin fecha de pago (con cualquiera de las dos fuentes) y cómo sale de la nota el que no se pagará; vacío si no hay ninguno."""
        self.ensure_one()
        if not (self.is_adjustment and not self._ne_es_nota_eliminar() and self._ne_estado_ante_dian() in (False, 'invoice_rejected') and self.company_id.l10n_co_ne_fuente_fecha_pago):
            return ''
        motivos = []
        for recibo in self.sudo()._ne_recibos_para_xml().sorted('date_to'):      # solo lectura (las fechas pueden salir de asientos que quien opera la nómina no ve)
            try:
                recibo._ne_fechas_pago()
            except UserError as error:
                motivos.append(error.args[0])
        if not motivos:
            return ''
        return _('%s Un recibo que no se va a pagar sale de la nota al cancelarlo; el que se pague en otro mes sale solo cuando tenga su fecha de pago.', ' '.join(motivos))

    # ──────────────────────────────────────────────────────────────────
    # Pagos vigentes (clase A, .335): ningún XML se genera ni se envía con un pago anulado
    # ──────────────────────────────────────────────────────────────────
    def _ne_exigir_pagos_vigentes(self, contra_el_xml=False):
        """La ÚNICA comprobación, usada por «Generar XML» y por las precondiciones de envío (al encolar y en el cron): cada recibo del XML sigue confirmado o pagado y su primera fecha de pago, según la fuente
        de la compañía, cae en el mes del documento. Con ``contra_el_xml`` (envío), además cada ``FechaPago`` del XML ya generado sigue siendo una fecha de pago de esos recibos. «Eliminar» no lleva pagos."""
        self.ensure_one()
        self._ne_exigir_recibos_libres()          # Q-111: va aquí para que un reintento la corra DESPUÉS de consultar por CUNE
        if self._ne_es_nota_eliminar():
            return
        recibos = self._ne_recibos_para_xml().sudo().sorted('date_to')
        anulados, dudas = (recibos | self._ne_reembolsados_pagados_del_mes())._ne_reembolsos()          # .341: también el que se pagó DESPUÉS de armar el XML sin él
        problemas, vigentes = list(dudas), set()
        for recibo in recibos:
            if recibo.state not in ('done', 'paid'):
                problemas.append(_('El recibo "%s" ya no está confirmado ni pagado.', recibo.display_name))
                continue
            if recibo in anulados:
                problemas.append(_('El recibo "%s" fue anulado por un reembolso confirmado.', recibo.display_name))
                continue
            try:
                fechas = recibo._ne_fechas_pago()
            except UserError as error:
                problemas.append(str(error))
                continue
            if fechas[0].replace(day=1) != self.period:
                problemas.append(_('El recibo "%(recibo)s" tiene fecha de pago %(fecha)s, fuera del mes %(mes)s.', recibo=recibo.display_name, fecha=fechas[0], mes=self.period.strftime('%Y-%m')))
            vigentes.update(str(fecha) for fecha in fechas)
        if contra_el_xml and not problemas:
            try:
                en_el_xml = ne_xml_utils.fechas_de_pago_de_xml(base64.b64decode(self.xml_attachment_id.datas))
            except Exception:      # XML ilegible: no se puede saber qué pagos lleva
                problemas.append(_('No se pueden leer las fechas de pago del XML generado.'))
            else:
                if en_el_xml - vigentes:
                    problemas.append(_('El XML generado lleva un pago del %(fechas)s que ya no es el de sus recibos (%(recibos)s).',
                                       fechas=', '.join(sorted(en_el_xml - vigentes)), recibos=', '.join(recibos.mapped('display_name'))))
        # .341: un XML que nunca viajó solo sale (y solo se genera) si lleva lo que hoy se compondría; los totales, con la misma función que lo arma.
        hoy = None
        if not problemas and not self.incierto and (not self._ne_estado_ante_dian() or self._ne_rechazado_por_regenerar()):
            hoy = self.sudo()._ne_composicion_de_hoy()          # solo lectura, como la comprobación de los pagos de arriba: sin exigir permiso contable
        if hoy is not None and hoy != self.payslip_ids:
            problemas.append(_('Hoy el documento llevaría otros recibos (%s).', self._ne_texto_de_la_diferencia(hoy)))
        elif hoy is not None and contra_el_xml:
            try:
                en_el_xml = ne_xml_utils.totales_de_xml(base64.b64decode(self.xml_attachment_id.datas))
                distintos = False
                if any(valor is not None for valor in en_el_xml):          # se compara lo que el XML declara
                    totales = self.sudo()._collect_documento_data()['totales']          # solo se usan los dos totales
                    distintos = any(valor is None or abs(valor - float(totales[clave])) > 0.005 for valor, clave in zip(en_el_xml, ('DevengadosTotal', 'DeduccionesTotal')))
            except Exception as error:      # sin poder compararlo no se envía
                problemas.append(_('No se puede comprobar que el XML generado corresponda a los recibos de hoy: %s', error))
            else:
                if distintos:
                    problemas.append(_('Los totales del XML generado ya no son los de los recibos de hoy.'))
        # .340: la nota deriva sus recibos de la cadena y deja fuera los anulados; un XML armado ANTES del reembolso todavía los lleva. Solo si la cadena tiene anulados se comparan los totales.
        if contra_el_xml and not problemas and self.is_adjustment and self._ne_con_sus_padres().payslip_ids._ne_reembolsos()[0]:
            try:
                datos = [recibo._collect_payslip_data() for recibo in recibos]
                en_el_xml = ne_xml_utils.totales_de_xml(base64.b64decode(self.xml_attachment_id.datas))
                actuales = [sum(float(d.get(clave) or 0.0) for d in datos) for clave in ('devengados_total', 'deducciones_total')]
                distintos = any(valor is None or abs(valor - actual) > 0.01 for valor, actual in zip(en_el_xml, actuales))
            except Exception as error:      # sin poder compararlo no se envía
                problemas.append(_('No se puede comprobar que el XML generado corresponda a los recibos vigentes: %s', error))
            else:
                if distintos:
                    problemas.append(_('Los totales del XML generado no son los de los recibos vigentes de la nota (%(recibos)s): lleva un recibo anulado por un reembolso.',
                                       recibos=', '.join(recibos.mapped('display_name'))))
        if not problemas:
            return
        if self.state == 'invoice_sending_failed':
            que_hacer = _('Tuvo un envío fallido y su XML pudo haber llegado a la DIAN: no se regenera. Consulte su estado por CUNE; si la DIAN lo aceptó, corríjalo con una nota de ajuste. Solo se reintenta '
                          'cuando el pago vuelva a estar registrado como viaja en el XML.')
        elif self.is_adjustment:
            que_hacer = _('Vuelva a preparar el mes del empleado («Enviar y Procesar» desde sus recibos) y genere el XML otra vez. Un recibo que no se va a pagar sale de la nota al cancelarlo.')
        else:
            que_hacer = _('Vuelva a preparar el mes del empleado («Enviar y Procesar» desde sus recibos) y genere el XML otra vez.')
        raise UserError(_('El documento "%(doc)s" no se puede generar ni enviar: %(problemas)s %(que_hacer)s', doc=self.display_name, problemas=' '.join(problemas), que_hacer=que_hacer))

    @api.model
    def _ne_tras_perder_un_pago(self, recibos):
        """Los ``recibos`` perdieron un pago. Con el envío en curso el cambio no se permite. Un documento que nunca viajó no puede quedar enviable: sale de la cola (no hay botón para sacarlo a mano) y su XML
        se descarta. Uno con envío fallido (o incierto) conserva su XML porque pudo haber llegado: si está en la cola, esta consulta primero por CUNE y no lo reenvía con el pago cambiado
        (``_ne_enviar_uno``). Pendiente o aceptado no se toca (se corrige con una nota de ajuste), ni la nota «Eliminar»."""
        for recibo in recibos.sudo():
            propio = recibo.l10n_co_ne_documento_id
            for doc in propio._ne_cadena():
                if doc.legacy or doc.eliminado or doc._ne_es_nota_eliminar() or doc._ne_estado_ante_dian() not in (False, 'invoice_sending_failed') or propio not in doc._ne_con_sus_padres():
                    continue
                if (doc.sending_data or {}).get('en_curso'):
                    raise UserError(_('No se puede cambiar el pago del recibo "%(recibo)s": el documento "%(doc)s" que lo lleva se está enviando a la DIAN en este momento. Espere el resultado e inténtelo otra vez.',
                                      recibo=recibo.display_name, doc=doc.display_name))
                if doc._ne_estado_ante_dian() or doc.incierto:
                    if doc.is_being_sent:
                        # Se escribe la fila: si la cola está enviando a la vez, la base detecta el cruce en lugar de que el envío no se entere.
                        doc.sending_data = dict(doc.sending_data, pago_perdido=fields.Datetime.to_string(fields.Datetime.now()))
                        doc.message_post(body=_('El recibo "%s" perdió su pago (anulado, en borrador, cancelado o con otra fecha): este envío fallido no se reenvía así. La cola consulta primero por CUNE si la DIAN '
                                                'ya tiene el documento.', recibo.display_name), message_type='comment', subtype_xmlid='mail.mt_note')
                elif doc.is_being_sent or doc.xml_attachment_id:
                    doc.write({'sending_data': False, 'xml_attachment_id': False, 'cune': False, 'etapa': 'draft'})
                    doc.message_post(body=_('El recibo "%s" perdió su pago (anulado, en borrador, cancelado o con otra fecha): el XML sin enviar se descartó y el documento no está en la cola de envío. Vuelva a '
                                            'preparar el mes.', recibo.display_name), message_type='comment', subtype_xmlid='mail.mt_note')

    def _ne_predecesor(self):
        """Bloque ``predecesor`` de una nota de ajuste: número, CUNE y fecha de emisión del documento padre (NIAE190 y
        NIAE192). Sin padre aceptado, sin su XML o sin su ``FechaGen`` es un error claro, nunca un valor vacío."""
        self.ensure_one()
        padre = self.parent_id
        if not padre:
            raise UserError(_('La nota de ajuste "%s" no tiene documento original (padre).', self.display_name))
        if padre.state != 'invoice_accepted' or padre.eliminado:
            # Un documento eliminado conserva su último intento aceptado: no es un padre válido (doc 53 §26b).
            raise UserError(_('La nota de ajuste "%(nota)s" solo se arma contra un documento aceptado por la DIAN '
                              'y no eliminado (el original está: %(estado)s).', nota=self.display_name,
                              estado=_('Eliminado por nota de ajuste') if padre.eliminado else
                              (dict(padre._fields['state'].selection).get(padre.state) or _('Sin enviar'))))
        if not (padre.consecutive and padre.cune):
            raise UserError(_('El documento original "%s" no tiene consecutivo o CUNE.', padre.display_name))
        if self.adjustment_ref_cune != padre.cune:
            raise UserError(_('El CUNE de referencia de la nota "%s" no es el del documento original.',
                              self.display_name))
        if not padre.xml_attachment_id:
            raise UserError(_('Falta el XML del documento original "%s": no se puede leer su fecha de emisión.',
                              padre.display_name))
        try:
            fecha = nota_ajuste.fecha_gen_de_xml(base64.b64decode(padre.xml_attachment_id.datas))
        except Exception:   # XML ilegible: error claro, no un valor vacío
            fecha = ''
        if not fecha:
            raise UserError(_('No se pudo leer la fecha de emisión (FechaGen) del XML del documento original "%s".',
                              padre.display_name))
        return nota_ajuste.predecesor(padre.consecutive, padre.cune, fecha)

    def _ne_periodo(self, contrato):
        """Bloque ``Periodo`` del documento mensual (D3): liquidación desde max(1.º del mes, ingreso) hasta el fin del
        contrato si termina antes del fin de mes, o hasta el fin de mes. Si el contrato terminó ANTES del mes del
        documento (último pago o liquidación al mes siguiente), el periodo es el del mes en que terminó: nunca el
        inicio queda después del fin. FechaRetiro sale solo de las liquidaciones del documento (``_ne_fecha_retiro``).
        TiempoLaborado 360/30 con el día de ingreso incluido (D19, Anexo §8.3.1)."""
        self.ensure_one()
        primero = self.period
        ultimo = (primero.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        inicio = max(primero, contrato.date_start) if contrato.date_start else primero
        fin = min(ultimo, contrato.date_end) if contrato.date_end else ultimo
        # H-F3-04, regla PROVISIONAL aprobada por el TL (23-nov, Q4; NO VERIFICADA con la DIAN, doc 95 §4.2): con el mes partido en segmentos, el periodo de liquidación de cada documento es el
        # primer y el último día cubiertos por SUS recibos, recortados al mes y al contrato. FechaIngreso y TiempoLaborado siguen como siempre. Con un solo segmento no cambia nada.
        desde = [contrato.date_start]
        if len(self._ne_segmentar(self.company_id, self._ne_recibos_del_mes(self.company_id, self.employee_id, self.period))) > 1:
            cubiertos = self._ne_recibos_para_xml()
            if cubiertos:
                desde.append(min(cubiertos.mapped('date_from')))
                inicio = max(inicio, desde[-1])
                fin = min(fin, max(cubiertos.mapped('date_to')))
        if inicio > fin:    # lo liquidado terminó antes del mes del documento: del 1.º del mes en que termina (o del ingreso / primer día cubierto, si es posterior) a ese fin
            inicio = max([fin.replace(day=1)] + [dia for dia in desde if dia])
        ahora = _dt.now(pytz.timezone('America/Bogota'))
        return {
            'FechaIngreso': str(contrato.date_start) if contrato.date_start else '',
            'FechaRetiro': self._ne_recibos_para_xml()._ne_fecha_retiro(),
            'FechaLiquidacionInicio': str(inicio),
            'FechaLiquidacionFin': str(fin),
            'TiempoLaborado': str(dian_utils.compute_worked_time_360(contrato.date_start, fin, inclusive=True)),
            'FechaGen': ahora.strftime('%Y-%m-%d'),
        }

    def _collect_documento_data(self, consecutivo=None, validando=False):
        """Diccionario del documento mensual para ``nomina_xml_builder``: los datos de cada recibo (código existente,
        sin reescribir constructores) fusionados por ``documento_merge``. ``consecutivo`` provisional (con prefijo)
        solo para armar la numeración cuando el documento aún no tiene el suyo; no gasta ninguno."""
        self.ensure_one()
        predecesor = self._ne_predecesor() if self.is_adjustment else None   # sin padre aceptado: error claro
        recibos = self._ne_recibos_para_xml().sorted('date_to')
        if not recibos:
            raise UserError(_('El documento "%s" no tiene recibos.', self.display_name))
        contrato = self.contract_id or recibos[-1].contract_id
        if self._ne_es_nota_eliminar():
            fechas = [str(self.period)]          # <Eliminar> no lleva FechasPagos; la fusión solo exige que haya una: un pago anulado no impide eliminar
        else:
            try:
                fechas = sorted({str(f) for slip in recibos for f in slip._ne_fechas_pago()})
            except UserError:
                sin_pago = self._ne_texto_nota_sin_pago()      # Q-36: en una nota se dice además cómo sale de ella
                if not sin_pago:
                    raise
                raise UserError(sin_pago) from None
        # Q-77: «PeriodoNomina» sale del calendario de pago del MISMO contrato que da el «Periodo»; la nota «Eliminar» no lo lleva.
        periodo_nomina = False if self._ne_es_nota_eliminar() else contrato._ne_periodo_nomina()
        if not periodo_nomina and not self._ne_es_nota_eliminar():
            raise UserError(contrato._ne_texto_sin_programar_pago(self.employee_id))
        datos_recibos = [slip._collect_payslip_data() for slip in recibos]
        try:
            datos = documento_merge.fusionar_documento(
                datos_recibos, fechas, self._ne_periodo(contrato), periodo_nomina)
        except documento_merge.ErrorFusion as error:
            raise UserError(_(
                'No se pueden fusionar los recibos del mes de %(empleado)s (%(mes)s): %(error)s%(ayuda)s',
                empleado=self.employee_id.name, mes=self.period.strftime('%Y-%m'), error=str(error),
                ayuda=_(' Si el cambio es de tipo de trabajador, el administrador del sistema puede activar «Separar el mes en documentos por cambio de tipo de trabajador» (Ajustes > Nómina): un documento por tramo, '
                        'con la «Novedad» del anterior. Hoy NO está verificado con la DIAN (doc 95 §4).') if not self.company_id.l10n_co_ne_segmentar_mes else ''))
        # §5.4: el CUNE depende de ValDev/ValDed/ValTol; un error de suma es un rechazo de la DIAN.
        descuadres = documento_merge.conciliar_fusion(datos_recibos, datos)
        if descuadres:
            raise UserError(_('La fusión de los recibos no cuadra: %s', ' '.join(descuadres)))
        if not self._ne_es_nota_eliminar():
            recibos._ne_completar_basico(datos)     # mes sin sueldo: «Basico» obligatorio con 0 días y 0.00, o error claro
        company = self.company_id
        numero = self.consecutive or consecutivo or ''
        prefijo = self._ne_prefijo()
        modo = company.l10n_co_ne_operation_mode_ids
        datos['numero_secuencia'] = dict(
            datos.get('numero_secuencia', {}), Prefijo=prefijo, Numero=numero,
            Consecutivo=numero[len(prefijo):] if prefijo and numero.startswith(prefijo) else numero)
        datos['proveedor_xml'] = dict(
            datos.get('proveedor_xml', {}),
            SoftwareSC=dian_utils.compute_software_security_code(modo.software_id, modo._ne_pin_del_software(), numero)
            if numero else '')
        novedad = self._ne_novedad_del_segmento(estricto=not validando)   # H-F3-04: del segmento 2 en adelante, «Novedad» con el CUNE del anterior (Anexo NIE199 y NIE204)
        if novedad:
            datos['novedad'] = novedad
        if self.is_adjustment:
            # Nota de ajuste (Anexo §5.5.8): TipoXML 103, ``novedad`` con el CUNE de referencia y la sección
            # <Reemplazar> o <Eliminar> armada por el servicio (sin duplicar el código del recibo).
            datos['informacion_general'] = dict(datos.get('informacion_general', {}), TipoXML='103')
            datos['novedad'] = {'CUNENov': self.adjustment_ref_cune, 'value': True}
            if self.adjustment_type == '2':
                datos['tipo_nota'] = '2'
                datos['eliminar'] = nota_ajuste.eliminar_desde(datos, predecesor)
            else:
                datos['tipo_nota'] = '1'
                datos['reemplazar'] = nota_ajuste.reemplazar_desde(datos, predecesor)
        return datos

    def _ne_construir_xml(self, datos):
        """XML del documento: nota de ajuste o nómina individual (ambos sin CUNE ni firma)."""
        self.ensure_one()
        if self.is_adjustment:
            return nomina_xml_builder.build_nota_ajuste_v2(datos)
        return nomina_xml_builder.build_nomina_individual_v2(datos)

    def _ne_xml_sin_firmar(self, consecutivo=None):
        """XML mensual sin CUNE ni firma (para validar o previsualizar; no gasta consecutivo)."""
        self.ensure_one()
        return self._ne_construir_xml(self._collect_documento_data(consecutivo))

    def _ne_validar_xml(self):
        """Alertas que dependen del XML (se llaman desde ``_ne_validar``): la fusión debe ser posible y, D4, un
        documento sin Salud ni FondoPension solo avisa (p. ej. un mes con un solo pago de prima, que no lleva salud ni
        pensión; sin bloqueo)."""
        self.ensure_one()
        alertas = []
        if not self._ne_recibos_para_xml():
            return alertas
        try:
            datos = self._collect_documento_data(consecutivo='PRE', validando=True)
        except UserError as error:
            return [{'key': 'xml', 'level': 'danger', 'message': str(error)}]
        nit = self.env.ref('l10n_co.rut', raise_if_not_found=False)
        if nit and self.employee_id.work_contact_id.l10n_latam_identification_type_id == nit:
            # Anexo, tabla 5.2.1: el codigo 31 (NIT) pasa el esquema, pero un trabajador (persona natural) se identifica
            # con Cedula, PPT, Cedula de extranjeria o Pasaporte: regla de negocio de InSoTech (David, 2026-11-14).
            alertas.append({'key': 'tipo_documento_trabajador', 'level': 'danger', 'message': _(
                'El empleado %(empleado)s está identificado con NIT. Un trabajador (persona natural) se identifica con '
                'Cédula de ciudadanía, Cédula de extranjería, PPT o Pasaporte: corrija el Tipo de documento en '
                'Contactos (contacto de trabajo del empleado) antes de enviar. El código 31 (NIT) pasa el esquema del '
                'Anexo (tabla 5.2.1) pero no corresponde a un trabajador.', empleado=self.employee_id.name)})
        if self.is_adjustment and self.adjustment_type == '2':
            return alertas   # <Eliminar> no lleva totales ni deducciones: no hay nada que conciliar
        dif_dev, dif_ded = documento_merge.diferencias_nodos(datos)
        if dif_dev or dif_ded:
            alertas.append({'key': 'totales_nodos', 'level': 'warning', 'message': _(
                'Los totales no son la suma de los nodos del XML (devengados %(dev)s, deducciones %(ded)s de '
                'diferencia): revise los conceptos antes de enviar.', dev=dif_dev, ded=dif_ded)})
        deducciones = datos.get('deducciones', {})
        if 'Salud' not in deducciones or 'FondoPension' not in deducciones:
            alertas.append({'key': 'sin_seguridad_social', 'level': 'warning', 'message': _(
                'El documento queda sin Salud o sin FondoPension (por ejemplo, un mes solo con prima): revíselo '
                'antes de enviarlo.')})
        diferencias = self._ne_conciliar_comprobantes()
        if diferencias:
            alertas.append({'key': 'conciliacion_comprobantes', 'level': 'warning', 'message': _(
                'Los comprobantes de pago no cuadran con los totales del documento en: %s. Suele deberse a líneas del '
                'recibo sin nodo en el XML de la DIAN; revíselas. El XML no se modifica.',
                '; '.join(self._ne_texto_diferencia(d) for d in diferencias))})
        return alertas

    # Representación gráfica oficial (Frente 5, C6a): solo para un documento ACEPTADO por la DIAN.
    def _ne_datos_representacion(self):
        """Datos de la representación gráfica (Res. 13/2021 art. 24: contenido mínimo de los arts. 5 y 17 y QR) leídos del
        XML validado del documento. Solo existe para un documento aceptado por la DIAN, con CUNE y consecutivo reales:
        nunca para borradores, pendientes, rechazados, eliminados ni migrados. No recalcula nada."""
        self.ensure_one()
        estado = dict(self._fields['state'].selection).get(self.state) or _('sin enviar')
        if self.legacy or self.eliminado:
            raise UserError(_('El documento "%s" está migrado o eliminado: no tiene representación gráfica.',
                              self.display_name))
        if self.state != 'invoice_accepted':
            raise UserError(_(
                'El documento "%(doc)s" no está aceptado por la DIAN (estado: %(estado)s): la representación gráfica '
                'solo se genera para documentos aceptados.', doc=self.display_name, estado=estado))
        if not (self.cune and self.consecutive and self.xml_attachment_id):
            raise UserError(_('El documento "%s" no tiene CUNE, consecutivo o XML validado.', self.display_name))
        try:
            return representacion_grafica.datos_representacion(self.xml_attachment_id.raw)
        except representacion_grafica.ErrorRepresentacion as error:
            raise UserError(_('No se puede generar la representación gráfica de "%(doc)s": %(error)s',
                              doc=self.display_name, error=str(error)))

    # Conciliación comprobante de pago ↔ documento mensual (Frente 5, C4): el comprobante (desglose del recibo, lo que
    # se le muestra al empleado) debe cuadrar con los valores del recibo que viajan al XML (devengados, deducciones y
    # su diferencia). Solo ALERTA: no bloquea y no toca el XML.
    _NE_UMBRAL_CONCILIACION = 1.0       # un peso: el XML lleva 2 decimales y las líneas pueden traer fracciones

    def _ne_conciliar_comprobantes(self):
        """Recibos del documento cuyo desglose del comprobante no cuadra con los totales que van al XML:
        ``[{'recibo', 'dev', 'ded', 'neto', 'motivo'}]`` con la diferencia (comprobante - XML) de devengado,
        deducciones y neto. Vacío si todo cuadra. Un recibo sin línea de neto se informa con su motivo (no falla).
        Solo lee: no escribe ni cambia el XML."""
        self.ensure_one()
        diferencias = []
        for recibo in self._ne_recibos_para_xml().sorted('date_to'):
            datos = recibo._collect_payslip_data()
            dev_xml = float(datos.get('devengados_total') or 0.0)
            ded_xml = float(datos.get('deducciones_total') or 0.0)
            try:
                desglose = recibo._ne_desglose()
            except UserError as error:
                diferencias.append({'recibo': recibo, 'dev': 0.0, 'ded': 0.0, 'neto': 0.0, 'motivo': str(error)})
                continue
            dev = desglose['devengado'] - desglose['anterior'] - dev_xml          # Q-134
            ded = desglose['deducciones'] - ded_xml
            neto = desglose['neto'] + desglose['consignado'] - desglose['anterior'] - (dev_xml - ded_xml)          # Q-78: van en el XML y no en el neto; Q-134: van en el neto y no en este XML
            if max(abs(dev), abs(ded), abs(neto)) >= self._NE_UMBRAL_CONCILIACION:
                diferencias.append({'recibo': recibo, 'dev': dev, 'ded': ded, 'neto': neto, 'motivo': False})
        return diferencias

    @api.model
    def _ne_texto_diferencia(self, diferencia):
        """Texto de una diferencia de conciliación (nombra el recibo y los importes)."""
        recibo = diferencia['recibo']
        if diferencia['motivo']:
            return '%s (%s)' % (recibo.display_name, diferencia['motivo'])
        moneda = recibo.company_id.currency_id
        return _('%(recibo)s (devengado %(dev)s, deducciones %(ded)s, neto %(neto)s)', recibo=recibo.display_name,
                 dev=moneda.format(diferencia['dev']), ded=moneda.format(diferencia['ded']),
                 neto=moneda.format(diferencia['neto']))

    # ──────────────────────────────────────────────────────────────────
    # Generar y firmar (etapa 3b): consecutivo, CUNE, firma y adjunto
    # ──────────────────────────────────────────────────────────────────
    def _ne_prefijo_nomina(self):
        """Prefijo de nómina electrónica de la compañía. Sin prefijo configurado es un error claro (``res.company._ne_prefijo_consecutivo``, .304: una sola fuente)."""
        self.ensure_one()
        return self.company_id._ne_prefijo_consecutivo(False)

    def _ne_prefijo_ajuste(self):
        """Prefijo de las notas de ajuste de la compañía. Sin prefijo es un error claro."""
        self.ensure_one()
        return self.company_id._ne_prefijo_consecutivo(True)

    def _ne_prefijo(self):
        """Prefijo del consecutivo de ESTE documento: el de ajuste para una nota, el de nómina para un original."""
        self.ensure_one()
        return self.company_id._ne_prefijo_consecutivo(self.is_adjustment)

    def _ne_siguiente_consecutivo(self):
        """Siguiente consecutivo oficial de la compañía (la misma secuencia no_gap del ciclo por recibo): UNA sola función, ``res.company._ne_tomar_consecutivo`` (.304), con los controles de
        número ya enviado, secuencia atrasada y número ya asignado; sin secuencia o sin prefijo es un error claro, no hay fallback."""
        self.ensure_one()
        return self.company_id._ne_tomar_consecutivo(self.is_adjustment)

    def _ne_intentos_reales(self):
        """Los intentos que sí fueron un envío a la DIAN (sin las validaciones en demo)."""
        self.ensure_one()
        return self.intento_ids.filtered(lambda i: i.state != 'invoice_demo')

    def _ne_envios_sin_rechazo(self):
        """El último envío de cada CUNE que NO terminó rechazado (pendiente, fallido o aceptado): con alguno no se genera otro XML. Un envío fallido seguido del rechazo del MISMO CUNE ya tiene veredicto."""
        self.ensure_one()
        ultimos = {intento.identifier: intento for intento in self._ne_intentos_reales().sorted(lambda i: (i.datetime or _dt.min, i.id))}
        return [intento for intento in ultimos.values() if intento.state != 'invoice_rejected']

    def _ne_numero_se_conserva(self, prefijo):
        """¿El XML que se va a generar lleva el consecutivo que el documento ya tiene? David, 27-nov-2026 (anula D-a del doc 53 §23.15): el número solo se consume cuando la DIAN lo acepta. Se conserva si nunca
        viajó, o si el ÚLTIMO envío de cada CUNE con ese número fue un rechazo (un fallo de conexión seguido del rechazo del MISMO CUNE ya tiene veredicto; un fallo posterior al rechazo, o de otro CUNE, no),
        ningún envío con ese número fue aceptado, ninguno recibió la regla 90 y no viajó en otro documento de la compañía. NO VERIFICADO que la DIAN admita repetirlo (Anexo V1.0,
        regla 90: «Solo se podrá transmitir una única vez el Número»): si contesta 90, ver ``_ne_dejar_por_conciliar``."""
        self.ensure_one()
        if not self.consecutive or not self.consecutive.startswith(prefijo):
            return False
        envios = self._ne_intentos_reales().filtered(lambda i: i.numero == self.consecutive)
        if not envios:
            return True
        ultimos = {intento.identifier: intento for intento in envios.sorted(lambda i: (i.datetime or _dt.min, i.id))}
        return (all(i.state == 'invoice_rejected' for i in ultimos.values()) and not any(i.state == 'invoice_accepted' or i._ne_recibio_regla_90() for i in envios)
                and not self.company_id._ne_numero_en_otro(self.consecutive, documento=self))

    def action_generar_xml(self):
        """Genera el XML mensual firmado: revalida, toma consecutivo (después de una corrida en seco), arma el
        XML fusionado, calcula el CUNE (depende de los totales fusionados), lo inserta, firma con XAdES-BES y
        guarda el adjunto. El documento queda 'ready' con su consecutivo, CUNE y XML (sin estado 'generado',
        doc 53 §18.6); un fallo después de tomar el número lo devuelve con el rollback (secuencia no_gap)."""
        self.env['l10n.co.ne.documento.mixin']._ne_exigir_administrador_de_nomina()      # H-F2-03: llega al certificado: solo el administrador de nomina
        self.ensure_one()
        # Se genera si nunca se envió, o si cada XML enviado terminó rechazado: se corrige y se regenera en el MISMO documento, con CUNE nuevo (el número, según ``_ne_numero_se_conserva``). Aceptado,
        # pendiente, incierto, eliminado o con un fallo de envío sin veredicto (se reintenta con el mismo XML) no se regeneran.
        if self.incierto or self.eliminado or not (self._ne_estado_ante_dian() in (False, 'invoice_rejected') and not self._ne_envios_sin_rechazo()):
            raise UserError(_(
                'El XML solo se genera para un documento en estado "Borrador", "Listo" o "Rechazado" que no se '
                'haya enviado con éxito (hoy: %s).',
                dict(self._fields['state'].selection).get(self.state) or dict(self._fields['etapa'].selection).get(self.etapa)))
        self._ne_validar()
        bloqueos = [a['message'] for a in (self.alertas or []) if a['level'] == 'danger']
        if bloqueos:
            raise UserError(_('El documento tiene bloqueos: %s', ' '.join(bloqueos)))
        self._ne_exigir_pagos_vigentes()
        company = self.company_id
        prefijo = self._ne_prefijo()
        if not self._ne_numero_se_conserva(prefijo):
            self._ne_xml_sin_firmar('%s1' % prefijo)   # corrida en seco: los errores de datos salen ANTES del número
            self.consecutive = self._ne_siguiente_consecutivo()
        datos = self._collect_documento_data()
        xml_bytes = self._ne_construir_xml(datos)
        cune = self._ne_calcular_cune(datos)
        if cune in self._ne_intentos_reales().mapped('identifier'):      # los envíos se distinguen SOLO por el CUNE (el número puede repetirse)
            raise UserError(_('El XML nuevo del documento "%s" tendría el mismo CUNE que uno ya enviado: genérelo otra vez en unos segundos.', self.display_name))
        xml_bytes = ne_xml_utils.insertar_cune_y_qr(xml_bytes, cune, company._ne_dian_qr_host())
        llave, cert_pem, cert_der, cert_obj, cadena = xml_signer.load_from_certificate(company._get_ne_certificate())
        firmado = xml_signer.sign_xml(
            xml_bytes=xml_bytes, private_key=llave, cert_pem=cert_pem, cert_der=cert_der, cert_obj=cert_obj,
            cert_chain=cadena)
        nit = (company.vat or 'SIN_NIT').replace('-', '').strip()
        recibos_del_xml = self._ne_recibos_para_xml()          # Q-111: antes de escribir el CUNE nuevo
        self.write({'cune': cune, 'xml_recibo_ids': [(6, 0, recibos_del_xml.ids)]})
        self.xml_attachment_id = self.env['ir.attachment'].create({
            'name': 'ne_%s_%s.xml' % (nit, self.consecutive), 'type': 'binary', 'datas': base64.b64encode(firmado),
            'res_model': self._name, 'res_id': self.id, 'mimetype': 'application/xml'})
        _logger.info('XML mensual generado para %s (CUNE: %s)', self.display_name, cune)
        return True

    def _ne_calcular_cune(self, datos):
        """CUNE del documento mensual (Anexo §8.1.1.4): ValDev/ValDed/ValTol son los totales FUSIONADOS."""
        self.ensure_one()
        company = self.company_id
        info = datos['informacion_general']
        totales = datos['totales']
        # Nota Eliminar: el Anexo §8.1.1.4 fija ValDev=ValDed=ValTol=0.00 y DocEmp=0 (no lee los totales).
        es_eliminar = bool(self.is_adjustment and self.adjustment_type == '2')
        valores = nota_ajuste.cune_valores(
            es_eliminar, {} if es_eliminar else totales, self.employee_id.identification_id or '')
        cune, _raw = cune_service.compute_cune(
            num_ne=self.consecutive, fec_ne=info['FechaGen'], hor_ne=info['HoraGen'],
            val_dev=valores['val_dev'], val_ded=valores['val_ded'],
            val_tol=valores['val_tol'], nit_ne=dian_utils.clean_nit(company.vat),
            doc_trab=valores['doc_trab'], cl_ne='103' if self.is_adjustment else '102',
            software_pin=company.l10n_co_ne_operation_mode_ids._ne_pin_del_software() or '',
            tipo_amb=company.l10n_co_ne_environment or '2')
        return cune

    # ──────────────────────────────────────────────────────────────────
    # Enviar a la DIAN (doc 53 §23.12 3.1, §23.15)
    # ──────────────────────────────────────────────────────────────────
    def _ne_fuera_de_plazo(self):
        """True si el plazo de transmisión (``fecha_limite``; para una nota, el de D4) ya venció. Un documento migrado
        (legacy) no tiene plazo."""
        self.ensure_one()
        return bool(self.fecha_limite and not self.legacy and fields.Date.context_today(self) > self.fecha_limite)

    def _ne_exigir_plazo(self, confirmado=False):
        """Bloqueo por plazo vencido (doc 53 §28.8, D7): política PROPIA de la compañía (apagada por defecto), no un
        rechazo de la DIAN (el Anexo no valida el plazo). Con el bloqueo activo y el plazo vencido, el documento solo
        se encola/envía si un administrador de nómina confirmó el envío extemporáneo."""
        self.ensure_one()
        if self.company_id.l10n_co_ne_bloquear_extemporaneo and self._ne_fuera_de_plazo() and not confirmado:
            raise UserError(_(
                'El plazo de transmisión del documento "%(doc)s" venció el %(fecha)s y la compañía exige confirmar el '
                'envío extemporáneo: marque "Confirmo envío extemporáneo" en Enviar y Procesar (solo el administrador de '
                'nómina puede confirmarlo).', doc=self.display_name, fecha=self.fecha_limite))

    def _ne_precondiciones_envio(self, confirmado=None, permitir_espera=False, comprobar_pagos=True):
        """UserError local, ANTES de tocar la DIAN: sin intento, sin consecutivo gastado. ``confirmado`` (envío
        extemporáneo): al encolar lo trae quien confirma; el cron lo lee de la cola (``sending_data``), así no puede
        saltarse el bloqueo."""
        self.ensure_one()
        nombre_estado = dict(self._fields['state'].selection).get(self.state)
        if self.legacy:
            raise UserError(_(
                'El documento "%s" es un documento migrado del ciclo por recibo: se reporta por recibo.',
                self.display_name))
        if self.eliminado:
            raise UserError(_('El documento "%s" ya fue eliminado por una nota de ajuste.', self.display_name))
        # H-F3-04: el segmento 2 en adelante no sale con la separación del mes apagada (error claro) ni antes de que el anterior sea aceptado. ``permitir_espera``: al ENCOLAR se acepta esperar (el cron lo
        # deja en espera y reintenta solo); al ENVIAR no.
        espera = self._ne_espera_anterior()
        if espera and not permitir_espera:
            raise UserError(espera)
        if self.is_adjustment:
            # La nota solo se envía contra el ÚLTIMO documento aceptado de su cadena, vigente y no eliminado (§23.16).
            padre = self.parent_id
            if not padre or padre.state != 'invoice_accepted' or padre.eliminado \
                    or padre != padre._ne_ultimo_aceptado():
                raise UserError(_(
                    'La nota de ajuste "%s" ya no cuelga del último documento aceptado de su cadena (o este fue '
                    'eliminado): no se envía. Cree una nota nueva.', self.display_name))
        if self.incierto:
            raise UserError(_('El documento "%s" tiene un envío incierto: consulte su estado primero.',
                              self.display_name))
        if self.state in ('invoice_pending', 'invoice_accepted'):
            raise UserError(_('El documento "%(doc)s" ya fue enviado a la DIAN (estado: %(estado)s).',
                              doc=self.display_name, estado=nombre_estado))
        if self.state == 'invoice_rejected':
            raise UserError(_(
                'La DIAN rechazó el XML vigente del documento "%s". Corrija los datos y use «Enviar y Procesar», '
                'que genera el XML otra vez: el mismo XML no se reenvía.', self.display_name))
        if self.etapa != 'ready' or not (self.cune and self.consecutive and self.xml_attachment_id):
            falta = _('Genere el XML del documento "%s" antes de enviarlo.', self.display_name)
            raise UserError(' '.join(filter(None, [falta, self._ne_texto_nota_sin_pago()])))
        if comprobar_pagos:
            self._ne_exigir_pagos_vigentes(contra_el_xml=True)
        # .304 (doc 77, A): el número de este documento no pudo haber viajado ya en otro (p. ej. tras restaurar o mover la secuencia).
        self.company_id._ne_exigir_numero_sin_viajar(self.consecutive, self.is_adjustment, documento=self)
        if confirmado is None:
            confirmado = bool((self.sending_data or {}).get('extemporaneo_confirmado'))
        self._ne_exigir_plazo(confirmado)
        self._ne_bloquear_en_habilitacion()
        self.company_id._l10n_co_ne_validar_config()

    def _ne_bloquear_en_habilitacion(self):
        """El documento mensual solo habla con la DIAN en Producción hasta la etapa 5 (D-b): una compañía en ambiente
        de pruebas o con el proceso de certificación activo se atiende por recibo."""
        self.ensure_one()
        company = self.company_id
        if company.l10n_co_ne_environment == '2' or company.l10n_co_ne_certification_process:
            raise UserError(_(
                'La compañía "%s" está en habilitación (ambiente de pruebas o proceso de certificación): en '
                'habilitación el ciclo es por recibo hasta que el documento mensual pase a habilitación. El '
                'documento mensual solo se transmite y se consulta en Producción.', company.name))

    def _ne_enviar_uno(self):
        """Envía UN documento a la DIAN y registra el resultado en un intento nuevo.

        No lanza por lo que responda o por lo que falle en la DIAN (queda en el intento: un fallo de conexión
        es "Envío fallido", reintentable con el MISMO consecutivo, CUNE y XML, nunca rechazo). Lanza UserError solo
        por precondiciones locales, antes de llamar. El ``state`` del documento se recalcula solo.

        H-DIAN-03 (doc 107): si el último envío del mismo CUNE falló (pudo haber llegado), primero se consulta por CUNE y solo se reenvía si la DIAN contesta que no lo conoce. La regla 90 de un envío
        no es un rechazo: se concilia por CUNE y, sin veredicto, el documento queda incierto.

        Returns:
            ``l10n.co.ne.documento.intento`` creado (o el anterior, conciliado o aún fallido, cuando no se reenvió); vacío si el reintento se detuvo porque un recibo perdió su pago (sale de la cola).
        """
        self.ensure_one()
        company = self.company_id
        previo = self._ultimo_intento()
        reintento = bool(previo) and previo.state == 'invoice_sending_failed' and previo.identifier == self.cune and not company.l10n_co_ne_demo_mode
        # Un reintento consulta antes por CUNE (el envío pudo haber llegado): los pagos se comprueban después, y solo si se va a reenviar.
        self._ne_precondiciones_envio(comprobar_pagos=not reintento)
        if reintento:
            consulta = self._ne_reconsultar_por_cune()
            if previo.state != 'invoice_sending_failed':          # la DIAN ya tenía el veredicto
                self.sending_data = False
                return previo
            if consulta.veredicto != dian_respuesta.NO_CONOCIDO:
                self._ne_nota_una_vez(_(
                    'No se reenvió: la consulta por CUNE no permite saber si la DIAN ya tiene este documento (%s). Solo se reenvía cuando la DIAN contesta que no lo conoce.',
                    consulta.mensaje or consulta.veredicto), 'No se reenvió: la consulta por CUNE')
                return previo
            try:
                self._ne_exigir_pagos_vigentes(contra_el_xml=True)
            except UserError as error:          # sin lanzar: la evidencia de la consulta se conserva
                self.sending_data = False
                self.message_post(body=_('La DIAN contestó que no conoce el CUNE y no se reenvió: %s', error), message_type='comment', subtype_xmlid='mail.mt_note')
                return previo.browse()
        xml = base64.b64decode(self.xml_attachment_id.datas)
        nit = (company.vat or 'SIN_NIT').replace('-', '').strip()
        filename = 'ne_%s_%s.xml' % (nit, self.consecutive)
        exchange = self.env['l10n.co.ne.exchange']
        respuesta = {}
        ya_procesado = False
        if company.l10n_co_ne_demo_mode:
            # Modo Demo: validación local, sin transmitir (mismo criterio que el ciclo por recibo).
            estado, zip_key = 'invoice_demo', ''          # Q-44: nunca «Aceptado» sin la DIAN
            message_json = {
                'is_valid': True, 'status_code': '00', 'detail': '', 'errors': [], 'transport': False, 'fault': [],
                'status': _('Validado localmente en Modo Demo (sin transmisión real a la DIAN).')}
        else:
            llave, cert_pem, _der, _cert_obj, cadena = xml_signer.load_from_certificate(company._get_ne_certificate())
            company._ne_exigir_cadena_completa(cadena)          # Q-147
            endpoint = company._ne_dian_endpoint()
            respuesta = soap_client.send_nomina_sync(
                xml_bytes=xml, filename=filename, private_key=llave, cert_pem=cert_pem, endpoint=endpoint,
                timeout=company._ne_config_int_param(
                    'l10n_co_nomina_electronica.soap_timeout_seconds', soap_client.SOAP_TIMEOUT))
            resultado = dian_respuesta.interpretar_respuesta(respuesta, contexto=dian_respuesta.CONTEXTO_ENVIO)
            estado = _ESTADO_INTENTO_POR_VEREDICTO[resultado.veredicto]
            ya_procesado = resultado.veredicto == dian_respuesta.YA_PROCESADO
            zip_key = resultado.zip_key
            message_json = dian_message.build_message_json(respuesta)
            exchange = self.env['l10n.co.ne.exchange'].create_exchange(
                company, 'send_sync', endpoint, respuesta, self.payslip_ids, documento=self)
        intento = self.env['l10n.co.ne.documento.intento'].create({
            'documento_id': self.id, 'datetime': fields.Datetime.now(), 'state': estado,
            'identifier': self.cune, 'zip_key': zip_key or False, 'numero': self.consecutive,
            'file_name': filename, 'sha256': hashlib.sha256(xml).hexdigest(),
            'attachment_id': self.xml_attachment_id.id, 'message_json': message_json,
            'test_environment': company.l10n_co_ne_environment == '2',
            'certification_process': bool(company.l10n_co_ne_certification_process),
            'exchange_id': exchange.id or False, 'ya_procesado': ya_procesado})
        intento._ne_guardar_application_response(respuesta)           # E-1: constancia de la DIAN legible (.xml)
        vals = {'sending_data': False}
        if zip_key:
            vals['zip_key'] = zip_key
        self.write(vals)
        self._ne_tras_veredicto()
        self.message_post(
            body=_('Envío a la DIAN: %s.', dict(intento._fields['state'].selection).get(estado)),
            message_type='comment', subtype_xmlid='mail.mt_note')
        if ya_procesado:
            self._ne_conciliar_ya_procesado(intento)
        return intento

    def _ne_conciliar_ya_procesado(self, intento):
        """H-DIAN-03 (b): la DIAN contestó que ya había procesado el documento (regla 90: ya tiene ese número). Se consulta por el CUNE propio en el acto; si no queda ACEPTADO, queda INCIERTO (fuera de la
        cola, por conciliar): nunca rechazado ni reintentable por sí solo."""
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                self._ne_reconsultar_por_cune()
        except Exception:   # noqa: BLE001 -- el intento ya está registrado: pase lo que pase, queda incierto
            _logger.exception('Documento %s: no se pudo consultar por CUNE tras la respuesta «procesado anteriormente»', self.id)
        if intento.state != 'invoice_accepted':
            self.incierto = True
            self._ne_nota_por_conciliar(intento.numero)

    def _ne_nota_por_conciliar(self, numero):
        self._ne_nota_una_vez(_(
            'La DIAN contestó que ya había procesado el número %(numero)s (regla 90) y no hay un documento aceptado con el CUNE de este envío: queda por conciliar. Puede estar aceptado con otro CUNE (otro '
            'sistema o una respuesta perdida): revíselo en la DIAN y use «Consultar estado DIAN por CUNE»; no genere otro XML. Solo si en la DIAN no hay ningún documento aceptado con este número, el '
            'administrador de nómina usa «Usar el siguiente número».', numero=numero), 'ya había procesado el número %s (regla 90)' % numero)

    def _ne_dejar_por_conciliar(self, intento, respuesta, exchange):
        """Una consulta sin documento aceptado sobre un envío con la regla 90 (o que la trae): el envío queda «Pendiente», incierto y marcado. Nada lo convierte por sí solo en rechazado (la siguiente
        generación tomaría el número siguiente y podría reportar dos veces la nómina) ni en «Envío fallido» (reenviar el mismo XML daría otra vez la regla 90): solo ``action_usar_numero_siguiente``."""
        self.ensure_one()
        mensaje = dian_message.build_message_json(respuesta)
        if intento:
            valores = {'state': 'invoice_pending', 'ya_procesado': True}
            if not intento._ne_recibio_regla_90():
                valores['message_json'] = mensaje          # si ya la tenía, se conserva la respuesta que la trajo
            intento.write(valores)
        else:
            intento = self.env['l10n.co.ne.documento.intento'].create({
                'documento_id': self.id, 'datetime': fields.Datetime.now(), 'state': 'invoice_pending', 'identifier': self.cune, 'numero': self.consecutive, 'ya_procesado': True,
                'attachment_id': self.xml_attachment_id.id, 'message_json': mensaje, 'exchange_id': exchange.id or False,
                'test_environment': self.company_id.l10n_co_ne_environment == '2', 'certification_process': bool(self.company_id.l10n_co_ne_certification_process)})
        self.incierto = True
        self._ne_nota_por_conciliar(intento.numero)

    def action_usar_numero_siguiente(self):
        """Única salida de un envío con la regla 90 que la consulta por CUNE no resolvió (TL, 27-nov-2026): el administrador de nómina declara que verificó en la DIAN que no hay documento aceptado con
        ese número. El envío queda rechazado y la siguiente generación toma un número NUEVO. No llama a la DIAN."""
        self.env['l10n.co.ne.documento.mixin']._ne_exigir_administrador_de_nomina()
        self.ensure_one()
        intento = self._ne_envio_por_conciliar()
        if not intento:
            raise UserError(_('El documento "%s" no tiene un envío con la regla 90 por conciliar.', self.display_name))
        intento.write({'state': 'invoice_rejected', 'ya_procesado': True})
        self.write({'incierto': False, 'sending_data': False})
        self.message_post(body=_(
            'Verifiqué en la DIAN que no hay documento aceptado con este número: usar el siguiente (número %(numero)s, confirmado por %(usuario)s).',
            numero=intento.numero, usuario=self.env.user.name), message_type='comment', subtype_xmlid='mail.mt_note')
        return True

    # Entrega de la representación gráfica y el XML al empleado (Frente 5, C6c). Solo tras la aceptación de la DIAN (patrón
    # de facturación: el correo sale después de la DIAN y solo si fue aceptado). Un fallo de correo NO cambia el estado DIAN.
    NE_MARCA_REPRESENTACION = 'Representación gráfica y XML enviados por correo'
    NE_PLANTILLA_REPRESENTACION_XMLID = 'l10n_co_nomina_electronica.mail_template_representacion_grafica'
    NE_REPORTE_REPRESENTACION_XMLID = 'l10n_co_nomina_electronica.action_report_representacion_grafica'

    def _ne_tras_veredicto(self):
        """Lo que sigue a un veredicto de la DIAN (envío síncrono, reconsulta o consulta por CUNE): aplicar la eliminación
        de una nota y, si se pidió, entregar la representación al empleado."""
        self._ne_aplicar_eliminacion()
        self._ne_avisar_composicion()
        self._ne_entregar_representacion_si_acepta()

    def _ne_entregar_representacion_si_acepta(self):
        """Para cada documento con la intención registrada y ya ACEPTADO por la DIAN, envía la representación. Nunca
        lanza: un fallo (sin correo, sin plantilla, error de render o de cola) queda como nota en el chatter y no cambia
        el estado DIAN; la intención se consume en ambos casos (se reintenta marcando de nuevo la casilla)."""
        for doc in self.filtered(lambda d: d.entregar_representacion and d.state == 'invoice_accepted'):
            try:
                with self.env.cr.savepoint():
                    doc._ne_enviar_representacion()
            except Exception as error:   # no se traga: queda en el chatter y en el log
                _logger.error('Fallo al enviar la representación del documento %s: %s', doc.display_name, error)
                doc.message_post(
                    body=_('Fallo al enviar la representación gráfica y el XML por correo: %s', error),
                    message_type='comment', subtype_xmlid='mail.mt_note')
            doc.entregar_representacion = False

    def _ne_zip_representacion(self):
        """Adjunto ZIP del documento: la representación gráfica (PDF) y el XML validado, con
        ``ir.attachment._build_zip_from_attachments`` (helper nativo). Se REUTILIZA el existente (mismo nombre). No es un
        contenedor definido por la DIAN: es una comodidad de este módulo."""
        self.ensure_one()
        self._ne_datos_representacion()          # solo para un documento aceptado, con XML y QR
        nombre = 'Nomina_electronica_%s.zip' % self.consecutive
        existente = self.env['ir.attachment'].search([
            ('res_model', '=', self._name), ('res_id', '=', self.id), ('name', '=', nombre)], limit=1)
        if existente:
            return existente
        reporte = self.env.ref(self.NE_REPORTE_REPRESENTACION_XMLID, raise_if_not_found=False)
        if not reporte:
            raise UserError(_('No se encontró el reporte de la representación gráfica (%s).',
                              self.NE_REPORTE_REPRESENTACION_XMLID))
        pdf, _tipo = self.env['ir.actions.report'].sudo()._render_qweb_pdf(reporte.id, self.ids)
        Adjunto = self.env['ir.attachment']
        piezas = Adjunto.create([
            {'name': 'Representacion_grafica_%s.pdf' % self.consecutive, 'raw': pdf, 'mimetype': 'application/pdf'},
            {'name': '%s.xml' % self.consecutive, 'raw': self.xml_attachment_id.raw, 'mimetype': 'application/xml'}])
        try:
            contenido = piezas._build_zip_from_attachments()
        finally:
            piezas.unlink()
        return Adjunto.create({
            'name': nombre, 'raw': contenido, 'mimetype': 'application/zip', 'res_model': self._name,
            'res_id': self.id})

    def _ne_enviar_representacion(self, template=None):
        """Envía al correo del contacto de trabajo del empleado el ZIP (PDF de la representación + XML validado), por la
        cola nativa de correo. Solo para un documento aceptado. Deja nota en el chatter."""
        self.ensure_one()
        correo = self.employee_id.work_contact_id.email
        if not correo:
            raise UserError(_('El empleado %s no tiene correo en su contacto de trabajo.', self.employee_id.name))
        template = template or self.env.ref(self.NE_PLANTILLA_REPRESENTACION_XMLID, raise_if_not_found=False)
        if not template:
            raise UserError(_('No se encontró la plantilla de correo "%s".', self.NE_PLANTILLA_REPRESENTACION_XMLID))
        adjunto = self._ne_zip_representacion()
        valores = {'email_to': correo, 'attachment_ids': [(6, 0, adjunto.ids)]}
        # Remitente: el usuario que envía (patron de la plantilla nativa de la colilla). Si lo envia el sistema (el cron
        # que recibe la aceptacion) no hay usuario humano: se deja el remitente por defecto del servidor de correo.
        if not self.env.user._is_superuser() and self.env.user.email:
            valores['email_from'] = self.env.user.email_formatted
        mail_id = template.send_mail(self.id, force_send=False, email_values=valores)
        if not self.env['mail.mail'].sudo().browse(mail_id).exists():
            raise UserError(_('La plantilla "%s" no generó el correo.', template.display_name))
        self.message_post(
            body=_('%(marca)s a %(correo)s.', marca=self.NE_MARCA_REPRESENTACION, correo=correo),
            message_type='comment', subtype_xmlid='mail.mt_note')
        return True

    def _ne_solicitar_entrega_representacion(self):
        """Desde Enviar y Procesar: si el documento ya está aceptado, envía la representación al momento; si no, registra
        la intención y la envía el cron/consulta que reciba la aceptación. Devuelve un texto de aviso o False."""
        self.ensure_one()
        if self.legacy or self.eliminado:
            raise UserError(_('El documento "%s" está migrado o eliminado: no tiene representación gráfica.',
                              self.display_name))
        ya_enviada = any(self.NE_MARCA_REPRESENTACION in str(m.body or '') for m in self.message_ids)
        aviso = _('%s: ya se había enviado la representación gráfica y el XML por correo antes.',
                  self.display_name) if ya_enviada else False
        self.entregar_representacion = True
        if self.state == 'invoice_accepted':
            self._ne_entregar_representacion_si_acepta()
        return aviso

    def _ne_aplicar_eliminacion(self):
        """Una nota Eliminar ACEPTADA marca a su padre como eliminado (``eliminado_por_id`` = la nota). Rechazada o
        pendiente no cambia nada; una Reemplazar aceptada deja al padre como histórico (§23.16, 6c)."""
        for nota in self:
            if nota.is_adjustment and nota.adjustment_type == '2' and nota.state == 'invoice_accepted' \
                    and nota.parent_id and not nota.parent_id.eliminado:
                nota.parent_id.write({'eliminado': True, 'eliminado_por_id': nota.id})
                nota.parent_id.message_post(
                    body=_('Eliminado por la nota de ajuste "%s".', nota.display_name),
                    message_type='comment', subtype_xmlid='mail.mt_note')

    # ──────────────────────────────────────────────────────────────────
    # Cola de envío y cron (doc 53 §23.17, 7b). Patrón de ``account.move.send``: ``sending_data`` + ``_trigger`` + cron.
    # ──────────────────────────────────────────────────────────────────
    _CRON_ENVIO_XMLID = 'l10n_co_nomina_electronica.ir_cron_ne_documento_send'

    def _ne_commit(self):
        """Único punto de ``commit`` de la cola (como ``_can_commit`` del nativo): un commit dentro de una prueba
        rompería su transacción, así que no se hace cuando hay una prueba en curso; las pruebas lo parchean."""
        if not modules.module.current_test:
            self.env.cr.commit()

    def _ne_cron_envio(self):
        # sudo: ``ir.cron`` solo lo lee el administrador del sistema y quien encola es el administrador de NÓMINA
        # (mismo criterio del nativo ``account.move.send``: consultar/disparar la acción planificada con sudo).
        cron = self.env.ref(self._CRON_ENVIO_XMLID, raise_if_not_found=False)
        if not cron:
            raise UserError(_('Falta la acción planificada del envío de documentos de nómina electrónica '
                              '(%s).', self._CRON_ENVIO_XMLID))
        return cron.sudo()

    def _ne_encolar(self, confirmo_extemporaneo=False):
        """Pone los documentos en la cola de envío. NO envía: lo hace el cron.

        Corre las MISMAS precondiciones de ``_ne_enviar_uno`` (el error sale ahora, no horas después) y exige que no
        estén ya en la cola. Es atómico: si uno falla, ninguno se encola. ``sending_data`` lleva autor, hora y el
        estado de reintentos; se dispara el cron una sola vez.

        ``confirmo_extemporaneo`` (D7): con el bloqueo por plazo activo, un documento fuera de plazo solo se encola si
        lo confirma un administrador de nómina; queda constancia (usuario, fecha y plazo vencido) en el chatter y en
        la cola, y el cron la respeta."""
        if confirmo_extemporaneo and not (self.env.is_superuser()
                                          or self.env.user.has_group('hr_payroll.group_hr_payroll_manager')):
            raise AccessError(_('Solo el administrador de nómina puede confirmar un envío extemporáneo.'))
        cron = self._ne_cron_envio()
        if not cron.active:
            raise UserError(_('La acción planificada de envío de nómina electrónica está archivada: actívela en '
                              'Ajustes > Técnico > Acciones planificadas para poder encolar envíos.'))
        for doc in self:
            if doc.is_being_sent:
                raise UserError(_('El documento "%s" ya está en la cola de envío.', doc.display_name))
            doc._ne_precondiciones_envio(confirmado=confirmo_extemporaneo, permitir_espera=True)
        ahora = fields.Datetime.to_string(fields.Datetime.now())
        for doc in self:
            datos = {
                'author_user_id': self.env.user.id, 'author_partner_id': self.env.user.partner_id.id,
                'queued_at': ahora, 'intentos': 0, 'proximo': ahora}
            if confirmo_extemporaneo and doc.company_id.l10n_co_ne_bloquear_extemporaneo and doc._ne_fuera_de_plazo():
                datos['extemporaneo_confirmado'] = {
                    'user_id': self.env.user.id, 'fecha': str(fields.Date.context_today(self)),
                    'plazo': str(doc.fecha_limite)}
                doc.message_post(
                    body=_('Envío extemporáneo confirmado por %(usuario)s el %(fecha)s: el plazo de transmisión venció '
                           'el %(plazo)s.', usuario=self.env.user.name, fecha=fields.Date.context_today(self),
                           plazo=doc.fecha_limite),
                    message_type='comment', subtype_xmlid='mail.mt_note')
            doc.sending_data = datos
        if self:
            cron._trigger()
        return self

    @api.model
    def _ne_espera_reintento(self, intentos, company):
        """Minutos de espera tras ``intentos`` fallos de transporte seguidos: base × 2^(n-1) con tope (5, 10, 20, 40, 60)."""
        base = company._ne_config_int_param('l10n_co_nomina_electronica.send_retry_minutes', 5)
        tope = company._ne_config_int_param('l10n_co_nomina_electronica.send_retry_max_minutes', 60)
        return min(base * 2 ** (intentos - 1), tope)

    def _ne_avisar_autor(self, partner_id, titulo, mensaje, advertencia=False):
        """Notificación nativa del bus (``simple_notification``, sin JavaScript propio) al autor del envío."""
        if partner_id:
            self.env['bus.bus']._sendone(
                self.env['res.partner'].browse(partner_id), 'simple_notification',
                {'title': titulo, 'message': mensaje, 'warning': advertencia})

    @api.model
    def _ne_barrido_en_curso(self, ahora):
        """Un envío ``en_curso`` más viejo que ``send_stale_minutes`` sin intento posterior es un proceso que murió
        durante el envío: el documento pasa a ``incierto`` (pudo llegar a la DIAN) y se avisa al autor. Con un intento
        posterior solo se limpia la cola. Un ``en_curso`` reciente no se toca (otro proceso puede estar enviando)."""
        company = self.env.company
        minutos = company._ne_config_int_param('l10n_co_nomina_electronica.send_stale_minutes', 15)
        limite = ahora - timedelta(minutes=minutos)
        for doc in self.sudo().search([('sending_data', '!=', False)]):
            datos = doc.sending_data or {}
            if not datos.get('en_curso'):
                continue
            desde = fields.Datetime.to_datetime(datos['en_curso'])
            if desde > limite:
                continue
            if doc.intento_ids.filtered(lambda i: i.create_date and i.create_date >= desde):
                doc.sending_data = False
                continue
            doc.write({'incierto': True, 'sending_data': False})
            doc.message_post(
                body=_('El proceso se interrumpió durante el envío a la DIAN: el documento queda como envío incierto. '
                       'Consulte su estado.'), message_type='comment', subtype_xmlid='mail.mt_note')
            doc._ne_avisar_autor(datos.get('author_partner_id'), _('Envío interrumpido'), _(
                'El envío de "%s" se interrumpió: consulte su estado en la DIAN.', doc.display_name), True)
            self._ne_commit()

    @api.model
    def _cron_enviar_cola(self):
        """Cron de envío: procesa la cola de documentos, uno por uno y aislados.

        1. Barrido de envíos interrumpidos. 2. Por compañía colombiana y fuera de habilitación, hasta
        ``send_batch_size`` documentos con ``proximo`` vencido (orden: mes e id), con candado de fila. 3. Por
        documento: COMMIT PREVIO de ``en_curso`` ANTES de llamar a la DIAN y otro al terminar (un ZipKey ya recibido
        no se pierde). Aceptado, rechazado o pendiente no se reintentan; un fallo de transporte sí, con espera
        creciente; un ``UserError`` local no; una excepción inesperada deja el documento ``incierto`` (nunca un fallo
        reintentable: pudo haber llegado a la DIAN)."""
        ahora = fields.Datetime.now()
        self._ne_barrido_en_curso(ahora)
        resultados = {}   # author_partner_id -> {'aceptado': n, ...}
        quedan = False
        companias = self.env['res.company'].sudo().search([
            ('partner_id.country_id.code', '=', 'CO'), ('l10n_co_ne_environment', '=', '1'),
            ('l10n_co_ne_certification_process', '=', False)])
        for company in companias:
            vencidos = self.sudo().search([
                ('company_id', '=', company.id), ('sending_data', '!=', False),
                ('legacy', '=', False), ('eliminado', '=', False)], order='period, id').filtered(
                lambda d: not (d.sending_data or {}).get('en_curso') and not (d.sending_data or {}).get('error')
                and fields.Datetime.to_datetime((d.sending_data or {}).get('proximo') or ahora) <= ahora)
            lote = company._ne_config_int_param('l10n_co_nomina_electronica.send_batch_size', 10)
            if len(vencidos) > lote:
                quedan = True
            vencidos = vencidos[:lote]
            if vencidos:
                self.env.cr.execute(
                    'SELECT id FROM l10n_co_ne_documento WHERE id IN %s FOR UPDATE SKIP LOCKED', (tuple(vencidos.ids),))
                vencidos = vencidos.browse([row[0] for row in self.env.cr.fetchall()])
            for doc in vencidos:
                if not doc.sending_data:
                    continue      # salió de la cola mientras se procesaba el lote (un recibo suyo perdió su pago)
                datos = dict(doc.sending_data)
                resumen = resultados.setdefault(datos.get('author_partner_id') or 0, {})
                # H-F3-04 (Q5 y Q7 del TL): el segmento 2 en adelante espera, sin error, a que el anterior sea aceptado; se reintenta solo (es un documento con plazo de 10 días hábiles). Un problema que el
                # usuario debe corregir (anterior rechazado, XML con un CUNENov viejo, separación apagada) sí es un error local, como cualquier otro.
                try:
                    espera = doc._ne_espera_anterior()
                except UserError as error:
                    doc.sending_data = {'error': str(error), 'author_partner_id': datos.get('author_partner_id')}
                    doc.message_post(body=_('No se envió el documento desde la cola: %s', error),
                                     message_type='comment', subtype_xmlid='mail.mt_note')
                    resumen['fallido'] = resumen.get('fallido', 0) + 1
                    self._ne_commit()
                    continue
                if espera:
                    datos['proximo'] = fields.Datetime.to_string(fields.Datetime.now() + timedelta(minutes=self._ne_espera_reintento(1, company)))
                    doc.sending_data = datos
                    doc._ne_nota_una_vez(espera, 'queda pendiente hasta que')      # una sola vez: el cron vuelve a pasar cada pocos minutos
                    self._ne_commit()
                    continue

                def contar(clave, _r=resumen):
                    _r[clave] = _r.get(clave, 0) + 1
                datos['en_curso'] = fields.Datetime.to_string(fields.Datetime.now())
                doc.sending_data = datos
                self._ne_commit()                      # commit previo: ANTES de llamar a la DIAN
                try:
                    with self.env.cr.savepoint():
                        intento = doc._ne_enviar_uno()
                except UserError as error:
                    doc.sending_data = {'error': str(error), 'author_partner_id': datos.get('author_partner_id')}
                    doc.message_post(body=_('No se envió el documento desde la cola: %s', error),
                                     message_type='comment', subtype_xmlid='mail.mt_note')
                    contar('fallido')
                except Exception as error:   # noqa: BLE001 -- pudo llegar a la DIAN: incierto, no reintento
                    _logger.exception('Cola de envío: error inesperado enviando el documento %s', doc.id)
                    doc.write({'incierto': True, 'sending_data': False})
                    doc.message_post(body=_('Error inesperado durante el envío (%s): el documento queda como envío '
                                            'incierto. Consulte su estado.', error),
                                     message_type='comment', subtype_xmlid='mail.mt_note')
                    contar('incierto')
                else:
                    if not intento:        # reintento detenido: un recibo perdió su pago; ya salió de la cola, con nota
                        contar('fallido')
                    elif intento.state == 'invoice_sending_failed':
                        intentos = int(datos.get('intentos') or 0) + 1
                        maximo = company._ne_config_int_param('l10n_co_nomina_electronica.send_max_retries', 5)
                        if intentos <= maximo:
                            espera = self._ne_espera_reintento(intentos, company)
                            doc.sending_data = {
                                'author_user_id': datos.get('author_user_id'),
                                'author_partner_id': datos.get('author_partner_id'),
                                'queued_at': datos.get('queued_at'), 'intentos': intentos,
                                'extemporaneo_confirmado': datos.get('extemporaneo_confirmado'),
                                'proximo': fields.Datetime.to_string(fields.Datetime.now() + timedelta(minutes=espera))}
                            contar('reintento')
                        else:
                            doc.write({'sending_data': False, 'incierto': True})          # H-DIAN-03: pudo haber llegado
                            doc.message_post(body=_('Se agotaron los reintentos de envío: el documento queda como envío incierto. Use «Consultar estado DIAN por CUNE»: si la DIAN contesta que no lo conoce, '
                                                    'podrá enviarse otra vez con el mismo XML.'), message_type='comment', subtype_xmlid='mail.mt_note')
                            contar('incierto')
                    else:
                        contar({'invoice_accepted': 'aceptado', 'invoice_rejected': 'rechazado', 'invoice_demo': 'validado en demo'}.get(
                            intento.state, 'pendiente'))
                self._ne_commit()
        # Avisos al autor y limpieza de los errores locales ya notificados.
        for doc in self.sudo().search([('sending_data', '!=', False)]):
            if (doc.sending_data or {}).get('error'):
                doc.sending_data = False
        for partner_id, resumen in resultados.items():
            if partner_id and resumen:
                texto = _('Envío a la DIAN: %s.', ', '.join('%s %s' % (n, k) for k, n in sorted(resumen.items())))
                self._ne_avisar_autor(partner_id, _('Nómina electrónica'), texto,
                                      bool(resumen.get('fallido') or resumen.get('incierto')))
        if quedan:
            self._ne_cron_envio()._trigger()

    # ──────────────────────────────────────────────────────────────────
    # Reconsultar el estado en la DIAN (doc 53 §23.12 3.2, §23.3)
    # ──────────────────────────────────────────────────────────────────
    def _ne_precondiciones_consulta(self):
        """UserError local, ANTES de tocar la DIAN. Devuelve el intento que se consulta (el último)."""
        self.ensure_one()
        if self.legacy:
            raise UserError(_('El documento "%s" es un documento migrado del ciclo por recibo: se consulta por '
                              'recibo.', self.display_name))
        if self.eliminado:
            raise UserError(_('El documento "%s" ya fue eliminado por una nota de ajuste.', self.display_name))
        intento = self._ultimo_intento()
        if not intento or intento.state == 'invoice_demo':
            raise UserError(_('El documento "%s" no se ha enviado a la DIAN: no hay nada que consultar.',
                              self.display_name))
        if intento.state in ('invoice_accepted', 'invoice_rejected'):
            raise UserError(_('El último envío del documento "%(doc)s" ya tiene veredicto de la DIAN (%(estado)s).',
                              doc=self.display_name,
                              estado=dict(intento._fields['state'].selection).get(intento.state)))
        if not intento.zip_key:
            raise UserError(_('El último envío del documento "%s" no tiene ZipKey: no se puede consultar su estado.',
                              self.display_name))
        self._ne_bloquear_en_habilitacion()
        self.company_id._l10n_co_ne_validar_config()
        return intento

    def _ne_respuesta_es_de_este_documento(self, respuesta, intento):
        """Un ZIP = un documento. Si la respuesta trae un identificador (CUNE; si no, número), debe ser el de este
        envío; sin identificadores se identifica por el ZipKey consultado."""
        cunes = dian_respuesta.candidatos_cune(respuesta)
        if cunes:
            return intento.identifier in cunes
        numeros = dian_respuesta.candidatos_numero(respuesta)
        if numeros:      # un número vuelto a usar no distingue envíos: sin CUNE en la respuesta no se sabe de cuál habla
            return intento.numero in numeros and not self._ne_numero_viajo_con_otro_cune(intento)
        return True

    def _ne_nota_una_vez(self, texto, clave):
        """Aviso en el chatter sin repetirlo en cada consulta (el cron reconsulta cada pocos minutos). ``clave`` es
        una frase fija del aviso, sin comillas ni símbolos HTML (el cuerpo se guarda escapado)."""
        self.ensure_one()
        if not self.message_ids.filtered(lambda m: m.body and clave in str(m.body)):
            self.message_post(body=texto, message_type='comment', subtype_xmlid='mail.mt_note')

    def _ne_reconsultar(self):
        """Consulta a la DIAN el estado del último envío (``GetStatusZip`` por su ZipKey) y lo aplica.

        - ``aceptado`` / ``rechazado``: actualiza el MISMO intento (no crea otro) y limpia ``incierto``.
        - ``pendiente``: el intento sigue pendiente; pasadas ``recheck_max_hours`` desde el envío, el documento queda
          ``incierto`` (sale de la reconsulta automática y se concilia a mano).
        - ``nivel_set``: la DIAN respondió sobre el SET de pruebas, no sobre este documento: no resuelve nada.
        - ``error_transporte``: no cambia el estado.
        - Respuesta de otro documento (CUNE distinto) o con varios resultados: no cambia el estado y avisa.
        Siempre guarda la evidencia de la consulta (inmutable). Lanza UserError solo por precondiciones locales.

        Returns:
            ``dian_respuesta.ResultadoDian`` de la consulta.
        """
        self.ensure_one()
        intento = self._ne_precondiciones_consulta()
        company = self.company_id
        llave, cert_pem, _der, _cert_obj, _cadena = xml_signer.load_from_certificate(company._get_ne_certificate())
        endpoint = company._ne_dian_endpoint()
        respuesta = soap_client.get_status_zip(
            track_id=intento.zip_key, private_key=llave, cert_pem=cert_pem, endpoint=endpoint,
            timeout=company._ne_config_int_param(
                'l10n_co_nomina_electronica.soap_timeout_seconds', soap_client.SOAP_TIMEOUT))
        resultado = dian_respuesta.interpretar_respuesta(respuesta, contexto=dian_respuesta.CONTEXTO_CONSULTA)
        self.env['l10n.co.ne.exchange'].create_exchange(
            company, 'get_status_zip', endpoint, respuesta, self.payslip_ids, queried_zip_key=intento.zip_key,
            parent_exchange=intento.exchange_id, documento=self)
        veredicto = resultado.veredicto
        if veredicto == dian_respuesta.ERROR_TRANSPORTE:
            return resultado
        if veredicto == dian_respuesta.NIVEL_SET:
            self._ne_nota_una_vez(_(
                'La DIAN respondió sobre el SET de pruebas, no sobre este documento: %s. No se cambia el estado.',
                resultado.mensaje), 'respondió sobre el SET de pruebas')
            return resultado
        if len(respuesta.get('DianResponses') or []) > 1:
            self._ne_nota_una_vez(_(
                'La DIAN devolvió varios resultados para un envío de un solo documento: no se cambia el estado. '
                'Revise la evidencia de la consulta.'), 'varios resultados para un envío')
            return resultado
        if veredicto in (dian_respuesta.ACEPTADO, dian_respuesta.RECHAZADO) \
                and not self._ne_respuesta_es_de_este_documento(respuesta, intento):
            self._ne_nota_una_vez(_(
                'La respuesta de la DIAN corresponde a otro documento (no coincide el CUNE del envío): no se cambia '
                'el estado. Revise la evidencia de la consulta.'), 'corresponde a otro documento')
            return resultado
        message_json = dian_message.build_message_json(respuesta)
        if veredicto == dian_respuesta.RECHAZADO and (intento._ne_recibio_regla_90() or dian_respuesta.es_ya_procesado(respuesta)):
            self._ne_dejar_por_conciliar(intento, respuesta, intento.exchange_id)
            return resultado
        if veredicto in (dian_respuesta.ACEPTADO, dian_respuesta.RECHAZADO):
            intento.write({'state': _ESTADO_INTENTO_POR_VEREDICTO[veredicto], 'message_json': message_json})
            intento._ne_guardar_application_response(respuesta)       # E-1
            self._ne_tras_veredicto()
            if self.incierto:
                self.incierto = False                    # el veredicto concilió el envío incierto
            self.message_post(
                body=_('Consulta a la DIAN: %s.', dict(intento._fields['state'].selection).get(intento.state)),
                message_type='comment', subtype_xmlid='mail.mt_note')
            return resultado
        # pendiente
        vals = {}
        if intento.state != 'invoice_pending':
            vals['state'] = 'invoice_pending'
        if intento.message_json != message_json:
            vals['message_json'] = message_json
        if vals:
            intento.write(vals)
        horas = company._ne_config_int_param('l10n_co_nomina_electronica.recheck_max_hours', 72)
        if not self.incierto and intento.datetime and fields.Datetime.now() - intento.datetime > timedelta(hours=horas):
            self.incierto = True
            self.message_post(
                body=_('La DIAN no dio veredicto en %s horas: el envío queda incierto y sale de la reconsulta '
                       'automática. Consulte su estado a mano.', horas),
                message_type='comment', subtype_xmlid='mail.mt_note')
        return resultado

    def _ne_reconsultar_por_cune(self):
        """Consulta a la DIAN el estado del documento por su CUNE (``GetStatus``, Anexo §9.8) y lo aplica (doc 53
        §23.17, 7a / D-A). Sirve cuando se perdió el ZipKey (el proceso murió tras el envío y antes del commit).

        El formato real de la respuesta es NO VERIFICADO hasta el piloto de producción: lo que no se pueda interpretar
        con ``interpretar_respuesta``, una respuesta de otro documento (``XmlDocumentKey`` distinto del CUNE) o con
        varios resultados NO cambia el estado y el documento SIGUE incierto: nunca se asume un veredicto.

        - ``aceptado`` / ``rechazado``: actualiza el último intento pendiente o fallido de este CUNE; sin intento, crea
          uno (identifier = CUNE, con la evidencia enlazada). Limpia ``incierto`` y aplica la eliminación.
        - ``pendiente`` y ``error_transporte``: no cambian nada.
        Siempre guarda la evidencia. Lanza UserError solo por precondiciones locales.
        """
        self.ensure_one()
        if self.legacy:
            raise UserError(_('El documento "%s" es un documento migrado del ciclo por recibo: se consulta por '
                              'recibo.', self.display_name))
        if self.eliminado:
            raise UserError(_('El documento "%s" ya fue eliminado por una nota de ajuste.', self.display_name))
        if not self.cune:
            raise UserError(_('El documento "%s" no tiene CUNE: no se puede consultar por CUNE.', self.display_name))
        ultimo = self._ultimo_intento()
        if ultimo and ultimo.state in ('invoice_accepted', 'invoice_rejected') and ultimo.identifier == self.cune:
            raise UserError(_('El último envío del documento "%(doc)s" ya tiene veredicto de la DIAN (%(estado)s).',
                              doc=self.display_name,
                              estado=dict(ultimo._fields['state'].selection).get(ultimo.state)))
        self._ne_bloquear_en_habilitacion()
        self.company_id._l10n_co_ne_validar_config()
        company = self.company_id
        llave, cert_pem, _der, _cert_obj, _cadena = xml_signer.load_from_certificate(company._get_ne_certificate())
        endpoint = company._ne_dian_endpoint()
        respuesta = soap_client.get_status(
            track_id=self.cune, private_key=llave, cert_pem=cert_pem, endpoint=endpoint,
            timeout=company._ne_config_int_param(
                'l10n_co_nomina_electronica.soap_timeout_seconds', soap_client.SOAP_TIMEOUT))
        resultado = dian_respuesta.interpretar_respuesta(respuesta, contexto=dian_respuesta.CONTEXTO_CONSULTA)
        exchange = self.env['l10n.co.ne.exchange'].create_exchange(
            company, 'get_status', endpoint, respuesta, self.payslip_ids, documento=self)
        veredicto = resultado.veredicto
        if veredicto in (dian_respuesta.ERROR_TRANSPORTE, dian_respuesta.PENDIENTE):
            return resultado
        if veredicto == dian_respuesta.NO_CONOCIDO:
            # Un envío con la regla 90 nunca vuelve a «Envío fallido»: la DIAN ya tiene ese número (queda por conciliar).
            if self.incierto and (not ultimo or ultimo.state != 'invoice_pending') and not (ultimo and ultimo._ne_recibio_regla_90()):
                self._ne_liberar_no_conocido(ultimo, respuesta, exchange)
            return resultado
        if veredicto == dian_respuesta.NIVEL_SET:
            self._ne_nota_una_vez(_(
                'La DIAN respondió sobre el SET de pruebas, no sobre este documento: %s. No se cambia el estado.',
                resultado.mensaje), 'respondió sobre el SET de pruebas')
            return resultado
        if len(respuesta.get('DianResponses') or []) > 1:
            self._ne_nota_una_vez(_(
                'La DIAN devolvió varios resultados para la consulta por CUNE: no se cambia el estado. Revise la '
                'evidencia de la consulta.'), 'varios resultados para la consulta')
            return resultado
        cunes = dian_respuesta.candidatos_cune(respuesta)
        if not cunes or self.cune not in cunes:
            self._ne_nota_una_vez(_(
                'La respuesta de la DIAN no identifica este documento (no coincide el CUNE): no se cambia el estado '
                'y el documento sigue como estaba. Revise la evidencia de la consulta.'), 'no identifica este documento')
            return resultado
        estado = _ESTADO_INTENTO_POR_VEREDICTO[veredicto]
        message_json = dian_message.build_message_json(respuesta)
        propio = ultimo.filtered(lambda i: i.identifier == self.cune and i.state in ('invoice_pending', 'invoice_sending_failed'))
        if veredicto != dian_respuesta.ACEPTADO and (dian_respuesta.es_ya_procesado(respuesta) or (propio and propio._ne_recibio_regla_90())):
            self._ne_dejar_por_conciliar(propio, respuesta, exchange)
            return resultado
        if propio:
            vals = {'state': estado, 'message_json': message_json}
            if respuesta.get('ZipKey') and not ultimo.zip_key:
                vals['zip_key'] = respuesta['ZipKey']
            ultimo.write(vals)
            ultimo._ne_guardar_application_response(respuesta)        # E-1
        else:
            nuevo = self.env['l10n.co.ne.documento.intento'].create({
                'documento_id': self.id, 'datetime': fields.Datetime.now(), 'state': estado,
                'identifier': self.cune, 'numero': self.consecutive, 'zip_key': respuesta.get('ZipKey') or False,
                'message_json': message_json, 'exchange_id': exchange.id or False,
                'test_environment': company.l10n_co_ne_environment == '2',
                'certification_process': bool(company.l10n_co_ne_certification_process)})
            nuevo._ne_guardar_application_response(respuesta)         # E-1
        self._ne_tras_veredicto()
        if self.incierto:
            self.incierto = False
        self.message_post(
            body=_('Consulta a la DIAN por CUNE: %s.', dict(self.env['l10n.co.ne.documento.intento']._fields[
                'state'].selection).get(estado)),
            message_type='comment', subtype_xmlid='mail.mt_note')
        return resultado

    def _ne_numero_viajo_con_otro_cune(self, intento):
        """True si el número de ``intento`` viajó en este documento con otro CUNE (un número vuelto a usar)."""
        self.ensure_one()
        return any(i.numero == intento.numero and i.identifier != intento.identifier for i in self._ne_intentos_reales())

    def _ne_liberar_no_conocido(self, ultimo, respuesta, exchange):
        """H-DIAN-03: la DIAN contestó que no conoce el CUNE de un documento incierto: queda «Envío fallido» con su MISMO XML, consecutivo y CUNE, y puede enviarse otra vez."""
        self.ensure_one()
        if not ultimo or ultimo.identifier != self.cune or ultimo.state != 'invoice_sending_failed':
            company = self.company_id
            self.env['l10n.co.ne.documento.intento'].create({
                'documento_id': self.id, 'datetime': fields.Datetime.now(), 'state': 'invoice_sending_failed', 'identifier': self.cune, 'numero': self.consecutive,
                'attachment_id': self.xml_attachment_id.id, 'message_json': dian_message.build_message_json(respuesta), 'exchange_id': exchange.id or False,
                'test_environment': company.l10n_co_ne_environment == '2', 'certification_process': bool(company.l10n_co_ne_certification_process)})
        self.incierto = False
        self.message_post(body=_('La DIAN contestó que no tiene registrado este CUNE: el documento puede enviarse otra vez con el mismo XML («Enviar y Procesar»).'),
                          message_type='comment', subtype_xmlid='mail.mt_note')

    # ──────────────────────────────────────────────────────────────────
    # Cron de reconsulta del documento (doc 53 §23.17, 7c). El cron del RECIBO no se toca.
    # ──────────────────────────────────────────────────────────────────
    _CRON_RECONSULTA_XMLID = 'l10n_co_nomina_electronica.ir_cron_ne_documento_recheck'

    @api.model
    def _ne_intervalo_reconsulta(self):
        """Minutos entre consultas = el intervalo editable de la acción planificada (30 por defecto)."""
        cron = self.env.ref(self._CRON_RECONSULTA_XMLID, raise_if_not_found=False)
        if not cron:
            return 30
        factor = {'minutes': 1, 'hours': 60, 'days': 1440, 'weeks': 10080, 'months': 43200}.get(cron.interval_type, 1)
        return max(cron.interval_number * factor, 1)

    @api.model
    def _cron_reconsultar_pendientes(self):
        """Reconsulta (``GetStatusZip``) los documentos cuyo último intento sigue pendiente o con envío fallido pero con
        ZipKey. Una consulta por documento por intervalo (``proxima_consulta``); tras ``n`` fallos de transporte seguidos
        la espera es ``min(intervalo × 2^n, send_retry_max_minutes)`` (30 → 60 y se queda en 60); un veredicto o una
        respuesta pendiente reinician el contador. Lotes de ``recheck_batch_limit`` en orden de envío ascendente (el que
        más espera, primero), commit por documento y aislamiento (un error no frena a los demás). Pasadas
        ``recheck_max_hours`` ``_ne_reconsultar`` lo deja ``incierto`` y sale de este cron."""
        ahora = fields.Datetime.now()
        intervalo = self._ne_intervalo_reconsulta()
        companias = self.env['res.company'].sudo().search([
            ('partner_id.country_id.code', '=', 'CO'), ('l10n_co_ne_environment', '=', '1'),
            ('l10n_co_ne_certification_process', '=', False)])
        for company in companias:
            candidatos = self.sudo().search([
                ('company_id', '=', company.id), ('incierto', '=', False), ('legacy', '=', False),
                ('eliminado', '=', False), ('state', 'in', ('invoice_pending', 'invoice_sending_failed'))])
            elegibles = candidatos.filtered(
                lambda d: d._ultimo_intento().zip_key and (not d.proxima_consulta or d.proxima_consulta <= ahora))
            lote = company._ne_config_int_param('l10n_co_nomina_electronica.recheck_batch_limit', 200)
            elegibles = elegibles.sorted(lambda d: (d._ultimo_intento().datetime or _dt.min, d.id))[:lote]
            tope = company._ne_config_int_param('l10n_co_nomina_electronica.send_retry_max_minutes', 60)
            for doc in elegibles:
                try:
                    with self.env.cr.savepoint():
                        resultado = doc._ne_reconsultar()
                except UserError as error:
                    doc.message_post(body=_('Reconsulta automática omitida: %s', error),
                                     message_type='comment', subtype_xmlid='mail.mt_note')
                    doc.proxima_consulta = ahora + timedelta(minutes=intervalo)
                except Exception:   # noqa: BLE001 -- un documento con error nunca frena a los demás
                    _logger.exception('Reconsulta automática: error consultando el documento %s', doc.id)
                    doc.proxima_consulta = ahora + timedelta(minutes=intervalo)
                else:
                    if resultado.veredicto == dian_respuesta.ERROR_TRANSPORTE:
                        fallos = doc.fallos_consulta + 1
                        doc.write({'fallos_consulta': fallos, 'proxima_consulta': ahora + timedelta(
                            minutes=min(intervalo * 2 ** fallos, tope))})
                    elif resultado.veredicto in (dian_respuesta.ACEPTADO, dian_respuesta.RECHAZADO):
                        doc.write({'fallos_consulta': 0, 'proxima_consulta': False})
                    else:   # pendiente o respuesta sobre el set: se vuelve a consultar en un intervalo
                        doc.write({'fallos_consulta': 0, 'proxima_consulta': ahora + timedelta(minutes=intervalo)})
                self._ne_commit()

    # ──────────────────────────────────────────────────────────────────
    # Restricciones
    # ──────────────────────────────────────────────────────────────────
    @api.constrains('company_id')
    def _check_company_colombia(self):
        """Inerte en compañías no colombianas (doc 51): no se crean documentos para ellas."""
        for doc in self:
            if not doc.company_id._ne_es_colombia():
                raise ValidationError(_(
                    'La compañía "%(compania)s" no es colombiana: el documento mensual de nómina electrónica '
                    'solo existe para compañías de Colombia.', compania=doc.company_id.name))

    @api.constrains('period')
    def _check_period(self):
        for doc in self:
            if doc.period and doc.period.day != 1:
                raise ValidationError(_(
                    'El mes del documento debe ser el primer día del mes; se recibió %(fecha)s.', fecha=doc.period))

    @api.constrains('company_id', 'employee_id', 'period', 'segmento', 'is_adjustment', 'legacy', 'eliminado')
    def _check_original_unico(self):
        for doc in self.filtered(lambda d: not d.is_adjustment and not d.legacy and not d.eliminado):
            otro = self.search([
                ('id', '!=', doc.id), ('company_id', '=', doc.company_id.id), ('employee_id', '=', doc.employee_id.id),
                ('period', '=', doc.period), ('segmento', '=', doc.segmento), ('is_adjustment', '=', False), ('legacy', '=', False),
                ('eliminado', '=', False)], limit=1)
            if otro:
                raise ValidationError(_(
                    'Ya existe un documento mensual activo de %(empleado)s para %(mes)s (%(otro)s). Solo puede haber '
                    'uno por empleado, mes y segmento del mes; para corregirlo cree una nota de ajuste.',
                    empleado=doc.employee_id.display_name, mes=doc.period.strftime('%Y-%m'), otro=otro.display_name))

    @api.constrains('is_adjustment', 'adjustment_ref_cune')
    def _check_adjustment_ref_cune(self):
        for doc in self:
            if doc.is_adjustment and not doc.adjustment_ref_cune:
                raise ValidationError(_(
                    'Para una nota de ajuste debe indicar el CUNE del documento original (%(doc)s).', doc=doc.display_name))

    @api.constrains('payslip_ids', 'company_id', 'employee_id')
    def _check_recibos(self):
        """Coherencia de sus recibos (la misma regla se valida del lado del recibo al enlazarlo)."""
        self.payslip_ids._check_documento_coherente()

    @api.model_create_multi
    def create(self, vals_list):
        """Un original activo por (compañía, empleado, mes): se comprueba ANTES del INSERT para dar el mensaje claro
        (el índice parcial ``l10n_co_ne_documento_mes_segmento_unico`` queda como respaldo ante concurrencia)."""
        vistos = set()
        for vals in vals_list:
            if vals.get('is_adjustment') or vals.get('legacy') or vals.get('eliminado') or not vals.get('period'):
                continue
            company = vals.get('company_id') or self.env.company.id
            clave = (company, vals.get('employee_id'), fields.Date.to_date(vals['period']), vals.get('segmento', 1))
            otro = self.search([
                ('company_id', '=', company), ('employee_id', '=', clave[1]), ('period', '=', clave[2]), ('segmento', '=', clave[3]),
                ('is_adjustment', '=', False), ('legacy', '=', False), ('eliminado', '=', False)], limit=1)
            if otro or clave in vistos:
                raise ValidationError(_(
                    'Ya existe un documento mensual activo para ese empleado, mes y segmento del mes (%(otro)s). Solo puede haber uno por '
                    'empleado, mes y segmento; para corregirlo cree una nota de ajuste.', otro=otro.display_name or clave[2]))
            vistos.add(clave)
        return super().create(vals_list)

    def unlink(self):
        for doc in self:
            if doc.legacy or doc.cune or doc.consecutive or doc.intento_ids:
                raise UserError(_(
                    'El documento "%(doc)s" ya tiene historia ante la DIAN (CUNE, consecutivo o intentos) y no se '
                    'puede borrar. Si hay un error, cree una nota de ajuste.', doc=doc.display_name))
        # Una nota en borrador suelta primero los recibos que adoptó (el M2O del recibo es ``restrict``).
        self.filtered('is_adjustment').payslip_ids.write({'l10n_co_ne_documento_id': False})
        return super().unlink()

    # ──────────────────────────────────────────────────────────────────
    # Migración: lo ya transmitido por recibo pasa a documentos legacy 1:1
    # ──────────────────────────────────────────────────────────────────
    @api.model
    def _ne_migrar_legacy(self, recibos=None):
        """Crea un documento ``legacy`` por cada recibo colombiano con historia DIAN (estado distinto de borrador, o
        CUNE, consecutivo o intercambios). NO quita nada del recibo. Idempotente: el recibo que ya apunta a un documento
        no se vuelve a migrar. Funciona con 0 filas. ``recibos`` limita la migración a esos recibos (las pruebas la
        usan para no depender de los datos de la base); sin él migra todos los pendientes. Devuelve los documentos
        creados."""
        Payslip = self.env['hr.payslip'].sudo().with_context(active_test=False)
        dominio = [
            ('l10n_co_ne_documento_id', '=', False),
            '|', '|', '|', ('l10n_co_ne_state', '!=', 'draft'), ('l10n_co_ne_cune', '!=', False),
            ('l10n_co_ne_consecutive', '!=', False), ('l10n_co_ne_exchange_ids', '!=', False)]
        if recibos is not None:
            dominio.append(('id', 'in', recibos.ids))
        recibos = Payslip.search(dominio, order='id')
        recibos = recibos.filtered(lambda s: s.company_id._ne_es_colombia())
        # Lo transmitido SOLO en habilitación (set de pruebas) no es un reporte real: no se migra (doc 53 §28.6). Un
        # recibo con consecutivo gastado pero sin intercambios sí se migra (ocupa ese número).
        recibos = recibos.filtered(lambda s: not s._ne_historia_solo_habilitacion())
        Documento = self.sudo().with_context(mail_notrack=True, mail_create_nolog=True)
        creados = Documento
        por_cune = {}
        for slip in recibos:
            doc = Documento.create(self._ne_valores_legacy(slip))
            creados |= doc
            if doc.cune:
                por_cune[doc.cune] = doc
            self._ne_crear_intento_legacy(doc, slip)
            slip._write({'l10n_co_ne_documento_id': doc.id})
        # _write no toca la caché: sin invalidar, el recibo seguiría mostrando el valor anterior en esta transacción.
        recibos.invalidate_recordset(['l10n_co_ne_documento_id'])
        recibos.modified(['l10n_co_ne_documento_id'])
        # Las notas de ajuste migradas apuntan a su original por CUNE (el original puede ser de un lote anterior).
        for doc in creados.filtered(lambda d: d.is_adjustment and d.adjustment_ref_cune):
            original = por_cune.get(doc.adjustment_ref_cune) or Documento.search(
                [('cune', '=', doc.adjustment_ref_cune), ('id', '!=', doc.id)], limit=1)
            if original:
                doc.parent_id = original
                if doc.adjustment_type == '2' and doc.state == 'invoice_accepted' and not doc.eliminado:
                    original.eliminado_por_id = doc
        _logger.info('Documentos legacy creados desde recibos ya transmitidos: %s', len(creados))
        return creados

    @api.model
    def _ne_recalcular_estado(self):
        """Recalcula ``state`` (y su related almacenado en el recibo) desde el último intento (doc 53 §26b). Lo usa la
        post-migración de .210: el campo almacenado tenía valores propios (borrador, listo, incierto, eliminado) que
        la pre-migración dejó vacíos. Idempotente."""
        docs = self.search([])
        self.env.add_to_compute(self._fields['state'], docs)
        self.env.flush_all()
        self.env.cr.execute("""
            UPDATE hr_payslip p SET l10n_co_ne_documento_state = d.state
              FROM l10n_co_ne_documento d
             WHERE p.l10n_co_ne_documento_id = d.id
               AND p.l10n_co_ne_documento_state IS DISTINCT FROM d.state
        """)
        self.env['hr.payslip'].invalidate_model(['l10n_co_ne_documento_state'])
        return docs

    @api.model
    def _ne_valores_legacy(self, slip):
        etapa, _estado_intento = _MAPA_ESTADO_LEGACY[slip.l10n_co_ne_state or 'draft']
        return {
            'company_id': slip.company_id.id,
            'employee_id': slip.employee_id.id,
            'contract_id': slip.contract_id.id or False,
            'period': slip.date_to.replace(day=1),
            'legacy': True,
            'etapa': etapa,
            'incierto': slip.l10n_co_ne_state == 'uncertain',
            'eliminado': slip.l10n_co_ne_state == 'eliminated',
            'cune': slip.l10n_co_ne_cune or False,
            'consecutive': slip.l10n_co_ne_consecutive or False,
            'xml_attachment_id': slip.l10n_co_ne_xml_attachment_id.id or False,
            'zip_key': slip.l10n_co_ne_zip_key or False,
            'hab_set_id': slip.l10n_co_ne_hab_set_id or False,
            'is_adjustment': slip.l10n_co_ne_is_adjustment,
            'adjustment_type': slip.l10n_co_ne_adjustment_type if slip.l10n_co_ne_is_adjustment else False,
            'adjustment_ref_cune': slip.l10n_co_ne_adjustment_ref_cune or False,
            'exchange_ids': [(6, 0, slip.l10n_co_ne_exchange_ids.ids)],
        }

    @api.model
    def _ne_crear_intento_legacy(self, doc, slip):
        """Un intento por documento legacy transmitido, con el motivo reparseado de la respuesta guardada."""
        _etapa, estado = _MAPA_ESTADO_LEGACY[slip.l10n_co_ne_state or 'draft']
        if not estado:
            return self.env['l10n.co.ne.documento.intento']
        envios = slip.l10n_co_ne_exchange_ids.filtered(lambda e: e.operation in _OPERACIONES_ENVIO).sorted('id')
        intercambio = envios[-1:]
        manifiesto = self.env['l10n.co.ne.exchange.document'].sudo().search(
            [('payslip_id', '=', slip.id)], order='id desc', limit=1)
        message_json = False
        if slip.l10n_co_ne_dian_response:
            try:
                message_json = dian_message.build_message_json(_parse_response(slip.l10n_co_ne_dian_response))
            except Exception:  # la respuesta guardada es texto libre: nunca bloquea la migración
                message_json = {'transport': 'PARSE_ERROR', 'errors': [], 'fault': [], 'is_valid': False,
                                'status_code': 'PARSE_ERROR', 'status': '', 'detail': ''}
        habilitacion = bool(slip.l10n_co_ne_hab_set_id)
        return self.env['l10n.co.ne.documento.intento'].sudo().create({
            'documento_id': doc.id,
            'datetime': intercambio.create_date or slip.write_date,
            'state': estado,
            'identifier': slip.l10n_co_ne_cune or False,
            'zip_key': slip.l10n_co_ne_zip_key or False,
            'numero': slip.l10n_co_ne_consecutive or False,
            'file_name': manifiesto.file_name or False,
            'sha256': manifiesto.sha256 or False,
            'attachment_id': slip.l10n_co_ne_xml_attachment_id.id or False,
            'message_json': message_json,
            'exchange_id': intercambio.id or False,
            'test_environment': habilitacion or slip.company_id.l10n_co_ne_environment == '2',
            'certification_process': habilitacion,
        })
