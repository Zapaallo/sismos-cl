"""Fuente SHOA / SNAM (Sistema Nacional de Alarma de Maremotos): **pendiente**.

El SHOA es la autoridad que declara el estado de amenaza de tsunami en Chile
(Informativo, Precaución, Alerta, Alarma, Cancelación), por zona del
territorio. Revisado el 22-nov-2026:

- ``https://www.shoa.cl`` y ``https://www.snamchile.cl`` responden
  ``403 Forbidden`` (balanceador AWS) a clientes automatizados desde fuera
  de Chile, incluso para ``robots.txt``. No se intentó eludirlo.
- No se encontró ningún canal legible por máquina documentado (CAP, RSS,
  JSON). Los boletines se difunden como texto/imagen en la web, por redes
  sociales y a SENAPRED, que es quien ordena la evacuación.
- SHOA no figura como autoridad con feed en el WMO Alert Hub.

Mientras no exista un canal autorizado, esta fuente siempre lanza
``FuenteNoDisponible``. Para la amenaza de tsunami usar ``ptwc`` (antecedente
temprano internacional) y ``senapred`` (evacuación). Ver
docs/FUENTES_ALERTAS.md, con un borrador de solicitud al SHOA.
"""

from __future__ import annotations

from datetime import datetime

from sismos_cl.fuentes.base import Fuente, FuenteNoDisponible, Resultado
from sismos_cl.transporte import Cliente

FUENTE = "shoa"
ATRIBUCION = "Servicio Hidrográfico y Oceanográfico de la Armada de Chile (SHOA)"
URL_SNAM = "https://www.snamchile.cl"

# Estados oficiales del SNAM, de menor a mayor, más la cancelación.
ESTADOS = ("informativo", "precaucion", "alerta", "alarma", "cancelacion")

MOTIVO = (
    "SHOA/SNAM no publica un canal legible por máquina (CAP/RSS/JSON) y sus "
    "sitios rechazan clientes automatizados (HTTP 403). Fuente deshabilitada "
    "hasta contar con un canal autorizado; ver docs/FUENTES_ALERTAS.md."
)


class FuenteShoa(Fuente):
    nombre = FUENTE
    atribucion = ATRIBUCION
    intervalo_s = 300.0

    def __init__(self, cliente: Cliente | None = None, **_opciones):
        # Misma firma que las demás fuentes, para instanciarlas de forma uniforme.
        self.cliente = cliente

    def consultar(self, desde: datetime | None = None) -> Resultado:
        raise FuenteNoDisponible(MOTIVO)
