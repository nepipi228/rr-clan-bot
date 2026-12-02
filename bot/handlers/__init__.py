from . import admin, player, tracker, war

# порядок важен: tracker ловит все сообщения и должен быть последним
routers = [player.router, admin.router, war.router, tracker.router]
