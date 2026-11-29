"""Prueba en vivo de las fuentes de alertas oficiales. NO se ejecuta en CI.

Hace una consulta real a cada fuente (unas pocas peticiones GET) e imprime un
resumen. Uso:

    python scripts/probar_fuentes.py            # todas
    python scripts/probar_fuentes.py ptwc dmc   # solo algunas

Por omisión PTWC se consulta sin filtro de producto, para ver siempre el
último boletín aunque no sea del Pacífico.
"""

from __future__ import annotations

import logging
import sys
import time
from datetime import timedelta

from sismos_cl.fuentes.airechile import FuenteAireChile
from sismos_cl.fuentes.base import FuenteNoDisponible
from sismos_cl.fuentes.conaf import FuenteCONAF
from sismos_cl.fuentes.dga import FuenteDga
from sismos_cl.fuentes.directemar import FuenteDirectemar
from sismos_cl.fuentes.dmc import FuenteDmc
from sismos_cl.fuentes.emsc import FuenteEMSC
from sismos_cl.fuentes.firms import FuenteFIRMS
from sismos_cl.fuentes.gfz import FuenteGFZ
from sismos_cl.fuentes.ptwc import FuentePtwc
from sismos_cl.fuentes.sec import FuenteSec
from sismos_cl.fuentes.senapred import URL_ALERT_HUB, FuenteSenapred
from sismos_cl.fuentes.senapred_eventos import FuenteSenapredEventos
from sismos_cl.fuentes.senapred_telegram import FuenteSenapredTelegram
from sismos_cl.fuentes.shoa import FuenteShoa

FUENTES = {
    "ptwc": lambda: FuentePtwc(productos=None),
    # API de la web (no documentada; ver aviso en el módulo), ventana de 7 días.
    "senapred": FuenteSenapred,
    "senapred_cap": lambda: FuenteSenapred(url_feed=URL_ALERT_HUB, ventana=timedelta(days=30)),
    "dmc": lambda: FuenteDmc(ventana=timedelta(days=2), max_cap_por_consulta=5),
    "senapred_telegram": FuenteSenapredTelegram,
    "senapred_eventos": FuenteSenapredEventos,
    "shoa": lambda: FuenteShoa(ventana=timedelta(days=7), max_detalles=1),
    # Crecidas (DGA, ArcGIS) y avisos marinos (DIRECTEMAR, texto de la Armada).
    "dga": FuenteDga,
    "directemar": FuenteDirectemar,
    # Calidad del aire (MMA) y cortes de luz (SEC).
    "airechile": FuenteAireChile,
    "sec": FuenteSec,
    # Incendios. FIRMS usa SISMOS_FIRMS_MAP_KEY si existe; si no, los archivos sin clave.
    "conaf": FuenteCONAF,
    "firms": FuenteFIRMS,
    # Sismos (reportes): EMSC FDSN y GFZ GEOFON, rectángulo de Chile.
    "emsc": FuenteEMSC,
    "gfz": FuenteGFZ,
}


def main(nombres: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="  [%(levelname)s] %(name)s: %(message)s")
    fallas = 0
    for nombre in nombres or list(FUENTES):
        fuente = FUENTES[nombre]()
        print(f"\n== {nombre}")
        t0 = time.monotonic()
        try:
            r = fuente.consultar()
        except FuenteNoDisponible as e:
            fallas += 1
            print(f"  NO DISPONIBLE: {e}")
            continue
        print(f"  {len(r.alertas)} alerta(s) en {time.monotonic() - t0:.1f} s (sin_cambios={r.sin_cambios})")
        if nombre == "senapred":
            r.alertas.sort(key=lambda x: x.emitida, reverse=True)
            print(f"  eventos: {sorted({a.extra.get('evento') for a in r.alertas})}")
        for a in r.alertas[:10]:
            areas = ", ".join(x.descripcion or "/".join(x.regiones) for x in a.areas[:3])
            print(f"  - {a.emitida:%Y-%m-%d %H:%M}Z [{a.estado.value}/{a.nivel}] {a.titulo[:90]}")
            print(f"      id={a.identificador} areas={areas[:100]!r}")
            if "fecha_hora_original" in a.extra:
                print(f"      fechaHora={a.extra['fecha_hora_original']!r} creada={a.extra.get('creada')} "
                      f"evento={a.extra.get('evento')} tipo={a.tipo.value} amenaza={a.extra.get('amenaza')!r}")
                print(f"      metaData: claves={a.extra.get('claves_metadata')}")
            if "afecta_chile" in a.extra:
                print(f"      producto={a.extra.get('producto')} afecta_chile={a.extra['afecta_chile']}")
        if r.reportes:
            print(f"  {len(r.reportes)} reporte(s) de sismo")
        for s in sorted(r.reportes, key=lambda x: x.hora, reverse=True)[:10]:
            print(f"  - {s.hora:%Y-%m-%d %H:%M:%S}Z M{s.magnitud} {s.tipo_magnitud or ''} "
                  f"autoridad={s.autoridad} revisado={s.revisado} {s.lugar or ''}")
    return 1 if fallas == len(nombres or FUENTES) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
