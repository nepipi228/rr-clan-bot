# Точка входа для хостингов с панелью (Pterodactyl и т.п.), где указывают файл запуска.
# Эквивалент команды: python -m bot
import asyncio

from bot.__main__ import main

if __name__ == "__main__":
    asyncio.run(main())
