import os
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase, with_loader_criteria

# Import settings - handle both package and direct execution
try:
    from .config import settings
except ImportError:
    from config import settings

# API processes and long-lived Celery workers must discard connections left
# behind by a PostgreSQL restart before handing them to a new transaction.
engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

class Base(DeclarativeBase):
    pass

def get_db():
    db = SessionLocal()
    event.listen(db, "do_orm_execute", _scope_request_assets)
    try:
        yield db
    finally:
        db.close()


def _scope_request_assets(state):
    """Apply the asset's privacy even to indirect lookups, lists, and stored files.

    Workers use SessionLocal directly. The internal synchronization account
    must also see private assets to maintain them and complete their release.
    """
    if not state.is_orm_statement or not state.is_select or state.session.info.get("jrc_service_account"):
        return
    from .models.asset import Asset

    viewer_id = state.session.info.get("asset_viewer_id")
    visible = Asset.jrc_pending_creation.is_(False)
    if viewer_id is not None:
        visible = visible | (Asset.created_by == viewer_id)
    state.statement = state.statement.options(with_loader_criteria(Asset, visible, include_aliases=True))
