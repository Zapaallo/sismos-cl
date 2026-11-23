"""Genera ``sismos_cl/datos/comunas.geojson`` desde los mapas vectoriales de la BCN.

Fuente: Biblioteca del Congreso Nacional de Chile (BCN), "Mapas vectoriales",
capa "División comunal: polígonos de las comunas de Chile"
(https://www.bcn.cl/siit/mapas_vectoriales). Condiciones de uso de la página:
"Las personas o instituciones pueden usar libremente esta información,
señalando como fuente a la Biblioteca del Congreso Nacional de Chile. El
material sólo posee carácter referencial". Ver ``sismos_cl/datos/ATRIBUCION.md``.

Dependencias SOLO para este script (no las usa la librería):

    pip install pyshp shapely      # shapely >= 2.1 (coverage_simplify)

Uso:

    python scripts/generar_comunas.py                    # descarga el zip oficial
    python scripts/generar_comunas.py --zip comunas.zip  # usa un zip ya descargado
    python scripts/generar_comunas.py --tolerancia 250   # metros (Web Mercator)
    python scripts/generar_comunas.py --area-minima 0.5  # km²: islotes menores se omiten

Proceso: lee el shapefile (EPSG:3857, Web Mercator), simplifica toda la
cobertura a la vez con ``shapely.coverage_simplify`` (Douglas-Peucker/
Visvalingam sobre los bordes compartidos, así dos comunas vecinas conservan
el mismo borde y no aparecen huecos ni traslapes), pasa a lon/lat WGS84 con la
fórmula inversa de Mercator esférico y redondea a ``--decimales``. Se omite la
"Zona sin demarcar" (código 0) y los islotes de menos de ``--area-minima``
km² (salvo la parte mayor de cada comuna). Salida determinista (ordenada por código).
"""

from __future__ import annotations

import argparse
import io
import json
import math
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

URL_OFICIAL = "https://www.bcn.cl/obtienearchivo?id=repositorio/10221/10396/5/comunas_final.zip"
SALIDA = Path(__file__).resolve().parent.parent / "sismos_cl" / "datos" / "comunas.geojson"

# codregion de la BCN -> nombre canónico (igual a REGIONES de sismos_cl/fuentes/senapred.py).
REGION_POR_CODIGO = {
    1: "Tarapacá", 2: "Antofagasta", 3: "Atacama", 4: "Coquimbo", 5: "Valparaíso",
    6: "O'Higgins", 7: "Maule", 8: "Biobío", 9: "La Araucanía", 10: "Los Lagos",
    11: "Aysén", 12: "Magallanes", 13: "Metropolitana", 14: "Los Ríos",
    15: "Arica y Parinacota", 16: "Ñuble",
}
_R = 6378137.0


def _a_lonlat(x: float, y: float, decimales: int) -> list[float]:
    lon = math.degrees(x / _R)
    lat = math.degrees(2 * math.atan(math.exp(y / _R)) - math.pi / 2)
    return [round(lon, decimales), round(lat, decimales)]


def _anillo(coords, decimales: int) -> list[list[float]]:
    salida: list[list[float]] = []
    for x, y in coords:
        p = _a_lonlat(x, y, decimales)
        if not salida or salida[-1] != p:
            salida.append(p)
    if salida and salida[0] != salida[-1]:
        salida.append(salida[0])
    return salida


def _area_km2(pol) -> float:
    """Área real aproximada de un polígono en Web Mercator (escala 1/cos² de la latitud)."""
    lat = math.radians(_a_lonlat(0.0, pol.centroid.y, 6)[1])
    return pol.area * math.cos(lat) ** 2 / 1e6


def _poligonos(geom, decimales: int, area_minima_km2: float) -> list[list[list[list[float]]]]:
    partes = [p for p in (list(geom.geoms) if geom.geom_type == "MultiPolygon" else [geom]) if not p.is_empty]
    mayor = max(partes, key=lambda p: p.area, default=None)
    salida = []
    for pol in partes:
        # Islotes muy pequeños: pesan mucho (archipiélagos del sur) y no aportan; la parte mayor siempre queda.
        if pol is not mayor and _area_km2(pol) < area_minima_km2:
            continue
        ext = _anillo(pol.exterior.coords, decimales)
        if len(ext) < 4:
            continue
        huecos = [h for h in (_anillo(i.coords, decimales) for i in pol.interiors) if len(h) >= 4]
        salida.append([ext, *huecos])
    return salida


def _leer_zip(ruta: str | None) -> bytes:
    if ruta:
        return Path(ruta).read_bytes()
    print(f"Descargando {URL_OFICIAL} ...", file=sys.stderr)
    req = urllib.request.Request(URL_OFICIAL, headers={"User-Agent": "sismos-cl/generar_comunas"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read()


def main(argv: list[str] | None = None) -> int:
    import shapefile  # pyshp
    import shapely
    from shapely.geometry import shape

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--zip", help="zip comunas_final.zip ya descargado (si no, se descarga)")
    ap.add_argument("--tolerancia", type=float, default=400.0, help="tolerancia de simplificación, m (EPSG:3857)")
    ap.add_argument("--decimales", type=int, default=4)
    ap.add_argument("--area-minima", type=float, default=2.0,
                    help="km²: se omiten islotes menores (salvo la parte mayor)")
    ap.add_argument("--salida", type=Path, default=SALIDA)
    args = ap.parse_args(argv)

    datos = _leer_zip(args.zip)
    with tempfile.TemporaryDirectory() as tmp:
        zipfile.ZipFile(io.BytesIO(datos)).extractall(tmp)
        shp = next(Path(tmp).rglob("*.shp"))
        lector = shapefile.Reader(str(shp), encoding="utf-8")
        filas = [(rec.as_dict(), shape(s.__geo_interface__)) for rec, s in zip(lector.records(), lector.shapes(),
                                                                                strict=True)]
        lector.close()

    filas = [(r, g if g.is_valid else shapely.make_valid(g)) for r, g in filas if int(r["cod_comuna"]) != 0]
    filas.sort(key=lambda x: int(x[0]["cod_comuna"]))
    simplificadas = shapely.coverage_simplify([g for _, g in filas], tolerance=args.tolerancia)

    features = []
    for (rec, _), geom in zip(filas, simplificadas, strict=True):
        if geom.geom_type == "GeometryCollection":
            geom = shapely.MultiPolygon([g for g in geom.geoms if g.geom_type == "Polygon"])
        pols = _poligonos(geom, args.decimales, args.area_minima)
        if not pols:
            print(f"aviso: {rec['Comuna']} quedó sin geometría", file=sys.stderr)
            continue
        features.append({
            "type": "Feature",
            "properties": {
                "comuna": rec["Comuna"].strip(),
                "region": REGION_POR_CODIGO[int(rec["codregion"])],
                "codigo": f"{int(rec['cod_comuna']):05d}",
            },
            "geometry": {"type": "MultiPolygon", "coordinates": pols},
        })

    doc = {
        "type": "FeatureCollection",
        "fuente": "Biblioteca del Congreso Nacional de Chile (BCN), Mapas vectoriales, División comunal",
        "url": "https://www.bcn.cl/siit/mapas_vectoriales",
        "simplificacion": {"tolerancia_m_epsg3857": args.tolerancia, "decimales": args.decimales,
                           "area_minima_km2": args.area_minima},
        "features": features,
    }
    args.salida.parent.mkdir(parents=True, exist_ok=True)
    texto = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    args.salida.write_text(texto + "\n", encoding="utf-8")
    vertices = sum(len(a) for f in features for p in f["geometry"]["coordinates"] for a in p)
    print(f"{len(features)} comunas, {vertices} vértices, {len(texto.encode()) / 1e6:.2f} MB -> {args.salida}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
