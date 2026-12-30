from django.urls import path

from . import views

app_name = "assistant"

urlpatterns = [
    path("assistant/chat/", views.ChatView.as_view(), name="chat"),
]
