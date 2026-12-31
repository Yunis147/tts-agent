from sqlalchemy import URL, create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

from server.config.settings import ReaderSettings


def mysql_engine(
    *,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    connect_timeout: int,
    read_timeout: int,
    write_timeout: int,
) -> Engine:
    url = URL.create(
        "mysql+mysqlconnector",
        username=user,
        password=password,
        host=host,
        port=port,
        database=database,
    )
    return create_engine(
        url,
        connect_args={
            "connection_timeout": connect_timeout,
            "read_timeout": read_timeout,
            "write_timeout": write_timeout,
            "allow_local_infile": False,
        },
        hide_parameters=True,
        poolclass=NullPool,
    )


def reader_engine(settings: ReaderSettings) -> Engine:
    if not isinstance(settings, ReaderSettings):
        raise TypeError("The runtime connection requires ReaderSettings")
    return mysql_engine(
        host=settings.host,
        port=settings.port,
        database=settings.database,
        user=settings.user,
        password=settings.password.get_secret_value(),
        connect_timeout=settings.connect_timeout,
        read_timeout=settings.read_timeout,
        write_timeout=settings.write_timeout,
    )
