# Atribución de datos: `comunas.geojson`

**Fuente:** Biblioteca del Congreso Nacional de Chile (BCN), "Mapas vectoriales",
capa "División comunal: polígonos de las comunas de Chile".

- Página oficial: https://www.bcn.cl/siit/mapas_vectoriales
- Archivo original: https://www.bcn.cl/obtienearchivo?id=repositorio/10221/10396/5/comunas_final.zip
  (`comunas_final.zip`, shapefile en EPSG:3857, 346 registros; consultado el 23-nov-2026)

**Condiciones de uso** (texto de la página oficial, citado tal cual):

> Los mapas vectoriales son puestos a disposición en virtud del principio de
> transparencia de la función pública. Las personas o instituciones pueden usar
> libremente esta información, señalando como fuente a la Biblioteca del Congreso
> Nacional de Chile. El material sólo posee carácter referencial, y bajo ninguna
> circunstancia debería ser utilizado para realizar trabajos que requieran
> precisión geodésica.

> Descargo de responsabilidad: Los mapas publicados en este sitio que se refieran
> o relacionen con los límites y fronteras de Chile no comprometen en modo alguno
> al Estado de Chile [...].

No es una licencia Creative Commons formal: es un permiso de uso libre con la
condición de citar la fuente (equivalente en la práctica a una atribución). Este
archivo cumple esa condición; quien redistribuya `comunas.geojson` debe mantener
esta atribución. El resto del repositorio es MIT; estos datos conservan las
condiciones de la BCN.

**Obra derivada** (generada con `scripts/generar_comunas.py`, reproducible):

- simplificación de toda la cobertura con `shapely.coverage_simplify`
  (tolerancia 400 m en EPSG:3857; los bordes compartidos entre comunas se
  simplifican igual en ambos lados);
- reproyección a WGS84 (lon/lat) y redondeo a 4 decimales (~11 m);
- se omiten la "Zona sin demarcar" (Campo de Hielo Sur) y los islotes de menos
  de 2 km² (salvo la parte mayor de cada comuna);
- propiedades reducidas a `comuna`, `region` (nombre canónico de
  `sismos_cl.fuentes.senapred.REGIONES`) y `codigo` (código comunal de 5 dígitos).

Resultado: 345 comunas (la capa de la BCN no incluye la comuna de Antártica).
Los límites son **referenciales y simplificados**: no sirven para decidir con
precisión a qué comuna pertenece un punto a pocos cientos de metros de un límite.
