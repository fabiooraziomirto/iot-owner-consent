from django.conf.urls import url
from iotronic_ui.iot.s4t import views

urlpatterns = [
    url(r'^$', views.IndexView.as_view(), name='index'),
    url(r'^graph/$', views.GraphView.as_view(), name='graph'),
]
