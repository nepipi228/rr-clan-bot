from . import admin, panel, public, war

# panel первым: в личке /start открывает админ-панель
routers = [panel.router, public.router, admin.router, war.router]
