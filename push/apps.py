from django.apps import AppConfig


class PushConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'push'
    verbose_name = 'Push no celular'

    def ready(self):
        from . import sinais  # noqa: F401 — liga os receivers das fontes que gravam com .create()
