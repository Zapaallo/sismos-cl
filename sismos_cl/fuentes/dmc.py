"""Fuente DMC (Dirección Meteorológica de Chile): avisos, alertas y alarmas.

Canal verificado en vivo (nov. 2026): RSS
``https://archivos.meteochile.gob.cl/portaldmc/rss/rss.php`` registrado en el
WMO Alert Hub como ``cl-meteo-es`` (estado "operating"). Cada ítem enlaza un
CAP 1.2 en español con polígonos por zona.

Es el único feed CAP oficial chileno que hoy funciona; se incluye porque los
eventos meteorológicos severos (sistemas frontales, calor extremo, viento)
suelen anteceder alertas de SENAPRED. Tipo ``METEOROLOGICA``; el nivel es la
categoría del RSS: ``aviso`` < ``alerta`` < ``alarma``.
"""

from __future__ import annotations

from sismos_cl.fuentes.cap import DocumentoCap, EntradaFeed, FuenteFeedCap, area_a_modelo, cap_a_alerta
from sismos_cl.fuentes.senapred import regiones_en
from sismos_cl.modelos import Alerta, TipoAlerta
from sismos_cl.texto import plano as _plano

FUENTE = "dmc"
ATRIBUCION = "Dirección Meteorológica de Chile (meteochile.gob.cl)"
URL_FEED = "https://archivos.meteochile.gob.cl/portaldmc/rss/rss.php"
NIVELES = ("aviso", "alerta", "alarma")


def nivel_dmc(*textos: str | None) -> str | None:
    t = _plano(" ".join(x for x in textos if x))
    for n in reversed(NIVELES):   # primero el más grave
        if t.startswith(n) or f" {n} " in f" {t} ":
            return n
    return None


def convertir_cap(doc: DocumentoCap, entrada: EntradaFeed | None = None) -> Alerta:
    info = doc.info()
    nivel = (nivel_dmc(entrada.categoria if entrada else None)
             or nivel_dmc(entrada.titulo if entrada else None)
             or nivel_dmc(info.titular if info else None)
             or nivel_dmc(info.evento if info else None))
    areas = []
    for a in doc.areas():
        # areaDesc: "Magallanes: Cordillera Austral Sur"
        areas.append(area_a_modelo(a, regiones=regiones_en((a.descripcion or "").split(":")[0])))
    titulo = (entrada.titulo if entrada and entrada.titulo else None) or (info.titular if info else None)
    return cap_a_alerta(doc, FUENTE, TipoAlerta.METEOROLOGICA, nivel=nivel, areas=tuple(areas), titulo=titulo,
                        extra={"categoria_feed": entrada.categoria if entrada else None,
                               "categoria": "meteorologica"})


class FuenteDmc(FuenteFeedCap):
    nombre = FUENTE
    atribucion = ATRIBUCION
    intervalo_s = 600.0
    url_feed = URL_FEED
    remitentes = ("meteochile", "meteorológica de chile", "meteorologica de chile")

    def convertir(self, doc: DocumentoCap, entrada: EntradaFeed) -> Alerta | None:
        return convertir_cap(doc, entrada)
