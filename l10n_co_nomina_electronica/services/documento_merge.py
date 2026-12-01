# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.

"""Fusion de los datos de varios recibos en UN documento mensual (spike de la etapa 3, doc 53 §5.3).

Funcion PURA (sin Odoo ni base de datos): recibe los diccionarios que ya produce
``HrPayslip._collect_payslip_data()`` por cada recibo del empleado en el mes y devuelve el diccionario
del documento mensual, listo para ``nomina_xml_builder``. No reescribe ningun constructor: la
aritmetica de cada recibo sigue siendo la del motor; aqui solo se AGREGA.

Reglas (cardinalidades del XSD v1.0.6 de la caja de herramientas DIAN, leidas del XSD real):
- ``Devengados/Basico`` [1..1], ``Primas`` [0..1], ``Cesantias`` [0..1], ``Deducciones/Salud`` [1..1],
  ``FondoPension`` [1..1], ``FondoSP`` [0..1] y los escalares [0..1] (Dotacion, RetencionFuente, AFC...):
  se SUMAN los campos numericos.
- ``Transporte`` [0..N]: se suma en UN elemento (el auxilio es mensual: un unico valor por documento).
- Listas [0..N] (HEDs..., Vacaciones, Incapacidades, Licencias, Bonificaciones, Libranzas...): se
  CONCATENAN, cada elemento es un hecho distinto (fechas propias).
- ``Porcentaje`` (Salud, FondoPension, Cesantias, FondoSP): debe ser igual en todos los recibos; si cambia
  dentro del mes se detiene con un error claro (no se promedia en silencio). En ``Cesantias`` solo lo aportan los recibos que pagan intereses.
- ``FechasPagos`` [1..N]: una fecha por cada fecha de pago distinta (la entrega quien llama, desde paid_date).
- Trabajador, Pago, Empleador: iguales en todos los recibos (si no, error que nombra el campo).
- Totales: suma de los totales de cada recibo; ComprobanteTotal = Devengados - Deducciones.
Dinero con Decimal (sin errores de coma flotante); los valores salen como texto con 2 decimales y los
conteos de dias como enteros, igual que los diccionarios de los recibos.
"""

from decimal import Decimal, ROUND_HALF_UP

CERO = Decimal('0')
DOS = Decimal('0.01')

# Campos numericos: conteos enteros y dinero. Cualquier otro campo numerico no listado se trata como texto
# y debe coincidir (p. ej. Tipo de incapacidad) -- un campo numerico nuevo fallara ruidosamente en las pruebas.
CAMPOS_ENTEROS = {'DiasTrabajados', 'Cantidad'}
CAMPOS_DINERO = {
    'SueldoTrabajado', 'AuxilioTransporte', 'ViaticoManuAlojS', 'ViaticoManuAlojNS', 'Pago', 'PagoNS',
    'PagoIntereses', 'Deduccion', 'DeduccionSP', 'DeduccionSub'}

SECCIONES_IGUALES = ('trabajador', 'pago', 'empleador')
LISTAS_DEVENGADOS = (
    'HEDs', 'HENs', 'HRNs', 'HEDDFs', 'HRDDFs', 'HENDFs', 'HRNDFs', 'Incapacidades', 'Bonificaciones',
    'Auxilios', 'HuelgasLegales', 'OtrosConceptos', 'Compensaciones', 'BonoEPCTVs', 'Comisiones',
    'PagosTerceros', 'Anticipos')
LISTAS_DEDUCCIONES = ('Sindicatos', 'Sanciones', 'Libranzas', 'PagosTerceros', 'Anticipos', 'OtrasDeducciones')
# Listas de importes sueltos (texto): el constructor del XML escribe un elemento por valor (``<Comision>100.00</Comision>``). Las demás listas son de diccionarios.
LISTAS_DE_VALORES = frozenset({'Comisiones', 'PagosTerceros', 'Anticipos', 'OtrasDeducciones'})
UNICOS_DEVENGADOS = ('Basico', 'Primas', 'Cesantias')
UNICOS_DEDUCCIONES = ('Salud', 'FondoPension', 'FondoSP')
ESCALARES_DEVENGADOS = ('Dotacion', 'ApoyoSost', 'Teletrabajo', 'BonifRetiro', 'Indemnizacion', 'Reintegro')
ESCALARES_DEDUCCIONES = (
    'PensionVoluntaria', 'RetencionFuente', 'AFC', 'Cooperativa', 'EmbargoFiscal', 'PlanComplementarios',
    'Educacion', 'Reintegro', 'Deuda')
GRUPOS_VACACIONES = ('VacacionesComunes', 'VacacionesCompensadas')
GRUPOS_LICENCIAS = ('LicenciaMP', 'LicenciaR', 'LicenciaNR')


class ErrorFusion(ValueError):
    """Los recibos no se pueden fusionar en un solo documento (dato inconsistente)."""


def _dec(valor):
    return Decimal(str(valor if valor not in (None, '') else '0'))


def _dinero(valor):
    return str(_dec(valor).quantize(DOS, rounding=ROUND_HALF_UP))


def _entero(valor):
    return str(int(_dec(valor)))


def _sumar_campo(campo, a, b):
    """a, b: valores (texto/numero) del mismo campo en dos recibos."""
    if campo in CAMPOS_ENTEROS:
        return _entero(_dec(a) + _dec(b))
    if campo in CAMPOS_DINERO:
        return _dinero(_dec(a) + _dec(b))
    # Porcentaje, Tipo y demas: deben coincidir (no se promedia en silencio)
    if str(a) != str(b):
        raise ErrorFusion(
            "El campo '%s' cambia entre recibos del mismo mes (%s frente a %s): no se promedia." % (
                campo, a, b))
    return a


def _sumar_nodo(nombre, acumulado, nuevo):
    """Suma dos nodos unicos {campo: valor}; ``acumulado`` puede ser None."""
    if not nuevo:
        return acumulado
    if acumulado is None:
        return dict(nuevo)
    resultado = dict(acumulado)
    for campo, valor in nuevo.items():
        if campo not in resultado or resultado[campo] in (None, ''):
            resultado[campo] = valor
        elif valor in (None, ''):
            continue
        elif isinstance(valor, (list, dict)):
            raise ErrorFusion("El nodo '%s' trae '%s' estructurado: no se fusiona." % (nombre, campo))
        else:
            resultado[campo] = _sumar_campo(campo, resultado[campo], valor)
    return resultado


def _concatenar(recibos, seccion, nombre):
    """Elementos de la lista ``nombre`` de todos los recibos, en orden: copias de los diccionarios; los importes sueltos pasan como están."""
    items = [item for datos in recibos for item in (datos.get(seccion, {}).get(nombre) or [])]
    return items if nombre in LISTAS_DE_VALORES else [dict(item) for item in items]


def _sumar_escalar(acumulado, nuevo):
    if nuevo is None:
        return acumulado
    if acumulado is None:
        return nuevo
    return _dinero(_dec(acumulado) + _dec(nuevo))


def _fusionar_transporte(recibos):
    """Un unico elemento de transporte con las sumas; sin transporte -> lista vacia."""
    total = {}
    hay = False
    for datos in recibos:
        transporte = datos.get('devengados', {}).get('Transporte')
        if not transporte:
            continue
        if isinstance(transporte, dict):
            transporte = [transporte]
        for item in transporte:
            hay = True
            for campo in ('AuxilioTransporte', 'ViaticoManuAlojS', 'ViaticoManuAlojNS'):
                if item.get(campo) is not None:
                    total[campo] = _sumar_escalar(total.get(campo), item[campo])
    return [total] if hay and total else []


def _fusionar_grupos(recibos, seccion, nombre, grupos):
    """Vacaciones / Licencias: dict de listas -> concatena cada grupo."""
    resultado = {grupo: [] for grupo in grupos}
    hay = False
    for datos in recibos:
        nodo = datos.get(seccion, {}).get(nombre) or {}
        for grupo in grupos:
            items = nodo.get(grupo) or []
            if items:
                hay = True
                resultado[grupo].extend(dict(i) for i in items)
    return resultado if hay else None


def _fusionar_cesantias(recibos):
    """``Cesantias`` del mes. El ``Porcentaje`` es el de los intereses: un recibo sin intereses (``PagoIntereses`` en cero, p. ej. el anual o la liquidación cuando ya se pagaron en la nómina, que sale con
    porcentaje 0) no lo aporta, así que no choca con el de los que sí los pagan. Entre los que pagan intereses sigue siendo igual para todos; si ninguno paga, el de los recibos."""
    nodos = [d.get('devengados', {}).get('Cesantias') for d in recibos if d.get('devengados', {}).get('Cesantias')]
    if any(_dec(nodo.get('PagoIntereses')) for nodo in nodos):
        nodos = [nodo if _dec(nodo.get('PagoIntereses')) else {campo: valor for campo, valor in nodo.items() if campo != 'Porcentaje'} for nodo in nodos]
    acum = None
    for nodo in nodos:
        acum = _sumar_nodo('Cesantias', acum, nodo)
    return acum


def fusionar_devengados(recibos):
    salida = {}
    for nombre in UNICOS_DEVENGADOS:
        if nombre == 'Cesantias':
            acum = _fusionar_cesantias(recibos)
        else:
            acum = None
            for datos in recibos:
                acum = _sumar_nodo(nombre, acum, datos.get('devengados', {}).get(nombre))
        if acum is not None:
            salida[nombre] = acum
    transporte = _fusionar_transporte(recibos)
    if transporte:
        salida['Transporte'] = transporte
    for nombre in LISTAS_DEVENGADOS:
        items = _concatenar(recibos, 'devengados', nombre)
        if items:
            salida[nombre] = items
    vacaciones = _fusionar_grupos(recibos, 'devengados', 'Vacaciones', GRUPOS_VACACIONES)
    if vacaciones:
        salida['Vacaciones'] = vacaciones
    licencias = _fusionar_grupos(recibos, 'devengados', 'Licencias', GRUPOS_LICENCIAS)
    if licencias:
        salida['Licencias'] = licencias
    for nombre in ESCALARES_DEVENGADOS:
        acum = None
        for datos in recibos:
            acum = _sumar_escalar(acum, datos.get('devengados', {}).get(nombre))
        if acum is not None:
            salida[nombre] = acum
    return salida


def _fusionar_fondo_sp(recibos):
    """``FondoSP`` del mes, en sus dos parejas (H-F3-04): ``Porcentaje``/``DeduccionSP`` (solidaridad) y ``PorcentajeSub``/``DeduccionSub`` (subsistencia). Los porcentajes salen de ``rate`` de la regla y de
    ``l10n_co_fsp_pct_solidaridad``: el de la subsistencia es el TRAMO del IBC de cada recibo menos la solidaridad, e informativo (el Anexo no lo valida contra la deduccion; en el XSD es opcional): dos recibos
    del mes pueden caer en tramos distintos (p. ej. una quincena con una bonificacion) y detenerse ahi bloquearia un documento legitimo. Si coinciden, ese valor; si no, el promedio ponderado por lo deducido de
    SU pareja (``DeduccionSP`` para ``Porcentaje``, ``DeduccionSub`` para ``PorcentajeSub``). Las deducciones se suman como siempre."""
    nodos = [d.get('deducciones', {}).get('FondoSP') for d in recibos if d.get('deducciones', {}).get('FondoSP')]
    if not nodos:
        return None
    parejas = (('Porcentaje', 'DeduccionSP'), ('PorcentajeSub', 'DeduccionSub'))
    porcentajes = {porcentaje for porcentaje, _deduccion in parejas}
    acum = None
    for nodo in nodos:
        acum = _sumar_nodo('FondoSP', acum, {campo: valor for campo, valor in nodo.items() if campo not in porcentajes})
    for porcentaje, deduccion in parejas:
        valores = [(nodo.get(porcentaje), _dec(nodo.get(deduccion))) for nodo in nodos if nodo.get(porcentaje) not in (None, '')]
        if not valores:
            continue
        distintos = {str(valor) for valor, _peso in valores}
        total = sum(peso for _valor, peso in valores)
        if len(distintos) == 1 or not total:
            acum[porcentaje] = valores[0][0]
        else:
            acum[porcentaje] = _dinero(sum(_dec(valor) * peso for valor, peso in valores) / total)
    return acum


def fusionar_deducciones(recibos):
    salida = {}
    for nombre in UNICOS_DEDUCCIONES:
        if nombre == 'FondoSP':
            acum = _fusionar_fondo_sp(recibos)
        else:
            acum = None
            for datos in recibos:
                acum = _sumar_nodo(nombre, acum, datos.get('deducciones', {}).get(nombre))
        if acum is not None:
            salida[nombre] = acum
    for nombre in LISTAS_DEDUCCIONES:
        items = _concatenar(recibos, 'deducciones', nombre)
        if items:
            salida[nombre] = items
    for nombre in ESCALARES_DEDUCCIONES:
        acum = None
        for datos in recibos:
            acum = _sumar_escalar(acum, datos.get('deducciones', {}).get(nombre))
        if acum is not None:
            salida[nombre] = acum
    return salida


def fusionar_documento(recibos, fechas_pagos, periodo, periodo_nomina):
    """Devuelve el diccionario del documento mensual.

    :param recibos: lista de diccionarios de ``_collect_payslip_data()``, del MISMO empleado y mes.
    :param fechas_pagos: fechas de pago DISTINTAS ('AAAA-MM-DD'), una por pago (de paid_date).
    :param periodo: dict ``Periodo`` del documento (FechaIngreso, FechaLiquidacionInicio/Fin,
        TiempoLaborado, FechaRetiro?, FechaGen) -- lo decide quien llama (D3).
    :param periodo_nomina: codigo del catalogo 5.5.1, el del calendario de pago del contrato (Q-77); vacio en la nota «Eliminar», que no lo lleva.
    """
    if not recibos:
        raise ErrorFusion('No hay recibos que fusionar.')
    if not fechas_pagos:
        raise ErrorFusion('Falta la fecha de pago: FechasPagos exige al menos una (1..N).')
    base = recibos[0]
    # H-F1-09 (decision del TL del 22-nov): un aprendiz que cambia de etapa dentro del mes (lectiva -> practica) cambia de TipoTrabajador; el documento mensual exige uno solo. Error claro que nombra al
    # empleado y los dos tipos. La decision de fondo (un documento o dos por mes) queda para la lectura del Anexo Tecnico (hallazgo del F3).
    trabajador_base = base.get('trabajador') or {}
    for otro in recibos[1:]:
        tipo_base, tipo_otro = trabajador_base.get('TipoTrabajador'), (otro.get('trabajador') or {}).get('TipoTrabajador')
        if tipo_base and tipo_otro and tipo_base != tipo_otro:
            nombre = ' '.join(filter(None, (trabajador_base.get('PrimerNombre'), trabajador_base.get('PrimerApellido')))) or '(sin nombre)'
            raise ErrorFusion(
                "El empleado %s (documento %s) cambia de tipo de trabajador dentro del mes (%s y %s, por ejemplo de la etapa lectiva a la practica de un aprendiz): el documento mensual exige un solo "
                "TipoTrabajador, asi que esos recibos no se pueden fusionar en uno." % (nombre, trabajador_base.get('NumeroDocumento', ''), tipo_base, tipo_otro))
    # H-F1-10: tras un aumento dentro del mes los recibos traen sueldos distintos; el resto de la seccion «trabajador» sigue siendo unico.
    def comparable(recibo, seccion):
        valor = recibo.get(seccion)
        if seccion == 'trabajador' and valor:
            return {clave: dato for clave, dato in valor.items() if clave != 'Sueldo'}
        return valor

    for seccion in SECCIONES_IGUALES:
        for otro in recibos[1:]:
            if comparable(otro, seccion) != comparable(base, seccion):
                raise ErrorFusion(
                    "La seccion '%s' difiere entre los recibos del mes: el documento mensual la exige "
                    "unica." % seccion)
    documento = {clave: valor for clave, valor in base.items()
                 if clave in ('numero_secuencia', 'lugar_generacion', 'proveedor_xml', 'empleador',
                              'trabajador', 'pago', 'codigo_qr', 'notas')}
    ultimo = recibos[-1].get('trabajador') or {}
    if documento.get('trabajador') and 'Sueldo' in ultimo:
        # el Sueldo del documento es el del ultimo tramo (los recibos llegan ordenados por fecha final). NV: no verificado contra el Anexo Tecnico.
        documento['trabajador'] = dict(documento['trabajador'], Sueldo=ultimo['Sueldo'])
    informacion = dict(base.get('informacion_general', {}))
    informacion.pop('PeriodoNomina', None)          # el de cada recibo no decide: manda el del documento
    if periodo_nomina:
        informacion['PeriodoNomina'] = periodo_nomina
    documento['informacion_general'] = informacion
    documento['periodo'] = dict(periodo)
    documento['fechas_pagos'] = sorted(set(str(f) for f in fechas_pagos))
    documento['devengados'] = fusionar_devengados(recibos)
    documento['deducciones'] = fusionar_deducciones(recibos)
    devengados = sum((_dec(d.get('devengados_total', 0)) for d in recibos), CERO)
    deducciones = sum((_dec(d.get('deducciones_total', 0)) for d in recibos), CERO)
    documento['devengados_total'] = float(devengados)
    documento['deducciones_total'] = float(deducciones)
    documento['comprobante_total'] = float(devengados - deducciones)
    documento['totales'] = {
        'DevengadosTotal': _dinero(devengados), 'DeduccionesTotal': _dinero(deducciones),
        'ComprobanteTotal': _dinero(devengados - deducciones)}
    return documento


# ───────────────────────────────────────────────────────────────────────────
# Conciliación de totales contra los nodos (doc 53 §5.4)
# ───────────────────────────────────────────────────────────────────────────
# Claves con VALOR en dinero dentro de cada sección (lista explícita tomada del constructor del XML; un campo
# nuevo no listado no se concilia). Los escalares (Dotacion, RetencionFuente...) son ellos mismos el valor.
CLAVES_DINERO_DEVENGADOS = frozenset({
    'SueldoTrabajado', 'AuxilioTransporte', 'ViaticoManuAlojS', 'ViaticoManuAlojNS', 'Pago', 'PagoNS', 'PagoS',
    'PagoIntereses', 'PagoAlimentacionS', 'PagoAlimentacionNS', 'BonificacionS', 'BonificacionNS', 'AuxilioS',
    'AuxilioNS', 'ConceptoS', 'ConceptoNS', 'CompensacionO', 'CompensacionE', 'Comision', 'PagoTercero', 'Anticipo', 'Dotacion', 'ApoyoSost',
    'Teletrabajo', 'BonifRetiro', 'Indemnizacion', 'Reintegro'})
CLAVES_DINERO_DEDUCCIONES = frozenset({
    'Deduccion', 'DeduccionSP', 'DeduccionSub', 'OtraDeduccion', 'PagoTercero', 'Anticipo', 'SancionPublic',
    'SancionPriv', 'PensionVoluntaria', 'RetencionFuente', 'AFC', 'Cooperativa', 'EmbargoFiscal',
    'PlanComplementarios', 'Educacion', 'Reintegro', 'Deuda'})


def suma_dinero(nodo, claves):
    """Suma (Decimal) de todo valor en dinero (claves de ``claves``) dentro de un nodo anidado de dicts/listas."""
    total = CERO
    if isinstance(nodo, dict):
        for clave, valor in nodo.items():
            if clave in LISTAS_DE_VALORES and isinstance(valor, list):
                total += sum((_dec(importe) for importe in valor), CERO)
            elif isinstance(valor, (dict, list)):
                total += suma_dinero(valor, claves)
            elif clave in claves and valor not in (None, ''):
                total += _dec(valor)
    elif isinstance(nodo, list):
        for item in nodo:
            total += suma_dinero(item, claves)
    return total


def conciliar_fusion(recibos, documento):
    """Errores (lista de textos; vacía = cuadra) de la fusión: (a) la suma de los nodos del documento es la suma de
    los nodos de los recibos, sin pérdida ni duplicación; (b) los totales del documento son la suma de los de los
    recibos y ComprobanteTotal = Devengados - Deducciones. Un error aquí cambiaría el CUNE (ValDev/ValDed/ValTol)."""
    errores = []
    for seccion, claves, total in (('devengados', CLAVES_DINERO_DEVENGADOS, 'DevengadosTotal'),
                                   ('deducciones', CLAVES_DINERO_DEDUCCIONES, 'DeduccionesTotal')):
        esperado = sum((suma_dinero(r.get(seccion, {}), claves) for r in recibos), CERO)
        fusion = suma_dinero(documento.get(seccion, {}), claves)
        if esperado != fusion:
            errores.append('La suma de %s del documento (%s) no es la de los recibos (%s).' % (
                seccion, _dinero(fusion), _dinero(esperado)))
        totales = sum((_dec(r.get('%s_total' % seccion, 0)) for r in recibos), CERO)
        if _dec(documento['totales'][total]) != totales.quantize(DOS, ROUND_HALF_UP):
            errores.append('%s del documento (%s) no es la suma de los recibos (%s).' % (
                total, documento['totales'][total], _dinero(totales)))
    dev = _dec(documento['totales']['DevengadosTotal'])
    ded = _dec(documento['totales']['DeduccionesTotal'])
    if _dec(documento['totales']['ComprobanteTotal']) != dev - ded:
        errores.append('ComprobanteTotal no es Devengados - Deducciones.')
    return errores


def diferencias_nodos(datos):
    """(Dev nodos - DevengadosTotal, Ded nodos - DeduccionesTotal) de UN documento o recibo: si el total declarado no
    es la suma de sus nodos en dinero, la DIAN valida los totales contra los nodos."""
    dev = suma_dinero(datos.get('devengados', {}), CLAVES_DINERO_DEVENGADOS) - _dec(datos['totales']['DevengadosTotal'])
    ded = suma_dinero(datos.get('deducciones', {}), CLAVES_DINERO_DEDUCCIONES) - _dec(datos['totales']['DeduccionesTotal'])
    return dev, ded
