from django.apps import AppConfig


class AprendizesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'aprendizes'
    verbose_name = 'Acompanhamento Período de Experiência'

    def ready(self):
        from . import signals  # noqa: F401 — colaborador × acompanhamento
