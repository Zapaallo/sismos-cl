"""Validación de los nombres geográficos que trae una alerta.

Comprueba que los nombres de región y comuna de las áreas de una alerta
correspondan a lugares reales de Chile. No valida coordenadas ni cobertura:
solo nombres. Sirve para detectar aguas abajo una geografía inverosímil (señal
de que una fuente cambió su formato o de un error de parseo): "Valle Central"
no es comuna, "Region Inventada" no es región.

Decisiones (se reutiliza lo que ya existe; no se reinventa la normalización):

- **Regiones.** Un nombre es conocido si, normalizado (sin tildes ni
  mayúsculas, quitando el prefijo "Región de/del/..."), coincide con una región
  canónica de ``sismos_cl.fuentes.senapred.REGIONES`` o con alguna de sus
  variantes. Se usa el normalizador de regiones de ``division`` y, como
  respaldo, ``regiones_en``. Así "Región del Biobío" resuelve a "Biobío" y
  "Arica" a "Arica y Parinacota".

- **Comunas.** Un nombre es conocido si ``division.geometria_comuna`` lo
  resuelve contra el GeoJSON empaquetado (con sus alias y comparando sin
  tildes). Una etiqueta de zona como "Valle Central", que no es una comuna
  real, queda como desconocida: ese es justamente el caso que interesa marcar.
  Si los datos comunales no están disponibles (``division.disponible()`` es
  False) no se puede verificar, así que no se reporta ninguna comuna (tolerante,
  para no inundar de falsos positivos).

- **Zonas sin nombres.** Un área marítima/offshore (DIRECTEMAR) suele traer
  solo ``descripcion`` con regiones/comunas vacías: no hay nada que verificar,
  es válida.
"""

from __future__ import annotations

from collections.abc import Iterable

from sismos_cl.division import _clave_region, disponible, geometria_comuna
from sismos_cl.fuentes.senapred import REGIONES, regiones_en
from sismos_cl.modelos import Alerta, Area
from sismos_cl.texto import plano

_REGIONES_PLANAS = {plano(c) for c in REGIONES}


def _region_conocida(nombre: str) -> bool:
    return _clave_region(nombre) in _REGIONES_PLANAS or bool(regiones_en(nombre))


def _comuna_conocida(nombre: str) -> bool:
    # Sin datos comunales no se puede afirmar que no exista.
    return not disponible() or geometria_comuna(nombre) is not None


def _nombres(valor) -> list[str]:
    """Nombres no vacíos de una tupla/lista (o un solo texto)."""
    if isinstance(valor, str):
        valor = (valor,)
    if not isinstance(valor, Iterable):
        return []
    return [n for n in (str(x).strip() for x in valor if x is not None) if n]


def _regiones_comunas(area) -> tuple[list[str], list[str]]:
    if isinstance(area, Area):
        return _nombres(area.regiones), _nombres(area.comunas)
    if isinstance(area, dict):
        return _nombres(area.get("regiones")), _nombres(area.get("comunas"))
    return [], []


def revisar_areas(areas) -> dict:
    """Revisa las áreas (un ``Area``/dict suelto o una tupla/lista de ellos) y
    devuelve ``{"regiones_desconocidas": [...], "comunas_desconocidas": [...]}``
    con los nombres que no corresponden a ninguna región/comuna real, sin
    repetir y en orden de aparición. Los que sí resuelven no se listan; listas
    vacías significan que todo cuadra."""
    if isinstance(areas, (Area, dict)):
        areas = (areas,)
    regiones_malas: list[str] = []
    comunas_malas: list[str] = []
    for area in areas or ():
        regiones, comunas = _regiones_comunas(area)
        for r in regiones:
            if r not in regiones_malas and not _region_conocida(r):
                regiones_malas.append(r)
        for c in comunas:
            if c not in comunas_malas and not _comuna_conocida(c):
                comunas_malas.append(c)
    return {"regiones_desconocidas": regiones_malas, "comunas_desconocidas": comunas_malas}


def geografia_valida(alerta) -> bool:
    """True si la alerta (un ``Alerta`` o el dict servido, con ``alerta["areas"]``)
    no trae ninguna región ni comuna desconocida."""
    if isinstance(alerta, Alerta):
        areas = alerta.areas
    elif isinstance(alerta, dict):
        areas = alerta.get("areas") or ()
    else:
        areas = ()
    problemas = revisar_areas(areas)
    return not problemas["regiones_desconocidas"] and not problemas["comunas_desconocidas"]
