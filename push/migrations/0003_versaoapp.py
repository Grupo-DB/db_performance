from django.db import migrations, models


def criar_linhas(apps, schema_editor):
    VersaoApp = apps.get_model('push', 'VersaoApp')
    VersaoApp.objects.get_or_create(plataforma='android', defaults={'ultima': '1.2.32'})
    VersaoApp.objects.get_or_create(plataforma='ios', defaults={'ultima': '1.2.32', 'url_loja': 'itms-beta://'})


class Migration(migrations.Migration):

    dependencies = [
        ('push', '0002_suprimentos'),
    ]

    operations = [
        migrations.CreateModel(
            name='VersaoApp',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('plataforma', models.CharField(choices=[('android', 'Android'), ('ios', 'iOS')], max_length=10, unique=True)),
                ('ultima', models.CharField(blank=True, default='', help_text='Ex.: 1.2.33. Mostra o aviso com "Depois" para quem está abaixo.', max_length=20, verbose_name='última versão')),
                ('minima', models.CharField(blank=True, default='', help_text='Abaixo dela o app fica bloqueado até atualizar. Vazio = sem bloqueio.', max_length=20, verbose_name='versão mínima')),
                ('url_loja', models.CharField(blank=True, default='', help_text='iPhone: itms-beta:// abre o TestFlight. Android: vazio usa a Play.', max_length=255, verbose_name='link da loja')),
                ('mensagem', models.TextField(blank=True, default='', help_text='Opcional: o que mudou, aparece na janela.')),
                ('atualizado_em', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': 'versão do app',
                'verbose_name_plural': 'versões do app',
            },
        ),
        migrations.RunPython(criar_linhas, migrations.RunPython.noop),
    ]
