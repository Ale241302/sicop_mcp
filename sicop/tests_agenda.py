"""Tests de la agenda por fecha (sicop_procedimientos_por_fecha).

Cubren lo que hacia imposible responder "que cierra manana":
  1. parseo de fechas en lenguaje natural (hoy, manana, esta semana, 3/12...)
  2. monto estimado: placeholders (<= 1) marcados como no confiables
  3. estado normalizado + banderas OBJETADO / RECURRIDO
  4. filtro de objeto con sinonimos (calzado -> bota/zapato)
  5. la tool queda expuesta en el servidor MCP (no "la tool no existe")

No tocan la base: son deterministas (SimpleTestCase).
"""
from datetime import date

from django.test import SimpleTestCase

from sicop import queries


class ParseFechaRangoTest(SimpleTestCase):
    """El parser de fechas es el corazon de 'que cierra manana'."""

    HOY = date(2026, 12, 2)  # miercoles

    def r(self, txt):
        return queries._parse_fecha_rango(txt, hoy=self.HOY)

    def test_hoy(self):
        self.assertEqual(self.r("que cierra hoy"), (self.HOY, self.HOY))

    def test_manana_con_y_sin_acento(self):
        esperado = (date(2026, 12, 3), date(2026, 12, 3))
        self.assertEqual(self.r("que cierra mañana"), esperado)
        self.assertEqual(self.r("que cierra manana"), esperado)

    def test_pasado_manana(self):
        self.assertEqual(self.r("pasado mañana")[0], date(2026, 12, 4))

    def test_ayer(self):
        self.assertEqual(self.r("lo que cerro ayer")[0], date(2026, 12, 1))

    def test_esta_semana_llega_al_domingo(self):
        self.assertEqual(self.r("que abre esta semana"),
                         (self.HOY, date(2026, 12, 6)))

    def test_proxima_semana_es_lunes_a_domingo(self):
        self.assertEqual(self.r("la proxima semana"),
                         (date(2026, 12, 7), date(2026, 12, 13)))

    def test_este_mes(self):
        self.assertEqual(self.r("lo que cierra este mes"),
                         (self.HOY, date(2026, 12, 31)))

    def test_dia_de_la_semana(self):
        self.assertEqual(self.r("que cierra el jueves")[0], date(2026, 12, 3))

    def test_en_n_dias(self):
        self.assertEqual(self.r("en los proximos 10 dias"),
                         (self.HOY, date(2026, 12, 12)))

    def test_dia_y_mes_con_nombre(self):
        self.assertEqual(self.r("3 de diciembre")[0], date(2026, 12, 3))

    def test_rango_con_nombre_de_mes(self):
        self.assertEqual(self.r("del 3 al 5 de diciembre"),
                         (date(2026, 12, 3), date(2026, 12, 5)))

    def test_mes_con_anio(self):
        self.assertEqual(self.r("diciembre 2026"),
                         (date(2026, 12, 1), date(2026, 12, 31)))

    def test_fecha_iso(self):
        self.assertEqual(self.r("aperturas 2026-12-03"),
                         (date(2026, 12, 3), date(2026, 12, 3)))

    def test_fecha_con_barras(self):
        self.assertEqual(self.r("que cierra 3/12"),
                         (date(2026, 12, 3), date(2026, 12, 3)))

    def test_sin_fecha_no_inventa(self):
        self.assertEqual(self.r("que licitaciones saco el ICE"), (None, None))

    def test_texto_vacio(self):
        self.assertEqual(queries._parse_fecha_rango("", hoy=self.HOY), (None, None))


class MontoTest(SimpleTestCase):
    """Los montos simbolicos de 1 no son presupuesto: se marcan y no se suman."""

    def test_placeholder_uno_no_es_confiable(self):
        confiable, nota = queries._monto_info(1)
        self.assertFalse(confiable)
        self.assertIn("placeholder", nota)

    def test_cero_no_es_confiable(self):
        self.assertFalse(queries._monto_info(0)[0])

    def test_nulo_no_es_confiable(self):
        self.assertFalse(queries._monto_info(None)[0])

    def test_monto_real_es_confiable(self):
        confiable, nota = queries._monto_info(1558154)
        self.assertTrue(confiable)
        self.assertIsNone(nota)


class EstadoTest(SimpleTestCase):
    """Estado normalizado + banderas de cartel objetado/recurrido."""

    def test_en_recepcion_de_ofertas_esta_vivo(self):
        self.assertEqual(queries._grupo_estado("En recepción de ofertas"), "EN_OFERTA")

    def test_objetado_manda_sobre_publicado(self):
        self.assertEqual(queries._grupo_estado("Publicado", objetado=True), "OBJETADO")

    def test_recurrido_manda_sobre_publicado(self):
        self.assertEqual(queries._grupo_estado("Publicado", recurrido=True), "RECURRIDO")

    def test_contrato_no_esta_vivo(self):
        self.assertEqual(queries._grupo_estado("Contrato"), "CONTRATADO")

    def test_adjudicado(self):
        self.assertEqual(queries._grupo_estado("Adjudicado"), "ADJUDICADO")

    def test_desierto(self):
        self.assertEqual(queries._grupo_estado("Desierto"), "CERRADO_SIN_ADJUDICACION")


class FiltroObjetoTest(SimpleTestCase):
    """El objeto del cartel se filtra con sinonimos: calzado = bota/zapato."""

    def test_calzado_expande_sinonimos(self):
        sql, params = queries._cond_texto_sql("calzado de seguridad")
        self.assertIn("CARTEL_NM", sql)
        self.assertIn("%bota%", params)
        self.assertIn("%zapato%", params)

    def test_sin_termino_no_filtra(self):
        self.assertEqual(queries._cond_texto_sql(""), ("true", []))


class ConsultaAgendaTest(SimpleTestCase):
    """El router distingue agenda por fecha de busqueda por institucion."""

    def test_cierra_manana_es_agenda(self):
        self.assertTrue(queries._es_consulta_agenda("cuantas licitaciones cierran mañana"))

    def test_que_abre_esta_semana_es_agenda(self):
        self.assertTrue(queries._es_consulta_agenda("que abre esta semana"))

    def test_sacar_licitaciones_sin_fecha_no_es_agenda(self):
        self.assertFalse(queries._es_consulta_agenda("cuantas licitaciones saco el ICE"))

    def test_campo_publicacion(self):
        self.assertEqual(queries._campo_agenda("que se publico en octubre"), "publicacion")
        self.assertEqual(queries._campo_agenda("que cierra en octubre"), "apertura")

    def test_lo_que_saco_la_institucion_en_un_mes_es_publicacion(self):
        # 'cuantas licitaciones saco el ICE en diciembre' = lo publicado ese mes
        self.assertEqual(
            queries._campo_agenda("cuantas licitaciones saco el ICE en diciembre"),
            "publicacion")
        self.assertTrue(
            queries._es_consulta_agenda("cuantas licitaciones saco el ICE en diciembre"))

    def test_ficha_de_un_proveedor_no_se_desvia_a_busqueda(self):
        ner = {"cedulas": [], "nro_sicop": None, "familia": None, "institucion": None,
               "proveedor": {"tipo": "PROVEEDOR", "cedula": "3101111127"},
               "entidad": {"tipo": "PROVEEDOR", "cedula": "3101111127"}}
        self.assertEqual(queries._clasificar_intencion("ficha de marluvas", ner),
                         "FICHA_PROVEEDOR")
        self.assertEqual(queries._clasificar_intencion("donde oferto marluvas", ner),
                         "BUSCAR_LICITACION")


class ToolExpuestaTest(SimpleTestCase):
    """La tool debe aparecer en el servidor MCP: nada de 'la tool no existe'."""

    def test_tool_registrada(self):
        from sicop.mcp_server import mcp

        nombres = [t.name for t in mcp._tool_manager.list_tools()]
        self.assertIn("sicop_procedimientos_por_fecha", nombres)

    def test_documentada_en_el_atlas(self):
        from sicop.atlas.tool_docs import CATEGORIAS, DOCS

        self.assertIn("sicop_procedimientos_por_fecha", DOCS)
        en_categorias = [t for _, tools in CATEGORIAS for t in tools]
        self.assertIn("sicop_procedimientos_por_fecha", en_categorias)
