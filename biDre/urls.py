from django.urls import path

from . import views

urlpatterns = [
    path('', views.DemonstrativoView.as_view(), name='bi-dre'),
]
