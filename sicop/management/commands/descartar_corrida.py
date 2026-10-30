"""Marca corridas como DESCARTADA (no las borra): no publicaron dato y ya
fueron reemplazadas por una corrida completa.

El panel de Atlas oculta las DESCARTADA; la fila sigue en ctl_corrida para
auditoria (append-only: nunca se borra historia).

Uso:
  python manage.py descartar_corrida diario-20261030-000006 diario-20261028-000005
  python manage.py descartar_corrida <id> --motivo "murio por OOM, reemplazada"
"""
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from sicop.models import CtlCorrida

# Solo se descarta lo que NO sirvio dato. Una PUBLICADO no se toca: es la que
# respalda lo que se esta sirviendo.
DESCARTABLES = ("FALLIDA", "BLOQUEADO", "EN_CURSO")


class Command(BaseCommand):
    help = "Marca corridas fallidas/bloqueadas como DESCARTADA (las oculta del Atlas)."

    def add_arguments(self, parser):
        parser.add_argument("corridas", nargs="+", help="CORRIDA_ID (uno o varios)")
        parser.add_argument("--motivo", default="reemplazada por una corrida completa")

    def handle(self, *args, **opts):
        motivo = opts["motivo"]
        for cid in opts["corridas"]:
            c = CtlCorrida.objects.filter(CORRIDA_ID=cid).first()
            if not c:
                raise CommandError(f"no existe la corrida {cid}")
            if c.ESTADO not in DESCARTABLES:
                raise CommandError(
                    f"{cid} esta {c.ESTADO}: solo se descarta {DESCARTABLES}")
            notas = f"{c.NOTAS or ''} | descartada: {motivo}".strip(" |")
            CtlCorrida.objects.filter(CORRIDA_ID=cid).update(
                ESTADO="DESCARTADA", NOTAS=notas, CERRADO_EN=timezone.now())
            self.stdout.write(self.style.SUCCESS(f"{cid}: {c.ESTADO} -> DESCARTADA"))
