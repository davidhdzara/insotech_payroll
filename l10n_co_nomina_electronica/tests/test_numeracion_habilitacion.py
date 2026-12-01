# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Q-114: la habilitación (todo lo que no es producción real) numera aparte, con las secuencias de pruebas HNE y HNA, y no gasta la numeración de producción. En producción un recibo de historia solo de
habilitación no cuenta como número «ya asignado». Ninguna secuencia existente cambia al actualizar."""

import importlib.util
from datetime import date
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.modules.module import get_module_path
from odoo.tests.common import TransactionCase, tagged

from ..services import nomina_xml_builder
from .common_documento import DocumentoFixture

_PRODUCCION = 'https://vpfe.dian.gov.co/WcfDianCustomerServices.svc'


@tagged('post_install', '-at_install')
class TestNumeracionDePruebas(DocumentoFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._fixture_documento('Compañía Numeración de Pruebas')

    # ── montaje ──────────────────────────────────────────────────────────────────────────────────────────────────────────
    def _secuencia(self, codigo, company=None):
        return self.env['ir.sequence'].search([('code', '=', 'l10n_co_nomina.%s' % codigo), ('company_id', '=', (company or self.company).id)])

    def _siguiente(self, secuencia):
        return self.company._ne_numero_siguiente(secuencia)

    def _poner_siguiente(self, secuencia, numero):
        secuencia.write({'number_next': numero})
        secuencia.invalidate_recordset(['number_next_actual', 'number_next'])

    def _recibo(self, numero=False):
        recibo = self._documento(date(2024, 1, 1)).payslip_ids[:1]
        recibo.l10n_co_ne_consecutive = numero
        return recibo

    def _envio(self, recibo, operacion='send_test_set', direccion=None):
        self.env['l10n.co.ne.exchange'].create({'company_id': self.company.id, 'operation': operacion, 'endpoint': direccion or self.company._ne_dian_endpoint('2'),
                                                'payslip_ids': [(6, 0, recibo.ids)]})

    def _intento_en_produccion(self, numero):
        self.env['l10n.co.ne.documento.intento'].create({
            'documento_id': self._documento(date(2024, 1, 1)).id, 'state': 'invoice_accepted', 'numero': numero, 'test_environment': False, 'certification_process': False})

    # ── numeración aparte ────────────────────────────────────────────────────────────────────────────────────────────────
    def test_la_habilitacion_numera_aparte_y_no_gasta_la_de_produccion(self):
        nomina, ajuste = self.company.l10n_co_ne_sequence_id, self._secuencia('ajuste')
        antes = (self._siguiente(nomina), self._siguiente(ajuste))
        self.assertEqual([self.company._ne_tomar_consecutivo(False), self.company._ne_tomar_consecutivo(False), self.company._ne_tomar_consecutivo(True)], ['HNE1', 'HNE2', 'HNA1'])
        self.company.write({'l10n_co_ne_environment': '1', 'l10n_co_ne_certification_process': True})
        self.assertEqual(self.company._ne_tomar_consecutivo(False), 'HNE3', 'El proceso de certificación tampoco es producción')
        self.assertEqual((self._siguiente(nomina), self._siguiente(ajuste)), antes)
        self.company.l10n_co_ne_certification_process = False
        self.assertEqual([self.company._ne_tomar_consecutivo(False), self.company._ne_tomar_consecutivo(True)], ['NE1', 'NA1'])

    def test_sin_secuencia_de_pruebas_es_un_error_claro(self):
        self._secuencia('hab_electronica').unlink()
        with self.assertRaisesRegex(UserError, 'no tiene secuencia de pruebas'):
            self.company._ne_tomar_consecutivo(False)
        self.assertEqual(self._siguiente(self.company.l10n_co_ne_sequence_id), 1)

    def test_un_recibo_con_numero_de_produccion_en_habilitacion_toma_uno_de_pruebas(self):
        recibo = self._recibo('NE0000000005')
        self.assertEqual(recibo._get_next_ne_consecutive(), 'HNE1')

    def test_la_corrida_en_seco_no_choca_con_un_recibo_que_ya_tiene_el_1(self):
        self._recibo('HNE1')
        otro = self._recibo()
        self.env.flush_all()

        def datos(recibo):
            recibo.env.flush_all()          # como la recopilación real: el número provisional llega a la base y la restricción de unicidad se comprueba
            return {'informacion_general': {}, 'totales': {}}
        with patch.object(type(otro), '_collect_payslip_data', datos), patch.object(nomina_xml_builder, 'build_nomina_individual_v2', return_value=b'<x/>'):
            otro._ne_corrida_en_seco()
        self.assertFalse(otro.l10n_co_ne_consecutive)

    def test_el_control_manual_solo_cuenta_en_produccion(self):
        self.company.l10n_co_ne_ultimo_nomina = 30
        self.assertEqual(self.company._ne_tomar_consecutivo(False), 'HNE1')
        self.company.l10n_co_ne_environment = '1'
        with self.assertRaisesRegex(UserError, 'va en 1'):
            self.company._ne_tomar_consecutivo(False)

    # ── producción: lo que es solo de habilitación no cuenta ─────────────────────────────────────────────────────────────
    def test_la_primera_de_produccion_es_la_1_aunque_haya_recibos_viejos_de_habilitacion(self):
        self._envio(self._recibo('NE1'))
        self._envio(self._recibo('NE2'), 'send_sync')
        self.assertTrue(self.company._ne_consecutivo_asignado('NE1'), 'En habilitación todo recibo cuenta')
        self.company.l10n_co_ne_environment = '1'
        self.assertFalse(self.company._ne_consecutivo_asignado('NE1'))
        self.assertEqual(self.company._ne_mayor_consecutivo_asignado(False), 0)
        self.assertEqual(self.company._ne_tomar_consecutivo(False), 'NE1')

    def test_ante_la_duda_el_numero_sigue_asignado(self):
        self._recibo('NE11')                                                             # sin ningún envío
        solo_consulta = self._recibo('NE12')
        self._envio(solo_consulta, 'get_status')                                         # una consulta no es un envío
        con_produccion = self._recibo('NE13')
        self._envio(con_produccion)
        self._envio(con_produccion, 'send_sync', _PRODUCCION)
        desconocida = self._recibo('NE14')
        self._envio(desconocida, 'send_sync', 'https://otra.direccion.test/ws')
        documento = self._documento(date(2024, 1, 1))
        documento.consecutive = 'NE15'                                                   # un documento mensual nunca se excluye
        self.company.l10n_co_ne_environment = '1'
        for numero in ('NE11', 'NE12', 'NE13', 'NE14', 'NE15'):
            with self.subTest(numero=numero):
                self.assertTrue(self.company._ne_consecutivo_asignado(numero))
        self.assertEqual(self.company._ne_mayor_consecutivo_asignado(False), 15)

    def test_un_numero_que_viajo_en_produccion_sigue_frenado_aunque_su_recibo_sea_de_habilitacion(self):
        self._envio(self._recibo('NE5'))
        self._intento_en_produccion('NE5')
        self.company.l10n_co_ne_environment = '1'
        self.assertTrue(self.company._ne_consecutivo_asignado('NE5'))
        with self.assertRaisesRegex(UserError, 'va en 1'):
            self.company._ne_tomar_consecutivo(False)

    # ── aviso en Ajustes ─────────────────────────────────────────────────────────────────────────────────────────────────
    def _aviso(self):
        self.company.invalidate_recordset(['l10n_co_ne_aviso_numeracion'])
        return self.company.l10n_co_ne_aviso_numeracion

    def test_aviso_si_la_primera_de_produccion_no_seria_la_1_y_nada_ha_viajado(self):
        self._envio(self._recibo('NE3'))                                                 # solo de habilitación: no avisa
        self.assertFalse(self._aviso())
        self._poner_siguiente(self.company.l10n_co_ne_sequence_id, 5)
        self.assertIn('NE1', self._aviso())
        self.assertEqual(self._siguiente(self.company.l10n_co_ne_sequence_id), 5, 'No se corrige sola')
        self._poner_siguiente(self.company.l10n_co_ne_sequence_id, 1)
        self.company.l10n_co_ne_sequence_id.padding = 10
        self.assertIn('NE0000000001', self._aviso(), 'El relleno también se avisa')
        self._poner_siguiente(self.company.l10n_co_ne_sequence_id, 5)
        self._intento_en_produccion('NE4')
        self.assertFalse(self._aviso())

    # ── secuencias nuevas y actualización ────────────────────────────────────────────────────────────────────────────────
    def test_las_secuencias_nuevas_nacen_sin_relleno_y_la_temporal_no_cambia(self):
        self.env.ref('l10n_co_nomina_electronica.seq_l10n_co_nomina_electronica').padding = 10      # como en una base ya instalada
        nueva = self.env['res.company'].create({'name': 'Compañía Nueva Q-114', 'country_id': self.env.ref('base.co').id, 'l10n_co_pila_tipo_aportante': '1',
                                                'l10n_co_pila_forma_presentacion': 'U'})
        for codigo in ('electronica', 'ajuste', 'hab_electronica', 'hab_ajuste'):
            with self.subTest(codigo=codigo):
                self.assertEqual((len(self._secuencia(codigo, nueva)), self._secuencia(codigo, nueva).padding), (1, 0))
        self.assertEqual(nueva.l10n_co_ne_pre_sequence_id.padding, self.env.ref('l10n_co_nomina_electronica.seq_l10n_co_nomina_temporal').padding)

    def _compania(self, nombre):
        return self.env['res.company'].create({'name': nombre, 'country_id': self.env.ref('base.co').id, 'l10n_co_pila_tipo_aportante': '1', 'l10n_co_pila_forma_presentacion': 'U'})

    def _propias(self, compania):
        return compania.l10n_co_ne_sequence_id | self._secuencia('ajuste', compania)

    def _foto(self, secuencias):
        secuencias.invalidate_recordset()
        return {s.id: (s.code, s.prefix, s.padding, s.number_next_actual, s.implementation, s.company_id.id) for s in secuencias}

    def _actualizar(self):
        ruta = '%s/migrations/18.0.3.0.378/post-migrate.py' % get_module_path('l10n_co_nomina_electronica')
        spec = importlib.util.spec_from_file_location('post_q114', ruta)
        migracion = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migracion)
        self.env.flush_all()
        migracion.migrate(self.env.cr, '18.0.3.0.377')

    def test_la_actualizacion_quita_el_relleno_solo_donde_nada_salio_en_produccion(self):
        solo_habilitacion = self._compania('Compañía Solo Habilitación Q-114')
        envio_dudoso = self._compania('Compañía Envío Real Q-114')
        for xmlid in ('seq_l10n_co_nomina_electronica', 'seq_l10n_co_nomina_ajuste'):
            self.env.ref('l10n_co_nomina_electronica.%s' % xmlid).padding = 10
        for compania in (self.company, solo_habilitacion, envio_dudoso):          # como en una base ya instalada
            self._propias(compania).write({'padding': 10})
            compania.l10n_co_ne_sequence_id.write({'number_next': 37})
        self._intento_en_produccion('NE0000000004')                              # self.company: ya viajó un número en producción
        self.env['l10n.co.ne.exchange'].create({'company_id': solo_habilitacion.id, 'operation': 'send_test_set', 'endpoint': solo_habilitacion._ne_dian_endpoint('2')})
        self.env['l10n.co.ne.exchange'].create({'company_id': envio_dudoso.id, 'operation': 'send_sync', 'endpoint': _PRODUCCION})
        plantillas = self.env['ir.sequence'].with_context(active_test=False).search([('code', 'like', 'l10n_co_nomina.%'), ('company_id', '=', False)])
        sin_tocar = plantillas | self._propias(envio_dudoso) | self._propias(self.company) | solo_habilitacion.l10n_co_ne_pre_sequence_id
        antes, de_habilitacion = self._foto(sin_tocar), self._foto(self._propias(solo_habilitacion))
        (self._secuencia('hab_electronica') | self._secuencia('hab_ajuste')).unlink()
        self._actualizar()
        self.assertEqual(self._foto(sin_tocar), antes, 'Donde viajó un número, las plantillas y la temporal no cambian')
        despues = self._foto(self._propias(solo_habilitacion))
        self.assertEqual({i: f[:2] + (0,) + f[3:] for i, f in de_habilitacion.items()}, despues, 'Sin envíos reales: solo cambia el relleno')
        self.assertEqual(solo_habilitacion.l10n_co_ne_sequence_id.get_next_char(37), 'NE37')
        self.assertEqual(self._secuencia('ajuste').padding, 10, 'A la compañía que ya envió en producción no se le toca ninguna secuencia (decisión del TL del 30-nov)')
        for codigo, prefijo in (('hab_electronica', 'HNE'), ('hab_ajuste', 'HNA')):
            creada = self._secuencia(codigo)
            self.assertEqual((len(creada), creada.prefix, creada.padding, self._siguiente(creada)), (1, prefijo, 0, 1))
        total = self.env['ir.sequence'].search_count([('code', 'like', 'l10n_co_nomina.%')])
        self._actualizar()
        self.assertEqual(self.env['ir.sequence'].search_count([('code', 'like', 'l10n_co_nomina.%')]), total, 'Repetirla no crea otras')

    def test_a_la_compania_que_ya_envio_en_produccion_no_se_le_toca_nada(self):
        """Como Guapante: ambiente de producción, un número aceptado y las secuencias avanzadas."""
        for secuencia in self._propias(self.company):
            secuencia.write({'padding': 10, 'number_next': 2})
        self._intento_en_produccion('NE0000000001')
        self.company.write({'l10n_co_ne_environment': '1', 'l10n_co_ne_certification_process': False})
        campos = ('l10n_co_ne_environment', 'l10n_co_ne_certification_process', 'l10n_co_ne_payroll_prefix', 'l10n_co_ne_adjust_prefix', 'l10n_co_ne_ultimo_nomina', 'l10n_co_ne_ultimo_ajuste',
                  'l10n_co_ne_sequence_id', 'l10n_co_ne_pre_sequence_id')
        propias = self._propias(self.company) | self.company.l10n_co_ne_pre_sequence_id
        antes = self._foto(propias), [self.company[c] for c in campos]
        self._actualizar()
        self.company.invalidate_recordset()
        self.assertEqual((self._foto(propias), [self.company[c] for c in campos]), antes)

