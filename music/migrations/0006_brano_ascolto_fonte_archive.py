from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("music", "0005_brano_ascolto_cache"),
    ]

    operations = [
        migrations.AlterField(
            model_name="brano",
            name="ascolto_fonte",
            field=models.CharField(
                blank=True,
                choices=[
                    ("bandcamp", "Bandcamp"),
                    ("archive", "Internet Archive"),
                    ("youtube", "YouTube"),
                ],
                max_length=20,
                null=True,
            ),
        ),
    ]
