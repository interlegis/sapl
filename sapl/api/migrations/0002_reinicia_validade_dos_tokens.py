from django.db import migrations
from django.utils import timezone


def reinicia_validade(apps, schema_editor):
    """Tokens passam a expirar. A validade dos que já existem conta a partir
    desta atualização, e não da criação, que pode ter sido há anos."""
    apps.get_model('authtoken', 'Token').objects.update(
        created=timezone.now())


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(reinicia_validade, migrations.RunPython.noop),
    ]
