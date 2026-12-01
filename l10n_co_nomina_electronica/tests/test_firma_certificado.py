# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""``xml_signer.load_from_certificate``: un certificado o una llave que se leen vacíos (adjunto sin archivo, base neutralizada) fallaban con un error técnico sin decir cuál certificado ni qué hacer; y una llave cargada
aparte con clave (queda cifrada) no se podía abrir porque la clave no se usaba. Dobles mínimos de ``certificate.certificate`` / ``certificate.key``: solo lo que la función lee."""

import base64
from datetime import datetime
from types import SimpleNamespace

from cryptography import x509
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from lxml import etree
from cryptography.x509.oid import NameOID

from odoo.addons.l10n_co_nomina_electronica.services import xml_signer
from odoo.exceptions import UserError
from odoo.tests.common import BaseCase, TransactionCase, tagged

NOMBRE = 'Certificado de Prueba Firma'
PIDE_RECARGAR = 'Vuelva a cargar'


def _traducir(texto, *args, **kwargs):
    return texto % (kwargs or args) if (kwargs or args) else texto


class _Registro(SimpleNamespace):
    env = SimpleNamespace(_=_traducir)

    def ensure_one(self):
        pass

    def with_context(self, **_contexto):
        return self

    def _get_certificate_chain(self):
        return self.cadena or [self]


@tagged('post_install', '-at_install')
class TestCargaDeCertificado(BaseCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        pki = _pki()
        cls.llave = pki['hoja'][1]
        cls.pem_certificado, cls.pem_intermedio, cls.pem_raiz = (base64.b64encode(pki[n][0].public_bytes(serialization.Encoding.PEM)) for n in ('hoja', 'intermedio', 'raiz'))

    def _pem_llave(self, clave=None):
        cifrado = serialization.BestAvailableEncryption(clave) if clave else serialization.NoEncryption()
        return base64.b64encode(self.llave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, cifrado))

    def _certificado(self, pem_llave=None, clave=False, pem_certificado=None, sin_llave=False, cadena=None):
        llave = False if sin_llave else _Registro(pem_key=self._pem_llave() if pem_llave is None else pem_llave, password=clave)
        registro = _Registro(display_name=NOMBRE, private_key_id=llave, cadena=cadena, content=False, pkcs12_password=False,
                             pem_certificate=self.pem_certificado if pem_certificado is None else pem_certificado)
        if cadena is None:          # la cadena nativa completa: hoja, intermedio y raíz
            registro.cadena = [registro] + [_Registro(display_name=nombre, pem_certificate=pem) for nombre, pem in (('Intermedio', self.pem_intermedio), ('Raíz', self.pem_raiz))]
        return registro

    def _carga(self, certificado):
        llave, cert_pem, cert_der, _objeto, cadena = xml_signer.load_from_certificate(certificado)
        self.assertEqual(llave.private_numbers(), self.llave.private_numbers())
        self.assertTrue(cert_pem and cert_der and cadena)

    def _pide_recargar(self, certificado):
        with self.assertRaisesRegex(UserError, PIDE_RECARGAR) as caso:
            xml_signer.load_from_certificate(certificado)
        self.assertIn(NOMBRE, str(caso.exception))

    def test_una_llave_sin_cifrar_se_carga(self):
        self._carga(self._certificado())

    def test_una_llave_sin_cifrar_con_clave_guardada_no_la_usa(self):
        self._carga(self._certificado(clave='sobra'))

    def test_una_llave_cifrada_se_abre_con_la_clave_del_registro(self):
        self._carga(self._certificado(pem_llave=self._pem_llave(b'secreta'), clave='secreta'))

    def test_una_llave_cifrada_sin_clave_o_con_clave_mala_pide_recargar(self):
        for clave in (False, 'otra'):
            self._pide_recargar(self._certificado(pem_llave=self._pem_llave(b'secreta'), clave=clave))

    def test_el_certificado_vacio_pide_recargar(self):
        for vacio in (False, b''):
            self._pide_recargar(self._certificado(pem_certificado=vacio))

    def test_la_llave_vacia_o_ausente_pide_recargar(self):
        for certificado in (self._certificado(pem_llave=b''), self._certificado(pem_llave=False), self._certificado(sin_llave=True)):
            self._pide_recargar(certificado)

    def test_un_certificado_de_la_cadena_vacio_pide_recargar(self):
        hoja = self._certificado()
        hoja.cadena = [hoja, _Registro(display_name='Intermedio', pem_certificate=False)]
        self._pide_recargar(hoja)


# ── Odoo 19 sin ``_get_certificate_chain``: la cadena sale del .p12 ─────────────────────────────

_CLAVE = 'clave-prueba'


def _pki(nombre_raiz='Raiz Prueba'):
    """``{hoja, intermedio, raiz: (certificado, llave)}``: cadena real de tres niveles."""
    def emitir(nombre, emisor=None, ca=True):
        llave = rsa.generate_private_key(public_exponent=65537, key_size=2048, backend=default_backend())
        sujeto = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nombre)])
        de, llave_emisora = (emisor[0].subject, emisor[1]) if emisor else (sujeto, llave)
        certificado = (x509.CertificateBuilder().subject_name(sujeto).issuer_name(de).public_key(llave.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(datetime(2026, 1, 1)).not_valid_after(datetime(2036, 1, 1))
                       .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
                       .sign(llave_emisora, hashes.SHA256(), default_backend()))
        return certificado, llave
    raiz = emitir(nombre_raiz)
    intermedio = emitir('Intermedio Prueba', raiz)
    return {'raiz': raiz, 'intermedio': intermedio, 'hoja': emitir('Empresa Prueba', intermedio, ca=False)}


def _p12(pki, otros, clave=_CLAVE):
    certificado, llave = pki['hoja']
    return base64.b64encode(pkcs12.serialize_key_and_certificates(
        b'prueba', llave, certificado, otros, serialization.BestAvailableEncryption(clave.encode())))


def _xml_firmado(carga):
    llave, cert_pem, cert_der, objeto, cadena = carga
    xml = b'<NominaIndividual xmlns="dian:gov:co:facturaelectronica:NominaIndividual" xmlns:ext="%s"><ext:UBLExtensions/></NominaIndividual>' % xml_signer.NS_EXT.encode()
    return etree.fromstring(xml_signer.sign_xml(xml, llave, cert_pem, cert_der, objeto, cadena))


class _SinCadenaNativa(SimpleNamespace):
    """``certificate.certificate`` de un Odoo sin ``_get_certificate_chain``."""
    env = SimpleNamespace(_=_traducir)

    def ensure_one(self):
        pass

    def with_context(self, **_contexto):
        return self


@tagged('post_install', '-at_install')
class TestCadenaDesdeElP12(BaseCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pki = _pki()
        cls.hoja, cls.intermedio, cls.raiz = (cls.pki[n][0] for n in ('hoja', 'intermedio', 'raiz'))

    def _certificado(self, contenido, clave=_CLAVE):
        llave = self.pki['hoja'][1].private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        return _SinCadenaNativa(
            display_name=NOMBRE, content=contenido, pkcs12_password=clave, pem_certificate=base64.b64encode(self.hoja.public_bytes(serialization.Encoding.PEM)),
            private_key_id=_Registro(pem_key=base64.b64encode(llave), password=False))

    def _no_firma(self, certificado):
        with self.assertRaisesRegex(UserError, 'cadena completa') as caso:
            xml_signer.load_from_certificate(certificado)
        self.assertIn(NOMBRE, str(caso.exception))

    def test_la_cadena_sale_ordenada_aunque_el_archivo_venga_desordenado_o_con_certificados_ajenos(self):
        ajeno = _pki('Otra Raiz')['raiz'][0]
        for otros in ([self.intermedio, self.raiz], [self.raiz, self.intermedio], [ajeno, self.raiz, self.intermedio, self.raiz]):
            cadena = xml_signer.load_from_certificate(self._certificado(_p12(self.pki, otros)))[4]
            self.assertEqual(cadena, [self.hoja, self.intermedio, self.raiz])

    def test_un_intermedio_del_mismo_nombre_que_no_firmo_la_hoja_no_entra(self):
        impostor = _pki()['intermedio'][0]
        cadena = xml_signer.load_from_certificate(self._certificado(_p12(self.pki, [impostor, self.intermedio, self.raiz])))[4]
        self.assertEqual(cadena, [self.hoja, self.intermedio, self.raiz])

    def test_el_xml_se_firma_con_los_tres_certificados(self):
        firmado = _xml_firmado(xml_signer.load_from_certificate(self._certificado(_p12(self.pki, [self.raiz, self.intermedio]))))
        self.assertEqual(len(firmado.findall('.//{%s}SigningCertificate/{%s}Cert' % (xml_signer.NS_XADES, xml_signer.NS_XADES))), 3)

    def test_sin_la_cadena_completa_no_se_firma(self):
        for otros in (None, [self.intermedio], [self.raiz]):
            self._no_firma(self._certificado(_p12(self.pki, otros)))

    def test_con_clave_mala_sin_archivo_o_sin_ser_un_p12_no_se_firma(self):
        completo = _p12(self.pki, [self.intermedio, self.raiz])
        for certificado in (self._certificado(completo, clave='otra'), self._certificado(False),
                            self._certificado(base64.b64encode(self.hoja.public_bytes(serialization.Encoding.PEM)), clave=False)):
            self._no_firma(certificado)


@tagged('post_install', '-at_install')
class TestCadenaNativaIncompleta(BaseCase):
    """Odoo con ``_get_certificate_chain`` que devuelve menos que la cadena completa."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pki = _pki()
        cls.hoja, cls.intermedio, cls.raiz = (cls.pki[n][0] for n in ('hoja', 'intermedio', 'raiz'))

    def _certificado(self, contenido, eslabones=()):
        def eslabon(certificado):
            return _Registro(display_name=NOMBRE, pem_certificate=base64.b64encode(certificado.public_bytes(serialization.Encoding.PEM)))
        llave = self.pki['hoja'][1].private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        registro = eslabon(self.hoja)
        registro.private_key_id = _Registro(pem_key=base64.b64encode(llave), password=False)
        registro.content, registro.pkcs12_password = contenido, _CLAVE
        registro.cadena = [registro] + [eslabon(c) for c in eslabones]
        return registro

    def test_la_cadena_incompleta_o_desordenada_se_completa_desde_el_p12(self):
        completo = _p12(self.pki, [self.raiz, self.intermedio])
        for eslabones in ((), (self.intermedio,), (self.raiz,), (self.raiz, self.intermedio)):
            cadena = xml_signer.load_from_certificate(self._certificado(completo, eslabones))[4]
            self.assertEqual(cadena, [self.hoja, self.intermedio, self.raiz])

    def test_sin_cadena_completa_en_ninguna_de_las_dos_no_se_firma(self):
        for contenido in (False, _p12(self.pki, None), _p12(self.pki, [self.intermedio])):
            for eslabones in ((), (self.intermedio,)):
                with self.assertRaisesRegex(UserError, 'cadena completa') as caso:
                    xml_signer.load_from_certificate(self._certificado(contenido, eslabones))
                self.assertIn(NOMBRE, str(caso.exception))

    def test_la_cadena_nativa_completa_no_necesita_el_archivo(self):
        cadena = xml_signer.load_from_certificate(self._certificado(False, (self.intermedio, self.raiz)))[4]
        self.assertEqual(cadena, [self.hoja, self.intermedio, self.raiz])


@tagged('post_install', '-at_install')
class TestCadenaConElRegistroNativo(TransactionCase):
    """Con un ``certificate.certificate`` real cargado desde un .p12 de tres niveles, sin simular ``load_from_certificate``."""

    def test_el_registro_real_firma_con_hoja_intermedio_y_raiz(self):
        pki = _pki()
        hoja, intermedio, raiz = (pki[n][0] for n in ('hoja', 'intermedio', 'raiz'))
        certificado = self.env['certificate.certificate'].create({
            'name': NOMBRE, 'content': _p12(pki, [raiz, intermedio]), 'pkcs12_password': _CLAVE, 'company_id': self.env.company.id})
        self.assertEqual(xml_signer._cadena_del_p12(certificado, hoja), [hoja, intermedio, raiz])
        carga = xml_signer.load_from_certificate(certificado)
        self.assertEqual(carga[3], hoja)
        self.assertEqual(carga[4], [hoja, intermedio, raiz])          # con la cadena nativa o con la del archivo
        firmado = _xml_firmado(carga)
        self.assertEqual(len(firmado.findall('.//{%s}SigningCertificate/{%s}Cert' % (xml_signer.NS_XADES, xml_signer.NS_XADES))), 3)
