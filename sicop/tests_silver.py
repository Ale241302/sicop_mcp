from decimal import Decimal

from django.test import SimpleTestCase

from sicop import silver
from sicop.models import FactOferta


class PrecisionOfertaTest(SimpleTestCase):
    def test_campos_monetarios_conservan_precision_de_bronce(self):
        for nombre in ("CANTIDAD_OFERTADA", "PU_OFERTADO_ORIG", "PU_OFERTADO_CRC"):
            campo = FactOferta._meta.get_field(nombre)
            self.assertEqual(campo.max_digits, 24, nombre)
            self.assertEqual(campo.decimal_places, 4, nombre)

    def test_crc_conserva_precio_fuente_grande(self):
        precio = Decimal("433217452640219.0000")
        self.assertEqual(silver._crc(precio, "CRC", Decimal("469.6900")), precio)
