from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.http import HttpResponse

from accounts.views import najva_service_worker

urlpatterns = [
    path('secret-admin-panel/', admin.site.urls),
    path('', include('music.urls')),  # 👈 تمام مسیرهای موزیک، سایتمپ و ربات اینجاست
    path('accounts/', include('accounts.urls')),
    path('payments/', include('payments.urls')),
    path('admin-dashboard/', include('dashboard.urls')),
    path('najva-messaging-sw.js', najva_service_worker, name='najva_service_worker'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
