from django.contrib.auth import views as auth_views
from django.urls import path

from config.throttling import limit_logins

from . import views

urlpatterns = [
    path("login/", limit_logins(auth_views.LoginView.as_view(template_name="auth/login.html",
                                                             redirect_authenticated_user=True)), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("signup/", views.signup, name="signup"),
]
