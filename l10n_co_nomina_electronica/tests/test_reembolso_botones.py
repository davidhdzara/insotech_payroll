# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-96 (porte a v19 de v18 .341): un recibo con reembolso no se elimina ni vuelve a borrador (tampoco desde su lote), con el reembolso confirmado no se cancela, un reembolso solo se confirma sobre su recibo, y en
Odoo 19 el recibo anulado entero y sin pago no ocupa su periodo («Corregir»), sin que su reembolso se pueda deshacer mientras otro recibo lo ocupe."""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from .common_documento import DocumentoFixture
from .common_reembolso import linea, otro_recibo, reembolsar, reembolsos_de
from .common_version import confirmar_a_mano
from .test_retefuente_mes import PREFIJO, MontajeRetencionMes


@tagged('post_install', '-at_install')
class TestReembolsoProtecciones(DocumentoFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._fixture_documento('Compañía Proteger Reembolsos')

    # ── utilidades ───────────────────────────────────────────────────
    def _recibo(self, valor=1500000.0):
        """Un recibo confirmado y sin pago, fuera de todo documento."""
        recibo = self._documento(date(2024, 3, 1), pagos=((15, 15),)).payslip_ids
        recibo.l10n_co_ne_documento_id = False
        linea(self.env, recibo, valor)
        recibo.action_payslip_unpaid()
        return recibo

    def _borrador_corregido(self, original, valor=1400000.0, **vals):
        corregido = self.env['hr.payslip'].create(dict({
            'name': 'Corrección', 'employee_id': original.employee_id.id, 'version_id': original.version_id.id, 'company_id': original.company_id.id, 'struct_id': original.struct_id.id,
            'date_from': original.date_from, 'date_to': original.date_to, 'origin_payslip_id': original.id}, **vals))
        linea(self.env, corregido, valor)
        return corregido

    def _asiento(self):
        diario = self.env['account.journal'].with_company(self.company).create({'name': 'Salarios reembolso', 'code': 'SLRE', 'type': 'general', 'company_id': self.company.id})
        return self.env['account.move'].with_company(self.company).create({'move_type': 'entry', 'journal_id': diario.id, 'date': date(2026, 3, 31)})

    def _falla(self, accion, *textos):
        with self.assertRaises(UserError) as error:
            accion()
        for texto in textos:
            self.assertIn(texto, error.exception.args[0])

    def _sin_guarda(self, nombre):
        """Así quedan los datos hechos antes de esta versión."""
        self.patch(type(self.env['hr.payslip']), nombre, lambda *args, **kwargs: None)

    # ── eliminar o volver a borrador ─────────────────────────────────
    def test_ningun_camino_elimina_ni_vuelve_a_borrador_un_recibo_con_reembolso(self):
        recibo = self._recibo()
        reembolso = reembolsar(recibo, confirmar=False)          # basta con que exista sin cancelar
        textos = ('No se puede eliminar ni volver a borrador', 'tiene el reembolso', 'id %s)' % recibo.id, 'id %s)' % reembolso.id, 'En este orden: 1) cancele')
        self._falla(lambda: recibo.write({'state': 'draft'}), *textos)
        recibo.action_payslip_cancel()                          # con el reembolso sin confirmar se cancela
        self._falla(recibo.action_payslip_draft, *textos)
        self._falla(recibo.unlink, *textos)
        self.assertEqual((recibo.exists(), recibo.state), (recibo, 'cancel'))
        reembolso.action_payslip_cancel()                       # la salida que dice el mensaje
        recibo.action_payslip_draft()
        recibo.unlink()
        self.assertFalse(recibo.exists())

    def test_la_proteccion_no_compara_lineas(self):
        recibo = self._recibo()
        reembolso = reembolsar(recibo, confirmar=False)
        reembolso.line_ids.write({'amount': -1.0, 'total': -1.0})
        self._falla(lambda: recibo.write({'state': 'draft'}), 'tiene el reembolso')

    def test_el_lote_no_vuelve_a_borrador_ni_se_elimina_con_recibos_reembolsados(self):
        cancelado = self._recibo()
        reembolso = reembolsar(cancelado, confirmar=False)
        cancelado.action_payslip_cancel()
        lote = self.env['hr.payslip.run'].create({'name': 'Lote reembolso', 'date_start': date(2026, 3, 1), 'date_end': date(2026, 3, 31), 'company_id': self.company.id})
        cancelado.payslip_run_id = lote
        textos = ('hay recibos reembolsados', 'id %s)' % cancelado.id, 'id %s)' % reembolso.id)
        self._falla(lote.action_draft, 'No se puede devolver el lote a borrador', *textos)
        self._falla(lote.unlink, 'No se puede eliminar el lote', *textos)
        self.assertEqual((lote.exists(), cancelado.state), (lote, 'cancel'))
        reembolso.action_payslip_cancel()
        lote.unlink()
        self.assertFalse(cancelado.exists())

    # ── cancelar y confirmar ─────────────────────────────────────────
    def test_no_se_cancela_un_recibo_con_reembolso_confirmado_si_el_reembolso_no_va(self):
        recibo = self._recibo()
        asiento = self._asiento()
        recibo.move_id = asiento
        reembolso = reembolsar(recibo, quitar_pago=False)
        textos = ('No se puede cancelar', 'id %s)' % recibo.id, 'id %s)' % reembolso.id, 'En este orden: 1) cancele')
        for camino in (recibo.action_payslip_cancel, lambda: recibo.write({'state': 'cancel'})):
            self._falla(camino, *textos)
        self.assertEqual((recibo.state, recibo.move_id), ('validated', asiento))          # el asiento no se reversó
        (recibo | reembolso).action_payslip_cancel()          # juntos sí
        self.assertEqual((recibo | reembolso).mapped('state'), ['cancel', 'cancel'])

    def test_un_reembolso_no_se_confirma_sin_un_recibo_que_lo_respalde(self):
        recibo = self._recibo()
        primero = reembolsar(recibo, confirmar=False)
        segundo = reembolsar(recibo, confirmar=False)
        confirmar_a_mano(primero)
        self._falla(lambda: confirmar_a_mano(segundo), 'No se puede confirmar el reembolso', 'ya tiene el reembolso', 'id %s)' % primero.id)
        self.assertEqual(segundo.state, 'draft')

        otro = self._recibo()
        suelto = reembolsar(otro, confirmar=False)
        otro.action_payslip_cancel()                          # con el reembolso sin confirmar, se puede
        self._falla(lambda: confirmar_a_mano(suelto), 'no está confirmado')
        suelto.origin_payslip_id = False
        self._falla(lambda: confirmar_a_mano(suelto), 'no está ligado a ningún recibo')

    def test_el_reembolso_de_un_reembolso_no_se_confirma(self):
        recibo = self._recibo()
        reembolso = reembolsar(recibo)
        de_nuevo = reembolsar(reembolso, confirmar=False, quitar_pago=False)
        self._falla(lambda: confirmar_a_mano(de_nuevo), 'devuelve otro reembolso')

    def test_un_reembolso_y_su_recibo_se_confirman_juntos(self):
        recibo = self._recibo()
        recibo.action_payslip_cancel()
        recibo.action_payslip_draft()
        reembolso = reembolsar(recibo, confirmar=False, quitar_pago=False)
        confirmar_a_mano(recibo | reembolso)
        self.assertEqual((recibo | reembolso).mapped('state'), ['validated', 'validated'])

    # ── datos hechos antes de esta versión ───────────────────────────
    def test_un_original_cancelado_con_su_reembolso_exacto_cuenta_como_anulado(self):
        self._sin_guarda('_ne_exigir_cancelar_antes_su_reembolso')
        recibo = self._recibo()
        reembolsar(recibo)
        recibo.action_payslip_cancel()
        nuevo = otro_recibo(recibo, 1450000.0, paid_date=date(2026, 3, 20))
        self.assertEqual((recibo | nuevo)._ne_reembolsos(), (recibo, []))

    def test_dos_reembolsos_confirmados_del_mismo_recibo_son_una_duda(self):
        self._sin_guarda('_ne_exigir_recibo_que_respalde')
        recibo = self._recibo()
        primero, segundo = reembolsar(recibo), reembolsar(recibo)
        anulados, dudas = recibo._ne_reembolsos()
        self.assertFalse(anulados)
        for texto in ('más de un reembolso confirmado', 'id %s)' % primero.id, 'id %s)' % segundo.id):
            self.assertIn(texto, ' '.join(dudas))

    # ── el periodo (solo v19: «Corregir» hace reembolso y recibo nuevo) ─
    def test_solo_el_anulado_entero_y_sin_pago_libera_su_periodo(self):
        original = self._recibo()
        reembolso = reembolsar(original, confirmar=False, quitar_pago=False)
        corregido = self._borrador_corregido(original)
        texto = 'el periodo se cruza'
        self._falla(corregido._ne_validar_sin_solape, texto)                          # reembolso sin confirmar y fuera de la operación
        (reembolso | corregido)._ne_validar_sin_solape()                              # van juntos: pasa
        confirmar_a_mano(reembolso)
        corregido._ne_validar_sin_solape()
        confirmar_a_mano(corregido)
        (original | corregido)._ne_validar_sin_solape()                               # validar el lote vuelve a mirar los ya confirmados

    def test_un_reembolso_parcial_no_libera_el_periodo(self):
        original = self._recibo()
        reembolso = reembolsar(original, confirmar=False)
        reembolso.line_ids.write({'amount': -700000.0, 'total': -700000.0})
        confirmar_a_mano(reembolso)
        self._falla(self._borrador_corregido(original)._ne_validar_sin_solape, 'el periodo se cruza')

    def test_un_original_pagado_no_libera_el_periodo_y_el_mensaje_dice_que_hacer(self):
        original = self._recibo()
        original.write({'state': 'paid', 'paid_date': date(2026, 3, 15)})
        reembolsar(original, quitar_pago=False)
        corregido = self._borrador_corregido(original)
        self._falla(corregido._ne_validar_sin_solape, 'el periodo se cruza', 'figura pagado', 'Si NO se pagó: pulse «Sin pagar»', 'Reintegro', 'En este orden: 1) no confirme', 'id %s)' % corregido.id)

    def test_el_reembolso_no_se_deshace_mientras_otro_recibo_ocupe_el_periodo(self):
        original = self._recibo()
        reembolso = reembolsar(original)
        corregido = self._borrador_corregido(original)
        confirmar_a_mano(corregido)
        textos = ('quedarían confirmados sobre el mismo periodo', 'id %s)' % corregido.id, 'En este orden: 1) cancele «')
        for camino in (reembolso.action_payslip_cancel, lambda: reembolso.write({'state': 'cancel'}), lambda: reembolso.write({'state': 'draft'})):
            self._falla(camino, *textos)
        self.assertEqual(reembolso.state, 'validated')
        corregido.action_payslip_cancel()
        reembolso.action_payslip_cancel()
        self.assertEqual((original.state, reembolso.state, corregido.state), ('validated', 'cancel', 'cancel'))

    # ── el original se paga DESPUÉS de corregirlo ────────────────────
    def _pagado_despues_de_corregir(self):
        original = self._recibo()
        reembolso = reembolsar(original)
        corregido = self._borrador_corregido(original)
        confirmar_a_mano(corregido)
        original.write({'state': 'paid', 'paid_date': date(2026, 3, 15)})          # como «Marcar como pagado» desde su lote
        return original, reembolso, corregido

    def test_pagado_despues_de_corregir_el_reembolso_no_se_cancela_y_las_dos_salidas_terminan(self):
        for se_pago in (False, True):
            with self.subTest(se_pago=se_pago):
                original, reembolso, corregido = self._pagado_despues_de_corregir()
                salidas = ('Si NO se pagó: pulse «Sin pagar»', 'se quedan como están', 'Reintegro', 'lo que le falte por pagar va como salario')
                self._falla(reembolso.action_payslip_cancel, 'quedarían confirmados sobre el mismo periodo', *salidas)
                anulados, dudas = original._ne_reembolsos()
                duda = ' '.join(dudas)
                self.assertFalse(anulados)
                for texto in salidas:
                    self.assertIn(texto, duda)
                self.assertRegex(duda, r'(?s)Si SÍ se pagó.*En este orden: 1\) cancele .*id %s\).*2\) cancele .*id %s\)' % (corregido.id, reembolso.id))          # primero, el otro recibo
                if se_pago:
                    corregido.action_payslip_cancel()
                    reembolso.action_payslip_cancel()
                    self.assertEqual((original | reembolso | corregido).mapped('state'), ['paid', 'cancel', 'cancel'])
                    self.assertEqual(original._ne_reembolsos(), (original.browse(), []))
                else:
                    original.action_payslip_unpaid()
                    self.assertEqual((original | corregido)._ne_reembolsos(), (original, []))
                    self.assertEqual((original | reembolso | corregido).mapped('state'), ['validated', 'validated', 'validated'])

    def test_con_un_reembolso_parcial_del_corregido_tambien_hay_salida(self):
        original, reembolso, corregido = self._pagado_despues_de_corregir()
        parcial = reembolsar(corregido, confirmar=False, quitar_pago=False)
        parcial.line_ids.write({'amount': -100000.0, 'total': -100000.0})
        confirmar_a_mano(parcial)
        self._falla(parcial.action_payslip_cancel, 'quite el pago de', 'id %s)' % original.id)
        original.action_payslip_unpaid()          # lo que dice el mensaje: con el original sin pago ya no ocupa el periodo
        parcial.action_payslip_cancel()
        corregido.action_payslip_cancel()
        reembolso.action_payslip_cancel()
        self.assertEqual((original | reembolso | corregido | parcial).mapped('state'), ['validated', 'cancel', 'cancel', 'cancel'])

    def test_los_pasos_no_piden_cancelar_un_recibo_con_su_reembolso_y_terminan_en_el_orden_que_dicen(self):
        original, reembolso, corregido = self._pagado_despues_de_corregir()
        parcial = reembolsar(corregido, confirmar=False, quitar_pago=False)
        parcial.line_ids.write({'amount': -100000.0, 'total': -100000.0})
        confirmar_a_mano(parcial)
        with self.assertRaises(UserError) as error:          # el que ocupa tiene su reembolso exacto: basta quitar el pago
            parcial.action_payslip_cancel()
        texto = error.exception.args[0]
        self.assertRegex(texto, r'(?s)En este orden: 1\) quite el pago de .*id %s\).*sin cancelarlo.*2\) cancele .*id %s\)' % (original.id, parcial.id))
        self.assertNotIn('y cancélelo', texto)
        with self.assertRaises(UserError) as error:          # el que ocupa tiene un reembolso parcial: la vuelta completa
            reembolso.action_payslip_cancel()
        texto = error.exception.args[0]
        self.assertRegex(texto, r'(?s)En este orden: 1\) quite por ahora el pago de .*id %s\).*2\) cancele .*id %s\).*3\) cancele .*id %s\).*4\) si el pago de .*id %s\) era real.*5\) cancele .*id %s\)' % (
            original.id, parcial.id, corregido.id, original.id, reembolso.id))
        original.action_payslip_unpaid()          # 1
        self._falla(original.action_payslip_cancel, 'No se puede cancelar', 'id %s)' % reembolso.id)          # por eso no se pide
        parcial.action_payslip_cancel()          # 2
        corregido.action_payslip_cancel()          # 3
        original.write({'state': 'paid', 'paid_date': date(2026, 3, 15)})          # 4
        reembolso.action_payslip_cancel()          # 5
        self.assertEqual((original | reembolso | corregido | parcial).mapped('state'), ['paid', 'cancel', 'cancel', 'cancel'])

    def test_el_reembolso_y_el_corregido_se_cancelan_juntos(self):
        original = self._recibo()
        reembolso = reembolsar(original)
        corregido = self._borrador_corregido(original)
        confirmar_a_mano(corregido)
        (reembolso | corregido).action_payslip_cancel()
        self.assertEqual((reembolso | corregido).mapped('state'), ['cancel', 'cancel'])


@tagged('post_install', '-at_install')
class TestReembolsoCorregirNativo(MontajeRetencionMes):
    """El asistente nativo «Corregir» sobre un recibo calculado por las reglas (Procedimiento 2: no espera a otros recibos del mes)."""

    def test_corregir_confirma_el_reembolso_y_el_corregido(self):
        contrato = self._contrato(tipo=self.env.ref(PREFIJO + 'hr_payroll_structure_type_co'))
        self._procedimiento_2(contrato)
        original = self._primera(contrato)
        confirmar_a_mano(original)
        asistente = self.env['hr.payslip.correction.wizard'].create({'employee_id': contrato.employee_id.id, 'payslip_id': original.id})
        asistente.action_correct_payslips()
        reembolso = reembolsos_de(original)
        corregido = original.related_payslip_ids - reembolso
        self.assertEqual((len(reembolso), len(corregido), reembolso.state, corregido.state), (1, 1, 'draft', 'draft'))
        self.assertGreater(len(original._ne_huella_de_lineas()), 5, 'Premisa: recibo calculado por las reglas')
        self.assertEqual(reembolso._ne_huella_de_lineas(-1), original._ne_huella_de_lineas(), 'Premisa: el reembolso nativo coincide exacto')
        with self.assertRaises(UserError):
            corregido._ne_validar_sin_solape()
        (reembolso | corregido)._ne_validar_sin_solape()
        confirmar_a_mano(reembolso)
        corregido._ne_validar_sin_solape()
        confirmar_a_mano(corregido)
        self.assertEqual((original | corregido)._ne_reembolsos(), (original, []))
        with self.assertRaises(UserError) as error:
            reembolso.action_payslip_cancel()
        self.assertIn('quedarían confirmados sobre el mismo periodo', error.exception.args[0])

    # ── Q-129: «Corregir» se detiene si perdería lo que tenía el recibo ──
    def _para_corregir(self, desde, hasta, estructura, novedades=()):
        contrato = self._contrato(periodicidad='monthly', tipo=self.env.ref(PREFIJO + 'hr_payroll_structure_type_co'))
        self._procedimiento_2(contrato)
        recibo = self._recibo(contrato, desde, hasta, estructura=estructura, novedades=novedades)
        confirmar_a_mano(recibo)
        return recibo, self.env['hr.payslip.correction.wizard'].create({'employee_id': contrato.employee_id.id, 'payslip_id': recibo.id})

    def _se_detiene_sin_crear(self, recibo, asistente, *textos):
        with self.assertRaises(UserError) as error:
            asistente.action_correct_payslips()
        for texto in ('No se puede usar «Corregir»', recibo._ne_referencia(), 'días trabajados editados a mano') + textos:
            self.assertIn(texto, error.exception.args[0])
        self.assertFalse(recibo.related_payslip_ids, 'Ni la devolución ni el corregido')

    def test_corregir_una_prima_se_detiene_sin_crear_nada(self):
        estructura = self.env.ref(PREFIJO + 'hr_payroll_structure_co_prima')
        prima, asistente = self._para_corregir(date(2026, 7, 1), date(2026, 12, 31), estructura)
        self._se_detiene_sin_crear(prima, asistente, 'la estructura «%s»' % estructura.name)

    def test_corregir_una_bonificacion_se_detiene_sin_crear_nada(self):
        bono, asistente = self._para_corregir(date(2026, 9, 10), date(2026, 9, 10), self.bonificacion, novedades=(('CO_BON_VALOR', 1000000.0),))
        self._se_detiene_sin_crear(bono, asistente, 'la estructura «%s»' % self.bonificacion.name, 'las novedades')

    def test_corregir_una_nomina_general_con_novedad_se_detiene(self):
        recibo, asistente = self._para_corregir(date(2026, 9, 1), date(2026, 9, 30), self.general, novedades=(('CO_BONIF_NOSAL', 100000.0),))
        self._se_detiene_sin_crear(recibo, asistente, 'las novedades «%s»' % recibo.input_line_ids.input_type_id.name)

    def test_corregir_una_nomina_general_con_lineas_editadas_se_detiene(self):
        recibo, asistente = self._para_corregir(date(2026, 9, 1), date(2026, 9, 30), self.general)
        recibo.edited = True
        self._se_detiene_sin_crear(recibo, asistente, 'líneas editadas a mano')

    def test_corregir_una_nomina_general_con_ajuste_de_la_empresa_se_detiene(self):
        contrato = self._contrato(periodicidad='monthly', tipo=self.env.ref(PREFIJO + 'hr_payroll_structure_type_co'))
        self._procedimiento_2(contrato)
        recibo = self._recibo(contrato, date(2026, 9, 1), date(2026, 9, 30))
        regla = self.general.rule_ids.filtered(lambda r: r.code == 'CO_BASICO')
        self.env['l10n.co.payslip.ajuste'].create({'slip_id': recibo.id, 'salary_rule_id': regla.id, 'amount': 1000.0})
        confirmar_a_mano(recibo)
        asistente = self.env['hr.payslip.correction.wizard'].create({'employee_id': contrato.employee_id.id, 'payslip_id': recibo.id})
        self._se_detiene_sin_crear(recibo, asistente, 'ajustes de la empresa')

    def test_lo_que_odoo_regenera_de_un_ajuste_salarial_no_detiene_corregir(self):
        contrato = self._contrato(periodicidad='monthly', tipo=self.env.ref(PREFIJO + 'hr_payroll_structure_type_co'))
        self.env['hr.salary.attachment'].create({
            'description': 'Libranza Q-129', 'employee_ids': [(6, 0, contrato.employee_id.ids)], 'other_input_type_id': self.env.ref(PREFIJO + 'input_l10n_co_libranza').id,
            'monthly_amount': 100000.0, 'date_start': date(2026, 1, 1), 'duration_type': 'unlimited', 'l10n_co_partner_id': self.entidad.id, 'l10n_co_saldo_pendiente': 0.0})
        recibo = self.env['hr.payslip'].create({
            'name': 'Con libranza', 'employee_id': contrato.employee_id.id, 'version_id': contrato.id, 'company_id': self.company.id, 'struct_id': self.general.id,
            'date_from': date(2026, 9, 1), 'date_to': date(2026, 9, 30)})
        self.assertTrue(recibo.input_line_ids, 'Premisa: la novedad nace del ajuste salarial')
        self.assertEqual(recibo._ne_lo_que_corregir_perderia(), [])
