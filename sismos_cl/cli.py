"""Línea de comandos: ``python -m sismos_cl`` o ``sismos-cl``.

Subcomandos:

- ``servir``: levanta el servicio HTTP (requiere el extra ``servicio``).
- ``consultar``: una pasada del motor y muestra los eventos (y avisos) recientes.
- ``probar-fuentes``: consulta cada fuente una vez y muestra si responde.

La configuración sale de las variables ``SISMOS_*`` (ver ``Config`` y
``sismos_cl.servicio.ajustes``).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sismos_cl import __version__
from sismos_cl.config import Config
from sismos_cl.servicio.redaccion import redactar

ZONA_CHILE = ZoneInfo("America/Santiago")


def _fabricas_fuentes() -> dict[str, Callable[[], object]]:
    """Fuentes conocidas, importadas solo al usarlas."""
    def fabrica(modulo: str, clase: str) -> Callable[[], object]:
        def crear():
            import importlib
            return getattr(importlib.import_module(f"sismos_cl.fuentes.{modulo}"), clase)()
        return crear

    return {
        "csn": fabrica("csn", "FuenteCSN"),
        "usgs": fabrica("usgs", "FuenteUSGS"),
        "ptwc": fabrica("ptwc", "FuentePtwc"),
        "senapred": fabrica("senapred", "FuenteSenapred"),
        "dmc": fabrica("dmc", "FuenteDmc"),
        "shoa": fabrica("shoa", "FuenteShoa"),
        "conaf": fabrica("conaf", "FuenteCONAF"),
        "firms": fabrica("firms", "FuenteFIRMS"),
    }


def _hora_local(texto_o_hora) -> str:
    from sismos_cl.almacen import desde_iso
    hora = desde_iso(texto_o_hora) if isinstance(texto_o_hora, str) else texto_o_hora
    return hora.astimezone(ZONA_CHILE).strftime("%Y-%m-%d %H:%M:%S") if hora else "?"


def _config(args) -> Config:
    sobre = {"ruta_db": args.db} if getattr(args, "db", None) else {}
    return Config.desde_entorno(**sobre)


# --- servir --------------------------------------------------------------------

class FiltroAcceso(logging.Filter):
    """Redacta el log de acceso de uvicorn (``GET /stream?token=...``)."""

    def filter(self, record: logging.LogRecord) -> bool:
        from sismos_cl.servicio.redaccion import redactar
        if isinstance(record.args, tuple):
            record.args = tuple(redactar(a, largo_max=None) if isinstance(a, str) else a for a in record.args)
        return True


def _puerto(texto: str) -> int:
    try:
        puerto = int(texto)
    except ValueError:
        raise ValueError(f"puerto inválido: {texto!r}") from None
    if not 0 < puerto < 65536:
        raise ValueError(f"puerto fuera de rango: {puerto}")
    return puerto


def cmd_servir(args) -> int:
    try:
        import uvicorn

        from sismos_cl.servicio.app import crear_app
    except ImportError:
        print('Falta el extra "servicio": pip install "sismos-cl[servicio]"', file=sys.stderr)
        return 2
    from sismos_cl.servicio.ajustes import AjustesServicio

    config = _config(args)
    ajustes = AjustesServicio.desde_entorno()
    if not ajustes.token:
        logging.getLogger("sismos_cl").warning(
            "sismos: SISMOS_TOKEN no definido: lectura abierta y POST deshabilitado")
    puerto = _puerto(args.port if args.port is not None else os.environ.get("SISMOS_PORT", "8000"))
    app = crear_app(config, ajustes=ajustes)

    class Servidor(uvicorn.Server):
        """Al recibir la señal de apagado, cierra primero los streams SSE (si no,
        uvicorn espera a que terminen y el apagado agota su plazo)."""

        def handle_exit(self, sig, frame) -> None:
            app.state.difusor.cerrar_desde_hilo()
            super().handle_exit(sig, frame)

    logging.getLogger("uvicorn.access").addFilter(FiltroAcceso())
    servidor = Servidor(uvicorn.Config(
        app, host=args.host, port=puerto, log_level=args.log_level, proxy_headers=True,
        forwarded_allow_ips=os.environ.get("SISMOS_PROXIES", "127.0.0.1"), timeout_graceful_shutdown=5))
    servidor.run()
    return 0


# --- consultar -----------------------------------------------------------------

def cmd_consultar(args) -> int:
    from sismos_cl.almacen import Almacen
    from sismos_cl.motor import Motor

    puntos: Sequence = ()
    ruta_puntos = args.puntos or os.environ.get("SISMOS_PUNTOS")
    if ruta_puntos:
        from sismos_cl.servicio.puntos import cargar_puntos
        puntos = cargar_puntos(ruta_puntos)

    temporal = None
    if not args.db:
        temporal = tempfile.TemporaryDirectory(prefix="sismos-")
        args.db = os.path.join(temporal.name, "sismos.db")
    try:
        config = _config(args)
        motor = Motor(Almacen(config.ruta_db), puntos=puntos, config=config)
        resultado = motor.paso()
        for nombre, error in resultado.fallidas.items():
            print(f"! {nombre}: {redactar(error)}", file=sys.stderr)
        ahora = datetime.now(timezone.utc)
        eventos = [e for e in motor.almacen.eventos(ahora - timedelta(hours=args.horas))
                   if e["magnitud_maxima"] >= args.min_magnitud]
        print(f"{len(eventos)} evento(s) en las últimas {args.horas:g} h "
              f"(fuentes: {', '.join(resultado.consultadas) or 'ninguna'}; hora de Chile)")
        for e in eventos:
            prof = f"{e['profundidad_km']:.0f} km" if e["profundidad_km"] is not None else "? km"
            print(f"  {_hora_local(e['hora'])}  M{e['magnitud']:.1f} (máx {e['magnitud_maxima']:.1f})  "
                  f"{prof:>7}  {e['lugar'] or ''}  [{','.join(e['fuentes'])}]")
        for a in resultado.avisos:
            print(f"AVISO {a['tipo']} {a['regla']} M{a['magnitud']:.1f} {a['lugar'] or ''}: "
                  + ", ".join(f"{x['nombre']} {x['distancia_hipocentral_km']} km" for x in a["afectados"]))
        for a in resultado.alertas:
            print(f"ALERTA {a['fuente']} [{a['estado']}/{a['nivel']}] {a['titulo']}")
        return 1 if resultado.consultadas and len(resultado.fallidas) == len(resultado.consultadas) else 0
    finally:
        if temporal is not None:
            temporal.cleanup()


# --- probar-fuentes --------------------------------------------------------------

def cmd_probar_fuentes(args) -> int:
    from sismos_cl.fuentes.base import FuenteNoDisponible

    fabricas = _fabricas_fuentes()
    nombres = args.fuentes or list(fabricas)
    desconocidas = [n for n in nombres if n not in fabricas]
    if desconocidas:
        print(f"fuentes desconocidas: {', '.join(desconocidas)} (hay: {', '.join(fabricas)})", file=sys.stderr)
        return 2
    fallas = 0
    for nombre in nombres:
        t0 = time.monotonic()
        try:
            fuente = fabricas[nombre]()
            r = fuente.consultar(None)
        except (FuenteNoDisponible, ImportError, OSError, ValueError) as e:
            fallas += 1
            print(f"{nombre:<9} NO DISPONIBLE ({time.monotonic() - t0:.1f} s): {redactar(str(e))}")
            continue
        print(f"{nombre:<9} ok en {time.monotonic() - t0:.1f} s: {len(r.reportes)} reporte(s), "
              f"{len(r.alertas)} alerta(s)")
        if args.detalle:
            for rep in sorted(r.reportes, key=lambda x: x.hora, reverse=True)[:5]:
                print(f"    {_hora_local(rep.hora)}  M{rep.magnitud:.1f}  {rep.lugar or ''}")
            for a in r.alertas[:5]:
                print(f"    {_hora_local(a.emitida)}  [{a.estado.value}/{a.nivel}] {a.titulo[:90]}")
    return 1 if fallas == len(nombres) else 0


# --- main ----------------------------------------------------------------------

def crear_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sismos-cl", description="Sismos, tsunamis y alertas de Chile.")
    p.add_argument("--version", action="version", version=f"sismos-cl {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="registro detallado")
    sub = p.add_subparsers(dest="comando", required=True)

    s = sub.add_parser("servir", help="levanta el servicio HTTP (API, SSE, webhooks)")
    s.add_argument("--host", default=os.environ.get("SISMOS_HOST", "127.0.0.1"))
    s.add_argument("--port", help="puerto (por defecto SISMOS_PORT o 8000)")
    s.add_argument("--db", help="ruta de la base SQLite (por defecto SISMOS_RUTA_DB)")
    s.add_argument("--log-level", default="info", choices=["critical", "error", "warning", "info", "debug"])
    s.set_defaults(funcion=cmd_servir)

    c = sub.add_parser("consultar", help="una pasada del motor; muestra los eventos recientes")
    c.add_argument("--horas", type=float, default=24)
    c.add_argument("--min-magnitud", type=float, default=0)
    c.add_argument("--db", help="base SQLite (por defecto, una temporal que se borra al terminar)")
    c.add_argument("--puntos", help="archivo JSON/CSV de puntos de interés (o SISMOS_PUNTOS)")
    c.set_defaults(funcion=cmd_consultar)

    f = sub.add_parser("probar-fuentes", help="consulta cada fuente una vez (hace peticiones reales)")
    f.add_argument("fuentes", nargs="*", help="nombres; por defecto todas")
    f.add_argument("--detalle", action="store_true", help="muestra los primeros elementos de cada fuente")
    f.set_defaults(funcion=cmd_probar_fuentes)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = crear_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        return args.funcion(args)
    except (ValueError, OSError) as e:   # configuración inválida (SISMOS_*), archivo de puntos, etc.
        print(f"error: {redactar(str(e))}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
