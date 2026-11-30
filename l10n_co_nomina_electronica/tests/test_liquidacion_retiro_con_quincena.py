# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""P0 (doc 111 §1): la liquidación paga solo los días del mes del retiro que ningún recibo de nómina confirmado haya pagado. Antes pagaba desde el día 1: salario y aportes dos veces.

Salario 3.000.000 (valor día 100.000); mes comercial de 30 días. Los esperados se calculan a mano."""

import re
from datetime import date

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from .common_version import confirmar_a_mano, crear_aumento, crear_empleado_con_contrato

INGRESO = date(2025, 1, 1)
PREFIJO = 'l10n_co_nomina_electronica.'


@tagged('post_install', '-at_install')
class TestLiquidacionRetiroConQuincena(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env['res.company'].create({
            'l10n_co_pila_tipo_aportante': '1', 'l10n_co_pila_forma_presentacion': 'U', 'country_id': cls.env.ref('base.co').id, 'l10n_co_pila_clase_riesgo': '1',
            'l10n_co_ne_febrero_modo': 'real', 'l10n_co_ne_redondeo_dias': 'DOWN', 'name': 'Compañía Retiro con Quincena'})
        cls.env = cls.company.with_company(cls.company).env
        cls.env.user.group_ids = [Command.link(cls.env.ref('hr_payroll.group_hr_payroll_manager').id)]
        cls.env['l10n.co.retefuente.uvt'].create({'year': '2026', 'company_id': cls.company.id, 'procedure': '1'})
        cls.tipo = cls.env['hr.payroll.structure.type'].create({'name': 'Retiro con Quincena', 'country_id': cls.env.ref('base.co').id, 'default_schedule_pay': 'semi-monthly'})
        cls.general = cls.env.ref(PREFIJO + 'hr_payroll_structure_co_nomina')
        cls.liquidacion = cls.env.ref(PREFIJO + 'hr_payroll_structure_co_liquidacion')
        cls.prima = cls.env.ref(PREFIJO + 'hr_payroll_structure_co_prima')
        cls.bonificacion = cls.env.ref(PREFIJO + 'hr_payroll_structure_co_bonificacion')
        cls.n = 0

    # ── fixtures ─────────────────────────────────────────────────────
    def _contrato(self, procedimiento=None, wage=3000000.0, **valores):
        """Empleado con su contrato (v19: la versión). El procedimiento 2 se fija por SQL: por ORM solo se cambia en junio o diciembre."""
        type(self).n += 1
        _empleado, version = crear_empleado_con_contrato(self.env, self.company, wage, INGRESO, self.tipo, nombre='Retirado %s' % self.n, **valores)
        if procedimiento:
            version.flush_recordset()
            self.env.cr.execute('UPDATE hr_version SET l10n_co_ne_retention_procedure = %s WHERE id = %s', (procedimiento, version.id))
            version.invalidate_recordset(['l10n_co_ne_retention_procedure'])
        return version

    def _recibo(self, contrato, desde, hasta, estructura=None, **extra):
        type(self).n += 1
        return self.env['hr.payslip'].create(dict({
            'name': 'Recibo Retiro %s' % self.n, 'employee_id': contrato.employee_id.id, 'version_id': contrato.id, 'company_id': self.company.id,
            'struct_id': (estructura or self.general).id, 'date_from': desde, 'date_to': hasta}, **extra))

    def _pagado(self, contrato, desde, hasta, **extra):
        recibo = self._recibo(contrato, desde, hasta, **extra)
        confirmar_a_mano(recibo)
        return recibo

    def _procedimiento_2(self, contrato):
        self.env['l10n.co.retefuente.procedure2'].create({'employee_id': contrato.employee_id.id, 'semester_start': date(2026, 1, 1), 'fixed_percentage': 1.0, 'months_considered': 12})

    def _liq(self, contrato, retiro):
        return self._recibo(contrato, contrato.contract_date_start, retiro, estructura=self.liquidacion)

    def _total(self, recibo, codigo):
        return sum(recibo.line_ids.filtered(lambda l: l.code == codigo).mapped('total'))

    def _falla(self, liquidacion, *textos):
        with self.assertRaises(UserError) as error:
            liquidacion._ne_liq_validar_mes()
        for texto in textos:
            self.assertIn(texto, str(error.exception))

    # ── los días ─────────────────────────────────────────────────────
    def test_sin_recibos_del_mes_paga_desde_el_dia_1(self):
        self.assertEqual(self._liq(self._contrato(), date(2026, 5, 20))._ne_dias_pagables(), 20)

    def test_con_la_primera_quincena_pagada_solo_paga_lo_que_falta(self):
        contrato = self._contrato()
        self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        liquidacion = self._liq(contrato, date(2026, 5, 20))
        liquidacion.compute_sheet()
        self.assertEqual(liquidacion._ne_tramo_pagable_periodo(), (date(2026, 5, 16), date(2026, 5, 20)))
        self.assertAlmostEqual(self._total(liquidacion, 'CO_LIQ_SALARIOS'), 500000.0, delta=0.01)
        self.assertEqual(self._total(liquidacion, 'CO_DIAS_SP'), 5)

    def test_con_todo_pagado_no_vuelve_a_pagar_dias_y_calcula(self):
        contrato = self._contrato()
        self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        liquidacion = self._liq(contrato, date(2026, 5, 15))
        liquidacion.compute_sheet()
        self.assertEqual(liquidacion._ne_dias_pagables(), 0)
        self.assertEqual(self._total(liquidacion, 'CO_LIQ_SALARIOS'), 0.0)
        self.assertEqual(self._total(liquidacion, 'CO_DIAS_SP'), 0)

    def test_con_todo_pagado_el_xml_no_pide_dias_ni_al_aprendiz(self):
        casos = (('dependiente', {}), ('aprendiz', {'l10n_co_pila_tipo_cotizante': '19', 'l10n_co_ne_contract_type': '4', 'wage': 1750905.0}))
        for nombre, datos in casos:
            with self.subTest(nombre):
                contrato = self._contrato(**datos)
                self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
                liquidacion = self._liq(contrato, date(2026, 5, 15))
                liquidacion.compute_sheet()
                devengados, _deducciones = liquidacion._map_salary_rules_to_xml()
                self.assertNotIn('Basico', devengados)          # los días van en el recibo que los pagó: el documento del mes los suma

    def test_un_recibo_semanal_que_cruza_el_mes(self):
        contrato = self._contrato()
        self._pagado(contrato, date(2026, 4, 27), date(2026, 5, 3))
        self.assertEqual(self._liq(contrato, date(2026, 5, 20))._ne_dias_pagables(), 17)

    def test_el_31_no_se_paga_otra_vez(self):
        contrato = self._contrato()
        self._pagado(contrato, date(2026, 1, 1), date(2026, 1, 30))
        self.assertEqual(self._liq(contrato, date(2026, 1, 31))._ne_dias_pagables(), 0)

    def test_febrero_completa_el_mes_comercial(self):
        for hasta, esperado in ((date(2026, 2, 15), 15), (date(2026, 2, 27), 3)):
            with self.subTest(hasta=hasta):
                contrato = self._contrato()
                self._pagado(contrato, date(2026, 2, 1), hasta)
                self.assertEqual(self._liq(contrato, date(2026, 2, 28))._ne_dias_pagables(), esperado)

    def test_un_recibo_reembolsado_no_cuenta(self):
        contrato = self._contrato()
        original = self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15), credit_note=True, origin_payslip_id=original.id)      # v19: el reembolso apunta a su original
        self.assertEqual(self._liq(contrato, date(2026, 5, 20))._ne_dias_pagables(), 20)

    def test_los_recibos_de_otro_contrato_y_de_meses_anteriores_no_cuentan(self):
        contrato = self._contrato()
        self._pagado(contrato, date(2026, 4, 16), date(2026, 4, 30))
        self._pagado(self._contrato(), date(2026, 5, 1), date(2026, 5, 15))
        self.assertEqual(self._liq(contrato, date(2026, 5, 20))._ne_dias_pagables(), 20)

    # ── nada se adivina ──────────────────────────────────────────────
    def test_un_recibo_del_mes_sin_confirmar_detiene(self):
        contrato = self._contrato()
        borrador = self._recibo(contrato, date(2026, 5, 1), date(2026, 5, 15))
        self._falla(self._liq(contrato, date(2026, 5, 20)), 'sin confirmar', borrador.name)

    def test_un_pago_posterior_al_retiro_detiene_el_calculo(self):
        contrato = self._contrato()
        recibo = self._pagado(contrato, date(2026, 5, 16), date(2026, 5, 30))
        self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        with self.assertRaisesRegex(UserError, 'posteriores al retiro') as error:
            self._liq(contrato, date(2026, 5, 20)).compute_sheet()
        self.assertIn(recibo.name, str(error.exception))

    def test_un_hueco_sin_pagar_detiene(self):
        contrato = self._contrato()
        self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 10))
        recibo = self._pagado(contrato, date(2026, 5, 16), date(2026, 5, 20))
        self._falla(self._liq(contrato, date(2026, 5, 25)), 'sin pagar', recibo.name)

    def test_una_prima_confirmada_del_semestre_detiene(self):
        contrato = self._contrato()
        prima = self._pagado(contrato, date(2026, 1, 1), date(2026, 6, 30), estructura=self.prima)
        self._falla(self._liq(contrato, date(2026, 5, 20)), 'prima', prima.name)
        self._liq(self._contrato(), date(2026, 5, 20))._ne_liq_validar_mes()          # sin prima ni recibos: nada que detener

    def test_la_prima_de_otro_semestre_no_detiene(self):
        contrato = self._contrato()
        self._pagado(contrato, date(2025, 7, 1), date(2025, 12, 31), estructura=self.prima)
        self._liq(contrato, date(2026, 5, 20))._ne_liq_validar_mes()

    def test_confirmar_vuelve_a_comprobar_el_mes(self):
        contrato = self._contrato()
        liquidacion = self._liq(contrato, date(2026, 5, 20))
        liquidacion.compute_sheet()
        self._recibo(contrato, date(2026, 5, 1), date(2026, 5, 15))
        for nombre in ('_ne_validar_cuenta_neto', '_ne_validar_pacto_no_salarial', '_ne_validar_afiliaciones'):
            self.patch(type(liquidacion), nombre, lambda s: None)
        with self.assertRaisesRegex(UserError, 'sin confirmar'):
            liquidacion.action_payslip_done()

    def test_un_recibo_confirmado_despues_de_calcular_deja_la_hoja_desactualizada(self):
        contrato = self._contrato(procedimiento='2')
        self._procedimiento_2(contrato)
        liquidacion = self._liq(contrato, date(2026, 5, 20))
        liquidacion.compute_sheet()
        self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        with self.assertRaisesRegex(UserError, 'no está al día'):
            liquidacion._ne_validar_hoja_al_dia()

    # ── lo restado queda protegido, en cualquier procedimiento ───────
    def test_lo_restado_no_se_anula_con_la_liquidacion_confirmada(self):
        contrato = self._contrato(procedimiento='2')
        self._procedimiento_2(contrato)
        quincena = self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        liquidacion = self._liq(contrato, date(2026, 5, 20))
        liquidacion.compute_sheet()
        self.assertEqual(liquidacion.l10n_co_ne_liq_pagados_ids, quincena)
        confirmar_a_mano(liquidacion)
        for operacion in ('action_payslip_cancel', 'action_payslip_draft', 'refund_sheet'):
            with self.subTest(operacion=operacion), self.assertRaisesRegex(UserError, re.escape(liquidacion.name)):
                getattr(quincena, operacion)()
        with self.assertRaisesRegex(UserError, re.escape(liquidacion.name)):
            quincena.write({'state': 'draft'})          # v19: «Set to Draft» del lote escribe el estado sin pasar por las acciones
        self.assertEqual(quincena.state, 'validated')

    def test_la_liquidacion_anulada_en_la_misma_operacion_no_bloquea(self):
        contrato = self._contrato()
        quincena = self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        liquidacion = self._liq(contrato, date(2026, 5, 20))
        liquidacion.compute_sheet()
        confirmar_a_mano(liquidacion)
        (quincena | liquidacion).write({'state': 'cancel'})
        self.assertEqual((quincena.state, liquidacion.state), ('cancel', 'cancel'))

    def test_el_reembolso_confirmado_de_un_recibo_del_mes_no_se_anula(self):
        contrato = self._contrato()
        original = self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        reembolso = self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15), credit_note=True, origin_payslip_id=original.id)
        liquidacion = self._liq(contrato, date(2026, 5, 20))
        liquidacion.compute_sheet()
        confirmar_a_mano(liquidacion)
        with self.assertRaisesRegex(UserError, re.escape(liquidacion.name)):
            reembolso.write({'state': 'draft'})          # anularlo reviviría el original que la liquidación volvió a pagar

    def test_los_pagados_no_se_escriben_a_mano(self):
        liquidacion = self._liq(self._contrato(), date(2026, 5, 20))
        with self.assertRaises(UserError):
            liquidacion.write({'l10n_co_ne_liq_pagados_ids': [Command.clear()]})

    def test_con_un_aumento_en_el_mes_del_retiro_cuenta_lo_pagado_con_la_version_anterior(self):
        contrato = self._contrato()
        self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        nueva = crear_aumento(self.env, contrato.employee_id, contrato, date(2026, 5, 16), 3300000.0)
        liquidacion = self._liq(nueva, date(2026, 5, 20))
        liquidacion.compute_sheet()
        self.assertEqual(liquidacion._ne_dias_pagables(), 5)
        self.assertAlmostEqual(self._total(liquidacion, 'CO_LIQ_SALARIOS'), 550000.0, delta=0.01)

    def test_la_liquidacion_confirmada_conserva_sus_dias(self):
        contrato = self._contrato()
        self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        liquidacion = self._liq(contrato, date(2026, 5, 20))
        liquidacion.compute_sheet()
        confirmar_a_mano(liquidacion)
        self._pagado(contrato, date(2026, 5, 16), date(2026, 5, 18))          # forzado por fuera (por la vía normal ya no se puede): el XML de la liquidación no cambia
        self.assertEqual(liquidacion._ne_dias_pagables(), 5)

    # ── el sentido inverso: con la liquidación confirmada no se vuelve a pagar ──
    def _liquidado(self, retiro=date(2026, 5, 20), quincena=True):
        contrato = self._contrato()
        if quincena:
            self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        liquidacion = self._liq(contrato, retiro)
        liquidacion.compute_sheet()
        confirmar_a_mano(liquidacion)
        return contrato, liquidacion

    def _nombra(self, liquidacion):
        return re.escape(liquidacion.name)

    def test_una_nomina_que_paga_dias_liquidados_no_se_calcula(self):
        casos = (('segunda quincena', True, date(2026, 5, 16), date(2026, 5, 31)), ('empieza el día del retiro', True, date(2026, 5, 20), date(2026, 5, 31)),
                 ('quincena que liquidó la propia liquidación', False, date(2026, 5, 1), date(2026, 5, 15)), ('semana que viene del mes anterior', False, date(2026, 4, 27), date(2026, 5, 3)))
        for nombre, quincena, desde, hasta in casos:
            with self.subTest(nombre):
                contrato, liquidacion = self._liquidado(quincena=quincena)
                recibo = self._recibo(contrato, desde, hasta)
                with self.assertRaisesRegex(UserError, self._nombra(liquidacion)):
                    recibo.compute_sheet()
                self.assertFalse(recibo.line_ids)

    def test_una_nomina_que_paga_dias_liquidados_no_se_confirma(self):
        contrato, liquidacion = self._liquidado()
        recibo = self._recibo(contrato, date(2026, 5, 16), date(2026, 5, 31))
        for nombre in ('_ne_validar_cuenta_neto', '_ne_validar_pacto_no_salarial', '_ne_validar_afiliaciones'):
            self.patch(type(recibo), nombre, lambda s: None)
        with self.assertRaisesRegex(UserError, self._nombra(liquidacion)):
            recibo.action_payslip_done()
        self.assertEqual(recibo.state, 'draft')

    def test_lo_que_no_paga_dias_liquidados_pasa(self):
        contrato, _liquidacion = self._liquidado()
        self._recibo(contrato, date(2026, 4, 16), date(2026, 4, 30))._ne_liq_validar_nomina_posterior()          # otro mes
        self._recibo(contrato, date(2026, 5, 1), date(2026, 5, 15), credit_note=True)._ne_liq_validar_nomina_posterior()          # un reembolso
        self._recibo(self._contrato(), date(2026, 5, 16), date(2026, 5, 31))._ne_liq_validar_nomina_posterior()          # otro contrato

    def test_ningun_recibo_que_empiece_despues_del_retiro_se_calcula(self):
        """Q-122: antes una nómina posterior al retiro pasaba (esta clase lo esperaba) y se pagaba a quien ya no está: sin fecha final en el contrato nada lo frenaba."""
        casos = (('resto del mes del retiro', None, date(2026, 5, 21), date(2026, 5, 31)), ('mes siguiente', None, date(2026, 6, 1), date(2026, 6, 15)),
                 ('bonificación', self.bonificacion, date(2026, 5, 21), date(2026, 5, 31)), ('prima del semestre siguiente', self.prima, date(2026, 7, 1), date(2026, 12, 31)))
        for nombre, estructura, desde, hasta in casos:
            with self.subTest(nombre):
                contrato, liquidacion = self._liquidado()
                self.assertFalse(contrato.contract_date_end, 'Premisa: sin fecha final')
                recibo = self._recibo(contrato, desde, hasta, estructura=estructura)
                with self.assertRaisesRegex(UserError, self._nombra(liquidacion) + '.*empieza después'):
                    recibo.compute_sheet()
                self.assertFalse(recibo.line_ids)

    def test_la_prima_que_contiene_el_retiro_no_se_calcula_y_la_del_semestre_anterior_si(self):
        contrato, liquidacion = self._liquidado()
        with self.assertRaisesRegex(UserError, self._nombra(liquidacion) + '.*prima del semestre'):
            self._recibo(contrato, date(2026, 1, 1), date(2026, 6, 30), estructura=self.prima)._ne_liq_validar_nomina_posterior()
        self._recibo(contrato, date(2025, 7, 1), date(2025, 12, 31), estructura=self.prima)._ne_liq_validar_nomina_posterior()

    def test_una_bonificacion_que_empieza_antes_del_retiro_pasa_aunque_se_pague_despues(self):
        contrato, _liquidacion = self._liquidado()
        self._recibo(contrato, date(2026, 5, 1), date(2026, 6, 15), estructura=self.bonificacion)._ne_liq_validar_nomina_posterior()
        self._recibo(contrato, date(2026, 5, 20), date(2026, 5, 31), estructura=self.bonificacion)._ne_liq_validar_nomina_posterior()          # empieza el día del retiro

    def test_el_lote_con_una_persona_retirada_se_detiene_nombrandola(self):
        retirado, _liquidacion = self._liquidado()
        activo = self._contrato()
        recibos = self._recibo(activo, date(2026, 6, 1), date(2026, 6, 15)) | self._recibo(retirado, date(2026, 6, 1), date(2026, 6, 15))
        with self.assertRaisesRegex(UserError, re.escape(retirado.employee_id.name) + '.*saque este recibo'):
            recibos.compute_sheet()

    def test_una_liquidacion_sin_confirmar_cancelada_o_reembolsada_no_bloquea(self):
        for caso in ('sin confirmar', 'cancelada', 'reembolsada'):
            with self.subTest(caso):
                contrato, liquidacion = self._liquidado(quincena=False)
                if caso == 'reembolsada':
                    self._pagado(contrato, liquidacion.date_from, liquidacion.date_to, estructura=self.liquidacion, credit_note=True, origin_payslip_id=liquidacion.id)
                else:
                    liquidacion.write({'state': 'draft' if caso == 'sin confirmar' else 'cancel'})      # v19: no existe «verify»
                self._recibo(contrato, date(2026, 5, 16), date(2026, 5, 31))._ne_liq_validar_nomina_posterior()
                self._recibo(contrato, date(2026, 6, 1), date(2026, 6, 15))._ne_liq_validar_nomina_posterior()          # Q-122: tampoco después

    # ── Procedimiento 2: el semestre es el del retiro, no el del ingreso ─
    def test_en_procedimiento_2_vale_el_porcentaje_del_semestre_del_retiro(self):
        """El «Desde» de una liquidación es el ingreso: con él se pedía o se aplicaba el porcentaje de un semestre viejo."""
        retenido = []
        for al_ingreso, al_retiro in ((30.0, 10.0), (10.0, 30.0)):
            contrato = self._contrato(procedimiento='2')
            for inicio, porcentaje in ((date(2025, 1, 1), al_ingreso), (date(2026, 1, 1), al_retiro)):
                self.env['l10n.co.retefuente.procedure2'].create({
                    'employee_id': contrato.employee_id.id, 'semester_start': inicio, 'fixed_percentage': porcentaje, 'months_considered': 12})
            liquidacion = self._liq(contrato, date(2026, 5, 20))
            liquidacion.compute_sheet()
            retenido.append(liquidacion.l10n_co_ne_rete_a_descontar)
        self.assertGreater(retenido[0], 0.0)
        self.assertAlmostEqual(retenido[1], 3 * retenido[0], delta=2.0)

    # ── el asistente avisa ───────────────────────────────────────────
    def _aviso(self, contrato, retiro):
        asistente = self.env['l10n.co.hr.liquidacion.wizard'].new({'employee_id': contrato.employee_id.id, 'version_id': contrato.id, 'date_end': retiro})
        return (asistente._onchange_ne_pagado_del_mes() or {}).get('warning', {}).get('message', '')

    def test_el_asistente_dice_hasta_cuando_esta_pagado_y_avisa_de_borradores(self):
        contrato = self._contrato()
        self.assertEqual(self._aviso(contrato, date(2026, 5, 20)), '')
        pagado = self._pagado(contrato, date(2026, 5, 1), date(2026, 5, 15))
        mensaje = self._aviso(contrato, date(2026, 5, 20))
        self.assertIn(pagado.name, mensaje)
        self.assertIn('15', mensaje)
        borrador = self._recibo(contrato, date(2026, 5, 16), date(2026, 5, 20))
        self.assertIn(borrador.name, self._aviso(contrato, date(2026, 5, 20)))
