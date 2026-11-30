# -*- coding: utf-8 -*-
"""Q-111 (porte a v19 de v18 .347): un recibo reportado no cambia de cadena. Lo que viajó queda grabado por CUNE; un recibo retenido no entra a otro mes, no cambia de documento ni se borra, y queda libre cuando la DIAN acepta una nota que ya
no lo lleva. Todo con *mock*: nada llama a la DIAN."""

from datetime import date, datetime

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests.common import tagged

from odoo.addons.l10n_co_nomina_electronica.services import nomina_xml_builder

from . import test_pago_anulado_documento
from .common_version import confirmar_a_mano
from .test_documento_enviar import ACEPTADA, CONEXION
from .test_pago_anulado_documento import _xml_nota

MARZO, ABRIL = date(2026, 3, 1), date(2026, 4, 1)


@tagged('post_install', '-at_install')
class TestReciboReportado(test_pago_anulado_documento.TestPagoAnuladoDocumento):

    def setUp(self):
        super().setUp()
        # Una «Eliminar» sobre una nota lee la fecha de emisión del XML de esa nota: el XML simulado la necesita.
        self._patch(nomina_xml_builder, 'build_nota_ajuste_v2', lambda datos: _xml_nota(datos).replace(b'<InformacionGeneral/>', b'<InformacionGeneral FechaGen="2026-04-02"/>'))

    # ── apoyo ────────────────────────────────────────────────────────
    def _envio(self, doc, estado, **vals):
        return self.env['l10n.co.ne.documento.intento'].create(dict(
            {'documento_id': doc.id, 'state': estado, 'identifier': doc.cune, 'numero': doc.consecutive, 'datetime': datetime(2026, 4, 2)}, **vals))

    def _recibo_de(self, doc, hasta, pago):
        recibo = self.env['hr.payslip'].create({
            'name': 'Recibo reportado', 'employee_id': doc.employee_id.id, 'version_id': doc.version_id.id, 'company_id': self.company.id, 'struct_id': self.struct.id,
            'date_from': hasta.replace(day=1), 'date_to': hasta})
        confirmar_a_mano(recibo, 'paid', paid_date=pago)
        return recibo

    def _del_mes(self, doc, mes):
        return self.Doc.search([('employee_id', '=', doc.employee_id.id), ('period', '=', mes), ('is_adjustment', '=', False)])

    def _a_abril(self, recibo):
        recibo.action_payslip_unpaid()
        self._pagar(recibo, date(2026, 4, 5))

    def _aceptado(self, pagos=((15, 15), (31, 31))):
        doc = self._documento(date(2024, 3, 1), pagos=pagos)
        doc._ne_validar()
        doc.action_generar_xml()
        self._aceptar(doc)
        return doc, doc.payslip_ids.sorted('date_to')

    def _nota_aceptada(self, doc):
        nota = doc.action_crear_ajuste('1')
        nota._ne_validar()
        nota.action_generar_xml()
        self._aceptar(nota)
        return nota

    def _eliminar_anterior_a_la_version(self, doc, padre):
        """Una nota «Eliminar» que ya existía cuando la cadena tenía un recibo liberado (hoy ``action_crear_ajuste`` la niega)."""
        return self.Doc.create({
            'company_id': doc.company_id.id, 'employee_id': doc.employee_id.id, 'period': doc.period, 'version_id': doc.version_id.id, 'is_adjustment': True, 'adjustment_type': '2',
            'parent_id': padre.id, 'adjustment_ref_cune': padre.cune, 'error_conocido_el': fields.Date.today()})

    def _intercambio(self, doc, recibos):
        return self.env['l10n.co.ne.exchange'].create_exchange(self.company, 'send_sync', 'https://dian.invalid', {}, recibos, documento=doc)

    def _sin_registro(self, doc, recibos_enviados):
        """Deja ``doc`` como uno enviado antes de .347: sin los recibos grabados y con el intercambio de envío."""
        intercambio = self._intercambio(doc, recibos_enviados)
        doc.sudo().write({'xml_recibo_ids': [(5, 0, 0)]})
        doc.intento_ids.sudo().write({'recibo_ids': [(5, 0, 0)], 'exchange_id': intercambio.id})

    def _movido_antes_de_la_version(self, doc, recibo):
        """El recibo, ya con fecha de abril, quedó enlazado al documento de abril (como podía pasar antes de .347)."""
        abril = self.Doc.create({'company_id': self.company.id, 'employee_id': doc.employee_id.id, 'version_id': doc.version_id.id, 'period': ABRIL})
        self.env.flush_all()
        recibo._write({'l10n_co_ne_documento_id': abril.id})          # por debajo de la guarda
        self.env.invalidate_all()
        recibo.modified(['l10n_co_ne_documento_id'])
        return abril

    def _claves(self, doc):
        return [alerta['key'] for alerta in (doc.alertas or [])]

    def _alerta(self, doc, clave):
        return ' '.join(alerta['message'] for alerta in (doc.alertas or []) if alerta['key'].startswith(clave))

    # ── lo grabado ───────────────────────────────────────────────────
    def test_generar_y_enviar_graban_los_recibos_del_xml_y_cada_envio_copia_los_de_su_cune(self):
        doc, (primero, segundo) = self._listo()
        self.assertEqual(doc.xml_recibo_ids, primero | segundo)
        rechazado = self._envio(doc, 'invoice_rejected')
        anterior = doc.cune
        self.assertEqual(rechazado.recibo_ids, primero | segundo)
        self._a_abril(segundo)
        self.Doc._ne_preparar(primero | segundo)
        doc.action_generar_xml()
        self.assertNotEqual(doc.cune, anterior, 'Premisa')
        self.assertEqual(doc.xml_recibo_ids, primero)
        consulta_del_anterior = self._envio(doc, 'invoice_rejected', identifier=anterior)
        self.assertEqual(consulta_del_anterior.recibo_ids, primero | segundo, 'La del CUNE que se consulta, no la vigente')
        self.assertEqual(self._envio(doc, 'invoice_accepted').recibo_ids, primero)

    # ── no se mueve, y alerta ────────────────────────────────────────
    def test_preparar_el_otro_mes_no_saca_el_recibo_de_un_documento_aceptado(self):
        doc, (primero, segundo) = self._aceptado()
        self._a_abril(segundo)
        resultado = self.Doc._ne_preparar(segundo)
        self.assertEqual(segundo.l10n_co_ne_documento_id, doc)
        self.assertFalse(self._del_mes(doc, ABRIL), 'No se crea un documento vacío')
        self.assertIn(doc.display_name, ' '.join(motivo for _recibo, motivo in resultado['sin_fecha']))
        self.assertEqual(doc.recibo_xml_ids, primero | segundo)
        doc._ne_validar()
        self.assertIn('nota de ajuste «Reemplazar»', self._alerta(doc, 'recibo_otro_mes'))
        abril = self._recibo_de(doc, date(2026, 4, 30), date(2026, 4, 30))
        documento_abril = self.Doc._ne_preparar(abril)['documentos']
        self.assertEqual((documento_abril.period, documento_abril.payslip_ids), (ABRIL, abril))
        self.assertIn(doc.display_name, self._alerta(documento_abril, 'recibo_en_otro_documento'))
        envio = self.env['l10n.co.ne.documento.send']
        alertas = [a for g in envio._ne_grupos(abril, self.Doc) for a in envio._ne_alertas_grupo(g) if a['key'] == 'recibo_en_otro_documento']
        self.assertEqual([(a['level'], a['confirmable'], a['confirma']) for a in alertas], [('warning', True, 'mes_incompleto')])

    def test_un_envio_sin_veredicto_tambien_retiene_y_un_rechazo_deja_pasar(self):
        for caso, estado, incierto in (('pendiente', 'invoice_pending', False), ('fallido', 'invoice_sending_failed', False), ('incierto', 'invoice_pending', True),
                                       ('rechazado', 'invoice_rejected', False)):
            with self.subTest(caso):
                doc, (primero, segundo) = self._listo()
                self._envio(doc, estado)
                doc.incierto = incierto
                self._a_abril(segundo)
                self.Doc._ne_preparar(segundo)
                if caso == 'rechazado':
                    self.assertEqual(segundo.l10n_co_ne_documento_id.period, ABRIL)
                    self.assertEqual(doc.payslip_ids, primero)
                else:
                    self.assertEqual(segundo.l10n_co_ne_documento_id, doc)
                    self.assertFalse(self._del_mes(doc, ABRIL))

    def test_en_la_cola_con_pagos_de_contabilidad_el_recibo_conciliado_en_otro_mes_no_se_mueve(self):
        pagos = {}
        self._patch(type(self.env['hr.payslip']), '_ne_fechas_pagos_contables', lambda s: list(pagos.get(s.id, [])))
        self.company.l10n_co_ne_fuente_fecha_pago = 'contabilidad'
        doc = self._documento(date(2024, 3, 1))
        primero, segundo = doc.payslip_ids.sorted('date_to')
        pagos.update({primero.id: [date(2026, 3, 15)], segundo.id: [date(2026, 3, 31)]})
        doc._ne_validar()
        doc.action_generar_xml()
        doc._ne_encolar()
        pagos[segundo.id] = [date(2026, 4, 5)]
        resultado = self.Doc._ne_preparar(segundo)
        self.assertEqual((segundo.l10n_co_ne_documento_id, doc.recibo_xml_ids), (doc, primero | segundo))
        self.assertIn(doc.display_name, ' '.join(motivo for _recibo, motivo in resultado['sin_fecha']))
        self.assertFalse(self._del_mes(doc, ABRIL))

    def test_una_nota_con_envio_fallido_conserva_lo_que_llevo_y_no_adopta_recibos_nuevos(self):
        doc, (primero, segundo) = self._aceptado()
        nota = doc.action_crear_ajuste('1')
        nota._ne_validar()
        nota.action_generar_xml()
        nota._ne_encolar()
        self.soap.return_value = CONEXION
        self._cron()
        self.assertEqual(nota.state, 'invoice_sending_failed', 'Premisa')
        nota.sending_data = False          # fuera de la cola sigue «abierta»: es la nota a la que antes se le sumaban recibos
        self.assertEqual(doc._ne_nota_abierta(), nota, 'Premisa')
        self._a_abril(segundo)
        self.assertEqual(nota.recibo_xml_ids, primero | segundo)
        self.assertEqual(segundo._ne_documentos_que_lo_retienen(), doc | nota)
        nuevo = self._recibo_de(doc, date(2026, 3, 31), date(2026, 3, 28))
        self.Doc._ne_preparar(nuevo | segundo)
        self.assertFalse(nuevo.l10n_co_ne_documento_id, 'No va en el XML de la nota: no se le enlaza')
        self.assertIn('recibo_tardio', self._claves(doc))
        self.assertFalse(self._del_mes(doc, ABRIL))

    # ── cómo queda libre ─────────────────────────────────────────────
    def test_la_reemplazar_aceptada_libera_el_recibo_y_el_mes_nuevo_lo_toma(self):
        doc, (primero, segundo) = self._aceptado()
        self._a_abril(segundo)
        nota = doc.action_crear_ajuste('1')
        self.assertEqual(nota._ne_recibos_para_xml(), primero)
        nota._ne_validar()
        self.assertIn(segundo.display_name, self._alerta(nota, 'recibo_fuera_de_la_nota'))
        nota.action_generar_xml()
        self.assertEqual(self._pagos_del_xml(nota), ['2026-03-15'])
        self.assertEqual(segundo._ne_documentos_que_lo_retienen(), doc, 'Mientras la nota no esté aceptada rige el original')
        self._aceptar(nota)
        self.assertFalse(segundo._ne_documentos_que_lo_retienen())
        self.Doc._ne_preparar(segundo)
        self.assertEqual(segundo.l10n_co_ne_documento_id.period, ABRIL)
        self.assertEqual((doc.recibo_xml_ids, nota.recibo_xml_ids), (primero | segundo, primero), 'Lo enviado sigue diciendo lo que llevó')
        with self.assertRaisesRegex(UserError, 'no admite una nota «Eliminar»'):
            doc.action_crear_ajuste('2')

    def test_el_mes_nuevo_ya_aceptado_adopta_en_su_nota_el_recibo_liberado(self):
        doc, (_primero, segundo) = self._aceptado()
        abril = self._recibo_de(doc, date(2026, 4, 30), date(2026, 4, 30))
        documento_abril = self.Doc._ne_preparar(abril)['documentos']
        documento_abril.action_generar_xml()
        self._aceptar(documento_abril)
        self._a_abril(segundo)
        documento_abril._ne_validar()
        self.assertNotIn('recibo_tardio', self._claves(documento_abril), 'Retenido por marzo: todavía no es de abril')
        self._nota_aceptada(doc)
        documento_abril._ne_validar()
        self.assertIn(segundo.display_name, self._alerta(documento_abril, 'recibo_tardio'))
        self.assertEqual(documento_abril.action_crear_ajuste('1').payslip_ids, segundo)

    def test_con_un_recibo_liberado_la_eliminar_que_ya_existia_no_sale_y_lo_retiene(self):
        doc, (_primero, segundo) = self._aceptado()
        self._a_abril(segundo)
        nota = self._nota_aceptada(doc)
        eliminar = self._eliminar_anterior_a_la_version(doc, nota)
        self.assertEqual(segundo._ne_documentos_que_lo_retienen(), doc, 'Si la «Eliminar» se aceptara, volvería a regir el original, que lo lleva')
        self.Doc._ne_preparar(segundo)
        self.assertFalse(self._del_mes(doc, ABRIL))
        with self.assertRaises(UserError) as negada:
            eliminar.action_generar_xml()
        self.assertIn('no admite una nota «Eliminar»', str(negada.exception))
        self.assertIn('Primero borre la nota «Eliminar»', str(negada.exception))
        self.assertFalse(eliminar.consecutive)
        eliminar.unlink()
        self.assertFalse(segundo._ne_documentos_que_lo_retienen())

    def test_con_un_solo_recibo_la_salida_es_eliminar_y_al_aceptarse_queda_libre(self):
        doc, recibo = self._aceptado(pagos=((31, 31),))
        self._a_abril(recibo)
        nota = doc.action_crear_ajuste('1')
        nota._ne_validar()
        self.assertIn('cree una nota «Eliminar»', self._alerta(nota, 'sin_recibos'))
        nota.unlink()
        eliminar = doc.action_crear_ajuste('2')
        eliminar._ne_validar()
        eliminar.action_generar_xml()
        self.assertEqual(recibo._ne_documentos_que_lo_retienen(), doc)
        self._aceptar(eliminar)
        eliminar._ne_aplicar_eliminacion()
        self.assertTrue(doc.eliminado)
        self.assertFalse(recibo._ne_documentos_que_lo_retienen())
        self.Doc._ne_preparar(recibo)
        self.assertEqual(recibo.l10n_co_ne_documento_id.period, ABRIL)

    def test_una_reemplazar_con_xml_que_se_queda_sin_recibos_no_manda_borrarla(self):
        """H3: con XML o número no se puede borrar y, abierta, impide crear otra: se dice que hoy no hay salida."""
        doc, recibo = self._aceptado(pagos=((31, 31),))
        nota = doc.action_crear_ajuste('1')
        nota._ne_validar()
        nota.action_generar_xml()
        self._a_abril(recibo)
        self.assertTrue(nota.consecutive, 'Premisa')
        nota._ne_validar()
        self.assertIn('no hay una salida', self._alerta(nota, 'sin_recibos'))
        self.assertNotIn('bórrela', self._alerta(nota, 'sin_recibos'))

    # ── casos ya dañados (el recibo se movió antes de .347) ──────────
    def _danado(self):
        doc, recibo = self._aceptado(pagos=((31, 31),))
        self._a_abril(recibo)
        return doc, recibo, self._movido_antes_de_la_version(doc, recibo)

    def test_un_documento_nuevo_con_un_recibo_ya_reportado_no_sale_y_al_prepararlo_lo_suelta(self):
        doc, recibo, abril = self._danado()
        self.assertEqual(recibo._ne_documentos_que_lo_retienen(), doc)
        with self.assertRaisesRegex(UserError, 'no se puede generar ni enviar. El recibo'):
            abril.action_generar_xml()
        self.assertFalse(abril.consecutive)
        self.Doc._ne_preparar(recibo)
        self.assertFalse(recibo.l10n_co_ne_documento_id)
        self.assertFalse(abril.exists(), 'Sin recibos ni historia, se retira')

    def test_sin_registro_los_recibos_salen_del_intercambio_de_envio_y_la_eliminar_toma_de_ahi_los_datos(self):
        doc, recibo, _abril = self._danado()
        self._sin_registro(doc, recibo)
        self.assertFalse(doc.payslip_ids | doc.intento_ids.recibo_ids, 'Premisa: como un original anterior a .347 que perdió su recibo')
        self.assertEqual(recibo._ne_documentos_que_lo_retienen(), doc)
        self.Doc._ne_preparar(recibo)
        eliminar = doc.action_crear_ajuste('2')
        self.assertEqual(eliminar._ne_recibos_para_xml(), recibo)
        eliminar._ne_validar()
        eliminar.action_generar_xml()
        self.assertTrue(eliminar.xml_attachment_id)
        self.assertFalse(recibo.l10n_co_ne_documento_id, 'Solo lectura: no se vuelve a enlazar')

    def test_sin_registro_una_reemplazar_aceptada_retiene_lo_que_viajo_en_el_documento_de_arriba(self):
        """H1: la nota deriva sus recibos del original; antes de .347 no quedaban en su intercambio, y uno ya movido tampoco está enlazado."""
        doc, (primero, segundo) = self._aceptado()
        nota = self._nota_aceptada(doc)
        self._sin_registro(doc, primero | segundo)
        self._sin_registro(nota, self.env['hr.payslip'])
        self._a_abril(segundo)
        abril = self._movido_antes_de_la_version(doc, segundo)
        self.assertEqual(segundo._ne_documentos_que_lo_retienen(), nota)
        with self.assertRaisesRegex(UserError, 'no se puede generar ni enviar. El recibo'):
            abril.action_generar_xml()

    def test_sin_registro_lo_que_solo_viajo_en_un_envio_rechazado_de_arriba_queda_libre(self):
        """D1: del documento de arriba cuentan los envíos aceptados o sin veredicto; lo que solo viajó en uno rechazado no se reportó."""
        doc, (primero, segundo) = self._aceptado()
        nota = self._nota_aceptada(doc)
        self._sin_registro(doc, primero)
        rechazado = self._envio(doc, 'invoice_rejected', identifier='%096x' % doc.id, datetime=datetime(2026, 4, 1))
        rechazado.sudo().write({'recibo_ids': [(5, 0, 0)], 'exchange_id': self._intercambio(doc, segundo).id})
        self._sin_registro(nota, self.env['hr.payslip'])
        self.assertEqual(doc.state, 'invoice_accepted', 'Premisa: el rechazo es anterior al envío aceptado')
        self._a_abril(segundo)
        abril = self._movido_antes_de_la_version(doc, segundo)
        self.assertFalse(segundo._ne_documentos_que_lo_retienen())
        abril._ne_validar()
        abril.action_generar_xml()
        self.assertTrue(abril.consecutive)

    def test_la_salida_con_un_aceptado_parte_del_original_y_no_ofrece_lo_que_se_niega(self):
        """D2: la nota se crea desde el original, solo hay una abierta y con un recibo liberado la cadena no admite «Eliminar»."""
        doc, (_primero, segundo) = self._aceptado()
        salida = doc._ne_texto_salida_con_aceptado()
        self.assertIn('Desde el documento original "%s"' % doc.display_name, salida)
        self.assertIn('la nota es «Eliminar»', salida)
        self.assertNotIn('nota abierta', salida)
        self._a_abril(segundo)
        borrador = doc.action_crear_ajuste('1')
        salida = doc._ne_texto_salida_con_aceptado()
        self.assertIn('Primero termine o borre la nota abierta "%s"' % borrador.display_name, salida)
        borrador._ne_validar()
        borrador.action_generar_xml()
        salida = doc._ne_texto_salida_con_aceptado()
        self.assertIn('no se puede borrar', salida)
        self.assertNotIn('termine o borre', salida)
        self._aceptar(borrador)
        salida = borrador._ne_texto_salida_con_aceptado()
        self.assertIn('Desde el documento original "%s"' % doc.display_name, salida)
        self.assertIn('hoy no hay una salida', salida)
        self.assertNotIn('la nota es «Eliminar»', salida)

    def test_un_fallido_con_un_recibo_de_otra_cadena_consulta_por_cune_dice_la_salida_y_no_reenvia(self):
        for caso, estado_del_otro, salida in (('lo retiene un aceptado', 'invoice_accepted', 'Desde el documento original'), ('lo retiene otro fallido', 'invoice_sending_failed', 'no hay una salida'),
                                              ('la DIAN ya lo tenía', 'invoice_accepted', False)):
            with self.subTest(caso):
                doc, (primero, _segundo) = self._fallido_en_cola()
                otro = self.Doc.create({'company_id': self.company.id, 'employee_id': doc.employee_id.id, 'version_id': doc.version_id.id, 'period': ABRIL})
                otro.cune = '%096x' % otro.id
                self._envio(otro, estado_del_otro, recibo_ids=[(6, 0, primero.ids)])
                if not salida:
                    self.consulta.return_value = dict(ACEPTADA, XmlDocumentKey=doc.cune)
                self._cron()
                self.consulta.assert_called_once()
                self.soap.assert_not_called()
                self.assertEqual((doc.state, doc.is_being_sent), ('invoice_sending_failed' if salida else 'invoice_accepted', False))
                if salida:
                    self.assertTrue(self._nota_en_chatter(doc, salida))

    # ── guardas del recibo ───────────────────────────────────────────
    def test_el_enlace_de_un_recibo_reportado_no_se_cambia_y_el_de_uno_sin_enviar_si(self):
        doc, (_primero, segundo) = self._listo()
        segundo.write({'l10n_co_ne_documento_id': False})
        segundo.write({'l10n_co_ne_documento_id': doc.id})
        self._aceptar(doc)
        with self.assertRaisesRegex(UserError, 'no puede cambiar de documento'):
            segundo.write({'l10n_co_ne_documento_id': False})
        with self.assertRaisesRegex(UserError, 'no puede cambiar de documento'):
            doc.write({'payslip_ids': [(3, segundo.id)]})

    def test_un_recibo_reportado_no_se_borra_ni_solo_ni_con_su_lote(self):
        doc, (primero, segundo) = self._aceptado()
        (primero | segundo).write({'state': 'cancel'})          # cancelar no quita el enlace ni los envíos: se permite
        with self.assertRaisesRegex(UserError, 'No se puede eliminar'):
            segundo.unlink()
        lote = self.env['hr.payslip.run'].create({
            'name': 'Lote recibo reportado', 'date_start': date(2026, 3, 1), 'date_end': date(2026, 3, 31), 'company_id': self.company.id})
        primero.write({'payslip_run_id': lote.id})
        with self.assertRaisesRegex(UserError, 'No se puede eliminar el lote'):
            lote.unlink()
        self.assertTrue(primero.exists() and segundo.exists() and doc.exists())
        libre = self._recibo_de(doc, date(2026, 5, 31), date(2026, 5, 31))
        libre.write({'state': 'cancel'})
        libre.unlink()
        self.assertFalse(libre.exists())
