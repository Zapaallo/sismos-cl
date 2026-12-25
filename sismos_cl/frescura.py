"""Frescura de los datos de una fuente: cuán vieja es su última lectura buena.

Complementa a ``atrasada`` (que mira si la fuente *tuvo éxito* en su último
intento) juzgando la **edad** del último éxito frente a la cadencia esperada
de la fuente (``intervalo_s``). Es puramente consultivo: no lee red ni base,
recibe los valores ya resueltos como argumentos.

El servicio puede fundir ``frescura`` en cada entrada de ``/salud`` (ver
``evaluar_frescura``), sin reemplazar a ``atrasada``: una fuente puede estar
al día en sus intentos y aun así entregar datos viejos, o al revés.

Estados de ``evaluar_frescura``:

- ``sin_datos``: nunca hubo un éxito (``ultimo_ok is None``).
- ``fresca``:   edad <= ``factor_atrasada * intervalo_s``.
- ``atrasada``: edad <= ``factor_vieja * intervalo_s``.
- ``vieja``:    más que eso.

Una edad negativa (``ultimo_ok`` en el futuro, por desfase de reloj) se trata
como 0 y, por tanto, como ``fresca``.
"""

from __future__ import annotations

from datetime import datetime

# Peor a mejor: el peor estado de un conjunto manda en el resumen.
_ORDEN = ("sin_datos", "vieja", "atrasada", "fresca")


def evaluar_frescura(
    ultimo_ok: datetime | None,
    ahora: datetime,
    intervalo_s: float,
    *,
    factor_atrasada: float = 3.0,
    factor_vieja: float = 10.0,
) -> dict:
    """Juzga la frescura del último éxito de una fuente.

    - ``ultimo_ok``: datetime UTC con tz del último éxito, o ``None``.
    - ``ahora``: datetime UTC con tz de referencia.
    - ``intervalo_s``: cadencia esperada de la fuente, en segundos.

    Devuelve ``{"estado", "edad_s", "umbral_atrasada_s", "umbral_vieja_s"}``.
    """
    umbral_atrasada_s = factor_atrasada * intervalo_s
    umbral_vieja_s = factor_vieja * intervalo_s
    base = {"umbral_atrasada_s": umbral_atrasada_s, "umbral_vieja_s": umbral_vieja_s}

    if ultimo_ok is None:
        return {"estado": "sin_datos", "edad_s": None, **base}

    edad_s = max(0.0, (ahora - ultimo_ok).total_seconds())   # desfase de reloj -> 0
    if edad_s <= umbral_atrasada_s:
        estado = "fresca"
    elif edad_s <= umbral_vieja_s:
        estado = "atrasada"
    else:
        estado = "vieja"
    return {"estado": estado, "edad_s": edad_s, **base}


def resumen_frescura(fuentes: dict[str, dict], ahora: datetime) -> dict:
    """Frescura por fuente más el peor estado del conjunto.

    ``fuentes``: ``{nombre: {"ultimo_ok": dt|None, "intervalo_s": float}}``.
    Cada entrada admite además ``factor_atrasada``/``factor_vieja`` opcionales.

    Devuelve ``{"estado": <peor>, "fuentes": {nombre: <evaluar_frescura>}}``.
    Sin fuentes, el estado global es ``sin_datos``.
    """
    por_fuente = {
        nombre: evaluar_frescura(
            datos.get("ultimo_ok"),
            ahora,
            datos["intervalo_s"],
            **{k: datos[k] for k in ("factor_atrasada", "factor_vieja") if k in datos},
        )
        for nombre, datos in fuentes.items()
    }
    peor = min(
        (f["estado"] for f in por_fuente.values()),
        key=_ORDEN.index,
        default="sin_datos",
    )
    return {"estado": peor, "fuentes": por_fuente}
