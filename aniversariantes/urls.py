from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import EventoViewSet, HomenageadoViewSet

router = DefaultRouter()
router.register(r'eventos', EventoViewSet, basename='AniversarianteEvento')
router.register(r'homenageados', HomenageadoViewSet, basename='AniversarianteHomenageado')

urlpatterns = [path('', include(router.urls))]
