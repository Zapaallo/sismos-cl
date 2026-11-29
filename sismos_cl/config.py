"""Configuración de la librería.

``Config`` es un dataclass con valores por defecto razonables: la librería se
usa sin variables de entorno. ``Config.desde_entorno()`` lee las variables
``SISMOS_*`` (por ejemplo ``SISMOS_CERCANO_RADIO_KM=150``) sobre esos valores.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import timedelta
from typing import Any, get_type_hints

from sismos_cl.correlacion import PRIORIDAD_FUENTES, ParametrosCorrelacion
from sismos_cl.focos import ParametrosFocos
from sismos_cl.geo import REGION_CHILE, Region
from sismos_cl.reglas import ConfigReglas
from sismos_cl.relevancia import ConfigRelevancia

PREFIJO = "SISMOS_"
_VERDADERO = {"1", "true", "si", "sí", "yes", "on"}
_FALSO = {"0", "false", "no", "off", ""}


@dataclass(frozen=True)
class Config:
    # --- Almacenamiento -------------------------------------------------------
    ruta_db: str = "sismos.db"
    retencion_reportes_dias: float = 90
    retencion_avisos_meses: float = 24
    purga_cada_s: float = 3600

    # --- Fuentes --------------------------------------------------------------
    # Fuentes que crea ``fuentes_por_defecto`` (ver ``motor.FUENTES_DISPONIBLES``).
    # Opcionales: "csn" (uso no académico requiere autorización escrita del
    # CSN, ver docs/FUENTES_SISMOS.md §1.4), "dmc", "senapred",
    # "senapred_telegram" (canal oficial de Telegram, texto libre),
    # "senapred_eventos" (eventos informados de senapred.cl/eventos), "conaf",
    # "firms", "shoa" (snamchile.cl; solo responde desde Chile), "dga"
    # (crecidas de la DGA, ArcGIS), "directemar" (avisos marinos de la Armada),
    # "airechile" (episodios de calidad del aire, MMA), "sec" (cortes de luz).
    fuentes: tuple[str, ...] = ("emsc", "usgs", "gfz", "ptwc")
    # Agregar "emsc_ws" (websocket de EMSC) si la biblioteca websockets está instalada.
    emsc_ws_auto: bool = True
    # Intervalo por fuente (s). Las que no estén usan el ``intervalo_s`` de la fuente.
    intervalos_s: Mapping[str, float] = field(default_factory=dict, hash=False)
    backoff_max_s: float = 900
    timeout_http_s: float = 15
    user_agent: str | None = None
    # Al ponerse al día tras un corte: margen hacia atrás y tope.
    margen_desde_s: float = 300
    max_ponerse_al_dia_h: float = 7 * 24
    # Lo que se guarda aunque no genere aviso.
    magnitud_minima: float = 3.0

    # --- Correlación -----------------------------------------------------------
    correlacion_ventana_s: float = 90
    correlacion_distancia_km: float = 150
    correlacion_delta_magnitud: float = 1.0
    prioridad_fuentes: tuple[str, ...] = PRIORIDAD_FUENTES

    # --- Reglas ---------------------------------------------------------------
    cercano_magnitud_min: float = 4.5
    cercano_radio_km: float = 200
    usar_distancia_hipocentral: bool = True
    regional_magnitud_min: float = 6.5
    region_bbox: tuple[float, float, float, float] | None = REGION_CHILE.bbox
    # Si se indica (lat_min, lat_max, lng_min, lng_max), los reportes con
    # epicentro fuera no se guardan (SISMOS_REGION_GUARDADO). None = se guarda todo.
    region_guardado: tuple[float, float, float, float] | None = None
    tsunami_activo: bool = True
    tsunami_etiqueta: str = "costero"
    antiguedad_max_min: float = 60
    # Hasta cuándo (desde la hora del sismo) se emiten actualizaciones y
    # cancelaciones, y se recalculan afectados al cambiar los puntos.
    max_edad_actualizacion_min: float = 360
    delta_magnitud_actualizacion: float = 0.5
    # Consultas exitosas seguidas sin un reporte para darlo por retirado.
    ausencias_para_retirar: int = 3
    # Un evento preliminar que ninguna otra fuente sísmica (funcionando)
    # corrobora en este plazo pasa a "descartado". None = nunca.
    descartar_preliminar_min: float | None = 20
    # Al pasar de preliminar a confirmado, re-avisar si la magnitud mostrada
    # cambia al menos esto y cruza un umbral de regla o nivel.
    delta_magnitud_confirmacion: float = 0.3
    estimar_intensidad: bool = True

    # --- Relevancia de alertas oficiales (ver ``relevancia.py``) ------------------
    # Margen (km) alrededor del área de la alerta para marcar un punto como
    # afectado. Incendio confirmado (CONAF): 15 km, el frente avanza y el radio
    # se estima desde la superficie. Foco satelital sin confirmar (FIRMS): 5 km,
    # del orden del error de ubicación del píxel. Tsunami: 0 km y solo con
    # geometría (sin ella no se sabe qué puntos están en la costa). Resto
    # (meteorológica, emergencia, evacuación, otra): 0 km, el área oficial.
    relevancia_margen_incendio_km: float = 15
    relevancia_margen_foco_km: float = 5
    relevancia_margen_tsunami_km: float = 0
    relevancia_margen_otras_km: float = 0
    relevancia_max_afectados: int = 20

    # --- Focos satelitales e incendios oficiales (ver ``focos.py``) ----------------
    # Un foco FIRMS se enlaza con un incendio oficial (CONAF) si sus áreas
    # quedan a esta distancia o menos (km, borde a borde) y el foco se vio entre
    # ``antes`` horas antes y ``despues`` horas después del inicio oficial.
    focos_distancia_km: float = 3
    focos_ventana_antes_h: float = 24
    focos_ventana_despues_h: float = 6

    # --- Motor ----------------------------------------------------------------
    recarga_puntos_s: float = 300

    def reglas(self, region: Region | None = None) -> ConfigReglas:
        """Configuración de reglas. ``region`` (p. ej. con polígono) reemplaza al bbox."""
        return ConfigReglas(
            cercano_magnitud_min=self.cercano_magnitud_min,
            cercano_radio_km=self.cercano_radio_km,
            usar_distancia_hipocentral=self.usar_distancia_hipocentral,
            regional_magnitud_min=self.regional_magnitud_min,
            region=region or Region(bbox=self.region_bbox),
            tsunami_activo=self.tsunami_activo,
            tsunami_etiqueta=self.tsunami_etiqueta,
            antiguedad_max_min=self.antiguedad_max_min,
            max_edad_actualizacion_min=self.max_edad_actualizacion_min,
            delta_magnitud_actualizacion=self.delta_magnitud_actualizacion,
            estimar_intensidad=self.estimar_intensidad,
        )

    def relevancia(self) -> ConfigRelevancia:
        """Márgenes para ``relevancia.afectados_de_alerta``."""
        return ConfigRelevancia(
            margen_incendio_km=self.relevancia_margen_incendio_km,
            margen_foco_km=self.relevancia_margen_foco_km,
            margen_tsunami_km=self.relevancia_margen_tsunami_km,
            margen_otras_km=self.relevancia_margen_otras_km,
            max_afectados=self.relevancia_max_afectados,
            etiqueta_costero=self.tsunami_etiqueta,
        )

    def focos(self) -> ParametrosFocos:
        """Criterio para enlazar focos satelitales con incendios oficiales."""
        return ParametrosFocos(
            distancia_km=self.focos_distancia_km,
            antes=timedelta(hours=self.focos_ventana_antes_h),
            despues=timedelta(hours=self.focos_ventana_despues_h),
        )

    def correlacion(self) -> ParametrosCorrelacion:
        return ParametrosCorrelacion(
            ventana_s=self.correlacion_ventana_s,
            distancia_km=self.correlacion_distancia_km,
            delta_magnitud=self.correlacion_delta_magnitud,
            prioridad=self.prioridad_fuentes,
        )

    @classmethod
    def desde_entorno(cls, entorno: Mapping[str, str] | None = None, prefijo: str = PREFIJO,
                      **sobre: Any) -> Config:
        """Valores por defecto, luego variables ``SISMOS_<CAMPO>``, luego ``sobre``.

        Formatos: booleanos ``1/0, true/false, si/no``; tuplas separadas por
        coma (``SISMOS_FUENTES=csn,usgs,ptwc,dmc``, ``SISMOS_REGION_BBOX=-57,-17,-80,-66``; vacío = la regla regional
        aplica en cualquier lugar);
        ``SISMOS_INTERVALOS_S=csn:60,usgs:90``.
        """
        entorno = os.environ if entorno is None else entorno
        tipos = get_type_hints(cls)
        valores: dict[str, Any] = {}
        for f in fields(cls):
            crudo = entorno.get(prefijo + f.name.upper())
            if crudo is None:
                continue
            valores[f.name] = _convertir(f.name, tipos[f.name], crudo.strip())
        return replace(cls(), **{**valores, **sobre})


def _convertir(nombre: str, tipo: Any, crudo: str) -> Any:
    texto = str(tipo)
    try:
        if tipo is bool:
            if crudo.lower() in _VERDADERO:
                return True
            if crudo.lower() in _FALSO:
                return False
            raise ValueError(crudo)
        if tipo is float:
            return float(crudo)
        if tipo is int:
            return int(crudo)
        if nombre == "intervalos_s":
            pares = (p.split(":", 1) for p in crudo.split(",") if p.strip())
            return {k.strip(): float(v) for k, v in pares}
        if "tuple[float" in texto:
            if not crudo:
                return None
            partes = tuple(float(p) for p in crudo.split(","))
            if len(partes) != 4:
                raise ValueError("se esperaban 4 números")
            return partes
        if "tuple[str" in texto:
            return tuple(p.strip() for p in crudo.split(",") if p.strip())
        if "None" in texto and not crudo:
            return None
        return crudo
    except ValueError as e:
        raise ValueError(f"{PREFIJO}{nombre.upper()} inválido ({crudo!r}): {e}") from e
