from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sicop", "0008_ctlretencion_ctlsello_ctltrampa_dimentidad_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="factoferta",
            name="CANTIDAD_OFERTADA",
            field=models.DecimalField(blank=True, decimal_places=4, max_digits=24, null=True),
        ),
        migrations.AlterField(
            model_name="factoferta",
            name="PU_OFERTADO_ORIG",
            field=models.DecimalField(blank=True, decimal_places=4, max_digits=24, null=True),
        ),
        migrations.AlterField(
            model_name="factoferta",
            name="PU_OFERTADO_CRC",
            field=models.DecimalField(blank=True, decimal_places=4, max_digits=24, null=True),
        ),
    ]
