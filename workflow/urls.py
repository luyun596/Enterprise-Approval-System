from django.urls import path
from . import management_views, views

urlpatterns = [
    path('', views.available, name='workflow_available'),
    path('<int:pk>/new/', views.create, name='workflow_create'),
    path('templates/', management_views.templates, name='workflow_templates'),
    path('templates/new/', management_views.designer, name='workflow_new'),
    path('templates/<int:pk>/edit/', management_views.designer, name='workflow_edit'),
    path('templates/<int:pk>/toggle/', management_views.toggle, name='workflow_toggle'),
    path('templates/<int:pk>/versions/', management_views.versions, name='workflow_versions'),
]
