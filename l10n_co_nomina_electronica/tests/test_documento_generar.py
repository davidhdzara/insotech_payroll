# -*- coding: utf-8 -*-
"""Etapa 3b (doc 53 §5.4, §18.6): conciliacion de totales contra los nodos y generacion del XML mensual firmado
(consecutivo, CUNE reproducible, adjunto). Valores a mano: mes de dos quincenas con prima."""

import base64
import copy
import hashlib
from datetime import date, datetime
from lxml import etree

from odoo.exceptions import UserError
from odoo.tests.common import BaseCase, TransactionCase, tagged

from odoo.addons.l10n_co_nomina_electronica.services import (
    dian_utils, documento_merge as dm, nomina_xml_builder, xml_signer)

from .common_documento import DocumentoFixture, numerar_como_produccion
from .test_documento_merge import _recibo, PERIODO

NS = 'dian:gov:co:facturaelectronica:NominaIndividual'
XML_STUB = ('<NominaIndividual xmlns="%s"><InformacionGeneral/></NominaIndividual>' % NS).encode()
PIN = 'PIN-TEST'
FECHA, HORA = '2026-04-01', '10:00:00-05:00'


def _quincena_con_prima():
    """Segunda quincena con prima de 1.000.000: devengados 1.500.000 + 124.547,50 + 1.000.000 = 2.624.547,50."""
    datos = _recibo()
    datos['devengados']['Primas'] = {'Cantidad': '180', 'Pago': '1000000.00', 'PagoNS': '0.00'}
    datos['devengados_total'] = 2624547.50
    return datos


@tagged('post_install', '-at_install')
class TestConciliacion(BaseCase):

    def _fusion(self, recibos):
        return dm.fusionar_documento(recibos, ['2026-03-15', '2026-03-31'], PERIODO, '5')

    def test_cuadra_con_prima(self):
        recibos = [_recibo(), _quincena_con_prima()]
        doc = self._fusion(recibos)
        self.assertEqual(doc['totales'], {
            'DevengadosTotal': '4249095.00', 'DeduccionesTotal': '240000.00', 'ComprobanteTotal': '4009095.00'})
        self.assertEqual(dm.conciliar_fusion(recibos, doc), [])
        self.assertEqual(dm.diferencias_nodos(doc), (0, 0))   # 3.000.000 + 249.095 + 1.000.000 = 4.249.095

    def test_nodo_perdido_en_la_fusion_se_detecta(self):
        recibos = [_recibo(), _quincena_con_prima()]
        doc = self._fusion(recibos)
        del doc['devengados']['Primas']
        errores = dm.conciliar_fusion(recibos, doc)
        self.assertEqual(len(errores), 1)
        self.assertIn('devengados del documento (3249095.00) no es la de los recibos (4249095.00)', errores[0])

    def test_total_que_no_es_la_suma_se_detecta(self):
        recibos = [_recibo(), _recibo()]
        doc = self._fusion(recibos)
        doc['totales']['DeduccionesTotal'] = '239999.99'
        errores = dm.conciliar_fusion(recibos, doc)
        self.assertTrue(any('DeduccionesTotal' in e for e in errores))
        self.assertTrue(any('ComprobanteTotal' in e for e in errores))

    def test_total_declarado_distinto_de_los_nodos_da_diferencia(self):
        recibo = _recibo()
        recibo['devengados']['Dotacion'] = '50000.00'   # nodo en dinero que el total del recibo no incluye
        doc = self._fusion([recibo])
        dif_dev, dif_ded = dm.diferencias_nodos(doc)
        self.assertEqual((str(dif_dev), str(dif_ded)), ('50000.00', '0.00'))


@tagged('post_install', '-at_install')
class TestDocumentoGenerar(DocumentoFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._fixture_documento('Compañía Generar Documento')
        cls.env['l10n.co.ne.operation_mode'].create({
            'company_id': cls.company.id, 'software_id': 'SOFT-ID', 'software_pin': PIN, 'test_set_id': 'TS'})
        cls.company.l10n_co_ne_environment = '2'
        cls.secuencia = cls.env['ir.sequence'].create({
            'name': 'Secuencia NE prueba', 'prefix': 'NE', 'padding': 8, 'number_next': 15,
            'implementation': 'no_gap', 'company_id': cls.company.id})
        cls.company.l10n_co_ne_sequence_id = cls.secuencia

    def setUp(self):
        super().setUp()
        numerar_como_produccion(self)          # Q-114
        def fabrica(slip):
            # la segunda quincena (fin de mes) lleva la prima
            datos = copy.deepcopy(_quincena_con_prima() if slip.date_to.day > 15 else _recibo())
            datos['informacion_general'] = dict(datos['informacion_general'], FechaGen=FECHA, HoraGen=getattr(self, 'hora', HORA))
            return datos
        self._patch(type(self.env['hr.payslip']), '_collect_payslip_data', lambda s: fabrica(s))
        self._patch(dian_utils, 'compute_software_security_code', lambda *a: 'SC')
        self._patch(type(self.company), '_l10n_co_ne_validar_config', lambda s, *a, **k: None)
        self._patch(type(self.env['l10n.co.ne.documento']), '_ne_validar_datos_recibo', lambda s, slip: None)
        self._patch(type(self.company), '_get_ne_certificate', lambda s: True)
        self._patch(dian_utils, 'clean_nit', lambda *a, **k: '900123456')
        self._patch(xml_signer, 'load_from_certificate', lambda cert: (None, b'', b'', None, None))
        self._patch(xml_signer, 'sign_xml', lambda xml_bytes, **k: xml_bytes)
        self._patch(nomina_xml_builder, 'build_nomina_individual_v2', lambda datos: XML_STUB)
        self.doc = self._documento(date(2024, 3, 1))
        self.doc._ne_validar()

    def _cune_esperado(self, consecutivo='NE00000015', hora=HORA):
        raw = (consecutivo + FECHA + hora + '4249095.00' + '240000.00' + '4009095.00'
               + '900123456' + '1020304050' + '102' + PIN + '2')
        return hashlib.sha384(raw.encode()).hexdigest()

    def test_genera_con_consecutivo_cune_reproducible_y_adjunto(self):
        self.assertEqual(self.doc.etapa, 'ready')
        self.doc.action_generar_xml()
        self.assertEqual(self.doc.consecutive, 'NE00000015')
        self.assertEqual(self.doc.cune, self._cune_esperado())       # SHA-384 de la cadena armada a mano
        self.assertFalse(self.doc.state)                             # sin estado "generado" (§18.6)
        xml = etree.fromstring(base64.b64decode(self.doc.xml_attachment_id.datas))
        info = xml.find('{%s}InformacionGeneral' % NS)
        self.assertEqual(info.get('CUNE'), self.doc.cune)
        self.assertEqual(info.get('EncripCUNE'), 'CUNE-SHA384')
        self.assertTrue(xml.find('{%s}CodigoQR' % NS).text.endswith('documentkey=%s' % self.doc.cune))
        self.assertEqual(self.doc.xml_attachment_id.name, 'ne_SIN_NIT_NE00000015.xml')

    def test_cune_cambia_si_cambia_un_total(self):
        self.doc.consecutive = 'NE00000015'
        datos = self.doc._collect_documento_data()
        base = self.doc._ne_calcular_cune(datos)
        self.assertEqual(base, self._cune_esperado())
        self.assertEqual(base, self.doc._ne_calcular_cune(datos))     # reproducible
        datos['totales'] = dict(datos['totales'], DevengadosTotal='4249095.01')
        self.assertNotEqual(base, self.doc._ne_calcular_cune(datos))

    def test_regenerar_reutiliza_el_consecutivo_y_no_gasta_otro(self):
        self.doc.action_generar_xml()
        self.doc.action_generar_xml()
        self.assertEqual(self.doc.consecutive, 'NE00000015')
        self.assertEqual(self.secuencia.number_next_actual, 16)       # solo se gastó el 15

    def test_error_de_datos_sale_antes_de_gastar_el_numero(self):
        def revienta(datos):
            raise ValueError('constructor roto')
        self._patch(nomina_xml_builder, 'build_nomina_individual_v2', revienta)
        with self.assertRaises(ValueError):
            self.doc.action_generar_xml()
        self.assertFalse(self.doc.consecutive)
        self.assertEqual(self.secuencia.number_next_actual, 15)

    def test_sin_secuencia_error_claro(self):
        self.company.l10n_co_ne_sequence_id = False
        with self.assertRaisesRegex(UserError, 'secuencia de nómina electrónica'):
            self.doc.action_generar_xml()
        self.assertFalse(self.doc.consecutive)

    def test_con_bloqueos_no_genera(self):
        self.doc.payslip_ids.write({'l10n_co_ne_documento_id': False})
        with self.assertRaisesRegex(UserError, 'bloqueos'):
            self.doc.action_generar_xml()
        self.assertFalse(self.doc.consecutive)

    def test_ya_enviado_no_se_regenera(self):
        self.env['l10n.co.ne.documento.intento'].create({
            'documento_id': self.doc.id, 'state': 'invoice_pending'})
        with self.assertRaisesRegex(UserError, 'no se haya enviado'):
            self.doc.action_generar_xml()

    # ── un rechazo se corrige y se regenera en el MISMO documento; el número solo se consume si la DIAN lo acepta (David, 27-nov-2026; anula D-a del doc 53 §23.15) ──
    def _intento(self, estado, dt=datetime(2026, 4, 1, 10, 0), **vals):
        datos = {'documento_id': self.doc.id, 'state': estado, 'datetime': dt}
        datos.update(vals)
        return self.env['l10n.co.ne.documento.intento'].create(datos)

    def _generar_y_rechazar(self, dt=datetime(2026, 4, 1, 10, 0)):
        """Genera el XML vigente y registra un intento RECHAZADO de ese XML (con su consecutivo y CUNE)."""
        self.doc.action_generar_xml()
        return self._intento('invoice_rejected', dt, identifier=self.doc.cune, numero=self.doc.consecutive,
                             attachment_id=self.doc.xml_attachment_id.id)

    def _regenerar(self, hora='10:05:00-05:00'):
        self.hora = hora          # otra generación, otra hora: CUNE nuevo
        self.doc.action_generar_xml()

    def test_rechazado_vigente_sigue_en_rechazado(self):
        self._generar_y_rechazar()
        self.assertEqual(self.doc.state, 'invoice_rejected')

    def test_regenerar_desde_rechazado_conserva_el_numero_y_da_cune_y_xml_nuevos(self):
        rechazado = self._generar_y_rechazar()
        viejo = (self.doc.consecutive, self.doc.cune, self.doc.xml_attachment_id)
        self.assertEqual(viejo[0], 'NE00000015')
        self._regenerar()
        self.assertEqual(self.doc.consecutive, 'NE00000015')            # rechazado: el número no se consumió
        self.assertNotEqual(self.doc.cune, viejo[1])
        self.assertEqual(self.doc.cune, self._cune_esperado(hora='10:05:00-05:00'))
        self.assertNotEqual(self.doc.xml_attachment_id, viejo[2])
        self.assertTrue(viejo[2].exists())                               # el XML rechazado queda como evidencia
        self.assertEqual((rechazado.numero, rechazado.identifier, rechazado.attachment_id), (viejo[0], viejo[1], viejo[2]))
        self.assertEqual(self.doc.etapa, 'ready')                        # el XML vigente aún no se envió
        self.assertFalse(self.doc.state)
        self.assertEqual(self.secuencia.number_next_actual, 16)          # no se gastó otro

    def test_varios_rechazos_seguidos_conservan_el_numero(self):
        self._generar_y_rechazar()
        self._regenerar()
        self._intento('invoice_rejected', datetime(2026, 4, 2, 10, 0), identifier=self.doc.cune, numero=self.doc.consecutive)
        self.assertEqual(self.doc.state, 'invoice_rejected')
        self._regenerar('10:10:00-05:00')
        self._regenerar('10:11:00-05:00')                                # sin enviar: se puede repetir
        self.assertEqual((self.doc.consecutive, self.secuencia.number_next_actual), ('NE00000015', 16))

    def test_no_genera_un_xml_con_el_mismo_cune_de_uno_enviado(self):
        rechazado = self._generar_y_rechazar()
        adjunto = self.doc.xml_attachment_id
        with self.assertRaises(UserError) as exc:
            self.doc.action_generar_xml()                                # misma hora y mismos datos
        self.assertIn('mismo CUNE', str(exc.exception))
        self.assertEqual((self.doc.cune, self.doc.xml_attachment_id, self.doc.state), (rechazado.identifier, adjunto, 'invoice_rejected'))

    def test_un_fallo_seguido_del_rechazo_del_mismo_cune_conserva_el_numero(self):
        """Q-88: el rechazo del mismo CUNE es el veredicto de ese envío fallido, así que el número no se consumió."""
        self.doc.action_generar_xml()
        self._intento('invoice_sending_failed', datetime(2026, 4, 1, 9, 0), identifier=self.doc.cune, numero=self.doc.consecutive)
        self._intento('invoice_rejected', identifier=self.doc.cune, numero=self.doc.consecutive)
        self._regenerar()
        self.assertEqual((self.doc.consecutive, self.secuencia.number_next_actual), ('NE00000015', 16))

    def test_un_numero_con_un_envio_aceptado_no_se_conserva(self):
        """Q-88: aunque el último envío de ese CUNE sea un rechazo, un número que la DIAN aceptó ya se consumió."""
        rechazado = self._generar_y_rechazar()
        self.assertTrue(self.doc._ne_numero_se_conserva(self.doc._ne_prefijo()), 'Premisa: solo con el rechazo se conserva')
        self._intento('invoice_accepted', datetime(2026, 4, 1, 9, 0), identifier=rechazado.identifier, numero=rechazado.numero)
        self.assertFalse(self.doc._ne_numero_se_conserva(self.doc._ne_prefijo()))

    def test_sin_veredicto_del_ultimo_envio_de_un_cune_el_numero_no_se_conserva(self):
        """Q-88: un fallo POSTERIOR al rechazo del mismo CUNE, o un fallo de otro CUNE, pudo haber llegado a la DIAN."""
        for nombre, otro_cune in (('rechazo y después fallo del mismo CUNE', False), ('fallo de otro CUNE', True)):
            with self.subTest(nombre):
                self.doc = self._documento(date(2024, 3, 1))
                self.doc._ne_validar()
                rechazado = self._generar_y_rechazar(datetime(2026, 4, 1, 9, 0))
                self.assertTrue(self.doc._ne_numero_se_conserva(self.doc._ne_prefijo()), 'Premisa: solo con el rechazo se conserva')
                self._intento('invoice_sending_failed', identifier='x' * 96 if otro_cune else rechazado.identifier, numero=self.doc.consecutive)
                self.assertFalse(self.doc._ne_numero_se_conserva(self.doc._ne_prefijo()))
                with self.assertRaisesRegex(UserError, 'no se haya enviado'):
                    self.doc.action_generar_xml()

    def test_un_numero_que_recibio_la_regla_90_toma_numero_nuevo(self):
        respuesta = {'status_code': '99', 'errors': ['Regla: 90, Rechazo: Documento procesado anteriormente.']}
        for nombre, extra in (('marca del envio', {'ya_procesado': True}), ('respuesta guardada', {'message_json': respuesta})):
            with self.subTest(nombre):
                self.doc = self._documento(date(2024, 3, 1))
                self.doc._ne_validar()
                self.doc.action_generar_xml()
                usado = self.doc.consecutive
                self._intento('invoice_rejected', identifier=self.doc.cune, numero=usado, **extra)
                self._regenerar()
                self.assertNotEqual(self.doc.consecutive, usado)

    def test_un_numero_que_viajo_en_otro_documento_toma_numero_nuevo(self):
        self._generar_y_rechazar()
        otro = self._documento(date(2024, 3, 1))
        self.env['l10n.co.ne.documento.intento'].create({
            'documento_id': otro.id, 'state': 'invoice_rejected', 'numero': 'NE00000015', 'identifier': 'o' * 96, 'test_environment': True})
        self._regenerar()
        self.assertEqual(self.doc.consecutive, 'NE00000016')

    def test_la_lista_de_consecutivos_no_dice_reemplazado_por_el_mismo_numero(self):
        self._generar_y_rechazar()
        self._regenerar()
        self._intento('invoice_accepted', datetime(2026, 4, 2, 10, 0), identifier=self.doc.cune, numero=self.doc.consecutive)
        filas = self.env['l10n.co.ne.consecutivo'].search([('documento_id', '=', self.doc.id)]).sorted('id')
        self.assertEqual([(f.numero, f.estado, f.reemplazado_por) for f in filas], [('NE00000015', 'rechazado', False), ('NE00000015', 'aceptado', False)])

    def test_aceptado_no_se_regenera(self):
        self.doc.action_generar_xml()
        self._intento('invoice_accepted', identifier=self.doc.cune, numero=self.doc.consecutive)
        with self.assertRaisesRegex(UserError, 'no se haya enviado'):
            self.doc.action_generar_xml()
        self.assertEqual(self.doc.consecutive, 'NE00000015')

    def test_rechazado_y_despues_aceptado_no_se_regenera(self):
        self._generar_y_rechazar(datetime(2026, 4, 1, 10, 0))
        self._regenerar()
        self._intento('invoice_accepted', datetime(2026, 4, 2, 10, 0), identifier=self.doc.cune,
                      numero=self.doc.consecutive)
        self.assertEqual(self.doc.state, 'invoice_accepted')
        with self.assertRaisesRegex(UserError, 'no se haya enviado'):
            self.doc.action_generar_xml()

    def test_pendiente_fallo_de_envio_incierto_y_eliminado_no_se_regeneran(self):
        self.doc.action_generar_xml()
        pendiente = self._intento('invoice_pending', identifier=self.doc.cune, numero=self.doc.consecutive)
        with self.assertRaisesRegex(UserError, 'no se haya enviado'):
            self.doc.action_generar_xml()
        pendiente.state = 'invoice_sending_failed'                       # un fallo de envío se reintenta con el mismo XML
        with self.assertRaisesRegex(UserError, 'no se haya enviado'):
            self.doc.action_generar_xml()
        pendiente.state = 'invoice_rejected'
        self.doc.incierto = True
        with self.assertRaisesRegex(UserError, 'no se haya enviado'):
            self.doc.action_generar_xml()
        self.doc.incierto = False
        self.doc.eliminado = True
        with self.assertRaisesRegex(UserError, 'no se haya enviado'):
            self.doc.action_generar_xml()

    # ── sin prefijo configurado: error claro, no un default silencioso ('NE' o '') ──────────────────────
    def test_sin_prefijo_de_nomina_no_genera_y_nombra_la_compania(self):
        self.company.l10n_co_ne_payroll_prefix = False
        with self.assertRaises(UserError) as exc:
            self.doc.action_generar_xml()
        self.assertIn(self.company.name, str(exc.exception))
        self.assertIn('prefijo', str(exc.exception).lower())
        self.assertFalse(self.doc.consecutive)                                   # no se tomó número
        self.assertEqual(self.secuencia.number_next_actual, 15)

    def test_prefijo_en_blanco_tampoco_vale(self):
        self.company.l10n_co_ne_payroll_prefix = '   '
        with self.assertRaisesRegex(UserError, 'prefijo'):
            self.doc.action_generar_xml()

    def test_sin_prefijo_el_xml_sin_firmar_tampoco_se_arma(self):
        self.company.l10n_co_ne_payroll_prefix = False
        with self.assertRaisesRegex(UserError, 'prefijo'):
            self.doc._ne_xml_sin_firmar('NE1')

    def test_con_prefijo_configurado_el_xml_lo_usa(self):
        datos = self.doc._collect_documento_data('NE00000015')
        self.assertEqual(datos['numero_secuencia']['Prefijo'], 'NE')
        self.assertEqual(datos['numero_secuencia']['Consecutivo'], '00000015')

