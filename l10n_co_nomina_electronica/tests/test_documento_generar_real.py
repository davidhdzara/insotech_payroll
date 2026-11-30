# -*- coding: utf-8 -*-
"""Etapa 3b, prueba "de verdad" (pedida por Tech Lead): documento mensual con recibos REALES de una quincena,
calculados por el motor (compute_sheet), preparados con _ne_preparar y generados con action_generar_xml SIN parchear
la recoleccion, la fusion, el constructor del XML ni el CUNE. Solo se simula lo que no se puede tener en una prueba:
el certificado y la firma (no hay certificado de prueba). Ademas el XML se valida contra el XSD v1.0.6 que viaja en
el modulo (DIAN/Caja-de-Herramientas-Nomina-Electronica-V1-0). NO envia nada a la DIAN."""

import base64
import logging
import shutil
import tempfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lxml import etree

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.l10n_co_nomina_electronica.services import xml_signer
from .common_dane import ciudad_con_dane
from .common_documento import numerar_como_produccion
from .common_version import confirmar_a_mano, crear_contrato

_logger = logging.getLogger(__name__)
CAJA = Path(__file__).resolve().parent.parent / 'DIAN' / 'Caja-de-Herramientas-Nomina-Electronica-V1-0'
NS_EXT = 'urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2'


@tagged('post_install', '-at_install')
class TestDocumentoGenerarReal(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        pais = env.ref('base.co')
        estado = env['res.country.state'].search([('country_id', '=', pais.id)], limit=1)
        ciudad = ciudad_con_dane(env, estado, 'Ciudad Prueba Generar Real')
        cls.company = env['res.company'].create({
            'name': 'Empresa Generar Real', 'country_id': pais.id, 'vat': '900123456-8',
            'street': 'Calle 1 # 2-3', 'state_id': estado.id,
            'l10n_co_pila_clase_riesgo': '1', 'l10n_co_ne_febrero_modo': 'real', 'l10n_co_ne_redondeo_dias': 'DOWN',
            'l10n_co_pila_tipo_aportante': '1', 'l10n_co_pila_forma_presentacion': 'U',
            'l10n_co_ne_fuente_fecha_pago': 'recibo', 'l10n_co_ne_payroll_prefix': 'NE'})
        # El municipio de la compañía NO es un campo de res.company: el XML lo lee de su partner
        # (``company.partner_id.city_id``, hr_payslip._collect_payslip_data).
        cls.company.partner_id.write({
            'country_id': pais.id, 'state_id': estado.id, 'city_id': ciudad.id, 'street': 'Calle 1 # 2-3'})
        env['l10n.co.ne.operation_mode'].create({
            'company_id': cls.company.id, 'software_id': 'SOFT-REAL', 'software_pin': 'PIN-REAL', 'test_set_id': 'TS'})
        cls.company.l10n_co_ne_environment = '2'
        cls.company.l10n_co_ne_sequence_id = env['ir.sequence'].create({
            'name': 'Secuencia NE real', 'prefix': 'NE', 'padding': 8, 'number_next': 1,
            'implementation': 'no_gap', 'company_id': cls.company.id})
        tipo_id = env.ref('l10n_co.national_citizen_id')   # Cedula: un trabajador no se identifica con NIT (alerta tipo_documento_trabajador)
        tipo = env['hr.payroll.structure.type'].create({'name': 'Tipo Generar Real', 'country_id': pais.id})
        cls.empleado = env['hr.employee'].create({
            'name': 'Juan Perez', 'company_id': cls.company.id, 'identification_id': '1020304050',
            'l10n_co_ne_payment_method': '10', 'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00',
            'address_id': cls.company.partner_id.id})
        if tipo_id:
            cls.empleado.work_contact_id.l10n_latam_identification_type_id = tipo_id
        cls.contrato = crear_contrato(env, {
            'name': 'Contrato Generar Real', 'employee_id': cls.empleado.id, 'company_id': cls.company.id,
            'structure_type_id': tipo.id, 'wage': 3000000.0, 'date_start': date(2024, 3, 1), 'state': 'open',
            'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01',
            'l10n_co_pila_subtipo_cotizante': '00'})
        estructura = env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        cls.recibos = env['hr.payslip']
        for ini, fin in ((1, 15), (16, 31)):
            recibo = env['hr.payslip'].create({
                'name': 'Q %s-%s' % (ini, fin), 'employee_id': cls.empleado.id, 'version_id': cls.contrato.id,
                'company_id': cls.company.id, 'struct_id': estructura.id,
                'date_from': date(2026, 3, ini), 'date_to': date(2026, 3, fin)})
            recibo.compute_sheet()
            confirmar_a_mano(recibo, 'paid', paid_date=date(2026, 3, fin))
            cls.recibos |= recibo

    def setUp(self):
        super().setUp()
        numerar_como_produccion(self)          # Q-114
        for objetivo, atributo, valor in (
                (type(self.company), '_get_ne_certificate', lambda s: SimpleNamespace(date_end=False)),
                (xml_signer, 'load_from_certificate', lambda cert: (None, b'', b'', None, None)),
                (xml_signer, 'sign_xml', lambda xml_bytes, **k: xml_bytes)):
            parche = patch.object(objetivo, atributo, valor)
            parche.start()
            self.addCleanup(parche.stop)

    def _validar_xsd(self, xml_bytes, archivo='NominaIndividualElectronicaXSDV1.0.6.xsd'):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        (Path(tmp) / 'xsd').mkdir()
        xsd = CAJA / 'XSD' / archivo
        shutil.copy(xsd, Path(tmp) / 'xsd' / xsd.name)
        shutil.copytree(CAJA / 'Schemes', Path(tmp) / 'common')
        esquema = etree.XMLSchema(etree.parse(str(Path(tmp) / 'xsd' / xsd.name)))
        raiz = etree.fromstring(xml_bytes)
        extensiones = raiz.find('{%s}UBLExtensions' % NS_EXT)
        if extensiones is not None and len(extensiones) == 0:   # la firma real lo llena; aqui, relleno
            for _i in range(2):
                ext = etree.SubElement(extensiones, '{%s}UBLExtension' % NS_EXT)
                etree.SubElement(etree.SubElement(ext, '{%s}ExtensionContent' % NS_EXT), '{urn:relleno}Firma')
        valido = esquema.validate(etree.ElementTree(raiz))
        return valido, [e.message[:200] for e in esquema.error_log]

    def test_sin_calle_de_la_compania_el_documento_queda_bloqueado_con_el_motivo_y_no_toma_numero(self):
        """.339 (NIE038): la corrida en seco lo detiene antes de tomar el consecutivo, con un mensaje que dice qué completar."""
        self.company.partner_id.street = False
        doc = self.env['l10n.co.ne.documento']._ne_preparar(self.recibos)['documentos']
        self.assertIn('NIE038', ' '.join(a['message'] for a in (doc.alertas or []) if a['level'] == 'danger'))
        with self.assertRaisesRegex(UserError, 'NIE038'):
            doc.action_generar_xml()
        self.assertFalse(doc.consecutive)

    # ── Q-78: las cesantías anuales van en el documento de diciembre con las dos fuentes de fecha de pago ──
    def _cesantias_en_diciembre(self, fuente):
        self.company.l10n_co_ne_fuente_fecha_pago = fuente
        self.empleado.l10n_co_fondo_cesantias_id = self.env['res.partner'].create({'name': 'Fondo XML', 'l10n_co_entity_type': 'cesantias'})
        recibo = self.env['hr.payslip'].create({          # año ya cerrado: el documento de un mes futuro tiene otras alertas
            'name': 'Cesantías 2025', 'employee_id': self.empleado.id, 'version_id': self.contrato.id, 'company_id': self.company.id,
            'struct_id': self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_cesantias').id, 'date_from': date(2025, 1, 1), 'date_to': date(2025, 12, 31)})
        recibo.compute_sheet()
        confirmar_a_mano(recibo)
        documento = self._documento_de(recibo)
        self.assertEqual(documento.period, date(2025, 12, 1))
        raiz = etree.fromstring(self._xml_valido(documento))
        ces = sum(recibo.line_ids.filtered(lambda l: l.code == 'CO_CES_VALOR').mapped('total'))
        intereses = sum(recibo.line_ids.filtered(lambda l: l.code == 'CO_CES_INT').mapped('total'))
        nodo = raiz.find('.//{*}Devengados/{*}Cesantias')
        self.assertEqual((nodo.get('Pago'), nodo.get('Porcentaje'), nodo.get('PagoIntereses')), ('%.2f' % ces, '12.00', '%.2f' % intereses))
        self.assertEqual([f.text for f in raiz.findall('.//{*}FechaPago')], ['2025-12-31'])
        self.assertAlmostEqual(float(raiz.findtext('.//{*}ComprobanteTotal')), ces + intereses, delta=0.01)

    def test_la_liquidacion_que_paga_cesantias_anteriores_no_las_reporta_otra_vez(self):
        """Q-134: la línea que paga lo no consignado de 2025 va al neto del recibo, no al XML de marzo, y la conciliación la descuenta."""
        self.empleado.l10n_co_fondo_cesantias_id = self.env['res.partner'].create({'name': 'Fondo XML', 'l10n_co_entity_type': 'cesantias'})
        valores = {'employee_id': self.empleado.id, 'version_id': self.contrato.id, 'company_id': self.company.id}
        anual = self.env['hr.payslip'].create(dict(valores, name='Cesantías 2025', date_from=date(2025, 1, 1), date_to=date(2025, 12, 31),
                                                   struct_id=self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_cesantias').id))
        anual.compute_sheet()
        confirmar_a_mano(anual)
        liquidacion = self.env['hr.payslip'].create(dict(valores, name='Liquidación marzo', date_from=self.contrato.contract_date_start, date_to=date(2026, 3, 31), l10n_co_ne_liq_pagar_ces=True,
                                                         struct_id=self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_liquidacion').id))
        liquidacion.compute_sheet()
        pagado = sum(liquidacion.line_ids.filtered(lambda l: l.code == 'CO_LIQ_CES_ANT').mapped('total'))
        self.assertGreater(pagado, 0.0)
        confirmar_a_mano(liquidacion, 'paid', paid_date=date(2026, 3, 31))
        documento = self._documento_de(self.recibos | liquidacion)
        self.assertFalse(documento._ne_conciliar_comprobantes())
        raiz = etree.fromstring(self._xml_valido(documento))
        netos = sum(r._ne_desglose()['neto'] for r in self.recibos | liquidacion)
        self.assertAlmostEqual(float(raiz.findtext('.//{*}ComprobanteTotal')), netos - pagado, delta=1.0)

    def test_las_cesantias_anuales_van_en_diciembre_con_la_fecha_del_recibo(self):
        self._cesantias_en_diciembre('recibo')

    def test_las_cesantias_anuales_van_en_diciembre_con_la_fecha_de_contabilidad(self):
        self._cesantias_en_diciembre('contabilidad')

    # ── Mes sin sueldo (.339): «Devengados/Basico» es obligatorio ──
    def _basico_del_xml(self, xml_bytes):
        basico = etree.fromstring(xml_bytes).find('.//{*}Devengados/{*}Basico')
        return basico.get('DiasTrabajados'), basico.get('SueldoTrabajado')

    def test_un_mes_solo_con_prima_lleva_basico_en_cero_y_es_valido_en_la_nomina_y_en_la_nota(self):
        """Sin ningún recibo con días de sueldo, ``Basico`` va con 0 días y 0.00 (válido contra los dos XSD; NO VERIFICADO ante la DIAN, anexo NIE069/070). Antes: ``ValueError`` «Falta 'DiasTrabajados'»."""
        prima = self.env['hr.payslip'].create({
            'name': 'Prima junio', 'employee_id': self.empleado.id, 'version_id': self.contrato.id, 'company_id': self.company.id,
            'struct_id': self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_prima').id, 'date_from': date(2026, 1, 1), 'date_to': date(2026, 6, 30)})
        prima.compute_sheet()
        confirmar_a_mano(prima, 'paid', paid_date=date(2026, 6, 30))
        documento = self.env['l10n.co.ne.documento']._ne_preparar(prima)['documentos']
        self.assertEqual(documento.payslip_ids, prima)
        self.assertFalse([a['message'] for a in (documento.alertas or []) if a['level'] == 'danger'])
        documento.action_generar_xml()
        xml_bytes = base64.b64decode(documento.xml_attachment_id.datas)
        valido, errores = self._validar_xsd(xml_bytes)
        self.assertTrue(valido, 'XML de un mes solo con prima invalido contra el XSD de nomina: %s' % errores)
        self.assertEqual(self._basico_del_xml(xml_bytes), ('0', '0.00'))
        # Nota «Reemplazar»: el mismo Basico contra el XSD de ajuste
        self.company.l10n_co_ne_adjust_prefix = 'NA'
        secuencias = self.env['ir.sequence'].search([('code', '=', 'l10n_co_nomina.ajuste'), ('company_id', '=', self.company.id)])
        if not secuencias:
            secuencias = self.env['ir.sequence'].create({'name': 'Secuencia NA real', 'code': 'l10n_co_nomina.ajuste', 'company_id': self.company.id})
        secuencias.write({'prefix': 'NA', 'padding': 8, 'number_next': 1, 'implementation': 'no_gap'})
        self.env['l10n.co.ne.documento.intento'].create({
            'documento_id': documento.id, 'state': 'invoice_accepted', 'identifier': documento.cune, 'numero': documento.consecutive, 'datetime': datetime(2026, 7, 2)})
        nota = documento.action_crear_ajuste('1')
        nota.action_generar_xml()
        xml_nota = base64.b64decode(nota.xml_attachment_id.datas)
        valido, errores = self._validar_xsd(xml_nota, 'NominaIndividualDeAjusteElectronicaXSDV1.0.6.xsd')
        self.assertTrue(valido, 'Nota de un mes solo con prima invalida contra el XSD de ajuste: %s' % errores)
        self.assertEqual(self._basico_del_xml(xml_nota), ('0', '0.00'))

    def test_con_dias_de_sueldo_y_sin_valor_de_basico_hay_un_error_claro_y_no_se_toma_numero(self):
        self.recibos.line_ids.filtered(lambda l: l.code == 'CO_BASICO').write({'amount': 0.0, 'total': 0.0})
        documento = self.env['l10n.co.ne.documento']._ne_preparar(self.recibos)['documentos']
        self.assertIn('NIE069', ' '.join(a['message'] for a in (documento.alertas or []) if a['level'] == 'danger'))
        with self.assertRaisesRegex(UserError, 'NIE069'):
            documento.action_generar_xml()
        self.assertFalse(documento.consecutive)

    def test_dos_quincenas_reales_generan_un_documento_valido(self):
        resultado = self.env['l10n.co.ne.documento']._ne_preparar(self.recibos)
        self.assertFalse(resultado['sin_fecha'], resultado['sin_fecha'])
        doc = resultado['documentos']
        self.assertEqual(len(doc), 1)
        bloqueos = [a['message'] for a in (doc.alertas or []) if a['level'] == 'danger']
        self.assertFalse(bloqueos, 'bloqueos del documento real: %s' % bloqueos)
        self.assertEqual(doc.etapa, 'ready')
        self.assertFalse(doc.state)
        self.assertEqual(doc.payslip_ids, self.recibos)

        doc.action_generar_xml()
        self.assertTrue(doc.consecutive.startswith('NE'))
        self.assertRegex(doc.cune, r'^[0-9a-f]{96}$')
        xml_bytes = base64.b64decode(doc.xml_attachment_id.datas)
        valido, errores = self._validar_xsd(xml_bytes)
        self.assertTrue(valido, 'XML mensual real invalido contra el XSD v1.0.6: %s' % errores)

        # Totales del XML = suma de las lineas reales de los dos recibos
        raiz = etree.fromstring(xml_bytes)
        dev = Decimal(raiz.find('{*}DevengadosTotal').text)
        ded = Decimal(raiz.find('{*}DeduccionesTotal').text)
        esperado_dev = sum((Decimal(str(l.total)) for r in self.recibos for l in r.line_ids
                            if l.salary_rule_id.l10n_co_ne_dian_concept
                            and not l.salary_rule_id.l10n_co_ne_is_deduction), Decimal('0'))
        esperado_ded = sum((abs(Decimal(str(l.total))) for r in self.recibos for l in r.line_ids
                            if l.salary_rule_id.l10n_co_ne_dian_concept
                            and l.salary_rule_id.l10n_co_ne_is_deduction), Decimal('0'))
        self.assertEqual(dev, esperado_dev.quantize(Decimal('0.01')))
        self.assertEqual(ded, esperado_ded.quantize(Decimal('0.01')))
        periodo = raiz.find('{*}Periodo')
        self.assertEqual(periodo.get('TiempoLaborado'), '750')     # 2024-03-01 a 2026-03-31, D19
        self.assertEqual(periodo.get('FechaLiquidacionInicio'), '2026-03-01')
        self.assertEqual(periodo.get('FechaLiquidacionFin'), '2026-03-31')
        self.assertEqual([f.text for f in raiz.findall('.//{*}FechaPago')], ['2026-03-15', '2026-03-31'])
        self.assertEqual(raiz.find('{*}InformacionGeneral').get('PeriodoNomina'), '5')
        _logger.warning('GENERAR REAL: consecutivo=%s dev=%s ded=%s', doc.consecutive, dev, ded)

    # ── todas las listas del XML (.335, clase A) ─────────────────────
    _CONCEPTOS_DE_LINEA = (
        'HED', 'HEN', 'HRN', 'HEDDF', 'HRDDF', 'HENDF', 'HRNDF', 'BonificacionS', 'BonificacionNS', 'AuxilioS', 'AuxilioNS', 'OtroConceptoS', 'OtroConceptoNS',
        'CompensacionO', 'CompensacionE', 'BonoEPCTVS', 'BonoEPCTVNS', 'BonoAlimS', 'BonoAlimNS', 'Comision', 'PagoTercero', 'Anticipo',
        'Sindicato', 'Sancion', 'Libranza', 'PagoTerceroDed', 'AnticipoDed', 'OtraDeduccion')
    _ELEMENTOS_POR_RECIBO = {          # (seccion, ruta): elementos que pone cada recibo
        ('Devengados', 'HEDs/HED'): 1, ('Devengados', 'HENs/HEN'): 1, ('Devengados', 'HRNs/HRN'): 1, ('Devengados', 'HEDDFs/HEDDF'): 1, ('Devengados', 'HRDDFs/HRDDF'): 1,
        ('Devengados', 'HENDFs/HENDF'): 1, ('Devengados', 'HRNDFs/HRNDF'): 1, ('Devengados', 'Vacaciones/VacacionesComunes'): 1, ('Devengados', 'Vacaciones/VacacionesCompensadas'): 1,
        ('Devengados', 'Incapacidades/Incapacidad'): 1, ('Devengados', 'Licencias/LicenciaMP'): 1, ('Devengados', 'Licencias/LicenciaR'): 1, ('Devengados', 'Licencias/LicenciaNR'): 1,
        ('Devengados', 'Bonificaciones/Bonificacion'): 1, ('Devengados', 'Auxilios/Auxilio'): 1,
        ('Devengados', 'OtrosConceptos/OtroConcepto'): 2, ('Devengados', 'Compensaciones/Compensacion'): 1, ('Devengados', 'BonoEPCTVs/BonoEPCTV'): 1,
        ('Devengados', 'Comisiones/Comision'): 1, ('Devengados', 'PagosTerceros/PagoTercero'): 1, ('Devengados', 'Anticipos/Anticipo'): 1,
        ('Deducciones', 'Sindicatos/Sindicato'): 1, ('Deducciones', 'Sanciones/Sancion'): 1, ('Deducciones', 'Libranzas/Libranza'): 1,
        ('Deducciones', 'PagosTerceros/PagoTercero'): 1, ('Deducciones', 'Anticipos/Anticipo'): 1, ('Deducciones', 'OtrasDeducciones/OtraDeduccion'): 1}

    def _recibos_de_un_empleado_nuevo(self, quincenas, sueldo=3000000.0):
        empleado = self.env['hr.employee'].create({
            'name': 'Listas %s' % len(quincenas), 'company_id': self.company.id, 'identification_id': '102030407%s' % len(quincenas), 'l10n_co_ne_payment_method': '10',
            'l10n_co_ne_worker_type': '01', 'l10n_co_ne_worker_subtype': '00', 'address_id': self.company.partner_id.id})
        empleado.work_contact_id.l10n_latam_identification_type_id = self.env.ref('l10n_co.national_citizen_id')
        contrato = crear_contrato(self.env, {
            'name': 'Contrato Listas %s' % len(quincenas), 'employee_id': empleado.id, 'company_id': self.company.id, 'structure_type_id': self.contrato.structure_type_id.id,
            'wage': sueldo, 'date_start': date(2025, 1, 1), 'state': 'open', 'l10n_co_ne_contract_type': '2', 'l10n_co_pila_tipo_cotizante': '01',
            'l10n_co_pila_subtipo_cotizante': '00'})
        recibos = self.env['hr.payslip']
        for ini, fin in quincenas:
            recibo = self.env['hr.payslip'].create({
                'name': 'Listas %s-%s' % (ini, fin), 'employee_id': empleado.id, 'version_id': contrato.id, 'company_id': self.company.id,
                'struct_id': self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina').id, 'date_from': date(2026, 3, ini), 'date_to': date(2026, 3, fin)})
            recibo.compute_sheet()
            confirmar_a_mano(recibo, 'paid', paid_date=date(2026, 3, fin))
            recibos |= recibo
        return recibos

    def _agregar_una_linea_por_concepto(self, recibos, conceptos=None):
        estructura = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        for orden, concepto in enumerate(conceptos or self._CONCEPTOS_DE_LINEA, 1):
            regla = self.env['hr.salary.rule'].create({
                'name': 'Lista %s' % concepto, 'code': 'T_LISTA_%s' % concepto.upper(), 'sequence': 900 + orden, 'struct_id': estructura.id,
                'category_id': self.env.ref('hr_payroll.ALW').id, 'condition_select': 'none', 'amount_select': 'fix', 'amount_fix': 0.0, 'l10n_co_ne_dian_concept': concepto})
            for recibo in recibos:
                valor = (-1000.0 if regla.l10n_co_ne_is_deduction else 1000.0) - orden
                self.env['hr.payslip.line'].create({
                    'slip_id': recibo.id, 'salary_rule_id': regla.id, 'code': regla.code, 'name': regla.name, 'version_id': recibo.version_id.id,
                    'employee_id': recibo.employee_id.id, 'sequence': regla.sequence, 'quantity': 1.0, 'rate': 100.0, 'amount': valor, 'total': valor})

    def test_el_reintegro_va_en_el_xml_valido_y_suma_en_los_totales(self):
        recibo = self._recibos_de_un_empleado_nuevo(((1, 31),))
        antes = recibo._collect_payslip_data()
        recibo.write({'state': 'draft'})
        recibo.input_line_ids = [Command.create({'input_type_id': self.env.ref('l10n_co_nomina_electronica.%s' % nombre).id, 'amount': valor})
                                 for nombre, valor in (('input_co_reintegro_dev', 120000.0), ('input_co_reintegro_ded', 45000.0))]
        recibo.compute_sheet()
        confirmar_a_mano(recibo, 'paid', paid_date=date(2026, 3, 31))
        despues = recibo._collect_payslip_data()
        self.assertAlmostEqual(despues['devengados_total'] - antes['devengados_total'], 120000.0, delta=0.01)
        self.assertAlmostEqual(despues['deducciones_total'] - antes['deducciones_total'], 45000.0, delta=0.01)
        raiz = etree.fromstring(self._xml_valido(self._documento_de(recibo)))
        self.assertEqual({etree.QName(nodo.getparent()).localname: nodo.text for nodo in raiz.iter('{*}Reintegro')}, {'Devengados': '120000.00', 'Deducciones': '45000.00'})
        totales = [Decimal(next(raiz.iter('{*}%s' % nombre)).text) for nombre in ('DevengadosTotal', 'DeduccionesTotal', 'ComprobanteTotal')]
        devengados, deducciones = (Decimal('%.2f' % despues[clave]) for clave in ('devengados_total', 'deducciones_total'))
        self.assertEqual(totales, [devengados, deducciones, devengados - deducciones])

    def _con_ausencias(self, recibos):
        """Incapacidades, vacaciones y licencias salen de las Ausencias; aqui se agregan a los datos del recibo con la forma que arma el constructor (pago 0: no cambian los totales)."""
        original = type(recibos)._collect_payslip_data

        def datos_con_ausencias(recibo):
            datos = original(recibo)
            tramo = {'FechaInicio': str(recibo.date_from), 'FechaFin': str(recibo.date_from), 'Cantidad': '1'}
            con_pago = dict(tramo, Pago='0.00')
            datos['devengados'].update({
                'Incapacidades': [dict(con_pago, Tipo='1')], 'Vacaciones': {'VacacionesComunes': [dict(con_pago)], 'VacacionesCompensadas': [{'Cantidad': '1', 'Pago': '0.00'}]},
                'Licencias': {'LicenciaMP': [dict(con_pago)], 'LicenciaR': [dict(con_pago)], 'LicenciaNR': [dict(tramo)]}})
            return datos
        parche = patch.object(type(recibos), '_collect_payslip_data', datos_con_ausencias)
        parche.start()
        self.addCleanup(parche.stop)

    def test_todas_las_listas_dan_un_xml_valido_con_un_recibo_y_con_dos(self):
        """.335 (clase A): con comisiones, pagos a terceros, anticipos u otras deducciones el documento mensual se caia con ValueError."""
        for quincenas in (((1, 15),), ((1, 15), (16, 31))):
            with self.subTest(recibos=len(quincenas)):
                recibos = self._recibos_de_un_empleado_nuevo(quincenas)
                self._agregar_una_linea_por_concepto(recibos)
                self._con_ausencias(recibos)
                documento = self.env['l10n.co.ne.documento']._ne_preparar(recibos)['documentos']
                self.assertEqual((len(documento), documento.payslip_ids), (1, recibos))
                self.assertFalse([a['message'] for a in (documento.alertas or []) if a['level'] == 'danger'])
                documento.action_generar_xml()
                xml_bytes = base64.b64decode(documento.xml_attachment_id.datas)
                valido, errores = self._validar_xsd(xml_bytes)
                self.assertTrue(valido, 'XML con todas las listas invalido contra el XSD v1.0.6: %s' % errores)
                raiz = etree.fromstring(xml_bytes)
                for (seccion, ruta), por_recibo in self._ELEMENTOS_POR_RECIBO.items():
                    camino = './/{*}%s/%s' % (seccion, '/'.join('{*}%s' % parte for parte in ruta.split('/')))
                    self.assertEqual(len(raiz.findall(camino)), por_recibo * len(quincenas), '%s/%s' % (seccion, ruta))
                for seccion, total in (('Devengados', 'DevengadosTotal'), ('Deducciones', 'DeduccionesTotal')):
                    esperado = sum((abs(Decimal(str(l.total))) for r in recibos for l in r.line_ids
                                    if l.salary_rule_id.l10n_co_ne_dian_concept and l.salary_rule_id.l10n_co_ne_is_deduction == (seccion == 'Deducciones')), Decimal('0'))
                    self.assertEqual(Decimal(raiz.find('{*}%s' % total).text), esperado.quantize(Decimal('0.01')), seccion)
                comisiones = [Decimal(e.text) for e in raiz.findall('.//{*}Comisiones/{*}Comision')]
                self.assertEqual(comisiones, [abs(Decimal(str(l.total))).quantize(Decimal('0.01')) for r in recibos for l in r.line_ids if l.salary_rule_id.code == 'T_LISTA_COMISION' and l.total])          # sin las de valor cero de la vuelta anterior: el XML no las lleva

    # ── NIE139 (.336): ningún importe opcional viaja en cero ─────────
    _OPCIONALES = {          # elemento: atributos con ocurrencia 0-1 en el Anexo V1.0 y «optional» en el XSD
        'Transporte': ('AuxilioTransporte', 'ViaticoManuAlojS', 'ViaticoManuAlojNS'), 'Primas': ('PagoNS',), 'Bonificacion': ('BonificacionS', 'BonificacionNS'),
        'Auxilio': ('AuxilioS', 'AuxilioNS'), 'OtroConcepto': ('ConceptoS', 'ConceptoNS'), 'BonoEPCTV': ('PagoS', 'PagoNS', 'PagoAlimentacionS', 'PagoAlimentacionNS'),
        'FondoSP': ('Porcentaje', 'DeduccionSP', 'PorcentajeSub', 'DeduccionSub')}

    def _sin_opcionales_en_cero(self, xml_bytes):
        raiz = etree.fromstring(xml_bytes)
        en_cero, vacios = [], []
        for seccion in raiz.iter('{*}Devengados', '{*}Deducciones'):
            for nodo in seccion.iter():
                nombre = etree.QName(nodo).localname
                en_cero += [(nombre, a) for a in self._OPCIONALES.get(nombre, ()) if nodo.get(a) is not None and not Decimal(nodo.get(a))]
                texto = (nodo.text or '').strip()
                if not nodo.attrib and not texto and not len(nodo):
                    vacios.append(nombre)
                elif texto and not Decimal(texto):
                    en_cero.append((nombre, 'texto'))
        self.assertEqual((en_cero, vacios), ([], []), 'Opcionales en cero y nodos vacios del XML')

    def _atributos(self, xml_bytes, elemento):
        return [dict(nodo.attrib) for nodo in etree.fromstring(xml_bytes).iter('{*}%s' % elemento)]

    def _xml_valido(self, documento, archivo='NominaIndividualElectronicaXSDV1.0.6.xsd'):
        documento.action_generar_xml()
        documento._ne_exigir_pagos_vigentes(contra_el_xml=True)          # Q-96: con datos y redondeos reales, lo recién generado no se detiene al enviar
        xml_bytes = base64.b64decode(documento.xml_attachment_id.datas)
        valido, errores = self._validar_xsd(xml_bytes, archivo)
        self.assertTrue(valido, 'XML invalido contra %s: %s' % (archivo, errores))
        self._sin_opcionales_en_cero(xml_bytes)
        return xml_bytes

    def _documento_de(self, recibos):
        documento = self.env['l10n.co.ne.documento']._ne_preparar(recibos)['documentos']
        self.assertEqual((len(documento), documento.payslip_ids), (1, recibos))
        self.assertFalse([a['message'] for a in (documento.alertas or []) if a['level'] == 'danger'])
        self.assertNotIn('totales_nodos', [a['key'] for a in (documento.alertas or [])], 'Los totales siguen siendo la suma de los nodos')
        return documento

    def _comprobar_un_solo_lado(self, xml_bytes):
        for elemento, esperado, cuantos in (
                ('Bonificacion', {'BonificacionNS'}, 2), ('Auxilio', {'AuxilioNS'}, 2), ('OtroConcepto', {'DescripcionConcepto', 'ConceptoS'}, 2),
                ('BonoEPCTV', {'PagoAlimentacionNS'}, 2), ('Transporte', {'ViaticoManuAlojNS'}, 1), ('Primas', {'Cantidad', 'Pago'}, 1)):
            self.assertEqual([set(a) for a in self._atributos(xml_bytes, elemento)], [esperado] * cuantos, elemento)
        # Los obligatorios (1-1: NIE149/150 y NIE173/174) se escriben aunque valgan cero: el XSD los exige.
        self.assertEqual([a['CompensacionE'] for a in self._atributos(xml_bytes, 'Compensacion')], ['0.00'] * 2)
        self.assertEqual([a['SancionPublic'] for a in self._atributos(xml_bytes, 'Sancion')], ['0.00'] * 2)

    def test_la_huelga_legal_con_valor_detiene_el_xml_y_en_cero_no_se_informa(self):
        """Q-30 (Anexo Técnico V1.0, NIE143 a NIE145): el nodo de la huelga no tiene valor; los días saldrán de las ausencias (Q-102)."""
        recibo = self._recibos_de_un_empleado_nuevo(((1, 31),))
        self._agregar_una_linea_por_concepto(recibo, ('HuelgaLegal',))
        huelga = recibo.line_ids.filtered(lambda l: l.salary_rule_id.l10n_co_ne_dian_concept == 'HuelgaLegal')
        huelga.write({'quantity': 3.0, 'amount': 50000.0, 'total': 150000.0})
        with self.assertRaisesRegex(UserError, 'T_LISTA_HUELGALEGAL'):
            recibo._collect_payslip_data()
        huelga.write({'amount': 0.0, 'total': 0.0})
        self.assertNotIn('HuelgasLegales', recibo._collect_payslip_data()['devengados'])
        raiz = etree.fromstring(self._xml_valido(self._documento_de(recibo)))
        self.assertFalse(list(raiz.iter('{*}HuelgaLegal')))

    def test_un_concepto_con_un_solo_lado_no_escribe_el_otro_en_cero_ni_en_la_nomina_ni_en_la_nota(self):
        """Rechazo real de la DIAN (27-nov-2026, NE1): «Regla NIE139» por BonificacionS="0.00" con solo bonificacion no salarial en las dos quincenas."""
        recibos = self._recibos_de_un_empleado_nuevo(((1, 15), (16, 31)), sueldo=5000000.0)          # sin auxilio de transporte: Transporte solo con viaticos
        self._agregar_una_linea_por_concepto(recibos, ('BonificacionNS', 'AuxilioNS', 'OtroConceptoS', 'BonoAlimNS', 'ViaticoNS', 'Primas', 'CompensacionO', 'Sancion'))
        documento = self._documento_de(recibos)
        xml_bytes = self._xml_valido(documento)
        self._comprobar_un_solo_lado(xml_bytes)
        bonificaciones = [Decimal(a['BonificacionNS']) for a in self._atributos(xml_bytes, 'Bonificacion')]
        self.assertEqual(bonificaciones, [Decimal(str(l.total)).quantize(Decimal('0.01')) for r in recibos for l in r.line_ids if l.salary_rule_id.code == 'T_LISTA_BONIFICACIONNS'])
        # Nota «Reemplazar» sobre el documento aceptado: mismas reglas contra el XSD de ajuste
        self.company.l10n_co_ne_adjust_prefix = 'NA'
        secuencias = self.env['ir.sequence'].search([('code', '=', 'l10n_co_nomina.ajuste'), ('company_id', '=', self.company.id)])
        if not secuencias:
            secuencias = self.env['ir.sequence'].create({'name': 'Secuencia NA real', 'code': 'l10n_co_nomina.ajuste', 'company_id': self.company.id})
        secuencias.write({'prefix': 'NA', 'padding': 8, 'number_next': 1, 'implementation': 'no_gap'})
        self.env['l10n.co.ne.documento.intento'].create({
            'documento_id': documento.id, 'state': 'invoice_accepted', 'identifier': documento.cune, 'numero': documento.consecutive, 'datetime': datetime(2026, 4, 2)})
        nota = documento.action_crear_ajuste('1')
        xml_nota = self._xml_valido(nota, 'NominaIndividualDeAjusteElectronicaXSDV1.0.6.xsd')
        self.assertIsNotNone(etree.fromstring(xml_nota).find('{*}Reemplazar'))
        self._comprobar_un_solo_lado(xml_nota)

    def test_los_importes_opcionales_que_quedan_en_cero_no_se_escriben_ni_dejan_nodos_vacios(self):
        """Importes que netean cero (dos lineas opuestas): ni atributo, ni elemento, ni contenedor vacio; los obligatorios Salud y FondoPension siguen."""
        recibos = self._recibos_de_un_empleado_nuevo(((1, 15), (16, 31)), sueldo=5000000.0)
        original = type(recibos)._collect_payslip_data
        devengados = dict(
            {nombre: ['0.00'] for nombre in ('Comisiones', 'PagosTerceros', 'Anticipos')},
            **{nombre: '0.00' for nombre in ('Dotacion', 'ApoyoSost', 'Teletrabajo', 'BonifRetiro', 'Indemnizacion', 'Reintegro')},
            **{'Transporte': [{a: '0.00' for a in self._OPCIONALES['Transporte']}], 'Bonificaciones': [{a: '0.00' for a in self._OPCIONALES['Bonificacion']}],
               'Auxilios': [{a: '0.00' for a in self._OPCIONALES['Auxilio']}], 'BonoEPCTVs': [{a: '0.00' for a in self._OPCIONALES['BonoEPCTV']}],
               'OtrosConceptos': [dict({a: '0.00' for a in self._OPCIONALES['OtroConcepto']}, DescripcionConcepto='Neto cero')]})
        deducciones = dict(
            {nombre: ['0.00'] for nombre in ('PagosTerceros', 'Anticipos', 'OtrasDeducciones')},
            **{nombre: '0.00' for nombre in ('PensionVoluntaria', 'RetencionFuente', 'AFC', 'Cooperativa', 'EmbargoFiscal', 'PlanComplementarios', 'Educacion', 'Reintegro', 'Deuda')},
            FondoSP={a: '0.00' for a in self._OPCIONALES['FondoSP']})

        def con_ceros(recibo):
            datos = original(recibo)
            datos['devengados'].update(devengados)
            datos['deducciones'].update(deducciones)
            return datos
        parche = patch.object(type(recibos), '_collect_payslip_data', con_ceros)
        parche.start()
        self.addCleanup(parche.stop)
        raiz = etree.fromstring(self._xml_valido(self._documento_de(recibos)))
        for seccion, esperado in (('Devengados', ['Basico']), ('Deducciones', ['Salud', 'FondoPension'])):
            self.assertEqual([etree.QName(n).localname for n in raiz.find('{*}%s' % seccion)], esperado, seccion)

    def test_pensionado_y_cesantias_sin_intereses_llevan_los_obligatorios_en_cero(self):
        """Q-81 (Anexo V1.0 y XSD 1.0.6): ``FondoPension`` y ``PagoIntereses`` son obligatorios y se escriben aunque valgan cero. Que la DIAN acepte esos ceros NO está verificado."""
        recibo = self._recibos_de_un_empleado_nuevo(((1, 31),))
        recibo.write({'state': 'draft'})
        recibo.employee_id.l10n_co_ne_worker_subtype = '01'          # pensionado por vejez activo
        recibo.version_id.l10n_co_pila_subtipo_cotizante = '01'
        recibo.version_id.contract_date_start = date(1990, 5, 2)          # Q-78: la novedad «Cesantías» solo queda para el contrato anterior a la Ley 50 (régimen tradicional)
        recibo.input_line_ids = [Command.create({'input_type_id': self.env.ref('l10n_co_nomina_electronica.input_co_cesantias').id, 'amount': 800000.0})]
        recibo.compute_sheet()
        confirmar_a_mano(recibo, 'paid', paid_date=date(2026, 3, 31))
        self.assertFalse(recibo.line_ids.filtered(lambda l: l.code == 'CO_PENSION_EMP'), 'Premisa: el pensionado no cotiza pensión')
        raiz = etree.fromstring(self._xml_valido(self._documento_de(recibo)))
        self.assertEqual(dict(raiz.find('.//{*}Deducciones/{*}FondoPension').attrib), {'Porcentaje': '0.00', 'Deduccion': '0.00'})
        self.assertEqual(dict(raiz.find('.//{*}Devengados/{*}Cesantias').attrib), {'Pago': '800000.00', 'Porcentaje': '0.00', 'PagoIntereses': '0.00'})
        self.assertGreater(Decimal(raiz.find('.//{*}Deducciones/{*}Salud').get('Deduccion')), 0, 'El pensionado sí paga salud')

    def test_el_documento_de_un_aprendiz_es_valido_con_basico_en_cero_y_el_apoyo(self):
        """H-F1-09 (doc 88, D1): el apoyo es el sueldo del contrato. El XML lleva ``Basico`` (obligatorio en el XSD) con los dias y SueldoTrabajado 0.00, y ``ApoyoSost`` con el valor; antes, con sueldo 0 y
        la novedad, salia sin ``Basico`` y no se podia generar. Practica y lectiva. La regla de negocio de la DIAN para SueldoTrabajado 0 NO esta verificada (habilitacion)."""
        estructura = self.env.ref('l10n_co_nomina_electronica.hr_payroll_structure_co_nomina')
        tipo = self.contrato.structure_type_id
        for nombre, documento, cotizante, trabajador, apoyo in (('Ana Practica', '1020304061', '01', '19', 1750905.0), ('Luis Lectiva', '1020304062', '19', '12', 1313180.0)):
            empleado = self.env['hr.employee'].create({
                'name': nombre, 'company_id': self.company.id, 'identification_id': documento, 'l10n_co_ne_payment_method': '10', 'l10n_co_ne_worker_type': trabajador,
                'l10n_co_ne_worker_subtype': '00', 'address_id': self.company.partner_id.id})
            empleado.work_contact_id.l10n_latam_identification_type_id = self.env.ref('l10n_co.national_citizen_id')
            contrato = crear_contrato(self.env, {
                'name': 'Aprendizaje %s' % nombre, 'employee_id': empleado.id, 'company_id': self.company.id, 'structure_type_id': tipo.id, 'wage': apoyo, 'date_start': date(2026, 1, 1),
                'state': 'open', 'l10n_co_ne_contract_type': '4', 'l10n_co_pila_tipo_cotizante': cotizante, 'l10n_co_pila_subtipo_cotizante': '00'})
            recibos = self.env['hr.payslip']
            for ini, fin in ((1, 15), (16, 31)):
                recibo = self.env['hr.payslip'].create({
                    'name': '%s %s-%s' % (nombre, ini, fin), 'employee_id': empleado.id, 'version_id': contrato.id, 'company_id': self.company.id, 'struct_id': estructura.id,
                    'date_from': date(2026, 3, ini), 'date_to': date(2026, 3, fin)})
                recibo.compute_sheet()
                confirmar_a_mano(recibo, 'paid', paid_date=date(2026, 3, fin))
                recibos |= recibo
            resultado = self.env['l10n.co.ne.documento']._ne_preparar(recibos)
            doc = resultado['documentos']
            self.assertEqual(len(doc), 1, resultado)
            bloqueos = [a['message'] for a in (doc.alertas or []) if a['level'] == 'danger']
            self.assertFalse(bloqueos, '%s: %s' % (nombre, bloqueos))
            doc.action_generar_xml()
            xml_bytes = base64.b64decode(doc.xml_attachment_id.datas)
            valido, errores = self._validar_xsd(xml_bytes)
            self.assertTrue(valido, '%s: XML del aprendiz invalido contra el XSD v1.0.6: %s' % (nombre, errores))
            raiz = etree.fromstring(xml_bytes)
            basico = raiz.find('.//{*}Devengados/{*}Basico')
            self.assertEqual((basico.get('DiasTrabajados'), basico.get('SueldoTrabajado')), ('30', '0.00'), nombre)
            self.assertEqual(Decimal(raiz.find('.//{*}Devengados/{*}ApoyoSost').text), Decimal(str(apoyo)).quantize(Decimal('0.01')), nombre)
            self.assertEqual(Decimal(raiz.find('.//{*}Trabajador').get('Sueldo')), Decimal(str(apoyo)).quantize(Decimal('0.01')), nombre)
            if cotizante == '19':          # Q-81: a la lectiva no se le descuenta salud ni pensión; los dos nodos son obligatorios y van en cero
                for nodo in ('Salud', 'FondoPension'):
                    self.assertEqual(dict(raiz.find('.//{*}Deducciones/{*}%s' % nodo).attrib), {'Porcentaje': '0.00', 'Deduccion': '0.00'}, nodo)

