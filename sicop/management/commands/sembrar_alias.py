"""Siembra los alias curados en dim_entidad (los que usa el resolver de texto
libre: 'la caja' -> 4000042147).

Por que existe: `sync_dim_entidad` escribe alias='[]' siempre y no habia ninguna
fuente de alias, asi que dim_entidad tenia 0 entidades con alias y consultas
como "licitaciones de calzado de la caja" no resolvian la institucion.

Es idempotente: reemplaza la lista de alias de cada cedula por la curada.

Uso: python manage.py sembrar_alias
"""
import json

from django.core.management.base import BaseCommand
from django.db import connection

# (tipo, cedula, [alias tal como los dice la gente])
ALIASES = [
    ("INSTITUCION", "4000042139", ["la electrica", "el ice", "ice"]),
    ("INSTITUCION", "4000042147", ["la caja", "el seguro", "ccss",
                                   "caja costarricense de seguro social"]),
    ("INSTITUCION", "4000042146", ["el cnp", "consejo nacional de produccion"]),
    ("INSTITUCION", "2100042014", ["el minae", "minae", "ambiente y energia"]),
    ("INSTITUCION", "3007610100", ["cen-cinai", "cen cinai"]),
    ("PROVEEDOR", "3101095926", ["sondel"]),
    ("PROVEEDOR", "3101111127", ["marluvas"]),
    ("PROVEEDOR", "3101086562", ["esosa"]),
]


class Command(BaseCommand):
    help = "Siembra alias curados (la caja, la electrica, sondel, ...) en dim_entidad."

    def handle(self, *args, **opts):
        total = 0
        with connection.cursor() as cur:
            for tipo, cedula, alias in ALIASES:
                crudo = json.dumps(alias, ensure_ascii=False)
                cur.execute(
                    """
                    UPDATE dim_entidad
                       SET alias = %s::jsonb,
                           alias_norm = (
                               SELECT coalesce(jsonb_agg(f_norm(x)), '[]'::jsonb)
                                 FROM jsonb_array_elements_text(%s::jsonb) x
                           )
                     WHERE tipo = %s AND cedula = %s
                    """,
                    [crudo, crudo, tipo, cedula],
                )
                if cur.rowcount:
                    total += 1
                else:
                    self.stdout.write(self.style.WARNING(
                        f"sin fila en dim_entidad: {tipo} {cedula}"))
        self.stdout.write(self.style.SUCCESS(
            f"alias sembrados en {total} entidades de {len(ALIASES)}"))
