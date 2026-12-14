from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import GalpaoViewSet, MedicaoViewSet

router = DefaultRouter()
router.register(r'galpoes', GalpaoViewSet, basename='Galpao')
router.register(r'medicoes', MedicaoViewSet, basename='GalpaoMedicao')

urlpatterns = [path('', include(router.urls))]
