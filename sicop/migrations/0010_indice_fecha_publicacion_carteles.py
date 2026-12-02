# Indice para la agenda por fecha de publicacion (sicop_procedimientos_por_fecha).
# Sin el, filtrar un mes de publicaciones hacia un seq scan de todo sicop_carteles.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sicop", "0009_fact_oferta_precision_bronce"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="sicopcarteles",
            index=models.Index(fields=["FECHA_PUBLICACION"],
                               name="sicop_carte_FECHA_P_715086_idx"),
        ),
    ]
