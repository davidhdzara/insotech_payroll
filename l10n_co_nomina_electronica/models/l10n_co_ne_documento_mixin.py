# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.

"""
Mixin del ciclo DIAN de la nómina electrónica (etapa 1a del documento mensual).

Movimiento MECÁNICO desde hr_payslip.py: campos de estado/trazabilidad DIAN, consecutivo,
notas de ajuste, generación/envío/reconsulta y cron. Sin cambio de lógica. Hoy lo hereda solo
hr.payslip (1 recibo = 1 documento); en la etapa 1b el modelo l10n.co.ne.documento lo
reutilizará para el documento mensual por empleado.

Referencia: Anexo Técnico – Documento Soporte de Pago de Nómina Electrónica V1.0,
Resolución DIAN 000013 de 2021.
"""

import base64
import calendar
import hashlib
import logging
from collections import defaultdict
from datetime import datetime, timedelta

from pytz import timezone as _pytz_timezone
from lxml import etree as _etree

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError

from ..services import (
    cune as cune_service,
    dian_respuesta,
    dian_utils,
    nota_ajuste,
    ne_xml_utils,
    nomina_xml_builder,
    soap_client,
    xml_signer,
)

_logger = logging.getLogger(__name__)



# Tope de documentos 'sent' que _cron_recheck_sent_status() reconsulta por
# compañía en cada ejecución -- un lote acotado, no todo el histórico
# pendiente de una sola vez (ver data/ir_cron_dian_status_recheck.xml, cuyo
# intervalo SÍ es un dato editable en Ajustes, no una constante de código).
_CRON_RECHECK_BATCH_LIMIT = 200  # valor por defecto; el vigente es el ir.config_parameter recheck_batch_limit

# H-012 (2026-10-06): plazo máximo (horas) que un documento 'sent' se reconsulta
# automáticamente antes de marcarse 'uncertain' y salir del cron -- valor por defecto,
# overridable vía ir.config_parameter (ver data/ir_config_parameter_dian_data.xml). Evidencia
# real (NA0000000049, payslip 944, ZipKey 98e2fdc3): un documento puede quedar "sent" para
# siempre si la DIAN nunca vuelve a dar un veredicto del documento -- sin este límite el cron
# lo reconsulta cada 10 minutos sin fin.
_CRON_RECHECK_MAX_HOURS_DEFAULT = 72


class L10nCoNeDocumentoMixin(models.AbstractModel):
    """Ciclo DIAN de un documento de nómina electrónica (estado, CUNE, envío, ajustes)."""

    _name = 'l10n.co.ne.documento.mixin'
    _description = 'Ciclo DIAN del documento de nómina electrónica'

    # ──────────────────────────────────────────────────────────────────
    # Campos de estado y trazabilidad DIAN
    # ──────────────────────────────────────────────────────────────────
    l10n_co_ne_state = fields.Selection(
        selection=[
            ('draft', 'Borrador'),
            ('generated', 'XML Generado'),
            ('sent', 'Enviado a DIAN'),
            ('uncertain', 'Envío incierto - requiere conciliación'),
            ('accepted', 'Aceptado por DIAN'),
            ('demo', 'Validado en demo (no enviado)'),
            ('rejected', 'Rechazado por DIAN'),
            ('eliminated', 'Eliminado por nota de ajuste'),
        ],
        string='Estado DIAN',
        default='draft',
        copy=False,
        tracking=True,
        help='Estado del documento de nómina electrónica ante la DIAN.\n'
             '• Borrador: aún no se ha generado el XML.\n'
             '• XML Generado: XML construido, firmado y listo para envío.\n'
             '• Enviado a DIAN: transmitido al web service, pendiente respuesta.\n'
             '• Envío incierto: no hubo acuse válido; requiere conciliación.\n'
             '• Aceptado por DIAN: la DIAN validó y aceptó el documento.\n'
             '• Rechazado por DIAN: la DIAN rechazó el documento.',
    )

    l10n_co_ne_cune = fields.Char(
        string='CUNE',
        readonly=True,
        copy=False,
        index=True,
        help='Código Único de Nómina Electrónica. Identificador único '
             'e irrepetible del documento calculado según el algoritmo '
             'SHA-384 definido en el anexo técnico.',
    )

    l10n_co_ne_xml_attachment_id = fields.Many2one(
        comodel_name='ir.attachment',
        string='XML Firmado',
        readonly=True,
        copy=False,
        ondelete='set null',
        help='Adjunto que contiene el XML de nómina electrónica firmado '
             'digitalmente con el certificado .p12 de la empresa.',
    )

    l10n_co_ne_dian_request = fields.Text(
        string='Solicitud DIAN',
        readonly=True,
        copy=False,
        help='Petición SOAP/XML completa enviada al servicio web de la '
             'DIAN (SendTestSetAsync/GetStatusZip), guardada ANTES de '
             'enviarla. Sin esto, diagnosticar un rechazo real requiere '
             'reconstruir a ciegas qué se mandó a partir de la '
             'respuesta de error (incidente real 2026-10-04: bug de '
             'TestSetId solo se detectó indirectamente).',
    )

    l10n_co_ne_dian_response = fields.Text(
        string='Respuesta DIAN',
        readonly=True,
        copy=False,
        help='Respuesta completa del servicio web de la DIAN tras el '
             'envío del documento de nómina electrónica.',
    )

    l10n_co_ne_zip_key = fields.Char(
        string='ZipKey DIAN',
        readonly=True,
        copy=False,
        help='Identificador (ZipKey/trackId) devuelto por la DIAN al '
             'enviar el documento. Se usa para consultar el estado del '
             'procesamiento (GetStatusZip).',
    )

    l10n_co_ne_exchange_ids = fields.Many2many(
        comodel_name='l10n.co.ne.exchange',
        relation='l10n_co_ne_exchange_payslip_rel',
        column1='payslip_id', column2='exchange_id',
        string='Historial de intercambios DIAN', readonly=True, copy=False,
    )

    def _ne_response_text(self, value):
        """Envoltorio: la implementación vive en ``services/dian_respuesta.texto_respuesta``
        (doc 53 §23.12); se conserva el nombre para los llamadores y pruebas del recibo."""
        return dian_respuesta.texto_respuesta(value)

    def _ne_store_exchange(self, operation, endpoint, response, manifest=None,
                           queried_zip_key=None, parent_exchange=None,
                           unidentified_count=0):
        """Guarda evidencia completa (siempre, un registro histórico por intento) y
        actualiza el resumen visible del documento SOLO si de verdad cambió.

        H-012 (2026-10-06): un documento 'sent' sin resolver que el cron reconsulta cada 10
        minutos escribía aquí sin condición -- aunque la respuesta de la DIAN fuera
        exactamente la misma de la reconsulta anterior, write_date se actualizaba igual.
        Eso hacía parecer que el documento se "tocaba" constantemente sin ningún cambio
        real, y ensuciaba el orden por write_date que usa _cron_recheck_sent_status() para
        priorizar el lote.
        """
        exchange = self.env['l10n.co.ne.exchange'].create_exchange(
            self.company_id, operation, endpoint, response, self, manifest,
            queried_zip_key=queried_zip_key, parent_exchange=parent_exchange,
            unidentified_count=unidentified_count,
        )
        self._ne_guardar_application_response(response, exchange)     # E-1: constancia de la DIAN legible (.xml)
        new_request = self._ne_response_text(response.get('RawRequest'))
        new_response = self._ne_response_text(response.get('RawResponse'))
        changed = self.filtered(
            lambda slip: slip.l10n_co_ne_dian_request != new_request
            or slip.l10n_co_ne_dian_response != new_response
        )
        if changed:
            changed.write({
                'l10n_co_ne_dian_request': new_request,
                'l10n_co_ne_dian_response': new_response,
            })
        return exchange

    def _ne_guardar_application_response(self, respuesta, exchange):
        """E-1: adjunta al recibo (ciclo por recibo, habilitacion) el ``ApplicationResponse`` decodificado de UN envio o consulta como
        ``.xml`` (``ApplicationResponse_<consecutivo>_<intercambio>.xml``). Solo cuando el intercambio es de un unico recibo; sin
        ``ApplicationResponse`` no se crea nada. El sobre completo ya esta guardado en el intercambio."""
        if len(self) != 1:
            return self.env['ir.attachment']
        respuesta = respuesta or {}
        texto = respuesta.get('ApplicationResponse') or next(
            (r.get('ApplicationResponse') for r in respuesta.get('DianResponses') or [] if r.get('ApplicationResponse')), '')
        if not texto:
            return self.env['ir.attachment']
        contenido = texto.encode('utf-8') if isinstance(texto, str) else texto
        return self.env['ir.attachment'].sudo().create({
            'name': 'ApplicationResponse_%s_%s.xml' % (self.l10n_co_ne_consecutive or self.id, exchange.id or 'x'),
            'raw': contenido, 'mimetype': 'application/xml', 'res_model': self._name, 'res_id': self.id})

    @staticmethod
    def _ne_cune_candidates(result):
        """Envoltorio: ver ``services/dian_respuesta.candidatos_cune``."""
        return dian_respuesta.candidatos_cune(result)

    @staticmethod
    def _ne_number_candidates(result):
        """Envoltorio: ver ``services/dian_respuesta.candidatos_numero``."""
        return dian_respuesta.candidatos_numero(result)

    @staticmethod
    def _ne_is_set_level_status(response):
        """Envoltorio: ver ``services/dian_respuesta.es_respuesta_de_set`` (H-012)."""
        return dian_respuesta.es_respuesta_de_set(response)

    def _ne_match_dian_results(self, results, manifest):
        """Asocia resultados solo cuando la evidencia identifica un documento.

        Reglas confirmadas con Tech Lead (2026-10-04 y 2026-10-05, esta
        última con evidencia real de una respuesta GetStatusZip AUTORIZADA
        de la DIAN -- nómina SME-10, StatusCode 00):
        (a) match estricto por CUNE (XmlDocumentKey o
            DocumentReference/UUID) cuando DIAN lo entrega -- nunca por
            nombre de archivo, que DIAN puede omitir o repetir;
        (b) si DIAN no entrega CUNE pero sí el NÚMERO del documento
            (DocumentReference/ID), se empareja por
            ``l10n_co_ne_consecutive`` SOLO si ese número identifica
            exactamente 1 documento en el manifiesto;
        (c) si DIAN no entrega NINGÚN identificador (ni CUNE ni número) y
            el manifiesto de este ZipKey tiene exactamente 1 documento, el
            resultado solo puede ser de ese documento -- se aplica;
        (d) en cualquier otro caso (identificador presente pero sin
            coincidencia única, o sin identificador con >1 documento), no
            se cambia ningún estado -- se cuenta como "sin identificar"
            (valor de retorno ``unidentified``) para que quede visible en
            vez de adivinar.
        Un identificador que DIAN sí entrega pero que no coincide con nada
        del manifiesto NUNCA cae al siguiente nivel -- sería una
        contradicción, no una ausencia de dato.
        """
        by_cune = {}
        by_number = {}
        for line in manifest:
            if line.cune:
                by_cune.setdefault(line.cune, []).append(line)
            number = line.payslip_id.l10n_co_ne_consecutive
            if number:
                by_number.setdefault(number, []).append(line)
        matched = {}
        ambiguous = set()
        unidentified = 0
        for result in results:
            cune_candidates = self._ne_cune_candidates(result)
            number_candidates = self._ne_number_candidates(result)
            has_identifier = bool(cune_candidates or number_candidates)
            if cune_candidates:
                lines = [line for candidate in cune_candidates for line in by_cune.get(candidate, [])]
            elif number_candidates:
                lines = [line for candidate in number_candidates for line in by_number.get(candidate, [])]
            elif len(manifest) == 1:
                lines = list(manifest)
            else:
                unidentified += 1
                continue
            if len(lines) != 1:
                if has_identifier:
                    unidentified += 1
                continue
            line = lines[0]
            target = line.payslip_id
            # El resultado aplica exclusivamente a la misma versión firmada.
            current_xml = base64.b64decode(target.l10n_co_ne_xml_attachment_id.datas) if target.l10n_co_ne_xml_attachment_id else b''
            if target.l10n_co_ne_cune != line.cune or hashlib.sha256(current_xml).hexdigest() != line.sha256:
                continue
            if target.id in matched:
                ambiguous.add(target.id)
            else:
                matched[target.id] = result
        return matched, ambiguous, unidentified

    # ──────────────────────────────────────────────────────────────────
    # Campos para Notas de Ajuste
    # ──────────────────────────────────────────────────────────────────
    l10n_co_ne_is_adjustment = fields.Boolean(
        string='Es Nota de Ajuste',
        default=False,
        copy=False,
        help='Indica si este documento es una nota de ajuste (reemplazo '
             'o eliminación) de una nómina electrónica previamente '
             'aceptada por la DIAN.',
    )

    l10n_co_ne_adjustment_type = fields.Selection(
        selection=[
            ('1', 'Reemplazar'),
            ('2', 'Eliminar'),
        ],
        string='Tipo de Nota de Ajuste',
        default='1',
        copy=False,
        help='TipoNota del Anexo Técnico (5.5.8): Reemplazar sustituye el documento por uno '
             'corregido; Eliminar lo retira "por errores contables o de procedimiento". La DIAN '
             'no borra el documento original: solo lo marca como eliminado (H-001).',
    )

    l10n_co_ne_hab_set_id = fields.Char(
        string='Set de Habilitación DIAN',
        copy=False,
        index=True,
        help='TestSetId con el que se preparó este documento durante la habilitación '
             'automática. Permite que un set nuevo ignore los documentos de sets anteriores.',
    )

    l10n_co_ne_adjustment_ref_cune = fields.Char(
        string='CUNE Nómina Original',
        copy=False,
        help='CUNE del documento de nómina electrónica original al que '
             'hace referencia esta nota de ajuste.',
    )

    # ──────────────────────────────────────────────────────────────────
    # Consecutivo de nómina electrónica
    # ──────────────────────────────────────────────────────────────────
    l10n_co_ne_consecutive = fields.Char(
        string='Consecutivo NE',
        readonly=True,
        copy=False,
        help='Consecutivo interno del documento de nómina electrónica '
             'asignado automáticamente al generar el XML. Formato: '
             'PREFIJO + número secuencial.',
    )

    # ──────────────────────────────────────────────────────────────────
    # SQL Constraints
    # ──────────────────────────────────────────────────────────────────
    _sql_constraints = [
        (
            'l10n_co_ne_cune_unique',
            'UNIQUE(l10n_co_ne_cune)',
            'El CUNE debe ser único. Ya existe un documento de nómina '
            'electrónica con este CUNE.',
        ),
        (
            'l10n_co_ne_consecutive_company_unique',
            'UNIQUE(l10n_co_ne_consecutive, company_id)',
            'El consecutivo de nómina electrónica debe ser único por empresa.',
        ),
    ]

    # ──────────────────────────────────────────────────────────────────
    # Validaciones
    # ──────────────────────────────────────────────────────────────────
    @api.constrains('l10n_co_ne_is_adjustment', 'l10n_co_ne_adjustment_ref_cune')
    def _check_adjustment_ref_cune(self):
        """Si es nota de ajuste, el CUNE de referencia es obligatorio."""
        for payslip in self:
            if (
                payslip.l10n_co_ne_is_adjustment
                and not payslip.l10n_co_ne_adjustment_ref_cune
            ):
                raise ValidationError(_(
                    'Para una nota de ajuste debe indicar el CUNE de la '
                    'nómina electrónica original. Nómina: %s',
                    payslip.number or payslip.name,
                ))

    @api.model
    def _ne_exigir_administrador_de_nomina(self):
        """H-F2-03 (decisión del TL del 22-nov): TODO método público que llega al certificado —generar, firmar, transmitir o consultar a la DIAN— lo hace el administrador de nómina (o el del sistema, como
        ya exigía el motor de habilitación y como lo exige el permiso de ``certificate.certificate``), en TODOS los modos (habilitación y producción): coherente con los botones «Generar XML», «Regenerar XML»,
        «Enviar a DIAN», «Enviar y Procesar» y «Consultar Estado» del recibo, que son solo suyos. El oficial de nómina calcula y confirma, pero no transmite. Un botón con ``groups`` solo se oculta; esta es la
        barrera real. La prueba ``test_guarda_de_transmision`` recorre la cadena de llamadas y falla si un método público nuevo llega a ``_get_ne_certificate`` sin llamarla. El superusuario (crons, motor de
        habilitación y datos) no se restringe.

        El error nombra el ROL tal como el usuario lo ve en la ficha de usuarios (``full_name`` del grupo, sin el nombre técnico), como lo hacía el motor de habilitación (H-022): el mensaje se arma SOLO aquí. Si el
        grupo no existe, un error que lo dice (nunca un nombre escrito a mano)."""
        if self.env.su or self.env.user.has_group('hr_payroll.group_hr_payroll_manager') or self.env.user.has_group('base.group_system'):
            return
        grupo = self.env.ref('hr_payroll.group_hr_payroll_manager', raise_if_not_found=False)
        if not grupo:
            raise UserError(_(
                'Falta el grupo «hr_payroll.group_hr_payroll_manager» (administrador de nómina), que decide quién puede generar o transmitir el XML de nómina electrónica. Actualice el módulo de nómina de Odoo '
                'o avise al administrador del sistema.'))
        raise AccessError(_(
            'Solo el administrador de nómina (o el del sistema) puede generar, transmitir o consultar a la DIAN el XML de nómina electrónica (recibos y documentos mensuales), también en habilitación. '
            'Si necesita hacerlo, solicite que le asignen el rol "%(rol)s" o el de administrador del sistema. '
            'El oficial de nómina calcula y confirma los recibos, pero no los transmite: pídale el envío al administrador de nómina.', rol=grupo.full_name))

    def action_generate_ne_xml(self):
        """
        Genera el XML de nómina electrónica firmado.

        Flujo:
        1. Valida prerequisitos (nómina confirmada, datos completos).
        2. Asigna consecutivo NE si no existe.
        3. Recopila datos del payslip (``_collect_payslip_data``).
        4. Construye el XML con ``nomina_xml_builder``.
        5. Calcula el CUNE con ``cune_service``.
        6. Inserta el CUNE en el XML.
        7. Firma digitalmente con ``xml_signer``.
        8. Crea ``ir.attachment`` con el XML firmado.
        9. Actualiza estado a ``generated``.
        """
        self.ensure_one()
        self._ne_exigir_administrador_de_nomina()
        self._ne_bloquear_si_va_en_documento()
        self._validate_ne_prerequisites()

        # Asignar consecutivo oficial si no tiene uno, si es el temporal
        # PRE-NOM, o si tiene un prefijo que no corresponde a este tipo de
        # documento (AUD-DIAN-34 2026-10-04: ver _ne_expected_prefix()).
        expected_prefix = self._ne_expected_prefix()
        if (
            not self.l10n_co_ne_consecutive
            or not self.l10n_co_ne_consecutive.startswith(expected_prefix)
        ):
            # H-023: todo lo que no depende del número se prueba ANTES de gastarlo.
            self._ne_corrida_en_seco()
            self.l10n_co_ne_consecutive = self._get_next_ne_consecutive()


        # Recopilar datos
        payslip_data = self._collect_payslip_data()
        self._ne_completar_basico(payslip_data)

        # Construir XML sin firmar
        # NOTA (doc 24 §17): corte a builder v2 (dict_to_xml) restaurado e
        # instalado en staging_produccion 2026-09-12 por decisión explícita
        # de David -- riesgo aceptado conscientemente de usar este builder
        # para los envíos reales de habilitación ante la DIAN, ANTES de que
        # ese proceso ocurra. Ver 00_ESTADO_ACTUAL.md y doc 24 §17.
        if self.l10n_co_ne_is_adjustment:
            xml_bytes = nomina_xml_builder.build_nota_ajuste_v2(payslip_data)
        else:
            xml_bytes = nomina_xml_builder.build_nomina_individual_v2(payslip_data)

        # Calcular CUNE (11 campos según Anexo Técnico, incluye Software-Pin)
        company = self.company_id
        valores = self._ne_cune_valores(payslip_data)
        cune_value, _raw = cune_service.compute_cune(
            num_ne=self.l10n_co_ne_consecutive,
            fec_ne=payslip_data['informacion_general']['FechaGen'],
            hor_ne=payslip_data['informacion_general']['HoraGen'],
            val_dev=valores['val_dev'],
            val_ded=valores['val_ded'],
            val_tol=valores['val_tol'],
            nit_ne=dian_utils.clean_nit(company.vat),
            doc_trab=valores['doc_trab'],
            cl_ne='103' if self.l10n_co_ne_is_adjustment else '102',
            software_pin=company.l10n_co_ne_operation_mode_ids._ne_pin_del_software() or '',
            tipo_amb=company.l10n_co_ne_environment or '2',
        )
        self.l10n_co_ne_cune = cune_value

        # Insertar CUNE y CodigoQR en el XML
        xml_bytes = self._ne_insert_cune_and_qr(xml_bytes, cune_value)

        # Firmar XML con XAdES-BES
        private_key, cert_pem, cert_der, cert_obj, cert_chain = (
            xml_signer.load_from_certificate(company._get_ne_certificate())
        )
        signed_xml = xml_signer.sign_xml(
            xml_bytes=xml_bytes,
            private_key=private_key,
            cert_pem=cert_pem,
            cert_der=cert_der,
            cert_obj=cert_obj,
            cert_chain=cert_chain,
        )

        # Crear attachment (signed_xml ya es bytes)
        filename = self._get_ne_xml_filename()
        attachment = self.env['ir.attachment'].create({
            'name': filename,
            'type': 'binary',
            'datas': base64.b64encode(signed_xml),
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': 'application/xml',
        })
        self.l10n_co_ne_xml_attachment_id = attachment
        self.l10n_co_ne_state = 'generated'

        _logger.info(
            'XML de nómina electrónica generado para %s (CUNE: %s)',
            self.number or self.name,
            cune_value,
        )
        return True

    def action_send_ne_dian(self):

        """
        Envía el XML firmado al servicio web de la DIAN.

        Flujo:
        1. Valida que el XML esté generado.
        2. Lee el certificado digital de la empresa.
        3. Llama a ``soap_client.send_nomina_sync()`` para transmitir.
        4. Almacena la respuesta de la DIAN.
        5. Actualiza estado según resultado (accepted/rejected).
        """
        self.ensure_one()
        self._ne_exigir_administrador_de_nomina()
        self._ne_bloquear_si_va_en_documento()
        self._ne_exigir_no_reembolsado()
        if self.l10n_co_ne_state not in ('generated', 'rejected', 'demo'):
            raise UserError(_(
                'Solo puede enviar a la DIAN documentos en estado '
                '"XML Generado" o "Rechazado". Estado actual: %s',
                dict(self._fields['l10n_co_ne_state'].selection).get(
                    self.l10n_co_ne_state, self.l10n_co_ne_state
                ),
            ))

        if not self.l10n_co_ne_xml_attachment_id:
            raise UserError(_(
                'No se encontró el XML firmado. Genere el XML antes de '
                'intentar el envío a la DIAN.'
            ))

        company = self.company_id
        self._validate_company_ne_config(company)
        self._ne_exigir_numero_no_reusado()

        if company.l10n_co_ne_demo_mode:
            # Doc 37: Modo Demo -- equivalente a _send_bill_sync() del
            # l10n_co_dian nativo (Facturación). El XML ya se construyó,
            # calculó su CUNE y se firmó localmente en
            # action_generate_ne_xml() -- este modo únicamente evita la
            # transmisión real SendNominaSync al webservice de la DIAN.
            # No aplica a action_send_test_set() (habilitación real).
            self.l10n_co_ne_state = 'demo'          # Q-44: nunca «Aceptado» sin la DIAN ni elimina el original
            if self.l10n_co_ne_consecutive:
                self.number = self.l10n_co_ne_consecutive
            self.message_post(
                body=_(
                    'Nómina electrónica %s validada localmente en Modo '
                    'Demo (sin transmisión real a la DIAN).',
                    self.number or self.name,
                ),
                message_type='comment',
                subtype_xmlid='mail.mt_note',
            )
            return True

        # Leer XML firmado del attachment (como bytes)
        xml_content = base64.b64decode(
            self.l10n_co_ne_xml_attachment_id.datas
        )

        # Cargar certificado para firmar el sobre SOAP
        private_key, cert_pem, cert_der, _cert_obj, cert_chain = (
            xml_signer.load_from_certificate(company._get_ne_certificate())
        )
        company._ne_exigir_cadena_completa(cert_chain)          # Q-147

        # Determinar endpoint según ambiente -- único punto, ver ResCompany._ne_dian_endpoint()
        endpoint = company._ne_dian_endpoint()

        # Enviar a DIAN vía SendNominaSync
        filename = self._get_ne_xml_filename()
        response = soap_client.send_nomina_sync(
            xml_bytes=xml_content,
            filename=filename,
            private_key=private_key,
            cert_pem=cert_pem,
            endpoint=endpoint,
            timeout=company._ne_config_int_param(
                'l10n_co_nomina_electronica.soap_timeout_seconds', soap_client.SOAP_TIMEOUT),
        )

        # Procesar respuesta DIAN y preservar el payload exacto del intento.
        self._ne_store_exchange('send_sync', endpoint, response, [{
            'payslip': self, 'filename': filename, 'xml': xml_content,
        }])
        zip_key = response.get('ZipKey', '')
        if zip_key:
            self.l10n_co_ne_zip_key = zip_key
        # H-DIAN-02: el mismo intérprete del documento mensual; solo un veredicto de la DIAN acepta o rechaza.
        veredicto = dian_respuesta.interpretar_respuesta(response, contexto=dian_respuesta.CONTEXTO_ENVIO).veredicto

        if veredicto == dian_respuesta.ACEPTADO:
            self.l10n_co_ne_state = 'accepted'
            if self.l10n_co_ne_consecutive:
                self.number = self.l10n_co_ne_consecutive
            self._ne_marcar_original_eliminado()
            _logger.info(
                'Nómina electrónica %s ACEPTADA por DIAN (CUNE: %s)',
                self.number or self.name,
                self.l10n_co_ne_cune,
            )

        elif veredicto == dian_respuesta.RECHAZADO:
            self.l10n_co_ne_state = 'rejected'
            error_messages = response.get('ErrorMessages', [])
            detail = '; '.join(error_messages) if error_messages else response.get('ErrorMessage', 'Sin detalle')
            _logger.warning(
                'Nómina electrónica %s RECHAZADA por DIAN. Errores: %s',
                self.number or self.name,
                detail,
            )
            
            # Diagnóstico Inteligente para el Chatter
            diagnosis = "Ocurrió un error general de validación con el webservice de la DIAN."
            links = ""
            detail_lower = detail.lower()
            
            if 'nit' in detail_lower or 'documento' in detail_lower or 'identificacion' in detail_lower:
                diagnosis = "El número o tipo de identificación del trabajador o del empleador contiene caracteres inválidos o no está registrado."
                links = f'<br/>🔗 <a href="/odoo/hr.employee/{self.employee_id.id}">Abrir ficha del empleado para corregir</a>'
            elif 'correo' in detail_lower or 'email' in detail_lower:
                diagnosis = "El correo electrónico de trabajo del empleado falta o tiene un formato incorrecto."
                links = f'<br/>🔗 <a href="/odoo/hr.employee/{self.employee_id.id}">Corregir correo en ficha de empleado</a>'
            elif 'cuenta' in detail_lower or 'banco' in detail_lower or 'metodo' in detail_lower:
                diagnosis = "La información bancaria o método de pago del trabajador contiene datos erróneos o incompletos."
                links = f'<br/>🔗 <a href="/odoo/hr.contract/{self.contract_id.id}">Revisar contrato para corregir información bancaria</a>'
            elif 'salario' in detail_lower or 'ibc' in detail_lower or 'minimo' in detail_lower:
                diagnosis = "El salario base o el ingreso base de cotización (IBC) reportado presenta discrepancias matemáticas o de ley."
                links = f'<br/>🔗 <a href="/odoo/hr.contract/{self.contract_id.id}">Revisar salario en el contrato</a>'

            body = (
                f'❌ <b>Nómina rechazada por la DIAN</b><br/>'
                f'Consecutivo utilizado: <b>{self.l10n_co_ne_consecutive}</b><br/><br/>'
                f'📋 <b>Diagnóstico de Corrección:</b><br/>'
                f'{diagnosis}{links}<br/><br/>'
                f'<details>'
                f'<summary>🔧 Detalle técnico de la DIAN</summary>'
                f'<pre>{detail}</pre>'
                f'</details><br/>'
                f'Por favor corrija el dato y use <b>"Regenerar XML"</b>, que toma un consecutivo nuevo: el rechazado no se reenvía.'
            )
            
            self.message_post(
                body=body,
                message_type='comment',
                subtype_xmlid='mail.mt_note'
            )

        else:
            self.l10n_co_ne_state = 'uncertain'
            self.message_post(body=_(
                'La DIAN no dio un veredicto de este envío (consecutivo %s): el recibo queda como envío incierto. Use «Consultar Estado»; no regenere el XML.', self.l10n_co_ne_consecutive),
                message_type='comment', subtype_xmlid='mail.mt_note')
            if veredicto == dian_respuesta.YA_PROCESADO:          # la DIAN ya lo tenía: se concilia en el acto
                try:
                    with self.env.cr.savepoint():
                        self._ne_consultar_por_cune()
                except Exception:   # noqa: BLE001 -- el envío ya quedó registrado como incierto
                    _logger.exception('Recibo %s: no se pudo consultar por CUNE tras la respuesta «procesado anteriormente»', self.id)

        return True

    def _ne_consultar_por_cune(self):
        """H-DIAN-02: concilia un recibo incierto sin ZipKey (``GetStatus`` por CUNE). Solo aplica un veredicto que identifique ESTE CUNE; con «no conocido» explícito el recibo vuelve a «XML Generado»
        (mismo XML, consecutivo y CUNE) y puede enviarse; cualquier otra respuesta lo deja incierto. Siempre guarda la evidencia."""
        self.ensure_one()
        company = self.company_id
        llave, cert_pem, _der, _cert_obj, _cadena = xml_signer.load_from_certificate(company._get_ne_certificate())
        endpoint = company._ne_dian_endpoint()
        respuesta = soap_client.get_status(
            track_id=self.l10n_co_ne_cune, private_key=llave, cert_pem=cert_pem, endpoint=endpoint,
            timeout=company._ne_config_int_param('l10n_co_nomina_electronica.soap_timeout_seconds', soap_client.SOAP_TIMEOUT))
        veredicto = dian_respuesta.interpretar_respuesta(respuesta, contexto=dian_respuesta.CONTEXTO_CONSULTA).veredicto
        self._ne_store_exchange('get_status', endpoint, respuesta)
        if self.l10n_co_ne_state != 'uncertain':
            return veredicto
        if veredicto == dian_respuesta.NO_CONOCIDO:
            self.l10n_co_ne_state = 'generated'
            self.message_post(body=_('La DIAN contestó que no tiene registrado este CUNE: puede enviarse otra vez el mismo XML («Enviar a DIAN»).'), message_type='comment', subtype_xmlid='mail.mt_note')
            return veredicto
        concluyente = veredicto in (dian_respuesta.ACEPTADO, dian_respuesta.RECHAZADO) and len(respuesta.get('DianResponses') or []) <= 1 \
            and self.l10n_co_ne_cune in dian_respuesta.candidatos_cune(respuesta)
        if concluyente and veredicto == dian_respuesta.ACEPTADO:
            self.l10n_co_ne_state = 'accepted'
            if self.l10n_co_ne_consecutive:
                self.number = self.l10n_co_ne_consecutive
            self._ne_marcar_original_eliminado()
        elif concluyente:
            self.l10n_co_ne_state = 'rejected'
        self.message_post(body=_('Consulta a la DIAN por CUNE: %s.', dict(self._fields['l10n_co_ne_state'].selection).get(self.l10n_co_ne_state)),
                          message_type='comment', subtype_xmlid='mail.mt_note')
        return veredicto

    def action_create_adjustment(self):
        """
        Abre el asistente para crear una nota de ajuste referenciando
        el CUNE de esta nómina electrónica.

        Solo disponible si la nómina fue aceptada por la DIAN.
        """
        return self._ne_open_adjustment_form('1')

    def action_create_elimination(self):
        """Abre la nota de ajuste tipo Eliminar (H-001) del documento aceptado por la DIAN."""
        return self._ne_open_adjustment_form('2')

    def _ne_open_adjustment_form(self, tipo):
        self.ensure_one()
        self._ne_bloquear_si_va_en_documento()
        if self.l10n_co_ne_state != 'accepted':
            raise UserError(_(
                'Solo puede crear notas de ajuste para nóminas aceptadas '
                'por la DIAN.'
            ))
        if self.l10n_co_ne_is_adjustment and tipo == '2':
            raise UserError(_(
                'Por ahora solo se pueden eliminar nóminas individuales originales, no notas '
                'de ajuste.'
            ))

        return {
            'type': 'ir.actions.act_window',
            'name': _('Crear Nota de Ajuste de Nómina'),
            'res_model': 'hr.payslip',
            'view_mode': 'form',
            'target': 'current',
            'context': {
                'default_l10n_co_ne_is_adjustment': True,
                'default_l10n_co_ne_adjustment_type': tipo,
                'default_l10n_co_ne_adjustment_ref_cune': self.l10n_co_ne_cune,
                'default_employee_id': self.employee_id.id,
                'default_contract_id': self.contract_id.id,
                'default_struct_id': self.struct_id.id,
                'default_date_from': str(self.date_from),
                'default_date_to': str(self.date_to),
            },
        }

    def action_mass_generate_ne_xml(self):
        """Genera XML de nómina electrónica para múltiples nóminas."""
        self._ne_exigir_administrador_de_nomina()
        records = self.filtered(
            lambda p: p.state == 'done'
            and p.l10n_co_ne_state in ('draft', False)
        )
        if not records:
            raise UserError(_('No hay nóminas confirmadas pendientes de generar XML.'))

        errors = []
        for payslip in records:
            try:
                payslip.action_generate_ne_xml()
            except Exception as e:
                errors.append(f'{payslip.number or payslip.name}: {e}')

        if errors:
            raise UserError(_(
                'Se generaron %d de %d XMLs. Errores:\n%s',
                len(records) - len(errors),
                len(records),
                '\n'.join(errors),
            ))
        return True

    def action_mass_send_ne_dian(self):
        """Envía múltiples XMLs firmados a la DIAN."""
        self._ne_exigir_administrador_de_nomina()
        records = self.filtered(
            lambda p: p.l10n_co_ne_state in ('generated', 'rejected', 'demo')
        )
        if not records:
            raise UserError(_('No hay nóminas con XML generado pendientes de envío.'))

        errors = []
        for payslip in records:
            try:
                payslip.action_send_ne_dian()
            except Exception as e:
                errors.append(f'{payslip.number or payslip.name}: {e}')

        if errors:
            raise UserError(_(
                'Se enviaron %d de %d nóminas. Errores:\n%s',
                len(records) - len(errors),
                len(records),
                '\n'.join(errors),
            ))
        return True

    def action_send_test_set(self):
        """Envía el set de pruebas a la DIAN (SendTestSetAsync).

        Agrupa las nóminas en 'generated' (primer envío) o 'uncertain'
        (envío previo sin acuse válido -- el XML firmado ya existe y es
        reenviable tal cual, sin regenerar) y las envía como un set de
        pruebas al endpoint de habilitación.
        """
        self._ne_exigir_administrador_de_nomina()      # H-F2-03: llega al certificado: solo el administrador de nomina
        self._ne_bloquear_si_va_en_documento()
        records = self.filtered(
            lambda p: p.l10n_co_ne_state in ('generated', 'uncertain', 'demo')
        )
        records._ne_exigir_no_reembolsado()
        if not records:
            raise UserError(_(
                'No hay nóminas con XML generado, ni en envío incierto, '
                'para enviar como set de pruebas.'
            ))

        # La DIAN solo procesa UN documento por ZIP (Anexo 9.2; verificado 2026-10-04: de un
        # ZIP con 4 XML solo evaluó el primero y los otros nunca quedaron registrados).
        # Cada documento viaja en su propio ZIP y queda con su propio ZipKey.
        if len(records) > 1:
            results = [record.action_send_test_set() for record in records]
            sent = records.filtered(lambda p: p.l10n_co_ne_state == 'sent')
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Set de Pruebas Enviado'),
                    'message': _('Se enviaron %(sent)d de %(total)d documentos (un ZIP por documento).',
                                 sent=len(sent), total=len(records)),
                    'type': 'success' if len(sent) == len(records) else 'warning',
                    'sticky': True,
                },
            }

        company = records[0].company_id
        self._validate_company_ne_config(company)

        if not company.l10n_co_ne_certification_process:
            raise UserError(_(
                'Debe activar "Proceso de Certificación" en Ajustes > '
                'Nómina antes de enviar el set de pruebas a la DIAN.'
            ))

        if not company.l10n_co_ne_operation_mode_ids.test_set_id:
            raise UserError(_('Debe configurar el ID de Pruebas en el Modo de Operación de la compañía para enviar el set de pruebas.'))

        # Collect all signed XMLs
        # AUD-DIAN-34 (2026-10-04): si el SoftwareID/TestSetId de la
        # compañía cambió (ej. David se re-registró en el portal DIAN)
        # DESPUÉS de que el XML ya se generó y firmó, el SoftwareID
        # embebido queda desactualizado -- enviarlo igual mezcla un
        # SoftwareID viejo con un TestSetId nuevo, combinación inválida
        # que la DIAN rechaza (StatusCode 2). Pasó real hoy: costó
        # varios ciclos manuales de regenerar antes de notarlo.
        current_software_id = (
            company.l10n_co_ne_operation_mode_ids.software_id or ''
        ).encode()
        xml_files = {}
        manifest = []
        stale = []
        for payslip in records:
            if payslip.l10n_co_ne_xml_attachment_id:
                filename = payslip._get_ne_xml_filename()
                xml_bytes = base64.b64decode(payslip.l10n_co_ne_xml_attachment_id.datas)
                if current_software_id and current_software_id not in xml_bytes:
                    stale.append(payslip.name)
                    continue
                xml_files[filename] = xml_bytes
                manifest.append({
                    'payslip': payslip,
                    'filename': filename,
                    'xml': xml_bytes,
                })

        if stale:
            raise UserError(_(
                'El SoftwareID/TestSetId de la compañía cambió desde '
                'que se generó el XML de estas nóminas -- regénerelas '
                'antes de enviar (botón "Generar XML" o reiniciar el '
                'proceso de habilitación):\n%s',
                '\n'.join(stale),
            ))

        if not xml_files:
            raise UserError(_('No se encontraron XMLs firmados en las nóminas seleccionadas.'))

        # Load certificate
        private_key, cert_pem, cert_der, _cert_obj, cert_chain = (
            xml_signer.load_from_certificate(company._get_ne_certificate())
        )
        company._ne_exigir_cadena_completa(cert_chain)          # Q-147

        # Send test set -- SIEMPRE habilitación (el set de pruebas es un concepto propio de
        # ese ambiente), sin importar l10n_co_ne_environment de la compañía.
        endpoint = company._ne_dian_endpoint(environment='2')
        response = soap_client.send_test_set_async(
            xml_files=xml_files,
            test_set_id=company.l10n_co_ne_operation_mode_ids.test_set_id,
            private_key=private_key,
            cert_pem=cert_pem,
            endpoint=endpoint,
            timeout=company._ne_config_int_param(
                'l10n_co_nomina_electronica.soap_timeout_seconds', soap_client.SOAP_TIMEOUT),
        )

        zip_key = response.get('ZipKey', '')
        ack_valid = bool(zip_key and zip_key.strip()) and response.get('HttpStatus', 0) < 400 \
            and response.get('HttpStatus', 0) >= 200 and not response.get('SOAPFault') \
            and response.get('StatusCode') not in ('CONNECTION_ERROR', 'PARSE_ERROR', 'ERROR', '99') \
            and not response.get('TransportError')
        records._ne_store_exchange(
            'send_test_set', endpoint, response, manifest,
        )
        # Un timeout o acuse sin ZipKey es incierto: queda evidencia, pero no
        # se simula un envío exitoso ni se programa reintento automático.
        if not ack_valid:
            records.write({'l10n_co_ne_state': 'uncertain'})
            return {
                'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {
                    'title': _('Set de Pruebas no confirmado'),
                    'message': _('La DIAN no confirmó un ZipKey válido. El intento quedó registrado para conciliación.'),
                    'type': 'warning', 'sticky': True,
                },
            }
        # AUD-DIAN-34 (2026-09-14): antes no se persistia el ZipKey real
        # devuelto por SendTestSetAsync ni se marcaba 'sent' -- accion_
        # check_dian_status() caia a usar el CUNE como trackId (formato
        # distinto), y GetStatusZip lo rechazaba con StatusCode 89
        # "Formato trackId invalido" en el 100% de los casos reales.
        records.write({
            'l10n_co_ne_zip_key': zip_key,
            'l10n_co_ne_state': 'sent',
        })
        _logger.info(
            'Set de pruebas enviado: %d documentos. ZipKey: %s',
            len(xml_files), zip_key,
        )

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Set de Pruebas Enviado'),
                'message': _('Se enviaron %d documentos. ZipKey: %s') % (len(xml_files), zip_key),
                'type': 'success',
                'sticky': True,
            },
        }

    def _ne_exigir_numero_no_reusado(self):
        """.304 (doc 77, A y F): ANTES de enviar un recibo o una nota. (F) Un número que ya viajó y fue RECHAZADO no se reutiliza jamás: la DIAN devuelve el veredicto viejo (regla 90);
        se genera el XML otra vez, que toma uno nuevo. (A) El número no pudo haber viajado ya, en este ambiente, en OTRO documento de la compañía."""
        self.ensure_one()
        if self.l10n_co_ne_consecutive and self.l10n_co_ne_state == 'rejected' and self.env['l10n.co.ne.consecutivo'].sudo().search_count([
                ('payslip_id', '=', self.id), ('numero', '=', self.l10n_co_ne_consecutive), ('estado', '=', 'rechazado')]):
            raise UserError(_(
                'La DIAN rechazó el consecutivo %(numero)s de %(nombre)s: ese número no se reenvía (devolvería el veredicto viejo). Use «Regenerar XML», que toma un consecutivo nuevo.',
                numero=self.l10n_co_ne_consecutive, nombre=self.name))
        self.company_id._ne_exigir_numero_sin_viajar(self.l10n_co_ne_consecutive, self.l10n_co_ne_is_adjustment, payslip=self)

    def action_regenerate_ne_xml(self):
        """Regenera el XML con consecutivo y CUNE nuevos (no para documentos enviados/aceptados).

        Un documento rechazado o con el SoftwareID/TestSetId desactualizado no se puede reenviar
        tal cual: la DIAN devolvería el mismo veredicto viejo (regla 90, "procesado anteriormente").
        """
        self._ne_exigir_administrador_de_nomina()
        self._ne_bloquear_si_va_en_documento()
        for slip in self:
            if slip.l10n_co_ne_state in ('sent', 'accepted'):
                raise UserError(_(
                    'No se puede regenerar el XML de %s: ya fue enviado o aceptado por la DIAN.',
                    slip.name,
                ))
            if slip.l10n_co_ne_state == 'uncertain':
                raise UserError(_(
                    'No se puede regenerar el XML de %s: el envío está incierto (la DIAN puede tenerlo). Primero consulte su estado («Consultar Estado»): regenerar gasta otro consecutivo y puede duplicar el reporte.',
                    slip.name,
                ))
            slip.write({
                'l10n_co_ne_state': 'draft',
                'l10n_co_ne_consecutive': False,
                'l10n_co_ne_cune': False,
                'l10n_co_ne_zip_key': False,
                'l10n_co_ne_xml_attachment_id': False,
            })
            slip.action_generate_ne_xml()
        return True

    def action_check_dian_status(self):
        """Consulta una vez por ZipKey y distribuye solo resultados inequívocos."""
        self._ne_exigir_administrador_de_nomina()      # H-F2-03: llega al certificado: solo el administrador de nomina
        if not self:
            return True
        self._ne_bloquear_si_va_en_documento(consulta=True)
        companies = self.mapped('company_id')
        if len(companies) != 1:
            raise UserError(_('Seleccione nóminas de una sola compañía para consultar DIAN.'))
        company = companies
        sin_zip = self.filtered(lambda slip: not slip.l10n_co_ne_zip_key)
        if sin_zip.filtered(lambda slip: slip.l10n_co_ne_state != 'uncertain' or not slip.l10n_co_ne_cune):
            raise UserError(_('Hay nóminas sin ZipKey que no están en «Envío incierto»: no hay con qué consultarlas.'))
        for slip in sin_zip:          # H-DIAN-02: un envío síncrono incierto se concilia por CUNE
            slip._ne_consultar_por_cune()
        con_zip = self - sin_zip
        if not con_zip:
            return True
        private_key, cert_pem, cert_der, _cert_obj, _cert_chain = (
            xml_signer.load_from_certificate(company._get_ne_certificate())
        )

        endpoint = company._ne_dian_endpoint()
        timeout = company._ne_config_int_param(
            'l10n_co_nomina_electronica.soap_timeout_seconds', soap_client.SOAP_TIMEOUT)

        summaries = []
        for track_id in set(con_zip.mapped('l10n_co_ne_zip_key')):
            records = con_zip.filtered(lambda slip: slip.l10n_co_ne_zip_key == track_id)
            response = soap_client.get_status_zip(
                track_id=track_id, private_key=private_key, cert_pem=cert_pem,
                endpoint=endpoint, timeout=timeout,
            )
            # Consultas usan el manifiesto del último envío del mismo ZipKey;
            # nunca se reconstruye desde el XML actual de la nómina.
            sent = self.env['l10n.co.ne.exchange'].search([
                ('company_id', '=', company.id), ('operation', '=', 'send_test_set'),
                ('zip_key', '=', track_id)], order='id desc', limit=1)
            manifest = sent.document_ids
            # El emparejamiento se calcula ANTES de guardar la evidencia
            # para que "sin identificar" quede visible también en el
            # historial, no solo en la notificación de la sesión actual.
            matches, ambiguous, unidentified = records._ne_match_dian_results(
                response.get('DianResponses', []), manifest)
            # H-012 (2026-10-06): una respuesta de nivel SET (ver
            # _ne_is_set_level_status) nunca resuelve un documento, aunque
            # _ne_match_dian_results la haya emparejado por la regla "manifiesto de 1
            # documento, sin identificador" (pensada para un resultado genuino del
            # documento sin CUNE, no para un mensaje que ni siquiera es sobre el
            # documento) -- se descarta el match explícitamente, nunca se infiere
            # accepted/rejected de ella.
            set_level = self._ne_is_set_level_status(response)
            if set_level:
                matches = {}
            records._ne_store_exchange('get_status_zip', endpoint, response,
                queried_zip_key=track_id, parent_exchange=sent,
                unidentified_count=unidentified)
            for slip in records:
                result = matches.get(slip.id)
                if not result or slip.id in ambiguous:
                    continue
                valid = str(result.get('IsValid', '')).lower() == 'true'
                # AUD-DIAN-34 (2026-10-04): no existe en el Anexo Técnico
                # una tabla exhaustiva de StatusCode de GetStatusZip -- solo
                # el ejemplo real de rechazo que sí documenta (IsValid=false,
                # StatusCode=99, con ErrorMessage poblado de reglas NIE/ZB).
                # No se supone ningún otro código como rechazo: "fuera de
                # ('','00','0','90')" degradaba a 'rejected' estados que
                # solo estaban pendientes/incompletos, sin evidencia de
                # rechazo real de la DIAN.
                is_rejection = (
                    str(result.get('StatusCode', '')).strip() == '99'
                    or bool(result.get('ErrorMessages'))
                )
                # Una consulta pendiente/no identificada nunca degrada un
                # accepted. Rechazo terminal individual sí queda registrado.
                # H-001: 'eliminated' tampoco se degrada -- la DIAN sigue respondiendo el
                # veredicto viejo de aceptación del original al reconsultarlo.
                if valid and slip.l10n_co_ne_state not in ('accepted', 'eliminated'):
                    slip.l10n_co_ne_state = 'accepted'
                    if slip.l10n_co_ne_consecutive:
                        slip.number = slip.l10n_co_ne_consecutive
                    slip._ne_marcar_original_eliminado()
                elif not valid and is_rejection and slip.l10n_co_ne_state not in ('accepted', 'eliminated'):
                    slip.l10n_co_ne_state = 'rejected'
            summary = response.get('StatusDescription') or response.get('StatusMessage') or _('Sin respuesta')
            if set_level:
                # H-012 (2026-10-06, confirmado con el portal DIAN por David): esta
                # respuesta no es un estado transitorio que una reconsulta futura vaya a
                # resolver -- el set de pruebas ya quedó "Habilitado" y la DIAN no procesa
                # más documentos de él. Se marca 'uncertain' de inmediato (nunca se espera
                # al plazo de _CRON_RECHECK_MAX_HOURS_DEFAULT para un motivo ya conocido);
                # un 'accepted' ya confirmado antes nunca se degrada.
                to_mark = records.filtered(lambda slip: slip.l10n_co_ne_state == 'sent')
                for slip in to_mark:
                    slip.message_post(body=_(
                        'La DIAN respondió sobre el SET de pruebas, no sobre este '
                        'documento: "%(desc)s". El set ya está "Habilitado" y no procesa '
                        'más documentos de prueba -- este documento no se va a resolver '
                        'en este set. Revise el estado de habilitación de la compañía '
                        '(Ajustes > Nómina) antes de seguir reintentando.',
                        desc=summary,
                    ))
                to_mark.write({'l10n_co_ne_state': 'uncertain'})
                summary = _(
                    '%(summary)s (respuesta del SET de pruebas: ya está "Habilitado" y '
                    'no va a resolver este documento -- marcado "Envío incierto")',
                    summary=summary,
                )
            elif unidentified:
                summary = _(
                    '%(summary)s (%(n)d resultado(s) sin identificar -- '
                    'requieren conciliación manual, ver Historial DIAN)',
                    summary=summary, n=unidentified,
                )
            summaries.append(summary)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Estado DIAN'),
                'message': ' | '.join(summaries),
                'type': 'success' if any(s.l10n_co_ne_state == 'accepted' for s in self) else 'warning',
                'sticky': True,
            },
        }

    @api.model
    def _cron_recheck_sent_status(self):
        """Reconsulta documentos 'sent' que nadie volvió a consultar a mano (Ronda 1 DIAN,
        2026-10-05): 5 nóminas aceptadas en segundos quedaron en 'sent' durante 15 min porque
        nadie hizo clic en "Consultar Estado". El motor de habilitación sí reconsulta lo suyo
        (su propio cron en l10n_co_ne_habilitacion.py); el envío normal no tenía nada equivalente.

        No duplica la lógica SOAP: reutiliza action_check_dian_status() tal cual, agrupado por
        ZipKey para no repetir una misma consulta por cada nómina del mismo envío. Aislamiento:
        por compañía (ya lo exige action_check_dian_status), por lote acotado
        (_CRON_RECHECK_BATCH_LIMIT), y un ZipKey con error se registra y no frena a los demás.

        H-012 (2026-10-06): un documento que la DIAN nunca resuelve (evidencia real:
        NA0000000049) se reconsultaba cada 10 minutos para siempre. Dos ajustes:
        (1) pasado _CRON_RECHECK_MAX_HOURS_DEFAULT (u override), el documento sale del cron
        y queda 'uncertain' -- el botón "Consultar Estado" sigue disponible para revisarlo a
        mano en cualquier momento (ver su invisible en hr_payslip_views.xml).
        (2) el lote se procesa en orden de envío ascendente -- el que más tiempo lleva
        esperando entra primero, tanto al tope del lote como al orden de los grupos por
        ZipKey.

        H-012 (2026-10-07, hallazgo de Tech Lead corriendo esto en servidor real): "desde
        cuándo espera" NO se puede medir con write_date -- ese campo lo toca CUALQUIER
        escritura sobre el payslip, no solo esta integración DIAN (evidencia real: documentos
        de una copia de BD llevaban 'sent' desde hace tiempo, pero su write_date marcaba
        "hoy" por motivos ajenos a la DIAN -- con ese campo, el plazo nunca vencería). La
        fecha estable es la del envío real: create_date del l10n.co.ne.exchange
        ('send_sync'/'send_test_set') que produjo el ZipKey actual -- un registro histórico
        que ya existe y nunca se reescribe después de creado.
        """
        now = fields.Datetime.now()
        companies = self.env['res.company'].sudo().search([
            ('l10n_co_ne_hab_state', '!=', 'running'),
            ('partner_id.country_id.code', '=', 'CO'),
        ])
        for company in companies:
            # El motor de habilitación ya reconsulta sus propios 'sent' en su propio cron
            # (l10n_co_ne_habilitacion.py, paso 2 de _step()) -- consultarlos aquí también
            # duplicaría la consulta sobre el mismo ZipKey al mismo tiempo.
            pending = self.sudo().search([
                ('company_id', '=', company.id),
                ('l10n_co_ne_state', '=', 'sent'),
                ('l10n_co_ne_zip_key', '!=', False),
            ])
            if not pending:
                continue

            zip_keys = list(set(pending.mapped('l10n_co_ne_zip_key')))
            sends = self.env['l10n.co.ne.exchange'].sudo().search([
                ('company_id', '=', company.id),
                ('operation', 'in', ('send_sync', 'send_test_set')),
                ('zip_key', 'in', zip_keys),
            ], order='create_date desc')
            sent_since = {}
            for send in sends:
                sent_since.setdefault(send.zip_key, send.create_date)

            def _waiting_since(slip, _sent_since=sent_since):
                # Respaldo defensivo si no hay exchange (no debería pasar: zip_key solo se
                # asigna junto con el exchange que lo produjo) -- nunca por write_date.
                return _sent_since.get(slip.l10n_co_ne_zip_key) or slip.create_date

            batch_limit = company._ne_config_int_param(
                'l10n_co_nomina_electronica.recheck_batch_limit', _CRON_RECHECK_BATCH_LIMIT)
            pending = pending.sorted(key=_waiting_since)[:batch_limit]

            max_hours = company._ne_config_int_param(
                'l10n_co_nomina_electronica.recheck_max_hours',
                _CRON_RECHECK_MAX_HOURS_DEFAULT,
            )
            expired = pending.filtered(
                lambda slip: now - _waiting_since(slip) >= timedelta(hours=max_hours))
            if expired:
                for slip in expired:
                    slip.message_post(body=_(
                        'Reconsulta automática DIAN suspendida: pasaron más de '
                        '%(h)d horas sin que la DIAN diera un veredicto de este '
                        'documento. Queda marcado "Envío incierto -- requiere '
                        'conciliación" y ya no entra a la reconsulta automática -- '
                        'use "Consultar Estado" para revisarlo a mano cuando quiera.',
                        h=max_hours,
                    ))
                expired.write({'l10n_co_ne_state': 'uncertain'})
                self._cron_recheck_commit()
            pending = pending - expired
            if not pending:
                continue

            # dict.fromkeys en vez de sorted(set(...)) -- conserva el orden de llegada de
            # `pending` (ya viene ordenado por fecha de envío ascendente de arriba) en vez
            # de reordenar alfabéticamente por ZipKey.
            for zip_key in dict.fromkeys(pending.mapped('l10n_co_ne_zip_key')):
                group = pending.filtered(lambda slip: slip.l10n_co_ne_zip_key == zip_key)
                try:
                    group.action_check_dian_status()
                except Exception:  # noqa: BLE001 -- un ZipKey con error nunca debe frenar a los demás
                    _logger.exception(
                        'Reconsulta automática DIAN: error consultando ZipKey %s (compañía %s)',
                        zip_key, company.display_name,
                    )
                    self._cron_recheck_rollback()
                    continue
                self._cron_recheck_commit()

    def _cron_recheck_commit(self):
        """Confirma lo consultado hasta aquí (un ZipKey ya resuelto no puede perderse por un
        fallo posterior). Aislado para que las pruebas lo reemplacen -- mismo motivo y mismo
        patrón que l10n_co_ne_habilitacion._commit(): Odoo prohíbe cr.commit() en un test."""
        self.env.cr.commit()

    def _cron_recheck_rollback(self):
        """Deshace lo que haya quedado a medias tras un error en un ZipKey. Aislado por el mismo
        motivo que _cron_recheck_commit(): permite a las pruebas ejercer esta rama sin tocar la
        transacción real de la prueba."""
        self.env.cr.rollback()
        self.env.invalidate_all()

    def _ne_corrida_en_seco(self):
        """H-023: arma los datos y el XML con un consecutivo provisional, sin firmar ni
        persistir nada (savepoint que siempre se revierte), para que un error de datos o
        del constructor del XML salga ANTES de tomar un número de la secuencia.

        Las secuencias NE son ``no_gap`` (migración .137), así que un fallo posterior
        (firma, adjunto) también devuelve el número con el rollback; esta corrida evita
        además tocar la secuencia en los fallos más comunes."""
        self.ensure_one()

        class _CorridaEnSecoTerminada(Exception):
            pass

        try:
            with self.env.cr.savepoint():
                self.l10n_co_ne_consecutive = '%s0' % self._ne_expected_prefix()      # Q-114: sin relleno, «…1» ya puede ser de otro recibo; las secuencias nunca dan 0
                payslip_data = self._collect_payslip_data()
                self._ne_completar_basico(payslip_data)
                if self.l10n_co_ne_is_adjustment:
                    nomina_xml_builder.build_nota_ajuste_v2(payslip_data)
                else:
                    nomina_xml_builder.build_nomina_individual_v2(payslip_data)
                raise _CorridaEnSecoTerminada()
        except _CorridaEnSecoTerminada:
            pass

    def _ne_insert_cune_and_qr(self, xml_bytes, cune_value):
        """Escribe CUNE/EncripCUNE y CodigoQR en el XML (ver ``ne_xml_utils.insertar_cune_y_qr``). El host del QR
        cambia según el ambiente (Anexo Técnico, sección QRCode): único punto, ``ResCompany._ne_dian_qr_host()``."""
        return ne_xml_utils.insertar_cune_y_qr(xml_bytes, cune_value, self.company_id._ne_dian_qr_host())

    def _ne_predecessor_values(self):
        """(NumeroPred, FechaGenPred) del documento que reemplaza esta nota de ajuste.

        Anexo DIAN NIAE190/NIAE192: ``NumeroPred`` es el NUMERO del documento a reemplazar
        (prefijo + consecutivo, no un trozo del CUNE) y ``FechaGenPred`` la fecha de emision
        de ese documento (su ``InformacionGeneral/@FechaGen``), no el fin del periodo.
        """
        self.ensure_one()
        ref = self.l10n_co_ne_adjustment_ref_cune
        if not ref:
            return '', ''
        pred = self.search([
            ('l10n_co_ne_cune', '=', ref),
            ('l10n_co_ne_is_adjustment', '=', False),
            ('company_id', '=', self.company_id.id),
        ], limit=1)
        if not pred:
            return '', ''
        fecha = ''
        if pred.l10n_co_ne_xml_attachment_id:
            fecha = nota_ajuste.fecha_gen_de_xml(base64.b64decode(pred.l10n_co_ne_xml_attachment_id.datas))
        return pred.l10n_co_ne_consecutive or '', fecha

    def _ne_eliminar(self, data):
        """Envoltorio: la sección <Eliminar> se arma en ``services/nota_ajuste.eliminar_desde`` (H-001; doc 53
        §23.16, D-3)."""
        numero_pred, fecha_gen_pred = self._ne_predecessor_values()
        return nota_ajuste.eliminar_desde(data, nota_ajuste.predecesor(
            numero_pred, self.l10n_co_ne_adjustment_ref_cune or '', fecha_gen_pred))

    def _ne_cune_valores(self, payslip_data):
        """Envoltorio: valores variables del CUNE (ValDev, ValDed, ValTol, DocEmp, numeral 8.1.1.4 del Anexo) en
        ``services/nota_ajuste.cune_valores``; Eliminar lleva los valores fijos del Anexo (H-001)."""
        self.ensure_one()
        es_eliminar = bool(self.l10n_co_ne_is_adjustment and self.l10n_co_ne_adjustment_type == '2')
        # Eliminar no lee los totales (el Anexo fija ceros): un dato sin ``totales`` no debe fallar para ese tipo.
        totales = {} if es_eliminar else payslip_data['totales']
        return nota_ajuste.cune_valores(es_eliminar, totales, self.employee_id.identification_id or '')

    def _ne_marcar_original_eliminado(self):
        """H-001: cuando una nota de ajuste tipo Eliminar queda 'accepted', el documento
        ORIGINAL pasa a 'eliminated'. La DIAN no borra el original ni invalida su CUNE: solo
        lo marca con una observación (Anexo Técnico), así que el estado propio lo llevamos
        aquí, para que reportes y conciliación no lo sigan viendo como "Aceptado por DIAN".
        Se resuelve el original igual que _ne_predecessor_values(): por CUNE de referencia."""
        for note in self:
            if not (note.l10n_co_ne_is_adjustment and note.l10n_co_ne_adjustment_type == '2'
                    and note.l10n_co_ne_state == 'accepted' and note.l10n_co_ne_adjustment_ref_cune):
                continue
            original = self.search([
                ('l10n_co_ne_cune', '=', note.l10n_co_ne_adjustment_ref_cune),
                ('l10n_co_ne_is_adjustment', '=', False),
                ('company_id', '=', note.company_id.id),
            ], limit=1)
            if original and original.l10n_co_ne_state != 'eliminated':
                original.l10n_co_ne_state = 'eliminated'
                original.message_post(body=_(
                    'La DIAN aceptó la nota de ajuste tipo Eliminar %(nota)s: este documento '
                    'queda marcado como eliminado (la DIAN no lo borra, solo lo anota).',
                    nota=note.l10n_co_ne_consecutive or note.name))

    def _ne_reemplazar(self, data):
        """Envoltorio: la sección <Reemplazar> se arma en ``services/nota_ajuste.reemplazar_desde`` (doc 53 §23.16,
        D-3)."""
        numero_pred, fecha_gen_pred = self._ne_predecessor_values()
        return nota_ajuste.reemplazar_desde(data, nota_ajuste.predecesor(
            numero_pred, self.l10n_co_ne_adjustment_ref_cune or '', fecha_gen_pred))

    def _validate_ne_prerequisites(self):
        """Valida que la nómina cumpla los prerequisitos para generar XML."""
        self.ensure_one()
        self._ne_exigir_no_reembolsado()

        if self.state != 'done':
            raise UserError(_(
                'La nómina debe estar confirmada (estado "Hecho") antes '
                'de generar el XML de nómina electrónica.'
            ))

        if self.l10n_co_ne_state not in ('draft', 'rejected'):
            raise UserError(_(
                'Solo puede generar XML para nóminas en estado DIAN '
                '"Borrador" o "Rechazado".'
            ))

        company = self.company_id
        self._validate_company_ne_config(company)

        employee = self.employee_id
        if not employee.identification_id:
            raise UserError(_(
                'El empleado %s no tiene número de identificación configurado.',
                employee.name,
            ))

        contract = self.contract_id
        if not contract:
            raise UserError(_(
                'La nómina %s no tiene contrato asociado.',
                self.number or self.name,
            ))

        # H-021: antes de que action_generate_ne_xml() asigne el consecutivo.
        self._ne_validar_cuenta_transferencia()
        # H-024: nombre y apellido completos, también antes de gastar el consecutivo.
        employee._l10n_co_nombre_dian()
        # Q-17 (.332): «PeriodoNomina» sale del calendario de pago; la nota de ajuste tipo Eliminar no lo lleva.
        if not (self.l10n_co_ne_is_adjustment and self.l10n_co_ne_adjustment_type == '2') and not self._ne_periodo_nomina():
            raise UserError(contract._ne_texto_sin_programar_pago(employee))

    def _validate_company_ne_config(self, company):
        """Envoltorio: la validación vive en ``res.company._l10n_co_ne_validar_config()`` (doc 53
        §23.13); se conserva el nombre para el ciclo por recibo, la habilitación y las pruebas."""
        return company._l10n_co_ne_validar_config()

    def _ne_expected_prefix(self):
        """Prefijo que DEBE tener un consecutivo oficial de este payslip.

        AUD-DIAN-34 (2026-10-04): incidente real en Guapante -- la
        secuencia temporal (``l10n_co_ne_pre_sequence_id``) quedó mal
        configurada apuntando a la de Notas de Ajuste, así que una
        nómina INDIVIDUAL terminó con consecutivo "NA..." (prefijo de
        ajuste). El único chequeo que existía ("no empieza por
        PRE-NOM") no detecta esto -- un valor con el prefijo *equivocado*
        pero que no es PRE-NOM pasaba como si fuera válido. Defensa en
        profundidad: el consecutivo solo se considera válido si tiene
        el prefijo que corresponde a este tipo de documento.

        .304: sin prefijo configurado es un error claro (antes caía en 'NE'/'NA' en silencio).
        """
        self.ensure_one()
        return self.company_id._ne_prefijo_consecutivo(self.l10n_co_ne_is_adjustment)

    def _get_next_ne_consecutive(self):
        """
        Consecutivo oficial de nómina electrónica de este recibo o nota: el que ya tiene si
        lleva el prefijo que corresponde a su tipo; si no (temporal PRE-NOM o el prefijo de
        ajuste/nómina equivocado), uno nuevo de ``res.company._ne_tomar_consecutivo`` (.304:
        ÚNICA función que toma consecutivos; sin secuencia o sin prefijo es un error claro,
        ya no hay un fallback silencioso por prefijo por defecto y ``zfill``).
        """
        self.ensure_one()
        expected_prefix = self._ne_expected_prefix()
        if self.l10n_co_ne_consecutive and self.l10n_co_ne_consecutive.startswith(expected_prefix):
            return self.l10n_co_ne_consecutive
        return self.company_id._ne_tomar_consecutivo(self.l10n_co_ne_is_adjustment)

    def _get_ne_xml_filename(self):
        """Genera el nombre del archivo XML de nómina electrónica."""
        company = self.company_id
        nit = (company.vat or 'SIN_NIT').replace('-', '').strip()
        return 'ne_%s_%s.xml' % (nit, self.l10n_co_ne_consecutive or 'DRAFT')
