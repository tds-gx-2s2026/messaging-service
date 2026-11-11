import os

# Antes de importar app: los tests unitarios no se conectan, sólo se crea el engine.
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://messaging_user:messaging_pass@localhost:5435/messaging_db_test",
)
os.environ.setdefault("INTERNAL_API_KEY", "test-internal-key")
os.environ["NOTIFICATION_SERVICE_URL"] = ""
