"""Ciclo diario (plan FASE 2.4.2): 02:00 CR descarga+delta+senales+cola, gold y gates.

Horario: una sola corrida al dia a las 02:00 hora CR, de domingo a viernes
(horario muerto: nadie usa el sistema y el CPU queda libre el resto del dia).
El ZIP que procesa es el que la fuente publico ayer a las 08:00.

Pasos: TC del dia -> vigilar reescritura -> (extractor + recarga + silver si hubo
cambios) -> consolidar PENDIENTES -> senales -> cola -> gold (derivadas) -> tests.

Cada paso se registra en corrida_paso (estado, detalle, filas, duracion) para
auditar y afinar: todo queda trazado, no solo en stdout.
"""
import logging
import os
import subprocess
import sys
import time
from datetime import datetime

from django.utils import timezone

from . import autocorregir, control, resultado, senales, sellos, vigilancia
from .models import CorridaPaso, Senal

logger = logging.getLogger(__name__)

# Tope duro del extractor. Un extractor normal tarda ~9 min por anio con
# --months; 60 min da 6x de margen. Sin este tope, un extractor trabado deja la
# corrida EN_CURSO para siempre: el 28/10 y el 30/10 se colgaron dentro de
# extractor_2026_09,10 y nadie lo noto hasta la corrida del dia siguiente.
EXTRACTOR_TIMEOUT_S = int(os.environ.get("SICOP_EXTRACTOR_TIMEOUT_S", "3600"))


def _corrida_id(prefix="diario"):
    return f"{prefix}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"


def _registrar_paso(corrida, paso, estado, detalle, filas=None, duracion_ms=None):
    """Registra un paso del pipeline en corrida_paso (append-only)."""
    try:
        CorridaPaso.objects.create(
            corrida=corrida, paso=paso, estado=estado,
            detalle=str(detalle)[:3000], filas=filas, duracion_ms=duracion_ms,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("no pude registrar paso %s: %s", paso, e)


def _paso(corrida, paso, fn, detalle_ok=None, detalle_err=None):
    """Ejecuta fn, mide duracion y registra el paso OK/ERROR."""
    t0 = time.time()
    try:
        res = fn()
        ms = int((time.time() - t0) * 1000)
        _registrar_paso(corrida, paso, "OK",
                        detalle_ok(res) if detalle_ok else res,
                        duracion_ms=ms)
        return res
    except Exception as e:  # noqa: BLE001
        ms = int((time.time() - t0) * 1000)
        _registrar_paso(corrida, paso, "ERROR",
                        detalle_err(e) if detalle_err else str(e),
                        duracion_ms=ms)
        print(f"  paso {paso} ERROR (no bloquea el ciclo): {e}", flush=True)
        return None


def _run(cmd, cwd):
    """Corre un subprocess con tope duro de tiempo.

    subprocess.run(timeout=...) mata el hijo y relanza TimeoutExpired, que _paso
    registra como ERROR del paso. Sin timeout el proceso puede quedar vivo horas
    y la corrida EN_CURSO sin avisar (el watchdog tambien es un paso del ciclo,
    asi que no puede rescatar a la corrida que lo contiene).
    """
    try:
        r = subprocess.run(cmd, cwd=cwd, timeout=EXTRACTOR_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        print(f"  subprocess TIMEOUT {EXTRACTOR_TIMEOUT_S}s: {' '.join(cmd)}",
              flush=True)
        raise
    if r.returncode != 0:
        print(f"  subprocess ERROR {r.returncode}: {' '.join(cmd)}", flush=True)
    return r.returncode


def _cola_priorizada(corrida, max_n=20):
    orden = {"alta": 0, "media": 1, "baja": 2}
    q = list(Senal.objects.filter(corrida=corrida, estado="DETECTADA")
             .order_by("prioridad", "-fecha")[:max_n])
    print(f"cola priorizada: {len(q)} senales", flush=True)
    return q


def ciclo_diario(corrida=None, reprocesar=True, gold=True):
    """Un dia del ciclo. Devuelve el resumen."""
    from django.conf import settings
    from sicop.derivadas import run as run_derivadas

    corrida = corrida or _corrida_id()
    control.registrar_corrida(corrida, "ciclo_diario", notas="FASE 2")
    print(f"== ciclo diario {corrida} ==", flush=True)

    # Sello de codigo+config al arrancar (skill §12.5): si un agente edita el
    # extractor o la configuracion a mitad de corrida, el merge se rechaza.
    sello = _paso(corrida, "sello", lambda: sellos.sellar(corrida),
                  detalle_ok=lambda s: f"{len(s)} artefactos sellados") or {}

    # 0) TC del dia: consultar UNA vez, guardar en ctl_bccr_tc
    def _tc():
        from sicop import bccr
        return bccr.guardar_tc_del_dia(corrida=corrida)
    _paso(corrida, "tc_dia", _tc,
          detalle_ok=lambda d: f"TC {d.get('tc_bccr_compra')} ({d.get('fuente')})")

    # 1) vigilancia de reescritura
    cambios = _paso(corrida, "vigilancia", lambda: vigilancia.revisar_reescritura(corrida=corrida),
                    detalle_ok=lambda c: f"meses revisados; cambios={c}")
    recargados = []
    sello_roto = False  # codigo/config cambio a mitad de corrida (skill §12.5)
    if cambios and reprocesar:
        from collections import defaultdict

        from sicop import bronze, loader, silver

        extractor = os.path.join(settings.SICOP_SCRIPTS_DIR, "harness_actualizado", "sicop_loop.py")
        out = settings.SICOP_RECOVERY_DIR
        # Agrupar los meses cambiados por anio y reemplazar SOLO esos meses con
        # --replace: re-descarga el zip reescrito y reprocesa ese mes. Antes se
        # corria --year <anio> --force, que reconstruia los 12 meses aunque solo
        # uno hubiera cambiado (4-6 h, ~38% CPU).
        por_anio = defaultdict(list)
        for m in cambios:
            senales.emitir_cambio_fuente(corrida, m)
            por_anio[m[:4]].append(m[4:])
        anios_ok = set()  # anios cuyo extractor termino bien (rc=0)
        for y, mms in sorted(por_anio.items()):
            meses_arg = ",".join(sorted(set(mms)))
            # sembrar la base COMPLETA del anio en recuperacion: si no, el
            # --replace quita el mes de una copia parcial y el guard de recarga
            # rechaza el archivo -> el mes re-extraido nunca llega a silver.
            _paso(corrida, f"sembrar_{y}",
                  lambda y=y: loader.sembrar_recuperacion(
                      out, settings.SICOP_DATA_DIR, y),
                  detalle_ok=lambda s: f"{len(s)} CSV anuales sembrados")
            rc = _paso(corrida, f"extractor_{y}_{meses_arg}",
                       lambda y=y, meses_arg=meses_arg: _run(
                           [sys.executable, extractor, "--year", y, "--pesados",
                            "--months", meses_arg, "--replace", "--no-vigilancia",
                            "--out", out, "--base", settings.SICOP_DATA_DIR],
                           cwd=os.path.dirname(extractor)),
                       detalle_ok=lambda r, y=y, meses_arg=meses_arg:
                           f"anio {y} meses {meses_arg} re-extraidos rc={r}",
                       detalle_err=lambda e, y=y: f"extractor {y}: {e}")
            # rc != 0 o None (timeout/excepcion) = el anio NO se reproceso: si se
            # recargara, silver quedaria con el mes viejo y la senal de
            # reescritura se marcaria ATENDIDA sin haber ingerido el dato nuevo.
            if rc == 0:
                anios_ok.add(y)
            else:
                print(f"  extractor {y} no re-extrajo (rc={rc}): "
                      f"se omite recarga/bronce de {sorted(m for m in cambios if m[:4] == y)}",
                      flush=True)
        # Cuarentena del extractor -> base (antes quedaba solo en disco).
        qdir = os.path.join(out, "_cuarentena")
        _paso(corrida, "cuarentena",
              lambda: control.registrar_cuarentena_desde_archivo(corrida, qdir),
              detalle_ok=lambda n: f"{n} filas crudas en ctl_cuarentena")

        # Verificacion del sello (skill §12.5): el codigo/config que arranco es
        # el que termina. Si cambio algo a mitad de camino, no se publica mezcla.
        diffs = sellos.comparar(sello, sellos.sello_actual())
        sello_roto = bool(diffs)
        _registrar_paso(corrida, "sello_verificacion",
                        "ERROR" if sello_roto else "OK",
                        ("cambio a mitad de corrida: "
                         + "; ".join(f"{k} {a}->{b}" for k, a, b in diffs[:5]))
                        if sello_roto else f"{len(sello)} artefactos sin cambios")
        if sello_roto:
            print("  sello ROTO: se omite la recarga para no publicar una mezcla",
                  flush=True)

        # recargar a Postgres el/los anio(s) afectado(s)
        for y in ([] if sello_roto else sorted(anios_ok)):
            def _recargar(y=y):
                return loader.recargar_anio_afectado(
                    out, settings.SICOP_DATA_DIR, y, corrida=corrida,
                    sello_esperado=sello)
            r = _paso(corrida, f"recarga_{y}", _recargar,
                      detalle_ok=lambda rr: f"copiados={rr.get('copiados')}",
                      detalle_err=lambda e: f"recarga {y}: {e}")
            if r:
                recargados.append(r)
        # bronze + atender senal + silver: SOLO si el sello no se rompio y el
        # anio se re-extrajo (si no, el mes no se reproceso y marcarlo ATENDIDO
        # ocultaria la reescritura).
        if not sello_roto and anios_ok:
            # bronze: nuevo snapshot inmutable SOLO de los meses cambiados (append-only)
            def _broncear():
                total = 0
                for y in sorted(anios_ok):
                    meses_cambio = {m for m in cambios if m[:4] == y}
                    for setn in bronze.BRONZE_SETS:
                        p = os.path.join(out, f"{setn}_{y}.csv")
                        if os.path.exists(p) and os.path.getsize(p) > 1000:
                            total += bronze.construir(setn, p, corrida, meses=meses_cambio)
                return total
            meses_ok = sorted(m for m in cambios if m[:4] in anios_ok)
            _paso(corrida, "broncear", _broncear,
                  detalle_ok=lambda t: f"+{t} filas (meses {meses_ok})")
            # el mes ya se reproceso (recarga+bronce): la senal de reescritura queda ATENDIDA
            for m in cambios:
                if m[:4] in anios_ok:
                    senales.atender_cambio_fuente(m, corrida)
            if any(r.get("copiados") for r in recargados):
                _paso(corrida, "silver",
                      lambda: silver.build_all(corrida),
                      detalle_ok=lambda _: "6 hechos reconstruidos (fact_*)")

    # 2) consolidar PENDIENTES de resultado_decision
    _paso(corrida, "consolidar", lambda: resultado.consolidar_resultados(corrida),
          detalle_ok=lambda _: "decisiones consolidadas")

    # 3) senales del dia
    n = _paso(corrida, "senales", lambda: senales.generar_senales(corrida),
              detalle_ok=lambda x: f"{x} senales")

    # 4) cola priorizada
    _paso(corrida, "cola", lambda: _cola_priorizada(corrida),
          detalle_ok=lambda q: f"{len(q)} senales en cola")

    # 5) gold + gates
    if gold:
        _paso(corrida, "gold", lambda: run_derivadas(None),
              detalle_ok=lambda _: "derivadas (gold) recalculadas")
        # tras un gold largo (5-10 min) la conexion Django puede quedar con un
        # cursor server-side heredado que muere en el gate de tests ("cursor
        # _django_curs_... does not exist"). Cerrar para que tests abran conexion
        # fresca (cursores server-side de silver/derivadas NO se tocan).
        try:
            from django.db import connection
            connection.close()
        except Exception:  # noqa: BLE001
            pass
        # INTEGRIDAD: derivadas.run() no retorna nada (None tambien en exito),
        # asi que el exito se lee del paso registrado en corrida_paso, NO del
        # retorno de _paso. Si el paso gold quedo ERROR, NO servimos tests/capas
        # como si el dato fuera nuevo -> corrida BLOQUEADO y autocorregir re-corre.
        gold_ok = CorridaPaso.objects.filter(
            corrida=corrida, paso="gold", estado="OK").exists()
        if not gold_ok:
            fallidos = ["gold: derivadas no recalcularon (paso ERROR)"]
            ok = []
        else:
            res_tests = _paso(corrida, "tests",
                              lambda: control.run_tests(corrida),
                              detalle_ok=lambda r: f"{len(r[0])} PASS / {len(r[1])} FAIL")
            # robustez: _paso devuelve None si el paso lanzo excepcion; tratar
            # como fallo de tests (no crashear el ciclo con TypeError).
            if res_tests is None:
                ok, failed = [], ["tests: paso fallo (excepcion interna)"]
            else:
                ok, failed = res_tests
            fallidos = (failed or [])
        control.cerrar_corrida(corrida,
                               "BLOQUEADO" if (fallidos or sello_roto) else "PUBLICADO",
                               notas=(f"senales={n}; tests={len(fallidos)} fallidos; "
                                      f"{control.resumen_resultados(corrida).get(control.NO_EVALUADO, 0)} no evaluados"
                                      + ("; SELLO ROTO (mezcla rechazada)" if sello_roto else "")))
        # 5b) CAPAS DERIVADAS: SOLO si el gold + gate pasaron (el dato que se
        # sirve es el nuevo). Si gold/tests fallaron la corrida queda BLOQUEADO
        # y autocorregir re-corre gold+tests; las capas se sincronizan entonces.
        if not fallidos and not sello_roto:
            from sicop.sync_capas import sync_capas as run_sync_capas

            _paso(corrida, "capas", lambda: run_sync_capas(corrida=f"{corrida}-capas"),
                  detalle_ok=lambda r: f"{len(r['pasos'])} pasos; "
                                       f"{sum(1 for p in r['pasos'] if p['estado']=='OK')} OK")
    else:
        control.cerrar_corrida(corrida, "BLOQUEADO" if sello_roto else "OK",
                               notas=f"senales={n}"
                                     + ("; SELLO ROTO (mezcla rechazada)" if sello_roto else ""))

    # 6) AUTOCORREGIR: el cron detecta FAIL/BLOQUEADO/EN_CURSO colgadas y las
    # corrige dejando log (solo re-corre gold+tests una vez, boundado 6h).
    _paso(corrida, "autocorregir", lambda: autocorregir.corregir(),
          detalle_ok=lambda a: "; ".join(a))
    print(f"== fin ciclo {corrida} ==", flush=True)
    return {"corrida": corrida, "senales": n, "cambios": cambios}
