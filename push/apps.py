from django.apps import AppConfig


class PushConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'push'
    verbose_name = 'Push no celular'

    def ready(self):
        from . import sinais  # noqa: F401 — liga os receivers das fontes que gravam com .create()
        from . import sinais_pessoas  # noqa: F401 — feedback, vaga, uniforme
        from . import sinais_unidb  # noqa: F401
