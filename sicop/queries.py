"""Consultas de negocio SICOP compartidas entre la API y el MCP."""
from decimal import Decimal
from datetime import date, datetime, timedelta

from django.db.models import Count, Q, Sum

from .models import (
    SicopAdjudicaciones,
    SicopEvaluacionOfertas,
    SicopInvitaciones,
    GoldCarteraProveedor,
    GoldDesempenoProveedor,
    GoldDesempenoPorFamilia,
    GoldCatalogoProductos,
    GoldCompetenciaPorLinea,
    GoldExpedienteTrazabilidad,
    GoldCartelesObjetados,
    GoldRepresentanteEmpresas,
    GoldRepresentanteCompetencia,
    GoldExcepcionesPorAdjudicatario,
    GoldSancionesProveedores,
    GoldPrecioPorInstitucion,
)

# Nombres de mes/dia normalizados (sin acentos: f_norm_py los deja asi).
# Viven arriba porque los usa tanto el parser de fechas de la agenda como el
# clasificador de intenciones.
_MESES_FECHA = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "setiembre": 9, "septiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}
_DIAS_SEMANA = {"lunes": 0, "martes": 1, "miercoles": 2, "jueves": 3,
                "viernes": 4, "sabado": 5, "domingo": 6}


def to_plain(value):
    """Convierte tipos Django/Decimal/date a JSON-serializable."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "_meta") and not isinstance(value, dict):
        return {f.name: to_plain(getattr(value, f.name)) for f in value._meta.fields if f.name != "id"}
    if isinstance(value, dict):
        return {k: to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_plain(v) for v in value]
    return value


def pagina(qs, limit=0, offset=0):
    """Pagina un queryset SIN truncar en silencio.

    limit<=0 => SIN limite (devuelve TODAS las filas). Devuelve
    (filas, total_real, truncado)."""
    total = qs.count()
    off = max(0, int(offset or 0))
    if limit and int(limit) > 0:
        filas = list(qs[off:off + int(limit)])
    else:
        filas = list(qs[off:])
    return filas, total, len(filas) < total


def f_norm_py(texto):
    """Normaliza texto en Python como la funcion SQL f_norm: minusculas, sin
    acentos, espacios simples. Usada para normalizar el input del resolver."""
    import unicodedata

    s = (texto or "").strip().lower()
    s = "".join(c for c in unicodedata.normalize("NFKD", s)
                if not unicodedata.combining(c))
    return " ".join(s.split())


def _tc_del_dia():
    """TC CRC/USD oficial del dia guardado (ctl_bccr_tc). None si no hay."""
    try:
        from .bccr import tc_del_dia
        return tc_del_dia()
    except Exception:  # noqa: BLE001
        return None


def resolver_procedimientos(nros):
    """Mapa NRO_SICOP -> label humano {NRO_PROCEDIMIENTO, TIPO_PROCEDIMIENTO,
    INSTITUCION, PROCEDIMIENTO_LABEL}. Usado por el MCP para que el chat muestre
    el numero de procedimiento y la institucion en vez del codigo crudo."""
    from .models import SicopCarteles, SicopInstituciones

    nros = [str(n) for n in nros if n]
    if not nros:
        return {}
    cart = {}
    for r in SicopCarteles.objects.filter(NRO_SICOP__in=nros).values(
            "NRO_SICOP", "NRO_PROCEDIMIENTO", "CEDULA_INSTITUCION", "TIPO_PROCEDIMIENTO"):
        cart.setdefault(r["NRO_SICOP"], r)
    ceds = {r.get("CEDULA_INSTITUCION") for r in cart.values() if r.get("CEDULA_INSTITUCION")}
    inst = {}
    if ceds:
        for r in SicopInstituciones.objects.filter(CEDULA__in=ceds).values("CEDULA", "NOMBRE_INSTITUCION"):
            inst.setdefault(r["CEDULA"], r["NOMBRE_INSTITUCION"])
    out = {}
    for nro, r in cart.items():
        nombre_inst = inst.get(r.get("CEDULA_INSTITUCION")) or r.get("CEDULA_INSTITUCION")
        nproc = r.get("NRO_PROCEDIMIENTO")
        out[nro] = {
            "NRO_PROCEDIMIENTO": nproc,
            "TIPO_PROCEDIMIENTO": r.get("TIPO_PROCEDIMIENTO"),
            "INSTITUCION": nombre_inst,
            "PROCEDIMIENTO_LABEL": f"{nproc} · {nombre_inst}" if nproc else (nombre_inst or nro),
        }
    return out


def resolver_proveedores(cedulas):
    """Mapa CEDULA_PROVEEDOR -> NOMBRE_PROVEEDOR (label humano)."""
    from .models import SicopProveedores

    cedulas = [str(c) for c in cedulas if c]
    if not cedulas:
        return {}
    out = {}
    for r in (SicopProveedores.objects.filter(CEDULA_PROVEEDOR__in=cedulas)
              .values("CEDULA_PROVEEDOR", "NOMBRE_PROVEEDOR")):
        out.setdefault(r["CEDULA_PROVEEDOR"], r["NOMBRE_PROVEEDOR"])
    return out


def resolver_instituciones(cedulas):
    """Mapa CEDULA_INSTITUCION -> NOMBRE_INSTITUCION (label humano)."""
    from .models import SicopInstituciones

    cedulas = [str(c) for c in cedulas if c]
    if not cedulas:
        return {}
    out = {}
    for r in (SicopInstituciones.objects.filter(CEDULA__in=cedulas)
              .values("CEDULA", "NOMBRE_INSTITUCION")):
        out.setdefault(r["CEDULA"], r["NOMBRE_INSTITUCION"])
    return out


def resolver(texto, limit=5, tipos=None):
    """FASE B: resuelve texto libre -> entidades (proveedor/institucion) por
    alias exacto + similitud trigram sobre nombre_norm y alias_norm.

    Devuelve [{tipo, cedula, nombre, score, via}]. Tolerante a mayusculas,
    acentos y typos. Si el texto es una cedula limpia, devuelve el match directo."""
    import re

    from .models import DimEntidad

    t = (texto or "").strip()
    if not t:
        return []

    # cedula directa (9-12 digitos)
    if re.fullmatch(r"\d{9,12}", t):
        qs = DimEntidad.objects.filter(cedula=t)
        if tipos:
            qs = qs.filter(tipo__in=tipos)
        r = qs.values("tipo", "cedula", "nombre").first()
        if r:
            return [{"tipo": r["tipo"], "cedula": r["cedula"],
                     "nombre": r["nombre"], "score": 1.0, "via": "cedula"}]
        return []

    t_norm = f_norm_py(t)
    qs = DimEntidad.objects.filter(activo=True)
    if tipos:
        qs = qs.filter(tipo__in=tipos)

    # 1) alias o nombre exactos (normalizado)
    r = qs.filter(nombre_norm=t_norm).values("tipo", "cedula", "nombre").first()
    if not r:
        # alias_norm es JSONB (lista), no un array de postgres: usar contencion
        # (@>). Con "%s = ANY(alias_norm)" postgres lanzaba
        # "op ANY/ALL (array) requires array on right side" y tumbaba TODA
        # resolucion por texto libre.
        r = qs.filter(alias_norm__contains=[t_norm]).values(
            "tipo", "cedula", "nombre").first()
    if r:
        return [{"tipo": r["tipo"], "cedula": r["cedula"],
                 "nombre": r["nombre"], "score": 1.0, "via": "alias"}]

    # 2) similitud trigram sobre nombre_norm
    rows = list(qs.extra(
        select={"score": "similarity(nombre_norm, %s)"},
        select_params=[t_norm],
        where=["similarity(nombre_norm, %s) >= 0.35"],
        params=[t_norm],
        order_by=["-score"],
    ).values("tipo", "cedula", "nombre", "score")[:limit or None])

    # 3) ampliar con similitud sobre alias_norm (jsonb -> texto)
    rows2 = list(qs.extra(
        select={"score": "(SELECT max(similarity(a, %s)) "
                         "FROM jsonb_array_elements_text(alias_norm) a)"},
        select_params=[t_norm],
        where=["EXISTS (SELECT 1 FROM jsonb_array_elements_text(alias_norm) a "
               "WHERE similarity(a, %s) >= 0.35)"],
        params=[t_norm],
    ).values("tipo", "cedula", "nombre", "score").order_by("-score")[:limit or None])
    seen = {(r["tipo"], r["cedula"]) for r in rows}
    rows += [r for r in rows2 if (r["tipo"], r["cedula"]) not in seen]

    out = []
    for r in rows[:limit or None]:
        out.append({"tipo": r["tipo"], "cedula": r["cedula"],
                    "nombre": r["nombre"],
                    "score": round(float(r.get("score") or 0), 3), "via": "similitud"})
    return out


def _resolver_cedula(texto, tipos=None):
    """FASE B: si `texto` es una cedula numerica la devuelve tal cual; si es
    texto libre, la resuelve a la mejor cedula (proveedor o institucion segun
    tipos). Devuelve (cedula, tipo) o (None, None) si no resuelve."""
    import re

    t = (texto or "").strip()
    if not t:
        return None, None
    if re.fullmatch(r"\d{9,12}", t):
        return t, None
    r = resolver(t, limit=1, tipos=tipos)
    if r:
        return r[0]["cedula"], r[0]["tipo"]
    return None, None


def resumen():
    """Conteos por tabla, cacheados ~6h. Usa pg_class.reltuples (estimación
    inmediata del planner) en vez de count() sobre tablas gigantes."""
    from django.core.cache import cache

    clave = "sicop:resumen:v2"
    try:
        cached = cache.get(clave)
        if cached:
            return cached
    except Exception:  # noqa: BLE001  (Redis caido -> computar sin cache)
        cached = None

    from . import models as m
    from .loader import CORE_SETS, GOLD_SETS

    from django.db import connection

    # estimaciones del planner desde pg_class (barato, ~0ms para 50 tablas)
    reltuples = {}
    try:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT relname, reltuples::bigint FROM pg_class "
                "WHERE relkind='r' AND relname = ANY(%s)",
                [list(getattr(cls, "_meta").db_table for cls in
                      {getattr(m, mn, None) for mn in {**CORE_SETS, **GOLD_SETS}.values()}
                      if cls is not None)],
            )
            reltuples = {r[0]: r[1] for r in cur.fetchall()}
    except Exception:  # noqa: BLE001
        reltuples = {}

    counts = {}
    for name, model_name in {**CORE_SETS, **GOLD_SETS}.items():
        cls = getattr(m, model_name, None)
        if cls is None:
            continue
        try:
            counts[name] = reltuples.get(cls._meta.db_table)
        except Exception:  # noqa: BLE001
            counts[name] = None
    out = {
        "total_tablas": len(counts),
        "tablas": {k: v for k, v in sorted(counts.items())},
    }
    # NO cachear un resultado vacio: si la consulta a pg_class fallo (conexion
    # rota, tabla en mantenimiento), el null se quedaba cacheado 6 h y todas las
    # llamadas siguientes veian 43 tablas en null. Mejor recalcular siempre.
    if counts and all(v is not None for v in counts.values()):
        try:
            cache.set(clave, out, 6 * 3600)
        except Exception:  # noqa: BLE001
            pass
    return out


def _adjudicaciones_por_anio(cedula):
    """Adjudicaciones de un proveedor agregadas por anio, desde la union de
    fuentes (sicop_lineas_adjudicadas + sicop_adjudicaciones sin filas sin linea).

    El anio sale del cartel (fecha de publicacion) y, si no hay cartel, del ANO
    de la cruda. monto_crc suma los montos de la cruda y queda None si ese anio
    no tiene montos en la cruda (la cruda no siempre trae el detalle)."""
    from .models import (SicopAdjudicaciones, SicopCarteles,
                         SicopLineasAdjudicadas, SicopOfertas)

    reg = {}

    def _add(sicop, linea, ano, inst, monto):
        k = (sicop, _lk(linea))
        prev = reg.get(k)
        if prev is None:
            reg[k] = {"ano": ano, "inst": inst, "monto": monto}
            return
        if not prev["ano"] and ano:
            prev["ano"] = ano
        if not prev["inst"] and inst:
            prev["inst"] = inst
        if prev["monto"] is None and monto is not None:
            prev["monto"] = monto

    for r in (SicopAdjudicaciones.objects.filter(CEDULA_PROVEEDOR=cedula)
              .exclude(LINEA__isnull=True).exclude(LINEA="")
              .values("NRO_SICOP", "LINEA", "ANO", "CEDULA", "MONTO_ADJU_LINEA_CRC")):
        m = r["MONTO_ADJU_LINEA_CRC"]
        _add(r["NRO_SICOP"], r["LINEA"], (r["ANO"] or None), (r["CEDULA"] or None),
             float(m) if m is not None else None)

    lineas = list(SicopLineasAdjudicadas.objects.filter(CEDULA_PROVEEDOR=cedula)
                  .exclude(NRO_LINEA__isnull=True).exclude(NRO_LINEA="")
                  .values("NRO_SICOP", "NRO_LINEA"))
    sicops = {r["NRO_SICOP"] for r in lineas}
    cart = {}
    if sicops:
        for c in (SicopCarteles.objects.filter(NRO_SICOP__in=sicops)
                  .values("NRO_SICOP", "FECHA_PUBLICACION", "CEDULA_INSTITUCION")):
            cart.setdefault(c["NRO_SICOP"], c)
    for r in lineas:
        c = cart.get(r["NRO_SICOP"]) or {}
        fp = c.get("FECHA_PUBLICACION")
        _add(r["NRO_SICOP"], r["NRO_LINEA"], (str(fp)[:4] if fp else None),
             (c.get("CEDULA_INSTITUCION") or None), None)

    # fallback de anio: procedimientos sin cartel ni ANO en la cruda (directas).
    # Se usa la fecha REAL de presentacion de las ofertas de ese procedimiento.
    sin_anio = {s for (s, _l), v in reg.items() if not v["ano"]}
    if sin_anio:
        anio_of = {}
        for r in (SicopOfertas.objects.filter(NRO_SICOP__in=sin_anio)
                  .exclude(FECHA_PRESENTA_OFERTA__isnull=True)
                  .values("NRO_SICOP", "FECHA_PRESENTA_OFERTA")):
            f = r["FECHA_PRESENTA_OFERTA"]
            if f and r["NRO_SICOP"] not in anio_of:
                anio_of[r["NRO_SICOP"]] = str(f.year)
        for (s, _l), v in reg.items():
            if not v["ano"] and s in anio_of:
                v["ano"] = anio_of[s]

    agg = {}
    for (sicop, _linea), v in reg.items():
        a = agg.setdefault(v["ano"] or "(sin anio)", {
            "n_lineas": 0, "monto_crc": 0.0, "hay_monto": False,
            "procedimientos": set(), "instituciones": set()})
        a["n_lineas"] += 1
        a["procedimientos"].add(sicop)
        if v["inst"]:
            a["instituciones"].add(v["inst"])
        if v["monto"] is not None:
            a["monto_crc"] += v["monto"]
            a["hay_monto"] = True

    return [{
        "ANO": ano,
        "n_lineas": a["n_lineas"],
        "monto_crc": round(a["monto_crc"], 2) if a["hay_monto"] else None,
        "instituciones": len(a["instituciones"]),
        "procedimientos": len(a["procedimientos"]),
    } for ano, a in sorted(agg.items())]


def ficha_proveedor(cedula):
    """Ficha completa de un proveedor por cedula."""
    adj = _adjudicaciones_por_anio(cedula)
    perfil = SicopAdjudicaciones.objects.filter(CEDULA_PROVEEDOR=cedula).values("NOMBRE_PROVEEDOR", "PERFIL_PROV").first()
    cartera = list(GoldCarteraProveedor.objects.filter(CEDULA_PROVEEDOR=cedula).order_by("ANIO_EJECUCION"))
    desempeno = list(GoldDesempenoProveedor.objects.filter(CEDULA_PROVEEDOR=cedula))
    familias = list(GoldDesempenoPorFamilia.objects.filter(CEDULA_PROVEEDOR=cedula, MUESTRA_SUFICIENTE="S").order_by("-LINEAS_RECIBIDAS")[:10])
    tc_dia = _tc_del_dia()
    cartera_plain = []
    for c in cartera:
        d = to_plain(c)
        om = d.get("MONTO_OTRAS_MONEDAS_ORIGEN")
        base = float(d.get("MONTO_EJECUTADO_CRC") or 0)
        if tc_dia and om:
            d["EJECUTADO_TOTAL_ESTIMADO_CRC"] = round(base + float(om) * tc_dia, 2)
            d["TC_OFICIAL_DIA_USADO"] = tc_dia
            d["MONTO_OTRAS_MONEDAS_CRC_EST"] = round(float(om) * tc_dia, 2)
        cartera_plain.append(d)
    extra = ["adjudicaciones = captacion; cartera = ejecucion real; NO comparar niveles entre si"]
    if tc_dia:
        extra.append(f"monedas no CRC de cartera convertidas con el TC oficial del dia ({tc_dia}) cuando hay MONTO_OTRAS_MONEDAS_ORIGEN")
    else:
        extra.append("monedas no CRC en cartera sin convertir (fallo consultar el TC del dia)")
    return to_plain({
        "cedula": cedula,
        "nombre": perfil["NOMBRE_PROVEEDOR"] if perfil else None,
        "perfil": perfil["PERFIL_PROV"] if perfil else None,
        "adjudicaciones_por_anio": adj,
        "cartera_ejecucion_vs_captacion": cartera_plain,
        "tc_oficial_dia": tc_dia,
        "desempeno": desempeno,
        "familias_top": familias,
        "sobre": sobre("mixto: captacion (adjudicaciones) + ejecucion (cartera) + entrega (desempeno)", COBERTURA_CRUCE,
                       extra=extra),
    })


def mercado_familia(familia):
    """Mercado de una familia UNSPSC (8 digitos = prefijo de CODIGO_PRODUCTO_CL):
    adjudicatarios top, ofertas, catalogo y desempeno."""
    adj = list(
        SicopAdjudicaciones.objects.filter(PROD_ID_CL__startswith=familia)
        .values("CEDULA_PROVEEDOR", "NOMBRE_PROVEEDOR")
        .annotate(n_lineas=Count("id"), monto_crc=Sum("MONTO_ADJU_LINEA_CRC"))
        .order_by("-monto_crc")[:20]
    )
    ofertas = list(
        GoldCompetenciaPorLinea.objects.filter(CODIGO_PRODUCTO_CL__startswith=familia)
        .values("CEDULA_PROVEEDOR", "NOMBRE_PROVEEDOR")
        .annotate(registros_oferta_x_linea=Count("id"),
                  ofertas_distintas=Count("NRO_OFERTA", distinct=True),
                  n_ganadas=Count("id", filter=Q(ES_ADJUDICATARIO="S")))
        .order_by("-registros_oferta_x_linea")[:20]
    )
    catalogo = list(GoldCatalogoProductos.objects.filter(FAMILIA_UNSPSC=familia).order_by("-LINEAS_EJECUCION")[:20])
    desempeno = list(GoldDesempenoPorFamilia.objects.filter(FAMILIA_UNSPSC=familia).order_by("-LINEAS_RECIBIDAS")[:10])
    return to_plain({
        "familia": familia,
        "adjudicatarios_top_por_monto": adj,
        "oferentes_top": ofertas,
        "productos_top": catalogo,
        "desempeno_top": desempeno,
        "sobre": sobre("captacion (adjudicaciones) + ejecucion por lineas (desempeno)", COBERTURA_CRUCE,
                       extra=["adjudicatarios por monto usa PROD_ID_CL (16) y cubre solo 2021/2022/2025/2026",
                              "oferentes top limitado a la cobertura del cruce 62,6%"]),
    })


def competencia_procedimiento(nro_sicop):
    data = to_plain(list(
        GoldCompetenciaPorLinea.objects.filter(NRO_SICOP=nro_sicop).order_by("NRO_LINEA")))
    # precio minimo por linea (1 CRC de tolerancia) -> marca quien fue el mas barato
    minimos = {}
    for r in data:
        v = r.get("PRECIO_UNITARIO_CRC")
        ln = str(r.get("NRO_LINEA"))
        if v is None:
            continue
        if ln not in minimos or float(v) < float(minimos[ln]):
            minimos[ln] = v
    min_por_prov = {}
    for r in data:
        v = r.get("PRECIO_UNITARIO_CRC")
        ln = str(r.get("NRO_LINEA"))
        es_min = v is not None and minimos.get(ln) is not None and float(v) == float(minimos[ln])
        r["ES_PRECIO_MINIMO"] = bool(es_min)
        if es_min:
            p = r.get("NOMBRE_PROVEEDOR") or str((r.get("_claves") or {}).get("CEDULA_PROVEEDOR"))
            min_por_prov[p] = min_por_prov.get(p, 0) + 1
    adj = [r for r in data if r.get("ES_ADJUDICATARIO") == "S"]
    resumen = {
        "registros_oferta_x_linea": len(data),
        "ofertas_distintas": len({r.get("NRO_OFERTA") for r in data if r.get("NRO_OFERTA")}),
        "proveedores_distintos": len({r.get("CEDULA_PROVEEDOR") for r in data if r.get("CEDULA_PROVEEDOR")}),
        "lineas_del_cartel": len({str(r.get("NRO_LINEA")) for r in data if r.get("NRO_LINEA") is not None}),
        "lineas_adjudicadas": len({str(r.get("NRO_LINEA")) for r in adj}),
        "proveedores_adjudicados": len({r.get("CEDULA_PROVEEDOR") for r in adj}),
        "precio_minimo_por_proveedor": min_por_prov,
        "nota": ("'registros_oferta_x_linea' = filas (oferta x linea); 'ofertas_distintas' = "
                 "documentos de oferta. `ES_PRECIO_MINIMO` marca la oferta mas barata de cada linea "
                 "(el mas barato de la linea, NO necesariamente el ganador); "
                 "'precio_minimo_por_proveedor' = en cuantas lineas cada proveedor fue el mas barato."),
    }
    return to_plain({"nro_sicop": nro_sicop, "resumen": resumen, "lineas": data,
                     "sobre": sobre("captacion (ofertas x adjudicaciones)", COBERTURA_CRUCE,
                                    extra=["la ausencia de registro no es ausencia del hecho (cobertura 62,6%)"])})


def producto(codigo):
    rows = GoldCatalogoProductos.objects.filter(CODIGO_PRODUCTO_CL=codigo)
    return to_plain(list(rows))


def expediente(nro_sicop):
    row = GoldExpedienteTrazabilidad.objects.filter(NRO_SICOP=nro_sicop).first()
    if row:
        return to_plain(row)
    # fallback: la trazabilidad derivada solo cubre 2025-2026 (~18% de carteles);
    # si el procedimiento no esta, contar presencia directo desde tablas crudas.
    from .models import (SicopAdjudicaciones, SicopAdjudicacionesFirme, SicopCarteles,
                         SicopContratos, SicopOfertas, SicopOrdenesPedido,
                         SicopRecepciones)
    return to_plain({
        "NRO_SICOP": nro_sicop,
        "FALLBACK_CRUDO": True,
        "cartel": SicopCarteles.objects.filter(NRO_SICOP=nro_sicop).count(),
        "ofertas": SicopOfertas.objects.filter(NRO_SICOP=nro_sicop).count(),
        "adjudicacion_firme": SicopAdjudicacionesFirme.objects.filter(NRO_SICOP=nro_sicop).count(),
        "adjudicacion": SicopAdjudicaciones.objects.filter(NRO_SICOP=nro_sicop).count(),
        "contratos": SicopContratos.objects.filter(NRO_SICOP=nro_sicop).count(),
        "ordenes": SicopOrdenesPedido.objects.filter(NRO_SICOP=nro_sicop).count(),
        "recepciones": SicopRecepciones.objects.filter(NRO_SICOP=nro_sicop).count(),
        "nota": "la trazabilidad derivada solo cubre 2025-2026; conteos directos desde tablas crudas",
    })


def _lk(v):
    """Normaliza un numero de linea a string entero (para deduplicar)."""
    s = str(v if v is not None else "").strip()
    return str(int(s)) if s.isdigit() else s


def _enriquecer_procedimiento(rows):
    """Agrega NRO_PROCEDIMIENTO y CEDULA_INSTITUCION a filas que traen NRO_SICOP.

    Objetivo: que ninguna respuesta tenga que inventar ni atribuir el numero de
    procedimiento. Fuente: carteles (numero + institucion); si no hay cartel,
    la cruda de adjudicaciones (numero)."""
    from .models import SicopAdjudicaciones, SicopCarteles

    nros = {str(r.get("NRO_SICOP")) for r in rows if r.get("NRO_SICOP")}
    if not nros:
        return rows
    info = {}
    for c in SicopCarteles.objects.filter(NRO_SICOP__in=nros).values(
            "NRO_SICOP", "NRO_PROCEDIMIENTO", "CEDULA_INSTITUCION"):
        d = info.setdefault(str(c["NRO_SICOP"]), {})
        d["proc"] = d.get("proc") or c.get("NRO_PROCEDIMIENTO")
        d["ced_inst"] = d.get("ced_inst") or c.get("CEDULA_INSTITUCION")
    faltan = [n for n in nros if not info.get(n, {}).get("proc")]
    if faltan:
        for a in (SicopAdjudicaciones.objects
                  .filter(NRO_SICOP__in=faltan)
                  .exclude(NUMERO_PROCEDIMIENTO__isnull=True)
                  .exclude(NUMERO_PROCEDIMIENTO="")
                  .values("NRO_SICOP", "NUMERO_PROCEDIMIENTO", "CEDULA")):
            d = info.setdefault(str(a["NRO_SICOP"]), {})
            d["proc"] = d.get("proc") or a.get("NUMERO_PROCEDIMIENTO")
            d["ced_inst"] = d.get("ced_inst") or a.get("CEDULA")
    # fallback invitaciones: hay procedimientos sin cartel que SI estan en
    # gold_invitaciones, que trae numero de procedimiento e institucion.
    faltan2 = [n for n in nros
               if not info.get(n, {}).get("proc") or not info.get(n, {}).get("ced_inst")]
    if faltan2:
        from django.db import connection
        try:
            with connection.cursor() as cur:
                cur.execute('SELECT DISTINCT "NRO_SICOP", "NUMERO_PROCEDIMIENTO", "CED_INSTITUCION" '
                            'FROM sicop.gold_invitaciones WHERE "NRO_SICOP" = ANY(%s)', [list(faltan2)])
                for sicop, proc, inst in cur.fetchall():
                    d = info.setdefault(str(sicop), {})
                    d["proc"] = d.get("proc") or proc
                    d["ced_inst"] = d.get("ced_inst") or inst
        except Exception:  # noqa: BLE001
            pass
    for r in rows:
        d = info.get(str(r.get("NRO_SICOP"))) or {}
        if d.get("proc"):
            r.setdefault("NRO_PROCEDIMIENTO", d["proc"])
        if d.get("ced_inst"):
            r.setdefault("CEDULA_INSTITUCION", d["ced_inst"])
    return rows


def adjudicaciones(cedula=None, institucion=None, anio=None, nro_sicop=None, objeto=None, limit=0, offset=0):
    """Lineas ADJUDICADAS (nivel captacion: lo que un proveedor GANO), a nivel linea.

    Une sicop_lineas_adjudicadas (limpia) con sicop_adjudicaciones (mas completa,
    pero con filas sin linea cargadas desde AdjudicacionesFirme.csv, que se
    excluyen), deduplicando por (NRO_SICOP, NRO_LINEA): gana la tabla de lineas."""
    from .models import SicopAdjudicaciones, SicopCarteles, SicopLineasAdjudicadas

    la = (SicopLineasAdjudicadas.objects
          .exclude(NRO_LINEA__isnull=True).exclude(NRO_LINEA=""))
    cr = (SicopAdjudicaciones.objects
          .exclude(LINEA__isnull=True).exclude(LINEA=""))
    if cedula:
        la = la.filter(CEDULA_PROVEEDOR=cedula)
        cr = cr.filter(CEDULA_PROVEEDOR=cedula)
    if nro_sicop:
        la = la.filter(NRO_SICOP=nro_sicop)
        cr = cr.filter(NRO_SICOP=nro_sicop)
    if institucion or anio:
        cq = SicopCarteles.objects.all()
        if institucion:
            cq = cq.filter(CEDULA_INSTITUCION=institucion)
        if anio:
            cq = cq.filter(FECHA_PUBLICACION__year=int(anio))
        sicops = set(cq.values_list("NRO_SICOP", flat=True).distinct())
        if institucion:
            # la cruda tambien trae la institucion en la fila: cubre procedimientos
            # sin cartel (si no, se perderian adjudicaciones reales del proveedor).
            sicops |= set(SicopAdjudicaciones.objects.filter(CEDULA=institucion)
                          .values_list("NRO_SICOP", flat=True).distinct())
        la = la.filter(NRO_SICOP__in=sicops)
        cr = cr.filter(NRO_SICOP__in=sicops)
    if objeto:
        sicops_o = list(SicopAdjudicaciones.objects.filter(OBJETO_GASTO=objeto)
                        .values_list("NRO_SICOP", flat=True).distinct())
        la = la.filter(NRO_SICOP__in=sicops_o)
        cr = cr.filter(NRO_SICOP__in=sicops_o)

    cols_la = ("NRO_SICOP", "NRO_LINEA", "NRO_OFERTA", "NRO_ACTO", "CODIGO_PRODUCTO",
               "CEDULA_PROVEEDOR", "CANTIDAD_ADJUDICADA", "PRECIO_UNITARIO_ADJUDICADO",
               "TIPO_MONEDA", "DESCUENTO", "IVA", "OTROS_IMPUESTOS", "ACARREOS",
               "TIPO_CAMBIO_CRC", "TIPO_CAMBIO_DOLAR")
    merged = {}
    for r in la.values(*cols_la).order_by("NRO_SICOP", "NRO_LINEA"):
        merged[(r["NRO_SICOP"], _lk(r["NRO_LINEA"]))] = r
    cr_extra = {}
    for r in cr.values(
            "NRO_SICOP", "LINEA", "CEDULA_PROVEEDOR", "PROD_ID", "DESCR_BIEN_SERVICIO",
            "CANTIDAD", "UNIDAD_MEDIDA", "MONTO_UNITARIO", "MONEDA_ADJUDICADA",
            "MONTO_ADJU_LINEA_CRC", "FECHA_ADJUD_FIRME", "OBJETO_GASTO") \
            .order_by("NRO_SICOP", "LINEA"):
        key = (r["NRO_SICOP"], _lk(r["LINEA"]))
        cr_extra[key] = {
            "monto": r.get("MONTO_ADJU_LINEA_CRC"),
            "desc": r.get("DESCR_BIEN_SERVICIO"),
            "fecha": r.get("FECHA_ADJUD_FIRME"),
            "objeto": r.get("OBJETO_GASTO"),
            "unidad": r.get("UNIDAD_MEDIDA"),
        }
        merged.setdefault(key, {
            "NRO_SICOP": r["NRO_SICOP"], "NRO_LINEA": r["LINEA"],
            "CODIGO_PRODUCTO": r.get("PROD_ID"),
            "CEDULA_PROVEEDOR": r.get("CEDULA_PROVEEDOR"),
            "CANTIDAD_ADJUDICADA": r.get("CANTIDAD"),
            "PRECIO_UNITARIO_ADJUDICADO": r.get("MONTO_UNITARIO"),
            "TIPO_MONEDA": r.get("MONEDA_ADJUDICADA"),
            "MONTO_ADJU_LINEA_CRC": r.get("MONTO_ADJU_LINEA_CRC"),
            "DESCR_BIEN_SERVICIO": r.get("DESCR_BIEN_SERVICIO"),
            "FECHA_ADJUD_FIRME": r.get("FECHA_ADJUD_FIRME"),
            "OBJETO_GASTO": r.get("OBJETO_GASTO"),
        })
    # las filas que vienen de la tabla de lineas no traen monto/descripcion/objeto:
    # se completan desde la cruda cuando la misma (procedimiento, linea) existe alli.
    for k, r in merged.items():
        e = cr_extra.get(k)
        if not e:
            continue
        if r.get("MONTO_ADJU_LINEA_CRC") is None and e["monto"] is not None:
            r["MONTO_ADJU_LINEA_CRC"] = e["monto"]
        for dst, src in (("DESCR_BIEN_SERVICIO", "desc"), ("FECHA_ADJUD_FIRME", "fecha"),
                         ("OBJETO_GASTO", "objeto"), ("UNIDAD_MEDIDA", "unidad")):
            if r.get(dst) is None and e[src] is not None:
                r[dst] = e[src]

    def _orden(x):
        ln = _lk(x.get("NRO_LINEA"))
        return (str(x.get("NRO_SICOP") or ""), (0, int(ln)) if ln.isdigit() else (1, 0))

    total = len(merged)
    rows = to_plain(sorted(merged.values(), key=_orden))
    off = max(0, int(offset or 0))
    if limit and int(limit) > 0:
        rows = rows[off:off + int(limit)]
    else:
        rows = rows[off:]
    rows = _enriquecer_procedimiento(rows) if rows else []
    return {"resultados": rows, "total": total, "devueltas": len(rows),
            "truncado": len(rows) < total}


def carteles_objetados(institucion=None, limit=100):
    qs = GoldCartelesObjetados.objects.all()
    if institucion:
        qs = qs.filter(CEDULA_INSTITUCION=institucion)
    return to_plain(list(qs.order_by("-MONTO_EST")[:limit or None]))


def representantes(limit=50):
    return to_plain(list(GoldRepresentanteEmpresas.objects.order_by("-N_ADJUDICACIONES")[:limit or None]))


def representante_competencia(cedula_representante=None, limit=100):
    qs = GoldRepresentanteCompetencia.objects.all()
    if cedula_representante:
        qs = qs.filter(CEDULA_REPRESENTANTE=cedula_representante)
    return to_plain(list(qs.order_by("-N_OFERENTES_TOTAL")[:limit or None]))


def excepciones(cedula=None, limit=100):
    qs = GoldExcepcionesPorAdjudicatario.objects.all()
    if cedula:
        qs = qs.filter(CEDULA_PROVEEDOR=cedula)
    return to_plain(list(qs.order_by("-MONTO_CRC")[:limit or None]))


def sanciones(cedula=None):
    qs = GoldSancionesProveedores.objects.all()
    if cedula:
        qs = qs.filter(CEDULAS_PROVEEDOR__icontains=cedula)
    return to_plain(list(qs))


def precios_institucion(familia=None, marca=None, anio=None, limit=100):
    qs = GoldPrecioPorInstitucion.objects.all()
    if familia:
        qs = qs.filter(FAMILIA_UNSPSC=familia)
    if marca:
        qs = qs.filter(MARCA__icontains=marca)
    if anio:
        qs = qs.filter(ANIO=str(anio))
    return to_plain(list(qs.order_by("-RATIO_MAX_MIN")[:limit or None]))


# ---- sobre (envelope) requerido por el plan §5.4 ----
COBERTURA_CRUCE = 0.626
CAVEATS_BASE = [
    "cobertura del cruce oferta x oferente: 62,6% (1 mes 8%, acumulado)",
    # el caveat de corte/parcialidad se agrega dinamicamente en sobre()
    "conversiones de moneda usan TIPO_CAMBIO_CRC de la propia fila; ordenes no-CRC convertidas con TC implicito del mes (fallback TC del dia)",
    "MES_PUBLICACION NO es el mes de publicacion real: es el mes del primer ZIP donde se vio la fila (dedup del extractor). NO usar para series temporales/estacionalidad; los datos de un procedimiento pueden vivir bajo meses anteriores.",
    "ninguna serie multianual se publica sin declarar sus huecos: consultar /api/v1/ctl-deriva (deriva por anio)",
    "lineas_* / ofertas / proveedores / recepciones / recursos / ordenes_pedido en carga (recuperacion desde Observatorio)",
    "catalogo_productos.LINEAS_EJECUCION sale solo de lineas_contratadas+lineas_recibidas (no incluye ordenes): SKU con ejecucion sin adjudicacion respaldante son huecos de la fuente, no errores",
]

_CORTE_CACHE = {"ts": 0.0, "mes": None}


def _corte_datos(ttl=6 * 3600):
    """Ultimo mes cargado en el corpus (max MES_ZIP de adjudicaciones, la tabla
    de captacion mas completa). Cachea `ttl` segundos y nunca lanza: si falla
    devuelve None y el caveat de corte se omite."""
    ahora = datetime.now().timestamp()
    if _CORTE_CACHE["mes"] and (ahora - _CORTE_CACHE["ts"]) < ttl:
        return _CORTE_CACHE["mes"]
    mes = None
    try:
        mes = (SicopAdjudicaciones.objects
               .exclude(MES_ZIP__isnull=True).exclude(MES_ZIP="")
               .order_by("-MES_ZIP")
               .values_list("MES_ZIP", flat=True)[:1]
               .first())
    except Exception:  # noqa: BLE001
        mes = None
    if mes:
        _CORTE_CACHE["ts"] = ahora
        _CORTE_CACHE["mes"] = mes
    return mes


def _caveat_parcial():
    """Caveat de parcialidad/corte derivado del dato real (no hardcodeado)."""
    mes = _corte_datos()
    if not mes or len(str(mes)) < 6:
        return None
    anio, mm = str(mes)[:4], str(mes)[4:6]
    return (f"{anio} parcial (datos cargados hasta {anio}-{mm}); '{anio}' en "
            "adjudicaciones/contratos/recepciones es actividad observada, "
            f"no procedimientos nacidos {anio}")


def sobre(nivel_medicion="no_aplica", cobertura=None, moneda=None, extra=None):
    caveats = list(CAVEATS_BASE)
    corte = _caveat_parcial()
    if corte:
        caveats.insert(1, corte)
    if extra:
        caveats.extend(extra)
    return {
        "schema_version": 1,
        "nivel_medicion": nivel_medicion,
        "cobertura_cruce": cobertura,
        "moneda": moneda or "CRC | USD | EUR | JPY | GBP - nunca sumar sin convertir",
        "caveats": caveats,
    }


def _attached(data, **kwargs):
    if isinstance(data, dict):
        data["sobre"] = sobre(**kwargs)
    return data


def cara_a_cara(cedula_a, cedula_b, familia=None):
    """Comparacion directa de dos proveedores (plan: cara_a_cara)."""
    from collections import defaultdict

    qs = GoldCompetenciaPorLinea.objects.all()
    if familia:
        qs = qs.filter(CODIGO_PRODUCTO_CL__startswith=familia)
    rows = list(qs.values("NRO_SICOP", "NRO_LINEA", "CEDULA_PROVEEDOR", "NOMBRE_PROVEEDOR",
                          "PRECIO_UNITARIO_CRC", "ES_ADJUDICATARIO", "CODIGO_PRODUCTO_CL", "MES_PUBLICACION"))

    lines = defaultdict(dict)  # (nro_sicop, linea) -> {cedula: row}
    for r in rows:
        lines[(r["NRO_SICOP"], r["NRO_LINEA"])][r["CEDULA_PROVEEDOR"]] = r

    shared = []
    for key, ofs in lines.items():
        if cedula_a in ofs and cedula_b in ofs:
            shared.append((key, ofs[cedula_a], ofs[cedula_b]))

    a_wins = b_wins = 0
    a_cheaper = b_cheaper = 0
    deltas = []
    familias = defaultdict(lambda: {"A": 0, "B": 0})
    for key, ra, rb in shared:
        if ra["ES_ADJUDICATARIO"] == "S":
            a_wins += 1
        if rb["ES_ADJUDICATARIO"] == "S":
            b_wins += 1
        pa, pb = ra["PRECIO_UNITARIO_CRC"], rb["PRECIO_UNITARIO_CRC"]
        if pa is not None and pb is not None and pb:
            if pa < pb:
                a_cheaper += 1
            elif pb < pa:
                b_cheaper += 1
            deltas.append((pa - pb) / pb)
        fam = (ra.get("CODIGO_PRODUCTO_CL") or "")[:8]
        if fam:
            familias[fam]["A"] += 1
            familias[fam]["B"] += 1

    def per(ced):
        adj = SicopAdjudicaciones.objects.filter(CEDULA_PROVEEDOR=ced)
        agg = adj.aggregate(n=Count("id"), monto=Sum("MONTO_ADJU_LINEA_CRC"))
        car = GoldCarteraProveedor.objects.filter(CEDULA_PROVEEDOR=ced)
        ejec = car.aggregate(m=Sum("MONTO_EJECUTADO_CRC"))
        return {"cedula": ced, "adjudicaciones": {"lineas": agg["n"], "monto_crc": agg["monto"]},
                "ejecucion_total_crc": ejec["m"], "anios_cartera": car.count()}

    import statistics

    result = {
        "cedula_a": cedula_a,
        "cedula_b": cedula_b,
        "familia": familia,
        "lineas_ambos_ofertaron": len(shared),
        "victorias_a": a_wins,
        "victorias_b": b_wins,
        "veces_mas_barato_a": a_cheaper,
        "veces_mas_barato_b": b_cheaper,
        "delta_precio_mediano_A_vs_B_pct": round(statistics.median(deltas) * 100, 2) if deltas else None,
        "familias_compartidas": {f: v for f, v in sorted(familias.items(), key=lambda x: -x[1]["A"])[:15]},
        "perfil_a": per(cedula_a),
        "perfil_b": per(cedula_b),
        "sobre": sobre("captacion + ejecucion", COBERTURA_CRUCE,
                       extra=["cara_a_cara limitado a la cobertura del cruce 62,6%"]),
    }
    return result


def producto_historia(codigo_cl):
    """Historia de un producto (codigo CL 16): catalog, secuencia de precios ofertados, adjudicaciones e instituciones."""
    import statistics

    catalogo = list(GoldCatalogoProductos.objects.filter(CODIGO_PRODUCTO_CL=codigo_cl))
    ofertas = list(
        GoldCompetenciaPorLinea.objects.filter(CODIGO_PRODUCTO_CL=codigo_cl)
        .values("MES_PUBLICACION", "PRECIO_UNITARIO_CRC", "ES_ADJUDICATARIO",
                "NOMBRE_PROVEEDOR", "NRO_OFERTA")
    )
    por_anio = {}
    for o in ofertas:
        a = (o["MES_PUBLICACION"] or "")[:4]
        d = por_anio.setdefault(a, [])
        d.append(o)
    serie = []
    for anio in sorted(por_anio):
        vals = [o["PRECIO_UNITARIO_CRC"] for o in por_anio[anio] if o["PRECIO_UNITARIO_CRC"] is not None]
        n_ganadas = sum(1 for o in por_anio[anio] if o["ES_ADJUDICATARIO"] == "S")
        serie.append({
            "anio": anio,
            "registros_oferta_x_linea": len(por_anio[anio]),
            "ofertas_distintas": len({o["NRO_OFERTA"] for o in por_anio[anio] if o["NRO_OFERTA"]}),
            "n_adjudicaciones": n_ganadas,
            "precio_crc_mediano": statistics.median(vals) if vals else None,
            "precio_crc_min": min(vals) if vals else None,
            "precio_crc_max": max(vals) if vals else None,
        })

    adj = list(
        SicopAdjudicaciones.objects.filter(PROD_ID_CL=codigo_cl)
        .values("ANO").annotate(n_lineas=Count("id"), monto_crc=Sum("MONTO_ADJU_LINEA_CRC")).order_by("ANO")
    )
    proveedores = list(
        SicopAdjudicaciones.objects.filter(PROD_ID_CL=codigo_cl)
        .values("CEDULA_PROVEEDOR", "NOMBRE_PROVEEDOR")
        .annotate(n_lineas=Count("id"), monto_crc=Sum("MONTO_ADJU_LINEA_CRC"))
        .order_by("-monto_crc")[:10]
    )
    precio_inst = list(GoldPrecioPorInstitucion.objects.filter(CODIGO_PRODUCTO_CL=codigo_cl))
    return to_plain({
        "codigo_cl": codigo_cl,
        "catalogo": catalogo,
        "serie_precios_ofertados": serie,
        "adjudicaciones_por_anio": adj,
        "proveedores_top": proveedores,
        "precio_por_institucion": precio_inst,
        "sobre": sobre("captacion (adjudicaciones) + ofertas", COBERTURA_CRUCE,
                       extra=["CL ausente en 2020/2023/2024: serie incompleta esos anios",
                              "precios simbólicos (<=1 CRC) y digitaciones contaminan min/max - mirar mediana"]),
    })


def campo_buscar(termino, limit=20):
    """Busqueda en el catalogo de productos y proveedores (plan: campo_buscar).
    Usa f_norm() (inmutable, indexada por trigram) para tolerar mayusculas/
    acentos y bajar a <200ms."""
    from django.db.models import Func, Q

    termino_norm = "".join(
        c for c in (termino or "").strip().lower() if c.isalnum() or c == " "
    ).strip()
    if not termino_norm:
        return to_plain({
            "termino": termino,
            "productos": [],
            "proveedores": [],
            "instituciones": [],
        })

    # coincidencia de substring sobre la expresion indexada f_norm(col) LIKE '%term%'
    prov = (
        SicopAdjudicaciones.objects.annotate(
            prov_norm=Func("NOMBRE_PROVEEDOR", function="f_norm")
        )
        .filter(prov_norm__contains=termino_norm)
        .values("CEDULA_PROVEEDOR", "NOMBRE_PROVEEDOR")
        .annotate(lineas=Count("id"), monto_crc=Sum("MONTO_ADJU_LINEA_CRC"))
        .order_by("-monto_crc")[:limit or None]
    )
    inst = (
        SicopAdjudicaciones.objects.annotate(
            inst_norm=Func("INSTITUCION", function="f_norm")
        )
        .filter(inst_norm__contains=termino_norm)
        .values("CEDULA", "INSTITUCION")
        .annotate(lineas=Count("id"), monto_crc=Sum("MONTO_ADJU_LINEA_CRC"))
        .order_by("-monto_crc")[:limit or None]
    )
    productos = list(
        GoldCatalogoProductos.objects.annotate(
            desc_norm=Func("DESCRIPCION", function="f_norm")
        )
        .filter(desc_norm__contains=termino_norm)
        .order_by("-LINEAS_EJECUCION")[:limit or None]
    )
    return to_plain({
        "termino": termino,
        "productos": productos,
        "proveedores": list(prov),
        "instituciones": list(inst),
        "sobre": sobre("no aplica"),
    })


def perdidas_baratas(cedula=None, familia=None, limit=200):
    """Lineas donde un proveedor oferto mas barato que el ganador y perdio (cola de revision)."""
    from collections import defaultdict

    qs = GoldCompetenciaPorLinea.objects.all()
    if familia:
        qs = qs.filter(CODIGO_PRODUCTO_CL__startswith=familia)
    if cedula:
        qs = qs.filter(CEDULA_PROVEEDOR=cedula)
    rows = list(qs.values("NRO_SICOP", "NRO_LINEA", "CEDULA_PROVEEDOR", "NOMBRE_PROVEEDOR",
                          "PRECIO_UNITARIO_CRC", "ES_ADJUDICATARIO", "CODIGO_PRODUCTO_CL", "MES_PUBLICACION"))

    lines = defaultdict(list)
    for r in rows:
        lines[(r["NRO_SICOP"], r["NRO_LINEA"])].append(r)

    out = []
    for key, ofs in lines.items():
        ganadores = [o for o in ofs if o["ES_ADJUDICATARIO"] == "S"]
        if not ganadores:
            continue
        precio_ganador = min(g["PRECIO_UNITARIO_CRC"] for g in ganadores if g["PRECIO_UNITARIO_CRC"] is not None)
        if precio_ganador is None:
            continue
        for o in ofs:
            if o["ES_ADJUDICATARIO"] != "S" and o["PRECIO_UNITARIO_CRC"] is not None \
               and o["PRECIO_UNITARIO_CRC"] < precio_ganador:
                out.append({
                    "nro_sicop": o["NRO_SICOP"], "linea": o["NRO_LINEA"],
                    "proveedor": o["NOMBRE_PROVEEDOR"], "cedula": o["CEDULA_PROVEEDOR"],
                    "precio_ofertado_crc": o["PRECIO_UNITARIO_CRC"],
                    "precio_ganador_crc": precio_ganador,
                    "delta_vs_ganador_pct": round((precio_ganador - o["PRECIO_UNITARIO_CRC"]) / precio_ganador * 100, 2),
                    "mes": o["MES_PUBLICACION"],
                })
    out.sort(key=lambda x: -x["delta_vs_ganador_pct"])
    return {
        "perdidas_baratas": out[:limit or None],
        "total": len(out),
        "sobre": sobre("captacion (ofertas x adjudicaciones)", COBERTURA_CRUCE,
                       extra=["cola de revision, no conclusion: el motivo vive en el acta de estudio tecnico"]),
    }


def regimen_evaluacion(nro_sicop):
    """Regimen de evaluacion de un procedimiento (evaluacion_ofertas)."""
    rows = list(SicopEvaluacionOfertas.objects.filter(NRO_SICOP=nro_sicop).order_by("EVAL_ITEM_SEQNO"))
    return to_plain({"nro_sicop": nro_sicop, "factores": rows})


# ---- conjuntos recuperados (ofertas, lineas, proveedores, recepciones, recursos, ordenes, invitaciones) ----

def invitaciones_procedimiento(nro_sicop, limit=0, offset=0):
    """Quien fue invitado a un procedimiento (contratacion directa: la institucion
    elige a quien invitar). Usa gold_invitaciones (dedup, indices). limit=0 = SIN
    LIMITE. Devuelve total real y `truncado`."""
    from django.db import connection

    lim = int(limit) if limit and int(limit) > 0 else None
    off = max(0, int(offset or 0))
    rows, total = [], 0
    try:
        with connection.cursor() as cur:
            cur.execute('SELECT count(*) FROM sicop.gold_invitaciones WHERE "NRO_SICOP"=%s',
                        [nro_sicop])
            total = cur.fetchone()[0]
            sql = ('SELECT "NRO_SICOP","NUMERO_PROCEDIMIENTO","CEDULA_PROVEEDOR","NOMBRE_PROVEEDOR",'
                   '"CED_INSTITUCION","INSTITUCION","FECHA_INVITACION" FROM sicop.gold_invitaciones '
                   'WHERE "NRO_SICOP"=%s ORDER BY "FECHA_INVITACION"')
            params = [nro_sicop]
            if lim:
                sql += " LIMIT %s OFFSET %s"
                params += [lim, off]
            elif off:
                sql += " OFFSET %s"
                params += [off]
            cur.execute(sql, params)
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception:  # noqa: BLE001  (gold_invitaciones ausente -> cruda)
        qs = SicopInvitaciones.objects.filter(NRO_SICOP=nro_sicop).order_by("FECHA_INVITACION")
        total = qs.count()
        rows = list(qs[off: off + lim] if lim else qs[off:])
    return to_plain({"nro_sicop": nro_sicop, "invitados": rows, "total": total,
                     "devueltas": len(rows), "truncado": len(rows) < total})


def invitaciones_proveedor(cedula, limit=200, institucion=None, anio=None):
    """Procedimientos donde un proveedor fue invitado. Filtros opcionales por
    institucion (cedula) y anio (de publicacion del procedimiento). Devuelve el
    TOTAL real de coincidencias y `truncado` (si la lista supera `limit`), para
    que nunca se lea una lista recortada como si fuera completa.
    Usa gold_invitaciones (indice idx_ginv_ced) en vez de la cruda de 62M filas."""
    from django.db import connection

    limite = max(1, int(limit))
    cond = ['gi."CEDULA_PROVEEDOR"=%s']
    params = [cedula]
    if institucion:
        cond.append('gi."CED_INSTITUCION"=%s')
        params.append(institucion)
    if anio:
        cond.append('EXISTS (SELECT 1 FROM sicop_carteles c WHERE c."NRO_SICOP"=gi."NRO_SICOP" '
                    'AND c."FECHA_PUBLICACION" >= %s AND c."FECHA_PUBLICACION" < %s)')
        params.extend([f"{anio}-01-01", f"{int(anio) + 1}-01-01"])
    where = " AND ".join(cond)

    rows, total, total_procs = [], 0, 0
    try:
        with connection.cursor() as cur:
            cur.execute(f"SELECT count(*), count(distinct gi.\"NRO_SICOP\") "
                        f"FROM sicop.gold_invitaciones gi WHERE {where}", params)
            total, total_procs = cur.fetchone()
            cur.execute(
                'SELECT gi."NRO_SICOP", gi."NUMERO_PROCEDIMIENTO", gi."CED_INSTITUCION", '
                'gi."INSTITUCION", gi."FECHA_INVITACION" FROM sicop.gold_invitaciones gi '
                f'WHERE {where} ORDER BY gi."FECHA_INVITACION" DESC LIMIT %s',
                params + [limite])
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception:  # noqa: BLE001
        from .models import SicopCarteles

        qs = SicopInvitaciones.objects.filter(CEDULA_PROVEEDOR=cedula)
        if institucion:
            qs = qs.filter(CED_INSTITUCION=institucion)
        if anio:
            qs = qs.filter(NRO_SICOP__in=SicopCarteles.objects.filter(
                FECHA_PUBLICACION__year=int(anio)).values("NRO_SICOP"))
        total = qs.count()
        total_procs = qs.values("NRO_SICOP").distinct().count()
        rows = list(
            qs.values("NRO_SICOP", "NUMERO_PROCEDIMIENTO", "CED_INSTITUCION", "INSTITUCION",
                      "FECHA_INVITACION")
            .order_by("-FECHA_INVITACION")[:limite]
        )
    return to_plain({
        "cedula": cedula,
        "invitaciones": rows,
        "total": total,
        "total_procedimientos": total_procs,
        "devueltas": len(rows),
        "truncado": len(rows) < total,
        "nota": ("'total' = invitaciones (filas); 'total_procedimientos' = procedimientos "
                 "distintos. Usa el numero que necesites; NO cuentes a mano. Si truncado=True "
                 "hay mas de las devueltas: subi limit o filtra por institucion/anio."),
    })


def invitados_vs_ofertantes(nro_sicop):
    """Direccionamiento ex-ante: cuantos invitados vs cuantos ofertaron en un procedimiento."""
    from django.db import connection

    inv_ceds = set()
    try:
        with connection.cursor() as cur:
            cur.execute('SELECT "CEDULA_PROVEEDOR" FROM sicop.gold_invitaciones WHERE "NRO_SICOP"=%s', [nro_sicop])
            inv_ceds = {r[0] for r in cur.fetchall()}
    except Exception:  # noqa: BLE001
        inv_ceds = {i.CEDULA_PROVEEDOR for i in SicopInvitaciones.objects.filter(NRO_SICOP=nro_sicop)}
    ofertaron = list(GoldCompetenciaPorLinea.objects.filter(NRO_SICOP=nro_sicop))
    of_ceds = {o.CEDULA_PROVEEDOR for o in ofertaron}
    return to_plain({
        "nro_sicop": nro_sicop,
        "n_invitados": len(inv_ceds),
        "n_ofertaron": len(of_ceds),
        "invitados_que_no_ofertaron": len(inv_ceds - of_ceds),
        "oferto_sin_invitacion": len(of_ceds - inv_ceds),
        "tasa_respuesta_pct": round(len(of_ceds & inv_ceds) / len(inv_ceds) * 100, 1) if inv_ceds else None,
    })


def lineas_procedimiento(nro_sicop):
    """Cadena de linea de un procedimiento: lo que se pidio (cartel), se oferto y se adjudico."""
    from .models import SicopLineasCartel, SicopLineasOfertadas, SicopLineasAdjudicadas, SicopLineasContratadas, SicopLineasRecibidas

    def rows(model):
        return list(model.objects.filter(NRO_SICOP=nro_sicop)[:1000])

    return to_plain({
        "nro_sicop": nro_sicop,
        "lineas_cartel": rows(SicopLineasCartel),
        "lineas_ofertadas": rows(SicopLineasOfertadas),
        "lineas_adjudicadas": rows(SicopLineasAdjudicadas),
        "lineas_contratadas": rows(SicopLineasContratadas),
        "lineas_recibidas": rows(SicopLineasRecibidas),
    })


def proveedor_dim(cedula):
    """Registro del proveedor (dimension): tipo, tamano, zona, fechas de constitucion."""
    from .models import SicopProveedores

    row = SicopProveedores.objects.filter(CEDULA_PROVEEDOR=cedula).first()
    return to_plain(row)


def ordenes_proveedor(cedula, anio=None, limit=1000, institucion=None):
    """Ordenes de pedido de un proveedor (nivel EJECUCION). Total CRC sumable;
    monedas no CRC convertidas con el TC oficial del dia cuando esta disponible.
    Filtra por anio (elaboracion) e institucion (via el procedimiento de la orden)."""
    from .models import SicopAdjudicaciones, SicopCarteles, SicopOrdenesPedido

    qs = SicopOrdenesPedido.objects.filter(CEDULAPROVEEDOR=cedula)
    if anio:
        qs = qs.filter(FECHA_ELABORACION_ORDEN__year=anio)
    if institucion:
        sicops = set(SicopCarteles.objects.filter(CEDULA_INSTITUCION=institucion)
                     .values_list("NRO_SICOP", flat=True).distinct())
        sicops |= set(SicopAdjudicaciones.objects.filter(CEDULA=institucion)
                      .values_list("NRO_SICOP", flat=True).distinct())
        qs = qs.filter(NRO_SICOP__in=sicops)
    rows = list(qs.order_by("-FECHA_ELABORACION_ORDEN")[:limit or None])
    # TOTAL_ORDEN viene REPLICADO por linea: se deduplica por NRO_ORDEN (una orden
    # cuenta una vez) para no inflar ~3x ni contar lineas como si fueran ordenes.
    por_orden = {}
    for r in rows:
        if r.NRO_ORDEN not in por_orden:
            por_orden[r.NRO_ORDEN] = r
    ordenes_u = list(por_orden.values())
    tc_dia = _tc_del_dia()
    n_crc = sum(1 for r in ordenes_u if r.MONEDA_ORDEN == "CRC")
    otras = [r for r in ordenes_u if (r.MONEDA_ORDEN or "") not in ("", "CRC")]
    n_otras = len(otras)
    total_crc = float(sum((r.TOTAL_ORDEN or 0) for r in ordenes_u if r.MONEDA_ORDEN == "CRC"))
    total_otras_convertido = (float(sum((r.TOTAL_ORDEN or 0) for r in otras)) * tc_dia) if (tc_dia and n_otras) else None
    ordenes_plain = []
    for r in ordenes_u:
        d = {
            "NRO_ORDEN": r.NRO_ORDEN,
            "NRO_SICOP": r.NRO_SICOP,
            "NRO_CONTRATO": r.NRO_CONTRATO,
            "FECHA_ELABORACION": r.FECHA_ELABORACION_ORDEN.isoformat() if r.FECHA_ELABORACION_ORDEN else None,
            "MONEDA_ORDEN": r.MONEDA_ORDEN,
            "TOTAL_ORDEN": float(r.TOTAL_ORDEN) if r.TOTAL_ORDEN is not None else None,
            "ESTADO_ORDEN": r.ESTADO_ORDEN,
        }
        if tc_dia and (r.MONEDA_ORDEN or "") not in ("", "CRC") and r.TOTAL_ORDEN:
            d["TOTAL_ORDEN_CRC_EST"] = round(float(r.TOTAL_ORDEN) * tc_dia, 2)
        ordenes_plain.append(d)
    extra = ["TOTAL_ORDEN esta replicado por linea: totales solo deduplicados por NRO_ORDEN"]
    if tc_dia and n_otras:
        extra.append(f"monedas no CRC convertidas con el TC oficial del dia ({tc_dia}) -> TOTAL_ORDEN_CRC_EST por orden y total_otras_monedas_crc_est")
    elif n_otras:
        extra.append("monedas no CRC sin convertir (fallo consultar el TC del dia)")
    return to_plain({
        "cedula": cedula,
        "anio": anio,
        "institucion": institucion,
        "n_ordenes_muestra": len(ordenes_u),
        "n_filas_muestra": len(rows),
        "n_crc": n_crc,
        "n_otras_monedas": n_otras,
        "total_orden_crc_muestra": total_crc,
        "total_otras_monedas_crc_est": round(total_otras_convertido, 2) if total_otras_convertido is not None else None,
        "total_orden_crc_estimado_muestra": round(total_crc + total_otras_convertido, 2) if total_otras_convertido is not None else total_crc,
        "tc_oficial_dia": tc_dia,
        "ordenes": ordenes_plain,
        "sobre": sobre("ejecucion (ordenes de pedido)", None, extra=extra),
    })


def recursos_procedimiento(nro_sicop):
    """Recursos de objecion de un procedimiento con su desenlace."""
    from .models import SicopRecursos

    rows = list(SicopRecursos.objects.filter(NRO_SICOP=nro_sicop))
    return to_plain({"nro_sicop": nro_sicop, "recursos": rows})


# ---- FASE C: busqueda semantica (embeddings) ----

def _embed(texto):
    """Embed del texto via el servicio local (con prefijo 'query:' de e5-base)."""
    import os

    import requests

    url = os.environ.get("EMBEDDER_URL", "http://sicop_mcp-embedder-1:8500")
    try:
        r = requests.post(f"{url}/embed", json={"textos": [texto], "tipo": "query"}, timeout=30)
        r.raise_for_status()
        return r.json()["embeddings"][0]
    except Exception:  # noqa: BLE001
        return None


def buscar_productos_semantico(texto, limit=10):
    """FASE C: productos por similitud semantica + boost lexico (hybrid search).
    e5-base da similitudes planas; el boost por coincidencia trigram de los
    tokens del query sobre el texto embebido hace que el producto especifico
    (BATERIA PARA EQUIPO UPS) rankee por encima de los genericos (RESIDUO...)."""
    from django.db import connection

    vec = _embed(texto)
    if not vec:
        return {"error": "no se pudo embeber el texto (embedder caido)", "resultados": []}
    vec_str = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"

    # candidate pool: top-120 por coseno (pool amplio para re-rank)
    pool_sql = """
        SELECT e.ref_id AS codigo_cl, e.texto,
               1 - (e.embedding <=> %s::vector) AS sim
        FROM emb_doc e
        WHERE e.coleccion='PRODUCTO' AND e.embedding IS NOT NULL
        ORDER BY e.embedding <=> %s::vector
        LIMIT 120
    """
    tokens = [w for w in f_norm_py(texto).split()
              if len(w) > 4 and w not in {"para", "sobre", "con", "para", "como",
                                          "donde", "cuando", "cuanto", "entre"}]
    with connection.cursor() as cur:
        # pool: (a) semantico top-120 + (b) TODOS los que matchean tokens lexicos
        # (via trigram f_norm, indexado) -> el UPS "BATERIA PARA EQUIPO UPS" entra
        # aunque su sim coseno no llegue al top-120.
        cur.execute(pool_sql, [vec_str, vec_str])
        pool = {r[0]: (r[1], float(r[2])) for r in cur.fetchall()}
        if tokens:
            for tok in tokens:
                cur.execute(
                    "SELECT e.ref_id, e.texto, 1-(e.embedding <=> %s::vector) AS sim "
                    "FROM emb_doc e WHERE e.coleccion='PRODUCTO' AND e.embedding IS NOT NULL "
                    "AND f_norm(e.texto) LIKE %s ORDER BY e.embedding <=> %s::vector LIMIT 40",
                    [vec_str, f"%{tok}%", vec_str])
                for cod, txt, sim in cur.fetchall():
                    pool.setdefault(cod, (txt, float(sim)))
        # score por especificidad: matchear el token mas largo (bateria=7) vale mas
        # que el corto (para=4). score = sim + 0.25 * len(token_mas_largo_match).
        def _score(txt, sim):
            tn = f_norm_py(txt)
            best = max((len(tok) for tok in tokens if f" {tok} " in f" {tn} "), default=0)
            return float(sim) + 0.25 * best / 10.0  # hasta +0.175
        ranked = [{"codigo_cl": c, "texto": t, "sim": s,
                   "score": round(_score(t, s), 3)} for c, (t, s) in pool.items()]
        ranked.sort(key=lambda r: -r["score"])
        devueltas = ranked[:limit or None]
        return to_plain({
            "texto": texto,
            "resultados": devueltas,
            "devueltas": len(devueltas),
            "total_candidatos": len(ranked),
            "nota": ("ranking por similitud (pool: top-120 por coseno + coincidencias lexicas): "
                     "'devueltas' es la profundidad (K) pedida, no el universo."),
        })


def kb_buscar(pregunta, limit=5):
    """FASE C: busca en los documentos de conocimiento (08_kb) por similitud."""
    from django.db import connection

    vec = _embed(pregunta)
    if not vec:
        return {"error": "no se pudo embeber (embedder caido)", "resultados": []}
    vec_str = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
    lim = int(limit) if limit and int(limit) > 0 else None
    sql = """
        SELECT e.ref_id, e.texto, 1 - (e.embedding <=> %s::vector) AS sim
        FROM emb_doc e
        WHERE e.coleccion IN ('KB','NORMATIVA') AND e.embedding IS NOT NULL
        ORDER BY e.embedding <=> %s::vector
    """ + ("LIMIT %s" if lim else "LIMIT ALL")
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM emb_doc WHERE coleccion IN ('KB','NORMATIVA') "
                    "AND embedding IS NOT NULL")
        candidatos = cur.fetchone()[0]
        cur.execute(sql, ([vec_str, vec_str, lim] if lim else [vec_str, vec_str]))
        cols = [c[0] for c in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    return to_plain({
        "pregunta": pregunta,
        "resultados": rows,
        "devueltas": len(rows),
        "total_candidatos": candidatos,
        "nota": ("ranking por similitud: 'devueltas' es la profundidad (K) pedida, no el "
                 "universo; 'total_candidatos' es cuantos documentos hay para rankear."),
    })


# ---- FASE D: grafo (Apache AGE) ----

def _cypher(q):
    """Ejecuta una query Cypher contra el grafo 'sicop' via AGE. Devuelve lista
    de filas (cada celda es texto agtype)."""
    from django.db import connection

    with connection.cursor() as cur:
        try:
            cur.execute("LOAD 'age'")
            cur.execute("SET search_path = ag_catalog, public")
            cur.execute(f"SELECT * FROM cypher('sicop', $SICOP$ {q} $SICOP$) AS (x agtype)")
            return [r[0] for r in cur.fetchall()]
        finally:
            # no dejar search_path=ag_catalog,public en la conexion pooled: las
            # queries siguientes (p.ej. tools de invitaciones) resolverian mal.
            try:
                cur.execute("RESET search_path")
            except Exception:  # noqa: BLE001
                pass


def _ag_to_py(v):
    """Convierte un valor agtype (JSON-ish string) a Python."""
    import json

    s = str(v)
    if s.endswith("::vertex") or s.endswith("::edge"):
        s = s.split("::", 1)[0]
    try:
        return json.loads(s)
    except Exception:  # noqa: BLE001
        return s


def grafo_competidores(cedula, familia=None, limit=30):
    """FASE D: competidores de un proveedor en el grafo (aristas COMPITIO_CON).
    Con `familia` (6 digitos UNSPSC), filtra a los que compiten en esa familia
    (aristas COMPITE_EN) y devuelve quien gana mas."""
    ced, _ = _resolver_cedula(cedula, tipos=["PROVEEDOR"])
    if not ced:
        return {"error": f"no se pudo resolver '{cedula}'", "competidores": []}
    lim = int(limit) if limit and int(limit) > 0 else None
    limite_sql = f"LIMIT {lim}" if lim else ""
    if familia:
        fam = str(familia)[:6]
        q = (
            f"MATCH (p:Proveedor {{cedula: '{ced}'}})-[:COMPITE_EN]->(f:Familia {{familia: '{fam}'}}) "
            f"MATCH (o:Proveedor)-[r:COMPITE_EN]->(f) "
            f"WHERE o <> p "
            f"RETURN {{competidor: o.cedula, n_lineas: r.n_lineas, wins: r.wins, monto_crc: r.monto_crc}} "
            f"ORDER BY r.wins DESC {limite_sql}"
        )
        return {"cedula": ced, "familia": fam, "competidores": [_ag_to_py(r) for r in _cypher(q)]}
    rows = _cypher(
        f"MATCH (p:Proveedor {{cedula: '{ced}'}})-[r:COMPITIO_CON]-(o) "
        f"RETURN {{competidor: o.cedula, n_lineas: r.n_lineas, wins_a: r.wins_a, wins_b: r.wins_b}} "
        f"ORDER BY r.n_lineas DESC {limite_sql}"
    )
    return {"cedula": ced, "competidores": [_ag_to_py(r) for r in rows]}


# ---- FASE E: router en lenguaje natural ----

_STOP_QUERY_WORDS = {
    "cuantas", "cuantos", "cuanto", "cuanta", "quien", "quienes", "que",
    "como", "por", "para", "las", "los", "la", "el", "una", "un", "una",
    "con", "del", "en", "de", "y", "o", "a", "al", "ha", "han", "hace",
    "hecho", "hizo", "mas", "menos", "gana", "ganar", "compite", "compiten",
    "contra", "ficha", "perfil", "licitacion", "licitaciones", "sobre",
    "cual", "cuales", "donde", "cuando", "es", "son", "esta", "estan",
    "tiene", "tienen", "ver", "mira", "dame", "busca", "bueno", "todos",
    "todas", "este", "esta", "estos", "estas", "anio", "ano", "saco",
    "saca", "publico", "publica", "publicado", "publicada", "publicados",
    "publicadas", "publicar", "adjudico", "adjudica", "adjudicado",
    "adjudicada", "participo", "participa", "participado", "participar",
    "participacion", "participaciones", "oferto", "oferta", "ofrecio",
    "compro", "compra", "compro", "adquirio", "convocado", "convoco",
    "convocada", "saco", "sacado", "buscar", "que", "bien", "servicio",
    "tipo", "cualquier", "cartel", "carteles", "concurso", "convocatoria",
    "expediente", "procedimiento", "procedimientos", "publicada",
    "hay", "haber", "habia", "habra", "esas", "esos", "esa", "eso", "este",
    "esta", "estas", "estos", "vende", "venden", "vendo", "compra", "compran",
    "compro", "muchachos", "muchacho", "anduvo", "anda", "andar", "hacer",
    "hizo", "hacen", "hace", "ganaron", "ganan", "ganar", "ganado", "gano",
    "mira", "mire", "buscar", "busca", "busquen", "decime", "dame", "mostra",
    "aver", "chequea", "chequee", "revisa", "revisar", "cuentame", "dime",
    "cosas", "tema", "temas", "toda", "todo", "todos", "todas", "algo",
    "algunas", "algunos", "asi", "entonces", "pues", "tambien", "igual",
    "ahora", "recien", "hoy", "ayer", "pasado", "proximo", "siguiente",
    "mismo", "misma", "cualquier", "ninguna", "ninguno", "varias", "varios",
    # meses: son periodo, no producto (si no, "calzado en octubre" busca la
    # palabra 'octubre' dentro de DESC_LINEA y devuelve 0)
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
    "setiembre", "septiembre", "octubre", "noviembre", "diciembre",
    "ene", "feb", "abr", "jun", "jul", "ago", "sep", "oct", "nov", "dic",
    "mes", "meses",
    # conjugaciones de convocatoria/participacion
    "convoco", "convocaron", "convocadas", "convocados", "convocado",
    "convocada", "convocatoria", "convocatorias", "licitadas", "licitados",
    "licitado", "licitada", "sacaron", "salieron", "abrieron", "publicaron",
    "pidio", "pidieron", "solicito", "solicitaron", "requirio", "necesito",
    "necesitaron", "hubo", "hubieron", "existen", "existieron",
}

_INTENCIONES = [
    ("AGENDA", ["cierra", "cierran", "cierre", "vence", "vencen", "abre", "abren", "apertura", "aperturas", "se puede ofertar", "para ofertar", "plazo", "recepcion de ofertas", "presentar ofertas", "esta semana", "manana"]),
    ("FICHA_PROVEEDOR", ["ficha", "quien es", "perfil de", "proveedor", "empresa", "adjudicaciones de", "cuantas licitaciones", "cuanto ha ganado", "cuanto gana", "negocio de", "captacion", "ejecucion"]),
    ("MERCADO", ["mercado", "familia", "producto mas", "quienes proveen", "quien compra", "estructura de mercado"]),
    ("COMPETENCIA", ["compiten", "competencia", "rival", "contra quien", "cara a cara", "vs ", "versus", "quien gana", "compite"]),
    ("PROCEDIMIENTO", ["procedimiento", "expediente", "trazabilidad", "num sicop", "nro sicop", "como va", "en que etapa"]),
    ("BUSCAR_LICITACION", ["licitacion", "licitaciones", "cartel", "concurso", "saco", "publico", "adjudico", "participo", "participed", "oferto", "compro", "adquirio", "donde participa", "ha participado"]),
    ("PRECIO", ["precio", "cuanto cuesta", "paga de mas", "barato", "caro", "costo", "presupuesto"]),
    ("SPECS", ["especificacion", "spec", "atributo", "voltaje", "dimension", "capacidad", "tecnico"]),
    ("KB", ["por que", "como se", "que significa", "regla", "trampa", "dato", "conocimiento", "explicame"]),
    ("GRAFO", ["relacionado", "red de", "representante", "vinculos", "conecta", "cual es la relacion"]),
]

_TRAMPAS_NIVEL = {
    "adjudicaciones": "captacion (adjudicaciones)",
    "fact_oferta": "oferta",
    "ordenes_pedido": "ejecucion (ordenes de pedido)",
    "recepciones": "entrega (recepciones)",
}


# Ejemplos canonicos por intencion para el clasificador SEMANTICO (embeddings).
# Cubren el lenguaje natural ambiguo que las keywords no capturan. Se embeben una
# vez (cache en Redis) y la pregunta se clasifica contra el ejemplo mas cercano.
_EJEMPLOS_INTENCION = {
    "AGENDA": [
        "que licitaciones cierran manana",
        "que abre esta semana",
        "cuantas licitaciones vencen el 3 de diciembre",
        "que se puede ofertar en los proximos 7 dias",
        "que carteles cierran hoy",
        "agenda de aperturas de la proxima semana",
    ],
    "FICHA_PROVEEDOR": [
        "cuantas licitaciones ha ganado marluvas",
        "cuanto ha facturado sondel en total",
        "perfil de la empresa electro tecnica",
        "que tan grande es el negocio de sondel con el estado",
        "cuanto gana al anio la empresa 3101095926",
        "cartera de negocio de esosa",
    ],
    "BUSCAR_LICITACION": [
        "que licitaciones saco el ice este anio",
        "busca la licitacion de calzado del ice",
        "donde oferto sondel en la caja este anio",
        "que compro el ice en botas de seguridad",
        "en que concursos participo marluvas",
        "carteles de equipos de proteccion personal de este anio",
        "que hay de calzado con el ice",
        "las botas esas de la electrica",
        "quien le vende zapatos de seguridad al ice",
        "que licitaciones publico la junta de salud",
    ],
    "MERCADO": [
        "como es el mercado de equipos de seguridad",
        "quienes proveen calzado de seguridad en el pais",
        "estructura de mercado de la familia 461816",
        "que familias de productos son las mas grandes",
    ],
    "COMPETENCIA": [
        "contra quien compite sondel en equipo contra incendios",
        "cara a cara entre sondel y esosa",
        "quien le gana mas a marluvas en licitaciones",
        "competidores de la empresa 3101095926 en 461816",
    ],
    "PROCEDIMIENTO": [
        "como va la licitacion 2026XE-000001",
        "en que etapa esta el expediente 20251201265",
        "trazabilidad del procedimiento 20240317151",
        "verificar la licitacion 2026XE-000653",
    ],
    "PRECIO": [
        "cuanto cuesta una bota de seguridad",
        "quien paga de mas por el mismo producto",
        "precios de ups en distintas instituciones",
        "cuanto se pago por extintores el anio pasado",
    ],
    "SPECS": [
        "que especificaciones tiene la bota dielectrica",
        "voltaje y potencia de la ups modelo x",
        "atributos tecnicos del calzado de seguridad",
        "caracteristicas del producto 4618160492",
    ],
    "KB": [
        "por que el cartel habla en 16 digitos",
        "que significa mes de publicacion",
        "como se calcula el tipo de cambio",
        "que es la captacion versus la ejecucion",
    ],
    "GRAFO": [
        "cual es la relacion entre sondel y esosa",
        "representantes legales en comun entre proveedores",
        "red de empresas del representante x",
        "vinculos entre contratistas",
    ],
}

_CACHE_SEM = None  # cache en memoria del proceso: (lista_ejemplos_embebidos, labels)


def _clasificar_semantico(texto, top=3):
    """Clasifica la intencion por SIMILITUD SEMANTICA: embebe la pregunta y la
    compara (coseno) contra ejemplos canonicos de cada intencion (embebidos una
    vez, cache en memoria). Devuelve [(intencion, score), ...] ordenado. Si el
    embedder no responde, devuelve [] (el caller usa keywords como fallback)."""
    global _CACHE_SEM
    import math

    vec = _embed(texto)
    if not vec:
        return []

    # construir/cargar cache: ejemplos embebidos por intencion
    if _CACHE_SEM is None:
        ejemplos = []
        labels = []
        for intencion, frases in _EJEMPLOS_INTENCION.items():
            for fr in frases:
                ev = _embed("intencion: " + fr)
                if ev:
                    ejemplos.append(ev)
                    labels.append(intencion)
        if not ejemplos:
            return []
        _CACHE_SEM = (ejemplos, labels)

    ejemplos, labels = _CACHE_SEM
    # similitud coseno manual (evita numpy; 768-dim * ~50 ejemplos = trivial)
    def _cos(a, b):
        dot = sum(x * y for x, y in zip(a, b))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(x * x for x in b))
        return dot / (na * nb) if na and nb else 0.0

    scored = {}
    for ev, lab in zip(ejemplos, labels):
        s = _cos(vec, ev)
        if lab not in scored or s > scored[lab]:
            scored[lab] = s
    ranked = sorted(scored.items(), key=lambda kv: -kv[1])
    return ranked[:top]


_VERBOS_AGENDA = (
    "cierra", "cierran", "cierre", "vence", "vencen", "abre", "abren", "apertura",
    "anulacion", "se puede ofertar", "para ofertar", "plazo", "recepcion de ofertas",
    "presentar ofertas", "publico", "publicaron", "publicada", "publicadas",
    "publicado", "publicados", "salio", "salieron", "convocatoria", "saco",
    "convoco",
)
_PALABRAS_FECHA_AGENDA = tuple(_MESES_FECHA) + tuple(_DIAS_SEMANA) + (
    "hoy", "manana", "pasado manana", "ayer", "anteayer", "esta semana",
    "proxima semana", "semana que viene", "otra semana", "siguiente semana",
    "este mes", "mes que viene", "proximo mes", "siguiente mes", "fin de mes",
    "proximos dias", "siguientes dias",
)


def _es_consulta_agenda(texto):
    """True si la pregunta pide procedimientos POR FECHA (agenda), no por
    institucion/producto. Exige verbo de calendario + expresion de fecha: asi
    'cuantas licitaciones saco el ICE' no se desvia a la agenda."""
    import re

    t = f_norm_py(texto or "")
    if not t:
        return False
    tiene_verbo = any(v in t for v in _VERBOS_AGENDA)
    if not tiene_verbo:
        return False
    tiene_fecha = (
        any(p in t for p in _PALABRAS_FECHA_AGENDA)
        or bool(re.search(r"\b\d{1,2}[/-]\d{1,2}([/-]20\d{2})?\b", t))
        or bool(re.search(r"\b20\d{2}-\d{1,2}-\d{1,2}\b", t))
        or bool(re.search(rf"\b\d{{1,2}}\s+de\s+({'|'.join(_MESES_FECHA)})\b", t))
        or bool(re.search(r"\b(?:en|proximos|proximas|siguientes)\s+\d{1,2}\s+dias?\b", t))
    )
    if tiene_fecha:
        return True
    # "que se puede ofertar" / "que hay para ofertar": sin fecha explicita,
    # el caller usa la ventana por defecto (proximos 7 dias).
    return any(k in t for k in ("se puede ofertar", "para ofertar",
                                "que hay para ofertar", "donde ofertar"))


def _campo_agenda(texto):
    """'publicacion' si la pregunta habla de lo publicado; si no, 'apertura'."""
    t = f_norm_py(texto or "")
    if any(k in t for k in ("public", "salio", "salieron", "convocatoria",
                            "convoco", "saco")):
        if not any(k in t for k in ("cierra", "cierran", "cierre", "apertura",
                                    "abre", "abren", "vence", "vencen")):
            return "publicacion"
    return "apertura"


def _clasificar_intencion(texto, ner=None):
    """Clasifica la intencion: primero por keywords (rapido, determinista) y si
    queda GENERAL/KB ambiguo, refina por SEMANTICA (embeddings) para entender
    lenguaje natural coloquial sin necesidad de ser especifico."""
    t = f_norm_py(texto)
    mejor = ("GENERAL", 0)
    for nombre, kw in _INTENCIONES:
        score = sum(1 for k in kw if k in t)
        if score > mejor[1]:
            mejor = (nombre, score)
    nombre, score = mejor

    ner = ner or {}
    # un nro_sicop puntual en el texto -> expediente/trazabilidad, no busqueda libre
    if ner.get("nro_sicop"):
        return "PROCEDIMIENTO"
    # agenda por fecha: "que cierra manana", "que abre esta semana", "que se
    # publico en octubre". Va antes de las keywords de licitacion porque esas
    # mismas palabras aparecen en la pregunta y la desviarian a BUSCAR_LICITACION.
    if _es_consulta_agenda(texto):
        return "AGENDA"
    # preguntas de conteo/negocio de un proveedor ('cuantas licitaciones ha hecho
    # X', 'cuanto ha ganado X') -> FICHA, no busqueda de carteles sueltos.
    es_conteo = any(k in t for k in ("cuantas", "cuantos", "cuanto", "cuanta",
                                     "ha hecho", "ha ganado", "ha ganan", "negocio de"))
    if es_conteo and (ner.get("entidad") or ner.get("cedulas")):
        return "FICHA_PROVEEDOR"
    # preguntas de conocimiento -> KB, aunque mencionen 'carteles' u otra palabra
    # de la busqueda de licitaciones ('que dice la normativa sobre carteles
    # objetados' caia en BUSCAR_LICITACION y devolvia 0 procedimientos).
    if any(k in t for k in ("normativa", "reglamento", "que significa",
                            "como funciona", "definicion de", "ley de",
                            "la ley ", "que dice la ley")):
        return "KB"
    # 'busca/la licitacion de X' sin entidad de procedimiento puntual -> busqueda
    # por producto/institucion, salvo que sea 'cuantas licitaciones' (ficha).
    if score >= 1 and nombre == "BUSCAR_LICITACION":
        return "BUSCAR_LICITACION"
    # Si se resolvio un PROVEEDOR en el texto, es una pregunta de negocio sobre
    # donde participo/oferto/gano -> BUSCAR_LICITACION, aunque el clasificador de
    # keywords falle por typos ('licitaaciones', 'haaya', 'participed'). Excepcion:
    # si pide explicitamente la ficha/perfil, manda FICHA_PROVEEDOR.
    if (ner.get("proveedor") and nombre in ("GENERAL", "KB", "FICHA_PROVEEDOR")
            and not any(k in t for k in ("ficha", "perfil", "cartera"))):
        return "BUSCAR_LICITACION"
    # si las keywords no decidieron (GENERAL o empate debil) -> SEMANTICA: entender
    # lenguaje coloquial ('las botas esas de la electrica', 'que hay de calzado
    # con el ice'). Solo refina si la semantica tiene confianza razonable.
    if nombre in ("GENERAL", "KB"):
        sem = _clasificar_semantico(texto)
        if sem and sem[0][1] >= 0.35:
            # regla de negocio: si el texto menciona proveedor/institucion y la
            # semantica dice BUSCAR/FICHA, respetar la entidad
            return sem[0][0]
    return nombre


def _ner(texto):
    """Extrae entidades del texto: cedulas, nros sicop, familias y entidades por
    resolver (instituciones/proveedores). Estrategia por prioridad:
      1) tokens que son acronimos conocidos (ICE, CCSS, CNFL, etc.) -> alias exacto;
      2) fragmentos capitalizados (nombres propios de 1-2 palabras);
      3) n-gramas del resto, con tope de intentos baratos.
    Devuelve dict con cedulas, nro_sicop, familia, institucion, proveedor y entidad
    (la mejor). Evita resolver ruido de pregunta ('cuantas', 'licitacion')."""
    import re

    t = texto or ""
    out = {"cedulas": [], "nro_sicop": None, "familia": None,
           "institucion": None, "proveedor": None, "entidad": None}

    # --- cedulas explicitas ---
    for c in re.findall(r"\b\d{9,12}\b", t):
        out["cedulas"].append(c)
    # nro sicop: 11-12 digitos que empiezan con 20xx y suelen ser 2025XXXXXXXX
    m = re.search(r"\b(20\d{2}\d{5,8})\b", t)
    if m:
        out["nro_sicop"] = m.group(1)
    # familia unspsc: 6 u 8 digitos
    m = re.search(r"\b(\d{6,8})\b", t)
    if m and not any(m.group(1) == c for c in out["cedulas"]):
        out["familia"] = m.group(1)

    # --- tokenizacion original (con mayusculas) y normalizada ---
    orig_tokens = re.findall(r"[\wÁÉÍÓÚáéíóúÑñ.]+", t)
    tokens_norm = [f_norm_py(w) for w in orig_tokens]

    _STOP = {
        "cuantas", "cuantos", "cuanto", "cuanta", "quien", "quienes", "que",
        "como", "por", "para", "las", "los", "la", "el", "una", "un", "con",
        "del", "en", "de", "y", "o", "ha", "han", "hace", "hecho", "hizo",
        "mas", "menos", "gana", "ganar", "compite", "compiten", "contra",
        "ficha", "perfil", "licitacion", "licitaciones", "sobre", "cual",
        "cuales", "donde", "cuando", "es", "son", "esta", "estan", "tiene",
        "tienen", "ver", "mira", "dame", "busca", "bueno", "todos", "todas",
        "este", "esta", "estos", "estas", "anio", "ano", "saco", "saca",
        "publico", "publica", "publicado", "publicada", "publicados",
        "publicadas", "cartel", "carteles", "adjudico", "adjudica",
        "adjudicado", "participo", "participa", "participado", "oferto",
        "oferta", "compro", "compra", "adquirio", "buscar", "concurso",
        "convocatoria", "procedimiento",
    }

    def _intentar(fragmento, tipos=None, minimo=0.5):
        """Resolver un fragmento; devuelve el mejor match o None."""
        frag = f_norm_py(fragmento)
        if len(frag) < 2 or frag in _STOP:
            return None
        try:
            r = resolver(frag, limit=1, tipos=tipos)
        except Exception:  # noqa: BLE001
            return None
        if r and r[0]["score"] >= minimo:
            return r[0]
        return None

    candidatos = []

    # 1) acronimos en MAYUSCULAS (2-6 letras): ICE, CCSS, CNFL, RECOPE, JASEC...
    for w in orig_tokens:
        w_clean = re.sub(r"[.]", "", w)
        if w_clean.isupper() and 2 <= len(w_clean) <= 6 and w_clean.isalpha():
            candidatos.append(("acronimo", w_clean, 0.95))

    # 2) nombres propios: secuencias de 1-6 palabras que empiezan con mayuscula,
    #    permitiendo conectores 'de/del/de la' entre palabras capitalizadas
    #    (captura 'Instituto Costarricense de Electricidad', 'Caja Costarricense
    #    de Seguro Social', 'Municipalidad de San Jose', etc.).
    _CONEC = {"de", "del", "de", "la", "el", "los", "las"}
    i = 0
    while i < len(orig_tokens):
        w = orig_tokens[i]
        if w[:1].isupper() and len(w) > 1 and w not in _STOP:
            # extender mientras haya mayusculas o conectores entre mayusculas
            seq = [w]
            j = i + 1
            while j < len(orig_tokens):
                nw = orig_tokens[j]
                if nw[:1].isupper() and nw not in _STOP:
                    seq.append(nw)
                    j += 1
                elif nw in _CONEC and j + 1 < len(orig_tokens) and \
                        orig_tokens[j + 1][:1].isupper():
                    seq.append(nw)
                    seq.append(orig_tokens[j + 1])
                    j += 2
                else:
                    break
            # candidatos: la secuencia completa y prefijos de 2+ (para no perder
            # si el nombre real es mas corto que lo que capitalizo el usuario).
            # NUNCA emitir prefijos que terminen en conector ('...de'): son
            # fragmentos invalidos que resuelven a la institucion equivocada.
            for n in range(len(seq), 1, -1):
                if seq[n - 1] in _CONEC:
                    continue
                frag = " ".join(seq[:n])
                candidatos.append(("nombre", frag, 0.6))
            # la primera palabra sola como fallback
            candidatos.append(("nombre", w, 0.5))
            i = j
        else:
            i += 1

    # 3) palabras sueltas en minuscula que pueden ser alias/proveedor:
    #    'sondel', 'marluvas', 'esosa', 'electrica', 'ice' suelto, etc.
    #    Solo palabras "significativas" (>=3 letras, alfa, no stopword, no
    #    numeros). El resolver matchea por trigram contra alias_norm/nombre_norm
    #    asi que los alias coloquiales ('electrica') y marcas de proveedor
    #    ('sondel', 'marluvas') resuelven aunque esten en minuscula.
    #    NOTA: umbral minimo alto (0.75) para que verbos comunes ('vende',
    #    'anda', 'ganaron') NO resuelvan como proveedor por similitud casual.
    for i, w in enumerate(tokens_norm):
        if 3 <= len(w) <= 12 and w.isalpha() and w not in _STOP and \
           w not in {"con", "que", "para", "este", "esta", "una", "sus",
                     "sobre", "contra", "como", "mas", "menos", "pero",
                     "tambien", "para", "vende", "venden", "vender", "anda",
                     "andar", "anduvo", "ganaron", "ganar", "gano", "hace",
                     "hizo", "hacen", "mira", "dame", "aver"}:
            candidatos.append(("alias_corto", w, 0.75))
    # bigrama minuscula: 'la electrica' -> probar tambien el par
    for i in range(len(tokens_norm) - 1):
        a, b = tokens_norm[i], tokens_norm[i + 1]
        if b not in _STOP and 3 <= len(b) <= 12 and b.isalpha() and \
                a in {"la", "el", "los", "las", "don"}:
            candidatos.append(("alias_corto", f"{a} {b}", 0.72))

    # desempatar: probar en orden (acronimo, nombre 2pal, nombre 1pal, corto)
    visto = set()
    orden_prioridad = {"acronimo": 0, "alias_corto": 1, "nombre": 2}
    candidatos.sort(key=lambda c: (orden_prioridad[c[0]], -c[2]))
    mejores = {}          # tipo -> mejor entidad
    mejores_frag = {}     # tipo -> fragmento original
    intentos = 0
    for kind, frag, _min in candidatos:
        if frag in visto:
            continue
        visto.add(frag)
        if intentos >= 20:
            break
        intentos += 1
        # los acronimos en mayuscula y los alias cortos tipicos son de
        # instituciones: resolver primero como INSTITUCION. Tambien los nombres
        # que EMPIEZAN con palabra de institucion (instituto/caja/municipalidad/
        # ministerio/banco/caja/universidad/junta/consejo/ccss/mideplan/etc.)
        palabra0 = f_norm_py(frag.split()[0]) if frag else ""
        suena_inst = (palabra0 in {
            "instituto", "institucion", "caja", "municipalidad", "ministerio",
            "banco", "universidad", "junta", "consejo", "ccss", "poder",
            "superintendencia", "direccion", "secretaria", "hospital",
            "patronato", "colegio", "servicio", "recope", "aya",
        } or (kind == "acronimo")
                     or (kind == "alias_corto" and palabra0 in
                         {"ice", "ccss", "cnfl", "recope", "aya", "ina", "ins",
                          "ict", "mideplan", "mag", "poder", "aya", "aya"}))
        tipos = ["INSTITUCION"] if suena_inst else None
        r = _intentar(frag, tipos=tipos, minimo=_min)
        # si no matcheo como institucion, reintentar libre (p.ej. proveedor)
        if not r and tipos:
            r = _intentar(frag, minimo=_min)
        if r:
            t = r["tipo"]
            # quedarse con el mejor por tipo (institucion Y proveedor)
            if t not in mejores or r["score"] > mejores[t]["score"]:
                mejores[t] = r
                mejores_frag[t] = frag
            # si ya tenemos institucion y proveedor con buen score, cortar
            if ("INSTITUCION" in mejores and mejores["INSTITUCION"]["score"] >= 0.8
                    and "PROVEEDOR" in mejores and mejores["PROVEEDOR"]["score"] >= 0.8):
                break
    if mejores:
        # el "entidad" principal: preferir proveedor si hay ambos (ficha/competencia
        # se resuelve sobre el proveedor), sino la institucion.
        ent = mejores.get("PROVEEDOR") or mejores.get("INSTITUCION")
        out["entidad"] = ent
        out["entidad_match"] = mejores_frag.get(ent["tipo"])
        if "INSTITUCION" in mejores:
            out["institucion"] = mejores["INSTITUCION"]
            out.setdefault("institucion_match", mejores_frag.get("INSTITUCION"))
        if "PROVEEDOR" in mejores:
            out["proveedor"] = mejores["PROVEEDOR"]
    return out


def _termino_producto(texto, ner):
    """Deriva el termino de producto de la pregunta, quitando palabras de las
    entidades resueltas (institucion/proveedor) y verbos de busqueda.
    Ej: 'licitacion de calzado de seguridad que saco el ICE' -> 'calzado seguridad';
        'licitaciones donde Sondel oferto en el ICE' -> '' (solo entidades)."""
    import re

    t = f_norm_py(texto)
    stop = set(_STOP_QUERY_WORDS)
    for k in ("institucion_match", "proveedor_match", "entidad_match"):
        frag = ner.get(k)
        if frag:
            for w in f_norm_py(frag).split():
                if len(w) > 1:
                    stop.add(w)
    # tambien el nombre canonico de cada entidad (p.ej. 'instituto costarricense')
    for k in ("institucion", "proveedor", "entidad"):
        ent = ner.get(k)
        if isinstance(ent, dict):
            for w in f_norm_py(ent.get("nombre", "")).split():
                if len(w) > 2:
                    stop.add(w)
    palabras = [w for w in re.findall(r"[\w]+", t) if len(w) > 2 and w not in stop
                and not w.isdigit()]
    return " ".join(palabras)


_MESES_NOMBRE = {
    "enero": "01", "febrero": "02", "marzo": "03", "abril": "04",
    "mayo": "05", "junio": "06", "julio": "07", "agosto": "08",
    "setiembre": "09", "septiembre": "09", "octubre": "10",
    "noviembre": "11", "diciembre": "12",
}
_MESES_ABREV = {
    "ene": "01", "feb": "02", "mar": "03", "abr": "04", "may": "05",
    "jun": "06", "jul": "07", "ago": "08", "set": "09", "sep": "09",
    "oct": "10", "nov": "11", "dic": "12",
}


def _parse_mes(texto):
    """Normaliza un mes a 'AAAAMM'. Acepta 202610, 2026-10, 2026/10, '2026 10',
    'octubre 2026', 'oct 2026', 'octubre del 2026' y 'octubre' (anio de la base).
    Devuelve None si no hay mes reconocible."""
    import re

    if not texto:
        return None
    t = f_norm_py(texto)
    m = re.search(r"\b(20\d{2})[-/ ]?(0[1-9]|1[0-2])\b", t)
    if m:
        return m.group(1) + m.group(2)
    m = re.search(r"\b(20\d{2})(0[1-9]|1[0-2])\b", t)
    if m:
        return m.group(1) + m.group(2)
    num = None
    for nombre, mm in _MESES_NOMBRE.items():
        if re.search(rf"\b{nombre}\b", t):
            num = mm
            break
    if num is None:
        for abrev, mm in _MESES_ABREV.items():
            if re.search(rf"\b{abrev}\b", t):
                num = mm
                break
    if num is None:
        return None
    anio = re.search(r"\b(20\d{2})\b", t)
    if anio:
        return anio.group(1) + num
    # sin anio: el mes mas reciente de ese numero que exista en la base
    from .models import GoldMesPublicacion

    fila = (GoldMesPublicacion.objects.filter(MES_REAL__endswith=num)
            .order_by("-MES_REAL").values_list("MES_REAL", flat=True).first())
    return fila or None


def _periodo_consulta(texto):
    """(mes AAAAMM o None, anio o None) que pide la pregunta."""
    mes = _parse_mes(texto)
    anio = mes[:4] if mes else None
    if not anio:
        anio = _anio_consulta(texto, {})
    return mes, anio


def _anio_consulta(texto, ner):
    """Detecta el anio de la consulta: un 20XX explicito o 'este anio' -> anio
    actual (derivado de la maxima MES_PUBLICACION)."""
    import re

    m = re.search(r"\b(20\d{2})\b", texto or "")
    if m:
        return m.group(1)
    t = f_norm_py(texto)
    if any(w in t for w in ("este anio", "este ano", "el anio", "actual")):
        try:
            from .models import SicopCarteles
            from django.db.models import Max
            top = SicopCarteles.objects.aggregate(m=Max("MES_PUBLICACION"))["m"]
            if top and len(top) >= 4:
                return top[:4]
        except Exception:  # noqa: BLE001
            pass
    return None


# Sinonimos por palabra de producto: "calzado" tambien matchea "BOTA", "ZAPATO".
# Vive a nivel de modulo para que la busqueda de licitaciones y la agenda por
# fecha usen exactamente el mismo criterio.
_SINONIMOS_PRODUCTO = {
    "calzado": {"calzado", "zapato", "zapatos", "bota", "botas", "botin",
                "zapatillas", "calzado"},
    "zapato": {"calzado", "zapato", "zapatos", "botas", "bota", "calzado"},
    "bota": {"calzado", "zapato", "bota", "botas", "botin", "calzado"},
    "zapatos": {"calzado", "zapato", "zapatos", "bota", "botas", "botin"},
    "botas": {"calzado", "zapato", "bota", "botas", "botin"},
    "computadora": {"computadora", "computador", "computo", "pc", "laptop", "portatil"},
    "laptop": {"computadora", "computador", "laptop", "portatil", "notebook"},
    "impresora": {"impresora", "impresion"},
    "papel": {"papel", "papeleria", "resma"},
    "seguridad": {"seguridad"},
    "uniforme": {"uniforme", "uniforme", "vestimenta"},
    "medicamento": {"medicamento", "medicina", "farmaco", "farmaco", "droga"},
    "combustible": {"combustible", "gasolina", "diesel", "gasoil", "bunker", "carburante"},
    "llanta": {"llanta", "neumatico", "caucho", "cubierta"},
    "aceite": {"aceite", "lubricante", "lubricacion"},
    "alimento": {"alimento", "alimentacion", "comida", "viveres", "comestible"},
    "leche": {"leche", "lacteo"},
    "huevo": {"huevo", "huevos"},
    "carne": {"carne", "carnicos", "res", "pollo", "cerdo"},
    "desinfectante": {"desinfectante", "limpieza", "jabon", "desinfeccion"},
}


def procedimientos_buscar(institucion=None, proveedor=None, termino=None,
                          anio=None, mes=None, limit=0):
    """Busca licitaciones/procedimientos por institucion + termino de producto
    (calzado, UPS, etc.) y/o por proveedor participante. Cruza sicop_carteles
    (quien compro) con fact_requerimiento (lo que se pidio, DESC_LINEA) y con
    fact_oferta (quien oferto). Nivel: captacion (cartel) - ver trampa de
    subregistro si no hay adjudicacion."""
    from django.db import connection

    out = {"procedimientos": [], "sobre": sobre("captacion (cartel: lo que se pidio)",
           None, extra=["un cartel puede estar publicado sin adjudicacion aun",
                        "el termino se matchea sobre DESC_LINEA del requerimiento"])}
    try:
        if institucion:
            inst_ced = institucion.get("cedula") if isinstance(institucion, dict) else str(institucion)
        else:
            inst_ced = None
        if proveedor:
            prov_ced = proveedor.get("cedula") if isinstance(proveedor, dict) else str(proveedor)
        else:
            prov_ced = None
        termino = f_norm_py(termino or "").strip() or None
        mes = _parse_mes(mes) if mes else None
        if mes:
            anio = mes[:4]
        anio = anio or None
        if anio and not anio.isdigit():
            anio = None

        # sinonimos por palabra de producto (mapa unico a nivel de modulo)
        _SINONIMOS = _SINONIMOS_PRODUCTO

        def _grupos_termino(txt):
            """Divide el termino en grupos de sinonimos (uno por palabra).
            Devuelve lista de set de palabras: cada grupo debe matchear en el
            DESC_LINEA para que el cartel cuente."""
            palabras = [w for w in txt.split() if len(w) >= 4 and w not in
                        {"para", "tipo", "de", "con", "y", "del", "material"}]
            grupos = []
            for p in palabras:
                sinon = _SINONIMOS.get(p) or {p}
                grupos.append(sinon)
            return grupos

        grupos = _grupos_termino(termino) if termino else []

        def _cond_linea(alias, grupo_i):
            """Condicion SQL: el DESC_LINEA matchea el grupo de sinonimos.
            Devuelve (cond_sql_con_%s, lista_de_palabras) donde cada palabra se
            pasa como parametro ya con comodines (%%palabra%%)."""
            g = sorted(grupos[grupo_i])
            cond = " OR ".join(
                f"f_norm({alias}.\"DESC_LINEA\") LIKE %s"
                for _ in g)
            return f"({cond})", [f"%{w}%" for w in g]

        if grupos:
            cond_rm, params_rm = [], []
            for i in range(len(grupos)):
                c, pal = _cond_linea("rm", i)
                cond_rm.append(c)
                params_rm.extend(pal)
            cond_lineas_match = " AND ".join(cond_rm)          # alias rm
            cond_r2 = cond_lineas_match.replace("rm.", "r2.")  # alias r2
        else:
            cond_lineas_match = cond_r2 = "true"
            params_rm = []

        lim = int(limit) if limit and int(limit) > 0 else None
        sql_final = """
            WITH sel AS (
                SELECT c."NRO_SICOP" AS nro_sicop,
                       c."NRO_PROCEDIMIENTO" AS nro_proc,
                       c."TIPO_PROCEDIMIENTO" AS tipo,
                       c."MES_PUBLICACION" AS mes,
                       c."CEDULA_INSTITUCION" AS ced_inst,
                       c."FECHA_PUBLICACION" AS fecha_pub,
                       c."MONTO_EST" AS monto_est
                FROM sicop_carteles c
                WHERE (%s::text IS NULL OR c."CEDULA_INSTITUCION" = %s)
                  AND (%s::text IS NULL OR left(c."MES_PUBLICACION", 4) = %s)
                  AND (%s::text IS NULL OR COALESCE(
                         (SELECT m."MES_REAL" FROM gold_mes_publicacion m
                           WHERE m."NRO_SICOP" = c."NRO_SICOP"),
                         c."MES_PUBLICACION") = %s)
                  {sel_prov}
                ORDER BY c."MES_PUBLICACION" DESC, c."NRO_SICOP" DESC
            ),
            dedup AS (
                SELECT DISTINCT ON (nro_sicop) *
                FROM sel
                ORDER BY nro_sicop
            )
            {cte_match}, proc AS (
                SELECT s.*,
                       i."NOMBRE_INSTITUCION" AS institucion_nombre,
                       {sub_lineas_hit} AS lineas_hit,
                       (SELECT count(DISTINCT o."NRO_OFERTA") FROM fact_oferta o
                         WHERE o."NRO_SICOP" = s.nro_sicop) AS n_ofertas,
                       (SELECT count(*) FROM fact_oferta o
                         WHERE o."NRO_SICOP" = s.nro_sicop) AS n_registros_oferta,
                       COALESCE(NULLIF((SELECT count(DISTINCT la."NRO_LINEA")
                                          FROM sicop_lineas_adjudicadas la
                                         WHERE la."NRO_SICOP" = s.nro_sicop
                                           AND la."NRO_LINEA" IS NOT NULL), 0),
                                (SELECT count(DISTINCT fa."NRO_LINEA")
                                   FROM fact_adjudicacion fa
                                  WHERE fa."NRO_SICOP" = s.nro_sicop
                                    AND fa."NRO_LINEA" IS NOT NULL)) AS n_lineas_adjudicadas
                FROM dedup s
                LEFT JOIN (
                    SELECT DISTINCT ON ("CEDULA") "CEDULA", "NOMBRE_INSTITUCION"
                    FROM sicop_instituciones
                ) i ON i."CEDULA" = s.ced_inst
                WHERE (true)
                  {where_term}
                  AND (%s::text IS NULL OR EXISTS (SELECT 1 FROM fact_oferta o2
                         WHERE o2."NRO_SICOP" = s.nro_sicop AND o2."CEDULA_PROVEEDOR" = %s))
            )
            SELECT p.*,
                   {sub_ejemplo} AS lineas_ejemplo
            FROM proc p
            ORDER BY p.mes DESC, p.nro_sicop DESC
            {limit_sql}
        """.format(
            sel_prov=(
                f"AND EXISTS (SELECT 1 FROM fact_oferta ofv\n"
                f"            WHERE ofv.\"NRO_SICOP\" = c.\"NRO_SICOP\"\n"
                f"              AND ofv.\"CEDULA_PROVEEDOR\" = %s)"
            ) if prov_ced else "",
            cte_match=(
                ", match_lineas AS (\n"
                "    SELECT DISTINCT rm.\"NRO_SICOP\", rm.\"NUMERO_LINEA\", rm.\"DESC_LINEA\"\n"
                "    FROM fact_requerimiento rm\n"
                f"    WHERE {cond_lineas_match}\n)"
            ) if grupos else "",
            sub_lineas_hit=(
                "(SELECT count(DISTINCT ml.\"NUMERO_LINEA\") FROM match_lineas ml\n"
                "   WHERE ml.\"NRO_SICOP\" = s.nro_sicop)"
            ) if grupos else "0",
            where_term=(
                f"AND (%s::text IS NULL OR EXISTS (SELECT 1 FROM fact_requerimiento r2\n"
                f"       WHERE r2.\"NRO_SICOP\" = s.nro_sicop AND {cond_r2}))"
            ) if grupos else "",
            sub_ejemplo=(
                "(SELECT string_agg(DISTINCT left(ml2.\"DESC_LINEA\", 140), ' | ')\n"
                "  FROM (SELECT \"DESC_LINEA\", \"NUMERO_LINEA\" FROM match_lineas\n"
                "        WHERE \"NRO_SICOP\" = p.nro_sicop ORDER BY \"NUMERO_LINEA\" LIMIT 6) ml2)"
            ) if grupos else "NULL",
            limit_sql=("LIMIT %s" if lim else ""),
        )
        # orden de parametros (textual en sql_final):
        #   sel CTE:            inst, inst, anio, anio, [prov si sel_prov]
        #   match_lineas CTE:   params_rm (palabras con comodines)  [si grupos]
        #   proc where_term:    termino, luego params_rm otra vez (cond_r2)  [si grupos]
        #   proc where_prov:    prov, prov
        #   limit
        params = [inst_ced, inst_ced, anio, anio, mes, mes]
        if prov_ced:
            params += [prov_ced]
        if grupos:
            params += params_rm
        if grupos:
            params += [termino]
            params += params_rm
        params += [prov_ced, prov_ced]
        if lim:
            params += [lim]
        with connection.cursor() as cur:
            cur.execute(sql_final, params)
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        # resolver labels humanos de nro_sicop (procedimiento + institucion)
        labels = resolver_procedimientos([r["nro_sicop"] for r in rows])
        seen = set()
        uniq = []
        for r in rows:
            if r["nro_sicop"] in seen:
                continue
            seen.add(r["nro_sicop"])
            lab = labels.get(r["nro_sicop"]) or {}
            r["NRO_SICOP"] = r["nro_sicop"]
            r["NRO_PROCEDIMIENTO"] = r["nro_proc"]
            r["PROCEDIMIENTO_LABEL"] = lab.get("PROCEDIMIENTO_LABEL") or r["nro_proc"]
            r["tipo_procedimiento"] = r["tipo"]
            r["mes_publicacion"] = r["mes"]
            r["institucion"] = r["institucion_nombre"]
            r.pop("nro_proc", None)
            uniq.append(r)
        out["procedimientos"] = to_plain(uniq)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _familia_desde_termino(termino):
    """Mapea un termino de producto ('calzado seguridad') a la familia UNSPSC
    (6 digitos) mas frecuente en el catalogo. Devuelve None si no hay evidencia
    suficiente (menos de 3 productos): en ese caso NO se inventa una familia.

    Esto es lo que faltaba: el cartel dice "BOTA DE SEGURIDAD" y la consulta
    decia "calzado de seguridad"; buscar por texto deja fuera todo lo que usa
    otra palabra. La familia UNSPSC es el identificador estable.
    """
    from django.db import connection

    palabras = [w for w in f_norm_py(termino or "").split() if len(w) >= 4]
    if not palabras:
        return None
    try:
        with connection.cursor() as cur:
            cond = " AND ".join(["f_norm(\"DESCRIPCION\") LIKE %s"] * len(palabras))
            cur.execute(
                "SELECT left(\"FAMILIA_UNSPSC\", 6) AS fam, count(*) AS n "
                "FROM gold_catalogo_productos "
                f"WHERE {cond} AND \"FAMILIA_UNSPSC\" IS NOT NULL "
                "GROUP BY 1 ORDER BY n DESC LIMIT 1",
                [f"%{w}%" for w in palabras],
            )
            fila = cur.fetchone()
    except Exception:  # noqa: BLE001
        return None
    if not fila or fila[1] < 3:
        return None
    return str(fila[0])


def procedimientos_familia(familia_unspsc, mes=None, anio=None, institucion=None,
                           limit=0):
    """Licitaciones (cartel) que incluyen al menos una linea de la familia
    UNSPSC, con el mes de publicacion REAL (gold_mes_publicacion) y no
    MES_PUBLICACION (que es el zip donde se vio la fila por primera vez).

    familia_unspsc: prefijo de CODIGO_CL (4, 6 u 8 digitos; 461816 = calzado de
    proteccion). mes: 'AAAAMM' o texto ('octubre 2026'). Nivel: captacion.
    """
    from django.db import connection

    out = {"familia_unspsc": familia_unspsc, "procedimientos": [],
           "sobre": sobre("captacion (cartel: lo que se pidio)",
                          None, extra=["mes de publicacion REAL (FECHA_PUBLICACION)",
                                       "un cartel puede estar publicado sin adjudicacion aun"])}
    try:
        fam = str(familia_unspsc or "").strip()
        if not fam.isdigit() or len(fam) < 4:
            out["error"] = "familia_unspsc debe ser el prefijo UNSPSC (ej 461816)"
            return out
        mes = _parse_mes(mes) if mes else None
        if mes:
            anio = mes[:4]
        anio = str(anio) if anio and str(anio).isdigit() else None
        inst_ced = (institucion.get("cedula") if isinstance(institucion, dict)
                    else (str(institucion) if institucion else None))
        lim = int(limit) if limit and int(limit) > 0 else None

        sql = """
            WITH fam AS (
                SELECT "NRO_SICOP" AS nro,
                       count(DISTINCT "NUMERO_LINEA") AS lineas_familia,
                       string_agg(DISTINCT left("DESC_LINEA", 130), ' | ') AS ejemplo
                FROM fact_requerimiento
                WHERE left("CODIGO_CL", %s) = %s
                GROUP BY 1
            ), tot AS (
                SELECT "NRO_SICOP" AS nro,
                       count(DISTINCT "NUMERO_LINEA") AS lineas_totales
                FROM fact_requerimiento
                GROUP BY 1
            ), inst AS (
                SELECT DISTINCT ON ("CEDULA") "CEDULA", "NOMBRE_INSTITUCION"
                FROM sicop_instituciones
            )
            SELECT c."NRO_SICOP" AS nro_sicop,
                   c."NRO_PROCEDIMIENTO" AS nro_proc,
                   c."TIPO_PROCEDIMIENTO" AS tipo,
                   c."FECHA_PUBLICACION" AS fecha_pub,
                   c."MONTO_EST" AS monto_est,
                   COALESCE(m."MES_REAL", c."MES_PUBLICACION") AS mes,
                   i."NOMBRE_INSTITUCION" AS institucion,
                   f.lineas_familia, t.lineas_totales, f.ejemplo
            FROM fam f
            JOIN sicop_carteles c ON c."NRO_SICOP" = f.nro
            JOIN tot t ON t.nro = c."NRO_SICOP"
            LEFT JOIN gold_mes_publicacion m ON m."NRO_SICOP" = c."NRO_SICOP"
            LEFT JOIN inst i ON i."CEDULA" = c."CEDULA_INSTITUCION"
            WHERE (%s::text IS NULL
                   OR COALESCE(m."MES_REAL", c."MES_PUBLICACION") = %s)
              AND (%s::text IS NULL
                   OR left(COALESCE(m."MES_REAL", c."MES_PUBLICACION"), 4) = %s)
              AND (%s::text IS NULL OR c."CEDULA_INSTITUCION" = %s)
            ORDER BY c."FECHA_PUBLICACION" DESC, c."NRO_SICOP"
        """
        params = [len(fam), fam, mes, mes, anio, anio, inst_ced, inst_ced]
        if lim:
            sql += " LIMIT %s"
            params.append(lim)
        with connection.cursor() as cur:
            cur.execute(sql, params)
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        labels = resolver_procedimientos([r["nro_sicop"] for r in rows])
        seen, uniq = set(), []
        for r in rows:
            if r["nro_sicop"] in seen:
                continue
            seen.add(r["nro_sicop"])
            lab = labels.get(r["nro_sicop"]) or {}
            r["NRO_SICOP"] = r["nro_sicop"]
            r["NRO_PROCEDIMIENTO"] = r["nro_proc"]
            r["PROCEDIMIENTO_LABEL"] = lab.get("PROCEDIMIENTO_LABEL") or r["nro_proc"]
            r["MES_REAL"] = r["mes"]
            r["LINEAS_FAMILIA"] = r["lineas_familia"]
            r["LINEAS_TOTALES"] = r["lineas_totales"]
            for k in ("nro_sicop", "nro_proc", "mes", "lineas_familia",
                      "lineas_totales"):
                r.pop(k, None)
            uniq.append(r)
        out["procedimientos"] = to_plain(uniq)
        out["total"] = len(uniq)
        if mes:
            out["mes_real"] = mes
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


# ---------------------------------------------------------------------------
# AGENDA POR FECHA: que cierra / que abre / que se publico
# ---------------------------------------------------------------------------
# El corpus no tenia indice por fecha: sicop_tiempos_por_etapa barria desde 2020
# sin offset y ninguna tool filtraba por FECHAH_APERTURA. El dato siempre estuvo
# en la fuente (sicop_carteles.FECHAH_APERTURA, con indice propio). Aca se expone,
# resolviendo de paso los tres agujeros que impedian responder "que cierra manana":
#   1) carteles objetados/recurridos (la apertura puede correrse)
#   2) montos simbolicos (<= 1) que no son presupuesto
#   3) corte de datos (hasta que fecha hay carteles cargados)


def _hoy_cr():
    """Fecha de HOY en Costa Rica (America/Costa_Rica), no en UTC."""
    try:
        from django.utils import timezone

        return timezone.localdate()
    except Exception:  # noqa: BLE001
        return date.today()


def _fecha_iso(valor):
    """date desde date/datetime o texto 'YYYY-MM-DD' / 'DD/MM/YYYY'. None si no."""
    import re

    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    v = str(valor or "").strip()
    if not v:
        return None
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", v)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", v)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def _fin_de_mes(d):
    if d.month == 12:
        return date(d.year, 12, 31)
    return date(d.year, d.month + 1, 1) - timedelta(days=1)


def _parse_fecha_rango(texto, hoy=None):
    """Traduce una expresion de fecha en lenguaje natural a (desde, hasta).

    Acepta 'hoy', 'manana', 'pasado manana', 'ayer', 'esta semana',
    'la proxima semana', 'este mes', 'el proximo mes', 'en 10 dias',
    'el lunes', '3 de diciembre', 'del 3 al 5 de diciembre', '3/12',
    '2026-12-03' y 'diciembre 2026'. Devuelve (None, None) si no hay fecha:
    el caller decide el rango por defecto (no se inventa una fecha).
    """
    import re

    t = f_norm_py(texto or "")
    if not t:
        return None, None
    h = hoy or _hoy_cr()

    # 1) rango explicito con nombre de mes: "del 3 al 5 de diciembre de 2026"
    meses = "|".join(_MESES_FECHA)
    m = re.search(
        rf"(?:del|desde el|entre el)?\s*(\d{{1,2}})\s*(?:al|hasta el|y)\s*"
        rf"(\d{{1,2}})\s+de\s+({meses})(?:\s+(?:de|del)\s+(20\d{{2}}))?", t)
    if m:
        mm = _MESES_FECHA[m.group(3)]
        aa = int(m.group(4)) if m.group(4) else h.year
        try:
            return date(aa, mm, int(m.group(1))), date(aa, mm, int(m.group(2)))
        except ValueError:
            pass

    # 2) fecha explicita numerica: 2026-12-03 / 3/12/2026 / 03-12-2026
    m = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", t)
    if m:
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return d, d
        except ValueError:
            pass
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b", t)
    if m:
        try:
            d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            return d, d
        except ValueError:
            pass
    m = re.search(r"\b(\d{1,2})/(\d{1,2})\b", t)
    if m:
        try:
            d = date(h.year, int(m.group(2)), int(m.group(1)))
            if (h - d).days > 30:  # 3/1 en diciembre es del anio siguiente
                d = date(h.year + 1, int(m.group(2)), int(m.group(1)))
            return d, d
        except ValueError:
            pass

    # 3) relativos
    if "pasado manana" in t:
        d = h + timedelta(days=2)
        return d, d
    if re.search(r"\bmanana\b", t):
        d = h + timedelta(days=1)
        return d, d
    if re.search(r"\bhoy\b", t):
        return h, h
    if "anteayer" in t or "antiayer" in t:
        d = h - timedelta(days=2)
        return d, d
    if re.search(r"\bayer\b", t):
        d = h - timedelta(days=1)
        return d, d

    # 4) semanas
    if any(k in t for k in ("semana que viene", "proxima semana", "otra semana",
                            "siguiente semana")):
        lunes = h + timedelta(days=(7 - h.weekday()))
        return lunes, lunes + timedelta(days=6)
    if any(k in t for k in ("esta semana", "semana actual", "semana en curso")):
        return h, h + timedelta(days=6 - h.weekday())

    # 5) meses (rango completo)
    if any(k in t for k in ("mes que viene", "proximo mes", "siguiente mes")):
        primero = date(h.year + (1 if h.month == 12 else 0),
                       1 if h.month == 12 else h.month + 1, 1)
        return primero, _fin_de_mes(primero)
    if any(k in t for k in ("este mes", "mes actual", "mes en curso", "fin de mes")):
        return h, _fin_de_mes(h)

    # 6) "en los proximos 10 dias" / "siguientes 5 dias"
    m = re.search(r"\b(?:en|proximos|proximas|siguientes)\s+(?:los\s+|las\s+)?"
                  r"(\d{1,2})\s+dias?\b", t)
    if m:
        return h, h + timedelta(days=int(m.group(1)))

    # 7) dia de la semana: "el lunes", "el proximo viernes"
    for nombre, idx in _DIAS_SEMANA.items():
        if re.search(rf"\b{nombre}\b", t):
            delta = (idx - h.weekday()) % 7
            if delta == 0 and "proximo" in t:
                delta = 7
            d = h + timedelta(days=delta)
            return d, d

    # 8) "3 de diciembre [de 2026]"
    m = re.search(rf"\b(\d{{1,2}})\s+de\s+({meses})(?:\s+(?:de|del)\s+(20\d{{2}}))?", t)
    if m:
        mm = _MESES_FECHA[m.group(2)]
        aa = int(m.group(3)) if m.group(3) else h.year
        if not m.group(3) and mm < h.month:
            aa += 1
        try:
            d = date(aa, mm, int(m.group(1)))
            return d, d
        except ValueError:
            pass

    # 9) solo el mes: "diciembre", "diciembre 2026"
    for nombre, mm in _MESES_FECHA.items():
        if re.search(rf"\b{nombre}\b", t):
            m_anio = re.search(r"\b(20\d{2})\b", t)
            aa = int(m_anio.group(1)) if m_anio else h.year
            primero = date(aa, mm, 1)
            return primero, _fin_de_mes(primero)

    return None, None


def _monto_info(monto):
    """(confiable, nota) del MONTO_EST de un cartel.

    La fuente publica montos simbolicos de 1 (placeholder) en cientos de
    carteles: sumarlos contamina cualquier total. Se marcan y se excluyen.
    """
    if monto is None:
        return False, "sin monto estimado en el cartel"
    try:
        v = Decimal(str(monto))
    except Exception:  # noqa: BLE001
        return False, "monto ilegible en la fuente"
    if v <= 1:
        return False, "monto simbolico (<= 1): placeholder de la fuente, no es presupuesto"
    return True, None


def _grupo_estado(stat, objetado=False, recurrido=False):
    """Estado normalizado del cartel (una sola etiqueta estable)."""
    s = f_norm_py(stat or "")
    if objetado or s.startswith("objetado"):
        return "OBJETADO"
    if "apelacion" in s or "revocacion" in s or recurrido:
        return "RECURRIDO"
    if s in ("publicado", "en recepcion de ofertas", "en apertura"):
        return "EN_OFERTA"
    if "evaluacion" in s:
        return "EN_EVALUACION"
    if "adjudicad" in s or "firme" in s:
        return "ADJUDICADO"
    if "contrato" in s:
        return "CONTRATADO"
    if any(k in s for k in ("desierto", "infructuoso", "sin efecto", "nulidad")):
        return "CERRADO_SIN_ADJUDICACION"
    return "OTRO"


def _cond_texto_sql(texto, alias="c"):
    """Condicion SQL que matchea el OBJETO del cartel con el termino y sus
    sinonimos ('calzado' -> bota/zapato). Devuelve (sql, params)."""
    palabras = [w for w in f_norm_py(texto or "").split()
                if len(w) >= 4 and w not in {"para", "tipo", "con", "del", "material"}]
    if not palabras:
        return "true", []
    conds, params = [], []
    for p in palabras:
        sinon = sorted(_SINONIMOS_PRODUCTO.get(p) or {p})
        sub = " OR ".join([f"f_norm(coalesce({alias}.\"CARTEL_NM\",'')) LIKE %s"] * len(sinon))
        conds.append(f"({sub})")
        params.extend([f"%{w}%" for w in sinon])
    return " AND ".join(conds), params


def _corte_agenda(hoy=None):
    """Bloque de frescura: hasta que fecha hay carteles cargados.

    Sin esto, un "no hay nada" se confunde con "no hay nada en la fuente". El
    corte se calcula con el dato real, no con una constante hardcodeada.
    """
    hoy = hoy or _hoy_cr()
    out = {"hoy": hoy.isoformat(), "datos_hasta": None, "ultima_carga": None,
           "dias_desde_ultima_publicacion": None, "frescura": "DESCONOCIDA",
           "aperturas_futuras": None, "nota": ""}
    try:
        from django.db import connection

        with connection.cursor() as cur:
            cur.execute('SELECT max("FECHA_PUBLICACION"), max("MES_ZIP"), '
                        'count(*) FILTER (WHERE "FECHAH_APERTURA" >= now()) '
                        'FROM sicop_carteles')
            pub, meszip, futuras = cur.fetchone()
    except Exception as exc:  # noqa: BLE001
        out["nota"] = f"no se pudo leer el corte de datos ({type(exc).__name__})"
        return out
    out["ultima_carga"] = meszip
    out["aperturas_futuras"] = int(futuras or 0)
    if pub:
        out["datos_hasta"] = pub.isoformat()
        dias = (hoy - pub).days
        out["dias_desde_ultima_publicacion"] = dias
        out["frescura"] = "AL_DIA" if dias <= 2 else ("ACEPTABLE" if dias <= 5 else "ATRASADA")
        out["nota"] = (f"carteles cargados hasta el {pub} ({dias} dia(s) antes de hoy). "
                       "Un cartel publicado despues de esa fecha puede faltar en la "
                       "base: no significa que no exista en SICOP.")
    return out


def procedimientos_por_fecha(fecha=None, desde=None, hasta=None, campo="apertura",
                             institucion=None, estado=None, tipo=None, texto=None,
                             limit=0, offset=0):
    """Licitaciones por FECHA de apertura (cierre de ofertas) o de publicacion.

    fecha: lenguaje natural ('manana', 'esta semana', '3 de diciembre').
    desde/hasta: rango exacto 'YYYY-MM-DD' (tienen prioridad sobre `fecha`).
    campo: 'apertura' (default) o 'publicacion'.
    El objeto del cartel sale de CARTEL_NM (disponible tambien en procedimientos
    vivos, donde lineas_cartel esta vacio).
    """
    from django.db import connection
    from django.utils import timezone

    hoy = _hoy_cr()
    supuesto = None
    d1 = _fecha_iso(desde)
    d2 = _fecha_iso(hasta)
    if d1 or d2:
        d1 = d1 or d2
        d2 = d2 or d1
        if d1 > d2:
            d1, d2 = d2, d1
    elif fecha:
        d1, d2 = _parse_fecha_rango(fecha, hoy)
        if not d1:
            d1, d2 = hoy, hoy + timedelta(days=7)
            supuesto = (f"no se reconocio una fecha en '{fecha}': se muestran las "
                        "aperturas de los proximos 7 dias")
    else:
        d1, d2 = hoy, hoy + timedelta(days=7)
        supuesto = "sin fecha explicita: aperturas de los proximos 7 dias"

    campo = "publicacion" if f_norm_py(str(campo or "")).startswith("publi") else "apertura"
    cond_texto, params_texto = _cond_texto_sql(texto)

    # --- WHERE sobre sicop_carteles (usa el indice de FECHAH_APERTURA) ---
    if campo == "apertura":
        try:
            desde_ts = timezone.make_aware(datetime(d1.year, d1.month, d1.day))
            hasta_ts = timezone.make_aware(datetime(d2.year, d2.month, d2.day)) + timedelta(days=1)
        except Exception:  # noqa: BLE001
            desde_ts = datetime(d1.year, d1.month, d1.day)
            hasta_ts = datetime(d2.year, d2.month, d2.day) + timedelta(days=1)
        where = ['c."FECHAH_APERTURA" >= %s', 'c."FECHAH_APERTURA" < %s']
        params = [desde_ts, hasta_ts]
    else:
        where = ['c."FECHA_PUBLICACION" >= %s', 'c."FECHA_PUBLICACION" <= %s']
        params = [d1, d2]

    if institucion:
        ced = None
        try:
            ced, _ = _resolver_cedula(institucion, tipos=["INSTITUCION"])
        except Exception:  # noqa: BLE001
            ced = None
        if ced:
            where.append('c."CEDULA_INSTITUCION" = %s')
            params.append(str(ced))
        else:
            where.append('c."CEDULA_INSTITUCION" IN (SELECT "CEDULA" FROM '
                         'sicop_instituciones WHERE f_norm("NOMBRE_INSTITUCION") LIKE %s)')
            params.append(f"%{f_norm_py(str(institucion))}%")

    if tipo:
        where.append('f_norm(coalesce(c."TIPO_PROCEDIMIENTO",\'\')) LIKE %s')
        params.append(f"%{f_norm_py(str(tipo))}%")

    if cond_texto and cond_texto != "true":
        where.append(cond_texto)
        params.extend(params_texto)

    cte = f"""
        WITH base AS (
            SELECT DISTINCT ON (c."NRO_SICOP")
                   c."NRO_SICOP" AS nro,
                   c."NRO_PROCEDIMIENTO" AS proc,
                   c."CEDULA_INSTITUCION" AS ced,
                   c."FECHA_PUBLICACION" AS pub,
                   c."FECHAH_APERTURA" AS ap,
                   c."MONTO_EST" AS monto,
                   c."CARTEL_STAT" AS stat,
                   c."CARTEL_NM" AS objeto,
                   c."CLAS_OBJ" AS clas,
                   c."TIPO_PROCEDIMIENTO" AS tipo,
                   c."MODALIDAD_PROCEDIMIENTO" AS modalidad,
                   c."DES_EXCEPCION" AS excepcion
            FROM sicop_carteles c
            WHERE {' AND '.join(where)}
            ORDER BY c."NRO_SICOP", c."MES_ZIP" DESC NULLS LAST, c.id DESC
        ), j AS (
            SELECT b.*,
                   i."NOMBRE_INSTITUCION" AS inst,
                   (o."NRO_SICOP" IS NOT NULL) AS en_objetados,
                   r."TIPO_RECURSO" AS rec_tipo,
                   r."RESULTADO" AS rec_resultado,
                   r."PROSPERO" AS rec_prospero
            FROM base b
            LEFT JOIN (
                SELECT DISTINCT ON ("CEDULA") "CEDULA", "NOMBRE_INSTITUCION"
                FROM sicop_instituciones
            ) i ON i."CEDULA" = b.ced
            LEFT JOIN (
                SELECT DISTINCT "NRO_SICOP" FROM gold_carteles_objetados
            ) o ON o."NRO_SICOP" = b.nro
            LEFT JOIN (
                SELECT DISTINCT ON ("NRO_SICOP")
                       "NRO_SICOP", "TIPO_RECURSO", "RESULTADO", "PROSPERO"
                FROM gold_recursos_desenlace
                ORDER BY "NRO_SICOP", "FECHA_PRESENTACION_RECURSO" DESC NULLS LAST
            ) r ON r."NRO_SICOP" = b.nro
        )
    """

    # --- filtro de estado (sobre j: ya tiene objetado/recurrido resueltos) ---
    est = f_norm_py(str(estado or ""))
    w_est, p_est = [], []
    if est and est not in ("todos", "todas", "todo", "cualquiera"):
        if est.startswith("vivo") or est in ("abierto", "abierta", "abiertos",
                                             "abiertas", "vigente", "vigentes",
                                             "ofertando", "en curso"):
            w_est.append("f_norm(coalesce(j.stat,'')) IN ('publicado','en recepcion "
                         "de ofertas','en apertura','objetado','apelacion o revocacion')")
        elif est.startswith("objetad"):
            w_est.append("(j.en_objetados OR f_norm(coalesce(j.stat,'')) LIKE 'objetado%%')")
        elif est.startswith("recurrid"):
            w_est.append("j.rec_tipo IS NOT NULL")
        else:
            w_est.append("f_norm(coalesce(j.stat,'')) LIKE %s")
            p_est.append(f"%{est}%")
    where_est = (" WHERE " + " AND ".join(w_est)) if w_est else ""

    try:
        with connection.cursor() as cur:
            # 1) agregados: total + por dia + por institucion (una sola pasada)
            cur.execute(cte + f"""
                SELECT COALESCE((j.ap AT TIME ZONE 'America/Costa_Rica')::date, j.pub) AS dia,
                       j.ced, j.inst,
                       count(*) AS n,
                       sum(j.monto) FILTER (WHERE j.monto > 1) AS monto_ok,
                       count(*) FILTER (WHERE j.monto IS NULL OR j.monto <= 1) AS sin_monto,
                       count(*) FILTER (WHERE j.en_objetados
                                          OR f_norm(coalesce(j.stat,'')) LIKE 'objetado%%') AS objetados
                FROM j{where_est}
                GROUP BY 1, 2, 3
                ORDER BY 1, 4 DESC
            """, params + p_est)
            agg = cur.fetchall()

            # 2) detalle paginado
            lim = int(limit) if limit and int(limit) > 0 else None
            off = max(0, int(offset or 0))
            sql_det = cte + f"""
                SELECT j.nro, j.proc, j.inst, j.ced, j.tipo, j.modalidad,
                       j.objeto, j.clas, j.excepcion, j.pub,
                       to_char(j.ap AT TIME ZONE 'America/Costa_Rica',
                               'YYYY-MM-DD"T"HH24:MI') AS ap_local,
                       j.ap, j.monto, j.stat, j.en_objetados,
                       j.rec_tipo, j.rec_resultado, j.rec_prospero
                FROM j{where_est}
                ORDER BY (j.ap IS NULL), j.ap, j.nro
            """
            if lim:
                sql_det += " LIMIT %s OFFSET %s"
                cur.execute(sql_det, params + p_est + [lim, off])
            else:
                if off:
                    sql_det += " LIMIT 100000 OFFSET %s"
                    cur.execute(sql_det, params + p_est + [off])
                else:
                    cur.execute(sql_det, params + p_est)
            cols = [c[0] for c in cur.description]
            detalle = [dict(zip(cols, r)) for r in cur.fetchall()]
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}",
                "consulta": {"campo": campo, "desde": d1.isoformat(),
                             "hasta": d2.isoformat()}}

    total = sum(int(r[3] or 0) for r in agg)
    por_dia, por_inst = {}, {}
    for dia, ced, inst, n, monto_ok, sin_monto, objetados in agg:
        k = dia.isoformat() if hasattr(dia, "isoformat") else str(dia)
        d = por_dia.setdefault(k, {"FECHA": k, "n": 0, "monto_estimado_crc": 0.0})
        d["n"] += int(n or 0)
        d["monto_estimado_crc"] += float(monto_ok or 0)
        nombre = inst or f"(institucion {ced})"
        g = por_inst.setdefault(nombre, {"INSTITUCION": nombre, "n": 0,
                                         "monto_estimado_crc": 0.0,
                                         "objetados": 0, "sin_monto_confiable": 0})
        g["n"] += int(n or 0)
        g["monto_estimado_crc"] += float(monto_ok or 0)
        g["objetados"] += int(objetados or 0)
        g["sin_monto_confiable"] += int(sin_monto or 0)

    filas = []
    for r in detalle:
        confiable, nota = _monto_info(r["monto"])
        obj = (bool(r["en_objetados"])
               or f_norm_py(r["stat"] or "").startswith("objetado"))
        rec = bool(r["rec_tipo"])
        grupo = _grupo_estado(r["stat"], obj, rec)
        alertas = []
        if obj:
            alertas.append("cartel objetado: la fecha de apertura puede correrse")
        if rec:
            res = r["rec_resultado"] or "sin desenlace publicado"
            alertas.append(f"recurso {r['rec_tipo']} ({res})")
        if not confiable:
            alertas.append("monto estimado no confiable (placeholder de la fuente)")
        dias = None
        if r["ap"] is not None:
            dias = (r["ap"].date() - hoy).days
        filas.append({
            "NRO_SICOP": r["nro"],
            "NRO_PROCEDIMIENTO": r["proc"],
            "INSTITUCION": r["inst"],
            "TIPO_PROCEDIMIENTO": r["tipo"],
            "MODALIDAD_PROCEDIMIENTO": r["modalidad"],
            "OBJETO": r["objeto"],
            "CLAS_OBJ": r["clas"],
            "EXCEPCION": r["excepcion"],
            "FECHA_PUBLICACION": r["pub"].isoformat() if r["pub"] else None,
            "FECHA_APERTURA": r["ap_local"],
            "DIAS_PARA_APERTURA": dias,
            "MONTO_EST": float(r["monto"]) if r["monto"] is not None else None,
            "MONTO_CONFIABLE": confiable,
            "MONTO_NOTA": nota,
            "ESTADO": r["stat"],
            "ESTADO_GRUPO": grupo,
            "VIVO": grupo in ("EN_OFERTA", "OBJETADO", "RECURRIDO", "EN_EVALUACION"),
            "OBJETADO": obj,
            "RECURRIDO": rec,
            "RECURSO_TIPO": r["rec_tipo"],
            "RECURSO_RESULTADO": r["rec_resultado"],
            "ALERTAS": alertas,
        })

    sin_conf = sum(1 for f in filas if not f["MONTO_CONFIABLE"])
    return {
        "consulta": {
            "campo": campo,
            "desde": d1.isoformat(),
            "hasta": d2.isoformat(),
            "institucion": institucion or None,
            "estado": estado or None,
            "tipo": tipo or None,
            "texto": texto or None,
            "supuesto": supuesto,
        },
        "total": total,
        "devueltas": len(filas),
        "truncado": len(filas) < total,
        "por_dia": list(por_dia.values()),
        "por_institucion": sorted(por_inst.values(), key=lambda g: (-g["n"], -g["monto_estimado_crc"])),
        "monto_total_estimado_crc": round(sum(f["monto_estimado_crc"] for f in por_inst.values()), 2),
        "montos_no_confiables_n": sin_conf,
        "procedimientos": filas,
        "corte": _corte_agenda(hoy),
        "sobre": sobre(
            "captacion (cartel: lo que se pidio)",
            None,
            extra=[
                "FECHA_APERTURA = fecha y hora oficial de apertura (cierre de recepcion de ofertas); "
                "un cartel objetado o recurrido puede tener fecha nueva",
                "MONTO_EST es estimacion del cartel, NO presupuesto adjudicado; los montos <= 1 son "
                "placeholders y se excluyen de las sumas (ver MONTO_CONFIABLE)",
                "el objeto sale de CARTEL_NM: en procedimientos vivos lineas_cartel esta vacio",
                "mira `corte.datos_hasta` antes de concluir que no hay nada: la base carga con rezago",
            ],
        ),
    }


def preguntar(pregunta):
    """FASE E: router de lenguaje natural. Clasifica la intencion, extrae
    entidades y responde con la tool gold correcta, declarando nivel de medicion
    y trampas aplicables. Sin LLM en el VPS."""
    texto = (pregunta or "").strip()
    if not texto:
        return {"error": "pregunta vacia"}

    ner = _ner(texto)
    intencion = _clasificar_intencion(texto, ner)
    mes, anio = _periodo_consulta(texto)
    termino = _termino_producto(texto, ner)
    familia = _familia_desde_termino(termino) if termino else None
    # "que calzado de seguridad se pidio en octubre" caia en MERCADO (estructura
    # del mercado). Si hay mes explicito y el termino resuelve a una familia, lo
    # que se pide es la lista de procedimientos de ese mes, no el mercado.
    if intencion == "MERCADO" and mes and familia and not ner.get("nro_sicop"):
        intencion = "BUSCAR_LICITACION"

    # --- resolver segun intencion ---
    respuesta = {"intencion": intencion, "entidades": ner}
    trampas = _trampas_aplicables(texto, ner)
    nivel = _nivel_medicion(intencion)

    try:
        if intencion == "FICHA_PROVEEDOR" and (ner["cedulas"] or ner["entidad"]):
            ced = ner["cedulas"][0] if ner["cedulas"] else ner["entidad"]["cedula"]
            respuesta["datos"] = ficha_proveedor(ced)
        elif intencion == "COMPETENCIA" and (ner["cedulas"] or ner["entidad"]):
            ced = ner["cedulas"][0] if ner["cedulas"] else ner["entidad"]["cedula"]
            respuesta["datos"] = grafo_competidores(ced, ner["familia"], limit=0)
        elif intencion == "MERCADO" and ner["familia"]:
            respuesta["datos"] = mercado_familia(ner["familia"])
        elif intencion == "PROCEDIMIENTO" and ner["nro_sicop"]:
            respuesta["datos"] = expediente(ner["nro_sicop"])
        elif intencion == "PRECIO" and ner["familia"]:
            respuesta["datos"] = precios_institucion(ner["familia"], limit=0)
        elif intencion == "AGENDA":
            # procedimientos por fecha de apertura (o de publicacion).
            d1, d2 = _parse_fecha_rango(texto)
            inst = ner.get("institucion")
            if isinstance(inst, dict):
                inst = inst.get("cedula")
            estado = "objetado" if "objetad" in f_norm_py(texto) else None
            respuesta["rango"] = {"desde": d1.isoformat() if d1 else None,
                                  "hasta": d2.isoformat() if d2 else None}
            respuesta["campo"] = _campo_agenda(texto)
            respuesta["datos"] = procedimientos_por_fecha(
                desde=d1, hasta=d2, campo=respuesta["campo"],
                institucion=inst, estado=estado, limit=0)
        elif intencion == "BUSCAR_LICITACION":
            # busqueda de licitaciones por institucion + producto y/o proveedor.
            # Si hay PROVEEDOR (ej 'donde ofertó Sondel'), el termino de producto
            # sobra: sicop busca por las ofertas del proveedor (EXISTS fact_oferta).
            if ner.get("proveedor"):
                termino = None
            if familia:
                # camino preciso: por familia UNSPSC + mes real de publicacion
                respuesta["datos"] = procedimientos_familia(
                    familia, mes=mes, anio=anio,
                    institucion=ner.get("institucion"), limit=0)
                respuesta["familia_unspsc"] = familia
                respuesta["mes_real"] = mes
            else:
                respuesta["datos"] = procedimientos_buscar(
                    institucion=ner.get("institucion"),
                    proveedor=ner.get("proveedor"),
                    termino=termino,
                    anio=anio,
                    mes=mes,
                )
        elif intencion in ("KB", "GENERAL"):
            respuesta["datos"] = kb_buscar(texto, limit=3)
        elif intencion == "SPECS":
            # specs via busqueda semantica de producto
            respuesta["datos"] = buscar_productos_semantico(texto, limit=5)
        else:
            # fallback: busqueda semantica + kb
            respuesta["datos"] = kb_buscar(texto, limit=3)
    except Exception as exc:  # noqa: BLE001
        respuesta["error"] = f"{type(exc).__name__}: {exc}"

    respuesta["nivel_medicion"] = nivel
    respuesta["trampas"] = trampas
    respuesta["sobre"] = sobre(nivel, None, extra=["respuesta del router FASE E; verificar con la tool especifica"])
    return to_plain(respuesta)


def _nivel_medicion(intencion):
    """Nivel de medicion por intencion (regla de la casa)."""
    if intencion in ("FICHA_PROVEEDOR",):
        return "mixto: captacion (adjudicaciones) + ejecucion (ordenes) segun el bloque"
    if intencion == "COMPETENCIA":
        return "captacion (adjudicaciones) por linea"
    if intencion == "MERCADO":
        return "captacion (adjudicaciones)"
    if intencion == "BUSCAR_LICITACION":
        return "captacion (cartel: lo que se pidio, mes real de publicacion)"
    if intencion == "AGENDA":
        return "captacion (cartel: lo que se pidio, por fecha de apertura o publicacion)"
    if intencion in ("PRECIO", "SPECS"):
        return "oferta (precios ofertados)"
    return "no aplica (conocimiento/regla)"


def _trampas_aplicables(texto, ner):
    """Consulta ctl_trampa para las trampas relevantes a la intencion/entidades."""
    try:
        from .models import CtlTrampa

        t = f_norm_py(texto)
        rows = list(CtlTrampa.objects.all().values("conjunto", "campo", "trampa")[:8])
        hits = []
        for r in rows:
            rt = f_norm_py(r["trampa"])
            if any(k in rt for k in t.split() if len(k) > 3):
                hits.append(r)
        return hits[:3]
    except Exception:  # noqa: BLE001
        return []


# ---- FASE §3.8: specs tecnicas + integridad (meta) ----

def producto_specs(codigo_cl, descripcion=None, limit=50):
    """Especificaciones tecnicas de un producto desde gold_atributos_producto.
    Acepta CODIGO_PRODUCTO_CL (16 dig) o una descripcion/marca para buscar."""
    from django.db.models import Count

    from .models import GoldAtributosProducto, GoldCatalogoProductos

    cod = (codigo_cl or "").strip()
    if not cod and descripcion:
        # resolver a codigo via el catalogo (substring normalizado)
        try:
            qs = GoldCatalogoProductos.objects.filter(f_norm__contains=f_norm_py(descripcion))
            r = qs.values("CODIGO_PRODUCTO_CL", "DESCRIPCION").first()
            cod = r["CODIGO_PRODUCTO_CL"] if r else None
        except Exception:  # noqa: BLE001
            cod = None
    if not cod and descripcion:
        # fallback: similitud semantica (embedder) cuando el substring no matchea
        try:
            res = buscar_productos_semantico(descripcion, limit=1).get("resultados") or []
            cod = res[0]["codigo_cl"] if res else None
        except Exception:  # noqa: BLE001
            cod = None
    if not cod:
        return {"error": "no se pudo resolver el producto", "resultados": []}

    specs = list(
        GoldAtributosProducto.objects.filter(CODIGO_PRODUCTO_CL=cod)
        .order_by("-N_LINEAS")
        .values("TIPO_ATRIBUTO", "VALOR", "UNIDAD", "N_LINEAS", "CANTIDAD_ADJUDICADA", "MARCA")
    )
    catalogo = GoldCatalogoProductos.objects.filter(CODIGO_PRODUCTO_CL=cod).values(
        "DESCRIPCION", "MARCA", "MODELO", "FAMILIA_UNSPSC").first()
    # agrupar por atributo
    agrupado = {}
    for s in specs:
        k = s["TIPO_ATRIBUTO"]
        agrupado.setdefault(k, []).append(
            {"valor": s["VALOR"], "unidad": s["UNIDAD"], "n_lineas": s["N_LINEAS"],
             "cantidad_adjudicada": s["CANTIDAD_ADJUDICADA"], "marca": s["MARCA"]}
        )
    return to_plain({
        "codigo_cl": cod,
        "producto": catalogo,
        "n_atributos": len(specs),
        "specs": agrupado,
        "resumen": {k: len(v) for k, v in agrupado.items()},
        "sobre": sobre("specs del catalogo (adjudicaciones+ejecucion)", None,
                       extra=["cobertura solo sobre productos adjudicados"]),
    })


def integridad(tabla=None, mes=None, moneda=False):
    """FASE §3.8: consulta el esquema meta (auditoria del paquete COMPLETO):
    claves canonicas, censo mes-tabla, huecos por mes, subregistro de monedas."""
    from django.db import connection

    out = {"sobre": "esquema meta: auditoria de integridad (paquete Alejandro COMPLETO)"}
    with connection.cursor() as cur:
        if tabla:
            cur.execute("SELECT * FROM meta.claves_canonicas WHERE tabla=%s", [tabla])
            cols = [c[0] for c in cur.description]
            out["claves_canonicas"] = [dict(zip(cols, r)) for r in cur.fetchall()]
            cur.execute(
                "SELECT aaaamm, filas_zip, filas_base, pct_cargado, veredicto, nota "
                "FROM meta.censo_mes_tabla WHERE tabla=%s ORDER BY aaaamm LIMIT 60", [tabla])
            cols = [c[0] for c in cur.description]
            out["censo"] = [dict(zip(cols, r)) for r in cur.fetchall()]
        elif mes:
            cur.execute(
                "SELECT tabla, filas FROM meta.mapa_huecos_mes WHERE mes=%s", [mes])
            cols = [c[0] for c in cur.description]
            out["huecos_mes"] = [dict(zip(cols, r)) for r in cur.fetchall()]
        else:
            cur.execute("SELECT tabla, count(*) n FROM meta.claves_canonicas GROUP BY 1")
            out["tablas_auditadas"] = [{"tabla": r[0], "n": r[1]} for r in cur.fetchall()]
            cur.execute("SELECT veredicto, count(*) n FROM meta.censo_mes_tabla GROUP BY 1 ORDER BY 2 DESC")
            out["veredictos_censo"] = [{"veredicto": r[0], "n": r[1]} for r in cur.fetchall()]
            cur.execute("SELECT mes, count(*) n FROM meta.mapa_huecos_mes GROUP BY 1 ORDER BY 1 LIMIT 12")
            out["huecos_por_mes_top"] = [{"mes": r[0], "n": r[1]} for r in cur.fetchall()]
        # huecos IRRECUPERABLES de la fuente (declarados en meta.hueco_declarado)
        try:
            if tabla:
                cur.execute(
                    "SELECT mes, tipo, motivo FROM meta.hueco_declarado "
                    "WHERE conjunto=%s ORDER BY mes LIMIT 200", [tabla])
                cols = [c[0] for c in cur.description]
                out["huecos_fuente"] = [dict(zip(cols, r)) for r in cur.fetchall()]
            elif mes:
                cur.execute(
                    "SELECT conjunto, tipo, motivo FROM meta.hueco_declarado "
                    "WHERE mes=%s ORDER BY conjunto LIMIT 200", [mes])
                cols = [c[0] for c in cur.description]
                out["huecos_fuente"] = [dict(zip(cols, r)) for r in cur.fetchall()]
            else:
                cur.execute("SELECT tipo, count(*) n FROM meta.hueco_declarado GROUP BY 1 ORDER BY 2 DESC")
                out["huecos_fuente_por_tipo"] = [{"tipo": r[0], "n": r[1]} for r in cur.fetchall()]
                cur.execute("SELECT conjunto, count(*) n FROM meta.hueco_declarado GROUP BY 1 ORDER BY 2 DESC LIMIT 20")
                out["huecos_fuente_por_conjunto"] = [{"conjunto": r[0], "n": r[1]} for r in cur.fetchall()]
        except Exception:  # noqa: BLE001
            out["huecos_fuente"] = "no declarados aun (manage.py declarar_huecos)"
        if moneda:
            cur.execute("SELECT clase, anio, moneda, n_ordenes, monto_original FROM meta.moneda_subregistro")
            cols = [c[0] for c in cur.description]
            out["subregistro_moneda"] = [dict(zip(cols, r)) for r in cur.fetchall()]
    return to_plain(out)
