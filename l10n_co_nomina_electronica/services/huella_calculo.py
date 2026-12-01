# -*- coding: utf-8 -*-
# Part of InSoTech. See LICENSE file for full copyright and licensing details.
"""Huella del cálculo de un recibo de nómina (C-24, doc 106 §13). Python puro (sin Odoo): resume los datos PROPIOS del recibo con los que se calculó la hoja para comparar, al confirmar, si
siguen siendo los mismos. Quien la usa es ``hr.payslip`` (``_ne_huella_calculo``): aquí solo se normaliza y se resume.

Normalización: las listas se ordenan por su texto (el orden de las líneas no cambia la huella, pero las repetidas SÍ cuentan), los números se redondean a 6 decimales y ``-0.0`` vale ``0.0``, las
fechas van en ISO y un vínculo vacío es ``false``. El resultado lleva el prefijo de la versión de la fórmula: cambiar la fórmula cambia la versión y toda huella anterior queda desactualizada."""

import hashlib
import json

VERSION = '3'


def _numero(valor):
    return round(float(valor or 0.0), 6) + 0.0          # + 0.0: -0.0 -> 0.0


def _fecha(valor):
    return valor.isoformat() if valor else False


def _vinculo(valor):
    return valor or False


def _ordenadas(filas):
    return sorted(filas, key=json.dumps)


def huella(cabecera, salario, tramo, entradas, dias, ajustes, ausencias, mes=None, riesgo=False, promedio=None, aparte=None, cesantias=None, exoneracion=None, prima_tramos=None):
    """Texto ``"<versión>:<sha256>"`` de los datos de un recibo.

    :param cabecera: (empleado_id, contrato_id, estructura_id, fecha_desde, fecha_hasta)
    :param salario: salario del contrato del recibo
    :param tramo: (inicio, fin) del tramo pagable del recibo (solo v19: la vigencia de su versión y las fechas del contrato recortan el periodo sin que se recalcule el borrador)
    :param entradas: iterable de (tipo_de_novedad_id, importe)
    :param dias: iterable de (tipo_de_entrada_de_trabajo_id, número_de_días, número_de_horas)
    :param ajustes: iterable de (regla_id, cantidad, porcentaje, importe)
    :param ausencias: iterable de (ausencia_id, fecha_desde, fecha_hasta, tipo_de_ausencia_id)
    :param mes: lo que la retención lee del mes (R-2): ``None`` o ``[cierra, [[recibo_id, base, base_salarial, salud, pensión, retenido, exento], ...]]``
    :param riesgo: clase de riesgo ARL efectiva (la del contrato o, sin ella, la de la compañía); de ella sale la tarifa del aporte
    :param promedio: lo que un recibo de prima lee de otros para promediar lo variable: ``[total, días, [[recibo_id, valor], ...]]``; ``None`` (los demás recibos) no cambia su huella
    :param aparte: lo que las retenciones de prima y retiro leen de otros recibos; ``None`` (recibo sin prima ni pagos de retiro) no cambia su huella
    :param cesantias: base de las cesantías y, en el recibo anual, lo causado en el año; ``None`` en los demás recibos
    :param prima_tramos: tramos de sueldo que la prima lee de otros recibos cuando el sueldo fijo cambió; ``None`` no cambia su huella
    :param exoneracion: lo que la exoneración de aportes (E.T. 114-1) lee de otros recibos del mes; ``None`` (sin aportes patronales o sin otros confirmados) no cambia su huella
    """
    empleado, contrato, estructura, desde, hasta = cabecera
    datos = {
        'cabecera': [_vinculo(empleado), _vinculo(contrato), _vinculo(estructura), _fecha(desde), _fecha(hasta)],
        'salario': _numero(salario),
        'tramo': [_fecha(tramo[0]), _fecha(tramo[1])],
        'entradas': _ordenadas([[_vinculo(tipo), _numero(importe)] for tipo, importe in entradas]),
        'dias': _ordenadas([[_vinculo(tipo), _numero(numero), _numero(horas)] for tipo, numero, horas in dias]),
        'ajustes': _ordenadas([[_vinculo(regla), _numero(cantidad), _numero(porcentaje), _numero(importe)] for regla, cantidad, porcentaje, importe in ajustes]),
        'ausencias': _ordenadas([[_vinculo(ausencia), _fecha(inicio), _fecha(fin), _vinculo(tipo)] for ausencia, inicio, fin, tipo in ausencias]),
        'mes': mes,
        'riesgo': _vinculo(riesgo),
    }
    if promedio is not None:
        datos['promedio'] = promedio
    if aparte is not None:
        datos['aparte'] = aparte
    if cesantias is not None:
        datos['cesantias'] = cesantias
    if exoneracion is not None:
        datos['exoneracion'] = exoneracion
    if prima_tramos is not None:
        datos['prima_tramos'] = prima_tramos
    texto = json.dumps(datos, sort_keys=True, separators=(',', ':'))
    return '%s:%s' % (VERSION, hashlib.sha256(texto.encode('utf-8')).hexdigest())
