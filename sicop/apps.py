from django.apps import AppConfig


class SicopConfig(AppConfig):
    name = 'sicop'

    def ready(self):
        # Procesos de larga vida (mcp, celery): si la conexion de psycopg se
        # cierra por debajo, Django se queda con la referencia y el hilo falla
        # para siempre con "the connection is closed". Ver sicop/db_guard.py.
        from .db_guard import instalar

        instalar()
