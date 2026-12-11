from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, scoped_session, sessionmaker


def database_url(config) -> str:
    return f"postgresql://{config['DB_USER']}:{config['DB_PASSWORD']}@{config['DB_HOST']}:{config['DB_PORT']}/{config['DB_NAME']}"


def create_session(app):
    engine = create_engine(database_url(app.config))

    session = scoped_session(sessionmaker(bind=engine))
    return session


def create_session_factory(app) -> sessionmaker:
    """One engine (and connection pool) for a long-lived background thread."""
    engine = create_engine(database_url(app.config), pool_pre_ping=True)
    return sessionmaker(bind=engine)


class Base(DeclarativeBase):
    pass
