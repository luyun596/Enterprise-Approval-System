from django.urls import include, path
from django.contrib.auth import views as auth
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from approval import attachments, views as v
from approval.forms import LoginForm
urlpatterns=[
 path('',v.dashboard,name='dashboard'),
 path('accounts/register/',v.register,name='register'),
 path('accounts/login/',auth.LoginView.as_view(template_name='login.html', authentication_form=LoginForm, redirect_authenticated_user=True),name='login'),
 path('accounts/logout/',auth.LogoutView.as_view(),name='logout'),
 path('accounts/profile/',v.profile,name='profile'),path('accounts/password/',v.password,name='password'),
 path('applications/',v.applications,name='applications'),
 path('applications/new/<str:kind>/',v.create,name='create'),
 path('applications/<int:pk>/',v.detail,name='detail'),
 path('applications/<int:pk>/edit/',v.edit,name='edit'),
 path('applications/<int:pk>/copy/',v.copy_application,name='copy'),
 path('applications/<int:pk>/delete/',v.delete_application,name='delete'),
 path('applications/<int:pk>/action/<str:action>/',v.action,name='action'),
 path('applications/<int:pk>/upload/',attachments.upload,name='upload'),
 path('attachments/<int:pk>/download/',attachments.download,name='download'),
 path('attachments/<int:pk>/preview/',attachments.download,{'preview':True},name='preview'),
 path('attachments/<int:pk>/delete/',attachments.delete_file,name='delete_file'),
 path('tasks/',v.tasks,name='tasks'),path('tasks/done/',v.tasks,{'done':True},name='done'),
 path('notifications/',v.notifications,name='notifications'),path('notifications/poll/',v.poll,name='poll'),
 path('statistics/',v.statistics,name='statistics'),path('manage/',v.management,name='management'),
 path('workflow/',include('workflow.urls')),
 path('independent-workflow/',include(('workflow.urls','workflow'),namespace='legacy_workflow')),
]
urlpatterns+=staticfiles_urlpatterns()
