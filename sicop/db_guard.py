"""Guarda de conexion para los procesos de larga vida (MCP, celery).

Sintoma real (2026-10-30, contenedor mcp): durante la recarga del ciclo diario
las tools empezaron a fallar con

    psycopg.OperationalError: the connection is closed

y siguieron fallando en TODAS las llamadas. La conexion de psycopg estaba
cerrada pero Django conservaba la referencia (`self.connection is not None`), y
`ensure_connection()` solo reconecta cuando es `None`; `_cursor()` entonces pide
un cursor sobre un objeto muerto. El hilo queda inservible hasta reiniciar el
contenedor.

El arreglo: si la conexion de abajo esta cerrada, soltarla (None) para que
Django reconecte. No se toca nada dentro de un bloque atomico: ahi una conexion
cerrada significa transaccion rota y debe fallar como hoy.
"""
from django.db.backends.base.base import BaseDatabaseWrapper

_original = BaseDatabaseWrapper.ensure_connection


def _ensure_connection(self):
    conn = self.connection
    if conn is not None and getattr(conn, "closed", False) and not self.in_atomic_block:
        # conexion muerta con referencia viva: soltarla para reconectar
        self.connection = None
        self.closed_in_transaction = False
        self.needs_rollback = False
        self.run_on_commit = []
    return _original(self)


def instalar():
    """Idempotente: se llama desde AppConfig.ready() en cada proceso."""
    if getattr(BaseDatabaseWrapper, "_sicop_guarda_conexion", False):
        return
    BaseDatabaseWrapper.ensure_connection = _ensure_connection
    BaseDatabaseWrapper._sicop_guarda_conexion = True
